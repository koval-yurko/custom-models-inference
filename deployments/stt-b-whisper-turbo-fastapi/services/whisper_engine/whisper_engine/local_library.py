"""The speaker library of the Mac run (SPEAKERS_DIR, set by deployments/stt-b-whisper-turbo-fastapi/local-mac/model.py). It is separate from the cloud
library of STT-A (gs://<project>-stt-audio/speakers/), and starts empty. The paths and JSON are those of the STT API
(stt_api/speakers.py), so a live client calls the same routes. 2 differences: a sample upload sends the clip in the
body (no files flow, no signed URL), and the audio route answers with the WAV itself.

  GET    /v1beta/speakers                                  all speakers and their samples
  POST   /v1beta/speakers                                  {"name"} -> 201, a new speaker
  PUT    /v1beta/speakers/<id>                             {"name"}: rename
  DELETE /v1beta/speakers/<id>                             the speaker and all its samples
  POST   /v1beta/speakers/<id>/samples                     body: an audio clip of 1 to 30 s, any ffmpeg format -> 201
  GET    /v1beta/speakers/<id>/samples/<sample_id>/audio   the clip, 16 kHz mono WAV
  DELETE /v1beta/speakers/<id>/samples/<sample_id>         1 sample
  POST   /v1beta/speakers/known                            {"speakers"?: [id]} -> known_speakers, embedding_model

Layout: <dir>/<id>/meta.json {"id", "name", "created"}, <dir>/<id>/samples/<sample_id>.wav and .json
{"id", "speaker_id", "seconds", "created", "emb", "emb_model"}. The upload embeds the clip at once (Pyannote, the
space of the live session vectors), so /known sends only vectors and the client needs no audio URL.
"""
from __future__ import annotations

import asyncio
import io
import json
import shutil
import threading
import uuid
import wave
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from speech_engine import pipeline, speakers
from speech_engine.logic import ID_RE, BadRequest, MAX_KNOWN, MAX_SAMPLES, error_body

PREFIX = "/v1beta/speakers"
MAX_NAME = 40
MIN_SECONDS, MAX_SECONDS = 1.0, speakers.SAMPLE_MAX
MAX_UPLOAD = 20_000_000  # 30 s of 48 kHz stereo WAV is 11.5 MB
SR = 16000


def err(message, code=400):
    body = error_body(message, code)
    if code == 404:
        body["error"]["status"] = "NOT_FOUND"
    return JSONResponse(body, status_code=code)


def check_name(body):
    name = body.get("name") if isinstance(body, dict) else None
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= MAX_NAME:
        raise ValueError(f"name must be a string of 1 to {MAX_NAME} chars")
    return name.strip()


