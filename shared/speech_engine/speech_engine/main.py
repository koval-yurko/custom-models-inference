"""STT-A GPU service: the HTTP server. Qwen3-ASR + Qwen3-ForcedAligner + Pyannote behind the Gemini 3.5 Transcribe
contract, in a Vertex AI custom container or a Runpod worker (the same image). The transcription work is in pipeline.py.

Routes (Vertex AI: through :rawPredict, predict_route; Runpod: the load balancing endpoint):
  GET  /health                while the 3 models load: 503 (Vertex AI) or 204 (Runpod), then 200
  POST /v1beta/interactions   Gemini Interactions body -> output_text + word_info annotations. Extensions in
                              transcription_config: known_speakers, embedding_model, num_speakers (speaker library)
  POST /predict               Vertex AI body {"instances": [{"audio_uri"}], "parameters"} -> {"predictions": [answer]}
  POST /v1/audio/transcriptions  OpenAI multipart form (file, language, response_format, timestamp_granularities[],
                              diarize) -> json or verbose_json with segments[] (Meetily batch STT)

STT-B (deployments/stt-b-whisper-turbo-fastapi) starts this app with its own run and language list.

Run with 1 process only: each process loads all 3 models. Spec: docs/specs/2026-11-21-stt-a-design.md.
"""
from __future__ import annotations

import asyncio
import json
import os
import traceback
import urllib.request
from contextlib import asynccontextmanager
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from speech_engine.logic import (
    MAX_UPLOAD, BadRequest, error_body, openai_error, openai_job, parse_request, predict_to_interactions, to_verbose_json,
)
from speech_engine.pipeline import Models, transcribe

try:  # registers Qwen3-ASR in the vLLM model registry, also in a vLLM engine process made with spawn
    import qwen_asr  # noqa: F401
except ImportError:  # unit tests run without the model packages
    pass

# What made the answer (main.tf and the platform adapter set the values). The STT API service saves it with each
# version, to compare setups. The answer adds "gpu" (the GPU name of the loaded models).
SETUP = {k: os.environ.get(f"SETUP_{k.upper()}", "") for k in ("asr", "aligner", "diarization", "image_tag", "platform")}


