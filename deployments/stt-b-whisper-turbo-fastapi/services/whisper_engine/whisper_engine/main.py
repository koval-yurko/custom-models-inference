"""STT-B GPU service: the STT-A HTTP app (speech_engine.main.create_app) with the STT-B pipeline and the Whisper
language codes. Routes: GET /health and /ping, POST /v1beta/interactions, POST /predict (see speech_engine/main.py).

1 process, 1 Uvicorn worker: each process loads the models again. Spec: docs/specs/2026-11-28-stt-b-design.md.
"""
import os

from speech_engine.main import create_app, port
from whisper_engine.logic import WHISPER_LANGS
from whisper_engine.pipeline import transcribe

if __name__ == "__main__":
    import uvicorn

    from whisper_engine.models import RealModels

    # IPv4 on every platform. Not "::": asyncio sets IPV6_V6ONLY on it, and the Runpod health probe comes over IPv4.
    uvicorn.run(create_app(RealModels, os.environ["AUDIO_BUCKET"], run=transcribe, languages=WHISPER_LANGS),
                host="0.0.0.0", port=port(os.environ), workers=1)