def wav_bytes(audio: np.ndarray) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1), w.setsampwidth(2), w.setframerate(SR)
        w.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def add_library_routes(app: FastAPI, models, root: Path, embedding_model: str):
    """models() -> the loaded models or None. embedding_model: the name that /known sends and Configure checks."""
    root.mkdir(parents=True, exist_ok=True)
    lock = threading.Lock()  # 1 process; the sync routes run in a thread pool

    def now():
        return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")

    def read(path: Path) -> dict:
        return json.loads(path.read_text())

    def write(path: Path, obj: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(obj))
        tmp.replace(path)  # a crash never leaves half a file

    def speaker_dir(sid: str) -> Path | None:
        d = root / sid
        return d if ID_RE.match(sid) and (d / "meta.json").exists() else None

    def samples(d: Path) -> list[dict]:
        out = [read(p) for p in (d / "samples").glob("*.json") if p.with_suffix(".wav").exists()]
        return sorted(out, key=lambda s: s["created"])

    def library() -> list[dict]:
        people = [{**read(d / "meta.json"), "samples": samples(d)} for d in root.iterdir() if speaker_dir(d.name)]
        return sorted(people, key=lambda p: p["created"], reverse=True)

    def public(s):
        return {k: v for k, v in s.items() if k not in ("emb", "emb_model")}

    def embed(clips):
        m = models()
        if m is None:
            raise RuntimeError("models are loading")
        gate = getattr(m, "gate", None)  # live first: a file job waits (whisper_engine/priority.py)
        if gate is None:
            return m.embed(clips, SR)
        with gate.live():
            return m.embed(clips, SR)

    @app.get(PREFIX)
    def list_speakers():
        return {"speakers": [{**p, "samples": [public(s) for s in p["samples"]]} for p in library()]}

    @app.post(PREFIX, status_code=201)
    async def create(request: Request):
        try:
            name = check_name(await request.json())
        except ValueError as e:
            return err(str(e))
        p = {"id": str(uuid.uuid4()), "name": name, "created": now()}
        with lock:
            write(root / p["id"] / "meta.json", p)
        return {**p, "samples": []}

    @app.put(PREFIX + "/{sid}")
    async def rename(sid: str, request: Request):
        try:
            name = check_name(await request.json())
        except ValueError as e:
            return err(str(e))
        with lock:
            d = speaker_dir(sid)
            if d is None:
                return err("speaker not found", 404)
            meta = {**read(d / "meta.json"), "name": name}
            write(d / "meta.json", meta)
        return meta

    @app.delete(PREFIX + "/{sid}")
    def delete(sid: str):
        with lock:
            d = speaker_dir(sid)
            if d is None:
                return err("speaker not found", 404)
            shutil.rmtree(d)
        return {"deleted": sid}

    @app.post(PREFIX + "/known")
    async def known(request: Request):
        """It holds voice vectors (biometric data): the client must not store it."""
        raw = await request.body()
        try:
            body = json.loads(raw) if raw.strip() else {}
        except ValueError:
            return err("the body must be JSON")
        if not isinstance(body, dict):
            return err("the body must be a JSON object")
        ids = body.get("speakers")
        people = [p for p in library() if p["samples"]]
        if ids is not None:
            have = {p["id"] for p in library()}
            if not isinstance(ids, list) or not all(isinstance(i, str) and i in have for i in ids):
                return err("speakers must be a list of speaker ids of the library")
            people = [p for p in people if p["id"] in ids]
        if len(people) > MAX_KNOWN:
            return err(f"the library has {len(people)} speakers with samples; pick at most {MAX_KNOWN} in speakers")
        out = []
        for p in people:
            got = []
            for s in p["samples"][-MAX_SAMPLES:]:
                if s.get("emb_model") != embedding_model or not s.get("emb"):  # another model: embed the clip again
                    try:
                        v = (await run(embed, [load_wav(root / p["id"] / "samples" / f"{s['id']}.wav")]))[0]
                    except RuntimeError as e:
                        return err(str(e), 503)
                    s = {**s, "emb": speakers.to_b64(v), "emb_model": embedding_model}
                    with lock:
                        if speaker_dir(p["id"]):
                            write(root / p["id"] / "samples" / f"{s['id']}.json", s)
                got.append({"id": s["id"], "embedding": s["emb"]})
            out.append({"id": p["id"], "samples": got})
        return {"known_speakers": out, "embedding_model": embedding_model}

    @app.post(PREFIX + "/{sid}/samples", status_code=201)
    async def add_sample(sid: str, request: Request):
        if speaker_dir(sid) is None:
            return err("speaker not found", 404)
        data = await request.body()
        if not data or len(data) > MAX_UPLOAD:
            return err(f"the body must be an audio clip of 1 to {MAX_UPLOAD // 1_000_000} MB")
        try:
            audio, _ = await run(pipeline.decode, data, MAX_SECONDS + 1)
        except BadRequest as e:
            return err(str(e))
        seconds = len(audio) / SR
        if not MIN_SECONDS <= seconds <= MAX_SECONDS + 0.01:
            return err(f"the clip must be {MIN_SECONDS:.0f} to {MAX_SECONDS:.0f} s long, not {seconds:.1f} s")
        try:
            v = (await run(embed, [audio]))[0]
        except RuntimeError as e:
            return err(str(e), 503)
        smp = str(uuid.uuid4())
        s = {"id": smp, "speaker_id": sid, "seconds": round(seconds, 2), "created": now(),
             "emb": speakers.to_b64(v), "emb_model": embedding_model}
        with lock:
            d = speaker_dir(sid)
            if d is None:
                return err("speaker not found", 404)
            if len(samples(d)) >= MAX_SAMPLES:
                return err(f"a speaker has at most {MAX_SAMPLES} samples; delete one first")
            (d / "samples").mkdir(exist_ok=True)
            write(d / "samples" / f"{smp}.json", s)
            (d / "samples" / f"{smp}.wav").write_bytes(wav_bytes(audio))  # last: a sample without its clip is not listed
        return {"sample": public(s)}

    def sample_path(sid, smp) -> Path | None:
        d = speaker_dir(sid)
        p = d / "samples" / f"{smp}.wav" if d and ID_RE.match(smp) else None
        return p if p and p.exists() else None

    @app.get(PREFIX + "/{sid}/samples/{smp}/audio")
    def sample_audio(sid: str, smp: str):
        p = sample_path(sid, smp)
        return Response(p.read_bytes(), media_type="audio/wav") if p else err("sample not found", 404)

    @app.delete(PREFIX + "/{sid}/samples/{smp}")
    def delete_sample(sid: str, smp: str):
        with lock:
            p = sample_path(sid, smp)
            if p is None:
                return err("sample not found", 404)
            p.unlink()
            p.with_suffix(".json").unlink(missing_ok=True)
        return {"deleted": smp}


async def run(fn, *args):
    return await asyncio.to_thread(fn, *args)


def load_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768
