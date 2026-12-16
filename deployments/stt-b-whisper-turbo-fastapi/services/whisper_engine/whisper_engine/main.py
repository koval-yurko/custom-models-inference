"""STT-B GPU service: the STT-A HTTP app (speech_engine.main.create_app) with the STT-B pipeline and the Whisper
language codes. Routes: GET /health and /ping, POST /v1beta/interactions, POST /predict (see speech_engine/main.py),
and the live WebSockets /v1/listen and /v1/listen/speakers (whisper_engine/listen.py).

1 process, 1 Uvicorn worker: each process loads the models again. Spec: docs/specs/2026-11-28-stt-b-design.md.
"""
import os
from pathlib import Path

from speech_engine.main import SETUP, create_app, port
from whisper_engine.access import KeyCheck
from whisper_engine.listen import add_listen_route
from whisper_engine.local_library import add_library_routes
from whisper_engine.logic import WHISPER_LANGS
from whisper_engine.pipeline import transcribe


def create_live_app(load, audio_bucket: str, api_key: str | None = None, speakers_dir: str = ""):
    """The STT-A app plus /v1/listen and /v1/listen/speakers. The holder keeps the loaded models, which create_app keeps private.
    speakers_dir (the Mac run): the local speaker library on /v1beta/speakers (whisper_engine/local_library.py)."""
    holder = {}

    def keep():
        holder["m"] = load()
        return holder["m"]

    app = create_app(keep, audio_bucket, run=transcribe, languages=WHISPER_LANGS)
    add_listen_route(app, lambda: holder.get("m"))
    add_listen_route(app, lambda: holder.get("m"), "/v1/listen/speakers", speakers=True, audio_bucket=audio_bucket,
                     own_model=SETUP["diarization"])
    if speakers_dir:
        add_library_routes(app, lambda: holder.get("m"), Path(speakers_dir), SETUP["diarization"])
    return KeyCheck(app, api_key) if api_key else app


if __name__ == "__main__":
    import uvicorn

    from whisper_engine.models import RealModels

    # IPv4 on every platform. Not "::": asyncio sets IPV6_V6ONLY on it, and the Runpod health probe comes over IPv4.
    # No permessage-deflate: Modal closes a WebSocket at once when it is negotiated (research 16, evidence fact 4).
    uvicorn.run(create_live_app(RealModels, os.environ.get("AUDIO_BUCKET", ""),
                                    os.environ.get("LOCAL_API_KEY") or None, os.environ.get("SPEAKERS_DIR", "")),
                host=os.environ.get("HOST", "0.0.0.0"), port=port(os.environ), workers=1,
                ws_per_message_deflate=False)