def slack(text: str) -> None:
    """Post 1 Slack message. Runpod only: the adapter sets SLACK_BOT_TOKEN (Runpod writes no logs to GCP, so the
    log-based alerts cannot see it). A failure is only printed: it must never stop the models."""
    token = os.environ.get("SLACK_BOT_TOKEN", "")
    if not token:
        return
    body = json.dumps({"channel": os.environ.get("SLACK_CHANNEL", ""), "text": text}).encode()
    req = urllib.request.Request("https://slack.com/api/chat.postMessage", data=body, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=utf-8"})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            answer = json.load(r)
        if not answer.get("ok"):
            print(f"slack: {answer.get('error')}", flush=True)
    except Exception as e:  # noqa: BLE001
        print(f"slack: {e}", flush=True)


def port(environ) -> int:
    """PORT (container contract, the Runpod adapter sets it), else AIP_HTTP_PORT (Vertex AI), else 8080."""
    return int(environ.get("PORT") or environ.get("AIP_HTTP_PORT") or "8080")


def create_app(load: Callable[[], Models], audio_bucket: str, run: Callable = transcribe, languages=None) -> FastAPI:
    state: dict = {"models": None}
    title = os.environ.get("SLACK_TITLE", "STT-A")
    lock = asyncio.Lock()  # 1 request at a time on the GPU

    async def boot():
        """Load in a thread, so uvicorn opens the port at once (Vertex AI liveness is a TCP probe)."""
        try:
            state["models"] = await asyncio.to_thread(load)
            print("models ready", flush=True)  # scale-alerts reads this line
            await asyncio.to_thread(slack, f"🟢 {title} is ready")
        except Exception:  # noqa: BLE001 - exit, so the error is in the log and the container restarts. Not CancelledError: that is a normal shutdown
            traceback.print_exc()
            os._exit(1)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        task = asyncio.create_task(boot())
        yield
        task.cancel()
        if state["models"] is not None:
            slack(f"⚪ {title} scaled to 0")  # uvicorn runs this at SIGTERM; a SIGKILL sends nothing

    app = FastAPI(title="stt-a-qwen3-asr-diar", lifespan=lifespan)

    @app.get("/health")
    @app.get("/ping")  # the Runpod load balancer probes /ping and ignores HEALTH_CHECK_PATH (seen 2026-11-25)
    async def health(request: Request):
        # Runpod load balancing reads 204 as "initializing" and any other code as unhealthy: it stopped the worker
        # after about 10 min of 503 (worker log 2026-11-24 "container is unhealthy: dead"), before the load ended.
        code = 200 if state["models"] is not None else 204 if SETUP["platform"] == "runpod" else 503
        if code != state.get("health"):  # 1 line per change: shows that the platform probe arrives, and from where
            state["health"] = code
            print(f"health {code} to {request.client.host if request.client else '-'}", flush=True)
        if code == 204:
            return Response(status_code=204)
        if code == 503:
            return JSONResponse({"status": "loading"}, status_code=503)
        return {"status": "ok"}

    async def answer(request: Request, to_body=lambda b: b, wrap=lambda a: a):
        m = state["models"]
        if m is None:
            return JSONResponse(error_body("models are loading", 503), status_code=503)
        try:
            body = await request.json()
        except ValueError as e:
            return JSONResponse(error_body(f"body is not valid JSON: {e}"), status_code=400)
        try:
            job = parse_request(to_body(body), audio_bucket, own_model=SETUP["diarization"], languages=languages)
            async with lock:
                return wrap({**await asyncio.to_thread(run, m, job), "setup": {**SETUP, "gpu": getattr(m, "gpu", "")}})
        except BadRequest as e:
            return JSONResponse(error_body(str(e)), status_code=400)
        except Exception:  # noqa: BLE001 - the details go to the log only, not to the caller
            traceback.print_exc()
            return JSONResponse(error_body("internal error", 500), status_code=500)

    @app.post("/v1beta/interactions")
    async def interactions(request: Request):
        return await answer(request)

    @app.post("/predict")
    async def predict(request: Request):
        return await answer(request, predict_to_interactions, lambda a: {"predictions": [a]})

    @app.post("/v1/audio/transcriptions")
    async def transcriptions(request: Request):
        # The same Job, run and GPU lock as /v1beta/interactions; only the body and the answer differ.
        m = state["models"]
        if m is None:
            return JSONResponse(openai_error("models are loading", 503), status_code=503)
        try:
            try:
                form = await request.form()
            except Exception as e:  # noqa: BLE001 - a broken multipart body is the caller's error
                raise BadRequest(f"body is not valid multipart/form-data: {e}")
            upload = form.get("file")
            data = await upload.read(MAX_UPLOAD + 1) if hasattr(upload, "read") else None
            fields = {k: v for k, v in form.multi_items() if isinstance(v, str)}
            grans = form.getlist("timestamp_granularities[]") + form.getlist("timestamp_granularities")
            job, opts = openai_job(fields, grans, data, languages)
            async with lock:
                answer = await asyncio.to_thread(run, m, job)
            return to_verbose_json(answer, opts)
        except BadRequest as e:
            return JSONResponse(openai_error(str(e)), status_code=400)
        except Exception:  # noqa: BLE001 - the details go to the log only, not to the caller
            traceback.print_exc()
            return JSONResponse(openai_error("internal error", 500), status_code=500)

    return app


if __name__ == "__main__":
    import uvicorn

    from speech_engine.models import RealModels

    # IPv4 on every platform. Not "::": asyncio sets IPV6_V6ONLY on it, and the Runpod health probe comes over IPv4.
    uvicorn.run(create_app(RealModels, os.environ["AUDIO_BUCKET"]), host="0.0.0.0",
                port=port(os.environ), workers=1)
