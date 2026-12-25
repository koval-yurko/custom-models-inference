"""TTS-B server for the local Mac: Qwen3-TTS Base on mlx-audio, 1 pinned model (docs/research/20-tts-local-mac.md).

It runs in the venv of .local/tts-b/ (model.py `command`), on 127.0.0.1, with no key check (the Caddy gateway checks
LOCAL_API_KEY). The stock mlx_audio.server is not used: it loads any model a caller names and opens local files named
in ref_audio. This server takes only the TTS-B fields (the vLLM-Omni body of the cloud TTS-B):
  POST /v1/audio/speech  {input, ref_audio (data URL), ref_text, language, response_format, stream, stream_format}
  GET  /health           200 after the model is loaded; "busy": true while a request holds the GPU
A stream is raw 16-bit mono PCM at the model rate (24 kHz). Requests run 1 at a time (1 Metal GPU).
Each request writes a start line and an end line (done, client gone or error) to server.log.
Env: HOST, PORT, MODEL_DIR (the weights), SERVED_MODEL (the accepted `model` value).
"""

import base64, binascii, os

FORMATS = {"wav", "mp3", "flac", "opus", "pcm"}
LANGUAGES = {"auto", "chinese", "english", "german", "italian", "portuguese", "spanish", "japanese", "korean",
             "french", "russian"}  # codec_language_id of the 1.7B Base config, plus "auto"
MAX_INPUT = 5000  # characters: about 5 minutes of speech
MAX_REF_BYTES = 10 * 1024 * 1024  # a clone clip is 5 to 10 s; 10 MB is far above that


class BadRequest(ValueError):
    pass


def ref_bytes(value) -> bytes:
    """The audio bytes of a data URL. Anything else (a path, a URL, plain text) is a BadRequest."""
    if not isinstance(value, str) or not value.startswith("data:"):
        raise BadRequest("ref_audio must be a data URL: data:audio/wav;base64,...")
    header, _, payload = value.partition(",")
    if not header.endswith(";base64") or not payload:
        raise BadRequest("ref_audio must be a base64 data URL")
    if len(payload) > MAX_REF_BYTES * 4 // 3 + 4:
        raise BadRequest("ref_audio is larger than 10 MB")
    try:
        return base64.b64decode(payload, validate=True)
    except (binascii.Error, ValueError):
        raise BadRequest("ref_audio is not valid base64") from None


def check_request(body, served: str) -> dict:
    """The generate arguments of a request body, or a BadRequest. Unknown fields are ignored (speed, max_new_tokens)."""
    if not isinstance(body, dict):
        raise BadRequest("the body must be a JSON object")
    if body.get("model") not in (None, "", served):
        raise BadRequest(f"model must be {served}")
    text = body.get("input")
    if not isinstance(text, str) or not text.strip():
        raise BadRequest("input must be a non-empty string")
    if len(text) > MAX_INPUT:
        raise BadRequest(f"input is longer than {MAX_INPUT} characters")
    if body.get("voice"):
        raise BadRequest("this model has no fixed voices: send ref_audio and ref_text")
    ref_text = body.get("ref_text")
    if not isinstance(ref_text, str) or not ref_text.strip():
        raise BadRequest("ref_text (the words of ref_audio) is required")
    language = str(body.get("language") or "auto").lower()
    if language not in LANGUAGES:
        raise BadRequest(f"language must be one of {', '.join(sorted(LANGUAGES))}")
    stream = body.get("stream", False)
    if not isinstance(stream, bool):
        raise BadRequest("stream must be true or false")
    fmt = str(body.get("response_format") or ("pcm" if stream else "wav")).lower()
    if fmt not in FORMATS:
        raise BadRequest(f"response_format must be one of {', '.join(sorted(FORMATS))}")
    if stream and (fmt != "pcm" or body.get("stream_format", "audio") != "audio"):
        raise BadRequest('a stream is raw PCM only: response_format "pcm", stream_format "audio"')
    return {"text": text, "ref": ref_bytes(body.get("ref_audio")), "ref_text": ref_text, "lang_code": language,
            "format": fmt, "stream": stream}


