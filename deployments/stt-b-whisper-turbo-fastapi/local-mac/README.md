# STT-B on the local Mac

This folder holds only the Mac parts of STT-B. The shared CLI `local-mac/mac.py` reads them. Setup, every command and the deploy are in [`local-mac/README.md`](../../../local-mac/README.md). The STT-B commands with real values are in the STT-B README, section [Local Mac](../README.md#local-mac).

| File | Does |
|---|---|
| `model.json` | The settings: port 8688, the default model of the gateway, 5 GB memory, the health path, and the watched paths of the deploy |
| `model.py` | The hooks: `install` (venv and weights), `command` (the server argv and env), `test` (a 2-voice file to `/v1/audio/transcriptions`) |
| `requirements.txt` | The engine requirements plus `torch` and `torchaudio`. The cloud image gets `torch` from its base image |
| `tests/test_model.py` | Unit tests. `scripts/check.py` runs them |

## Mac switches of the engine

The engine is the same code as the cloud. `model.py` sets these values in the server env. The key check and CORS are in the local gateway (Caddy), not in the engine.

| Variable | Cloud default | Mac value | Why |
|---|---|---|---|
| `STT_DEVICE` | `cuda` | `mps` | The Mac has Apple Silicon, no NVIDIA GPU |
| `WHISPER_COMPUTE` | `float16` | `float16` | The same value. It is set so that a change is visible here |
| `LIVE_PARTIAL_SECONDS` | `1.0` | `2` | The Mac is slower, so a partial result comes less often |
| `SPEAKERS_DIR` | empty (no local library) | `.local/stt-b/speakers` | The Mac has its own speaker library on `/v1beta/speakers` (`whisper_engine/local_library.py`) |
| `HF_HUB_OFFLINE` | `1` (Dockerfile) | `1` | The weights are in `.local/stt-b/weights/`. The server never downloads |

The server listens on `127.0.0.1:8688` (`HOST`, `PORT`). It gets no `.env` secret: `command` passes only `PATH`, `HOME`, `TMPDIR`, `LANG` and `LC_ALL` from the environment.