def main():
    import asyncio, io, logging, time
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import asynccontextmanager

    import anyio
    import mlx.core as mx
    import numpy as np
    import uvicorn
    from fastapi import FastAPI, Request
    from fastapi.responses import JSONResponse, Response, StreamingResponse
    from mlx_audio.audio_io import write as audio_write
    from mlx_audio.tts.generate import load_audio
    from mlx_audio.tts.utils import load_model

    served = os.environ.get("SERVED_MODEL", "Qwen/Qwen3-TTS-12Hz-1.7B-Base")
    state = {}
    # Every MLX call runs on this 1 thread, and one request at a time holds `gpu_lock` (1 Metal GPU). An asyncio
    # lock, not a threading one: a client that hangs up mid-stream once left a paused generator holding a
    # threading.Lock, and every later request waited forever (eleven-labs-english-agent, 2026-12-24).
    gpu = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mlx")
    gpu_lock = asyncio.Lock()

    def on_gpu(fn, *args):
        return asyncio.wrap_future(gpu.submit(fn, *args))

    log = logging.getLogger("uvicorn.error")  # the stream and format of the uvicorn lines in server.log

    @asynccontextmanager
    async def gpu_request(mode, chars, ref_s):
        """Holds `gpu_lock` for 1 request and logs its start and end. The caller sets job["end"] = "done" and
        job["samples"]; a cancel (client gone) or an exception leaves the matching end text."""
        t0, job = time.monotonic(), {"end": "client gone", "samples": 0, "wait": None}
        log.info("tts %s start: %d chars, ref %.1f s, %s", mode, chars, ref_s,
                 "GPU busy: waits for the lock" if gpu_lock.locked() else "GPU free")
        try:
            async with gpu_lock:
                job["wait"] = time.monotonic() - t0
                yield job
        except Exception as e:
            job["end"] = f"error {type(e).__name__}: {e}"
            raise
        finally:
            log.info("tts %s end: %s, audio %.1f s in %.1f s (lock wait %s)", mode, job["end"],
                     job["samples"] / state["model"].sample_rate, time.monotonic() - t0,
                     "-" if job["wait"] is None else f"{job['wait']:.1f} s")

    class ClosingStream(StreamingResponse):
        """Closes its generator even when the client hangs up: Starlette's `async for` does not."""
        async def stream_response(self, send):
            try:
                await super().stream_response(send)
            finally:
                with anyio.CancelScope(shield=True):
                    await self.body_iterator.aclose()

    @asynccontextmanager
    async def lifespan(_):
        state["model"] = load_model(os.environ["MODEL_DIR"])  # uvicorn opens the port only after this
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    def error(code, msg):
        return JSONResponse({"error": {"message": msg, "code": code}}, status_code=code)

    def samples(audio):  # the model can give bfloat16, which NumPy cannot read
        return np.array(audio.astype(mx.float32))

    def encode(audio, rate, fmt) -> bytes:
        buf = io.BytesIO()
        audio_write(buf, audio, rate, format=fmt)
        return buf.getvalue()

    @app.get("/health")
    def health():
        return {"status": "ok", "model": served, "busy": gpu_lock.locked()}

    @app.post("/v1/audio/speech")
    async def speech(request: Request):
        try:
            args = check_request(await request.json(), served)
        except BadRequest as e:
            return error(400, str(e))
        except ValueError:
            return error(400, "the body must be JSON")
        model = state["model"]
        try:  # decode before the first byte, so a bad clip gets a real 400 and not a cut 200
            ref = load_audio(io.BytesIO(args["ref"]), sample_rate=model.sample_rate)
        except Exception:
            return error(400, "ref_audio is not a readable audio file")
        if not ref.size:
            return error(400, "ref_audio has no audio")
        kw = dict(text=args["text"], ref_audio=ref, ref_text=args["ref_text"], lang_code=args["lang_code"])
        req = (len(args["text"]), ref.size / model.sample_rate)

        if args["stream"]:
            async def chunks():
                async with gpu_request("stream", *req) as job:
                    gen = model.generate(**kw, stream=True, streaming_interval=0.5)
                    try:
                        while (r := await on_gpu(next, gen, None)) is not None:
                            if r.audio.size:
                                job["samples"] += r.audio.size
                                yield encode(samples(r.audio), model.sample_rate, "pcm")
                        job["end"] = "done"
                    finally:  # shielded: a cancelled request must still close the generator before the lock opens
                        with anyio.CancelScope(shield=True):
                            await on_gpu(gen.close)
            return ClosingStream(chunks(), media_type="audio/pcm")

        def whole():
            parts = [samples(r.audio) for r in model.generate(**kw)]
            return np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
        async with gpu_request(args["format"], *req) as job:
            audio = await on_gpu(whole)
            job["samples"], job["end"] = audio.size, "done"
        if not audio.size:
            return error(500, "the model made no audio")
        media = {"wav": "audio/wav", "mp3": "audio/mpeg", "flac": "audio/flac", "opus": "audio/ogg", "pcm": "audio/pcm"}
        return Response(encode(audio, model.sample_rate, args["format"]), media_type=media[args["format"]])

    uvicorn.run(app, host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ["PORT"]), log_level="info")


if __name__ == "__main__":
    main()
