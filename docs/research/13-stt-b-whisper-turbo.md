# Research: STT-B, Whisper large-v3-turbo with speakers in an own faster-whisper + FastAPI image

Date: 2026-11-28. Card: "5. STT-B: Whisper large-v3-turbo in own faster-whisper + FastAPI image". Status: research done. The user approved the 5 decisions below on 2026-11-28. No code is built yet.

## Goal

- An own GPU image with faster-whisper and Whisper large-v3-turbo, on 1 L4 (24 GB), with `compute_type="float16"`, 1 Uvicorn worker and the model loaded 1 time at start.
- A request with a GCS audio path returns the text, with 1 custom option (VAD or word timestamps).
- Each part of the transcript has a speaker ID (diarization). The user added this to the card on 2026-11-28.
- Write down the real-time factor (RTF) and the cold start. The service scales to 0.

## What changed since the card was written (2026-11-10)

The card text is older than most of the repo. These facts change the plan:

1. `infra/modules/vertex-model` does not exist now. Its code moved into `infra/modules/platform-vertex`. A deployment calls `infra/modules/model` (the facade) with a `platforms` list from `deploy.yaml` (`modal`, `vertex`, `runpod`). See `infra/README.md`, "Module: model (platforms)".
2. STT-A (`deployments/stt-a-qwen3-asr-diar/`) already has diarization. It runs Pyannote `speaker-diarization-community-1` in the same image as the ASR model, behind the Gemini 3.5 Transcribe contract (`POST /v1beta/interactions`, `word_info` annotations with `speaker`). Research: `06-stt-diarization.md`. Design: `docs/specs/2026-11-21-stt-a-design.md`.
3. STT-A also has a CPU STT API service (uploads, transcript history, evaluation with WER, cpWER and DER), a UI tab and a compare page (`docs/specs/2026-11-24-stt-compare-design.md`). All of them read the Gemini answer shape.
4. The convention for Python code is `deployments/<name>/services/<service>/` with a package, `tests/`, `Dockerfile` and `cloudbuild.yaml` (project memory, 2026-11-22). The card says `image/` with `app.py`. The newer convention wins unless the user says otherwise.
5. Modal serves STT-A now. Vertex AI and Runpod have `serve: false`. On Vertex AI, L4 stock in `us-central1` was often empty (project memory "Vertex AI 429 on a GPU model can mean no L4 stock").

## Model and runtime facts

| Item | Value | Source |
|---|---|---|
| faster-whisper | 1.2.1 (newest on PyPI, 2025-10-31). Needs `ctranslate2>=4.0,<5` | PyPI |
| CTranslate2 | 4.9.1 (2026-11-22). 4.5.0 and newer need CUDA 12 and cuDNN 9 | PyPI, faster-whisper README |
| Weights | `mobiuslabsgmbh/faster-whisper-large-v3-turbo` (the `turbo` and `large-v3-turbo` alias in faster-whisper `utils.py`). `model.bin` is 1.62 GB. License MIT | Hugging Face API |
| VRAM | About 2.0 to 2.7 GB in float16 | Runpod guide |
| Languages | 99. Word timestamps work in all of them (cross-attention DTW in faster-whisper) | faster-whisper README |
| Batched mode | `BatchedInferencePipeline` (since 1.1.0). It cuts the audio with Silero VAD and decodes chunks in a batch. The README says it is about 4 times faster | faster-whisper 1.1.0 release |
| Options in `transcribe()` | `word_timestamps`, `vad_filter`, `vad_parameters`, `language`, `beam_size`, `initial_prompt`, `batch_size` (batched only) | faster-whisper README |
| Pyannote | `pyannote.audio` 4.1.1 (2026-11-19), the same as STT-A. Needs torch. Weights are gated on Hugging Face (accept the conditions 1 time) | PyPI, STT-A |
| WhisperX | 3.8.6 (2026-05-25). faster-whisper + wav2vec2 alignment + Pyannote community-1. Pins `torch~=2.8.0` | PyPI |

Published RTF: no source gives faster-whisper + turbo + float16 on an L4. The Hugging Face Inference Endpoints post measures turbo on an L4 with Transformers in bfloat16, not with CTranslate2. So we must measure it.

### The cuDNN risk

CTranslate2 4.5+ loads cuDNN 9 at run time. torch 2.4+ wheels bring cuDNN 9 as the `nvidia-cudnn-cu12` pip package. So 1 image with torch (for Pyannote) and CTranslate2 works when both use cuDNN 9. The usual error is a missing `libcudnn_ops.so.9`. The fix is an `LD_LIBRARY_PATH` to the cuDNN folder of the pip package, or a base image with cuDNN 9 (`pytorch/pytorch:<2.8 or 2.9>-cuda12.x-cudnn9-runtime`). Check it in the first Cloud Build with a 1-line import test that loads both on the GPU.

## Diarization: how each word gets a speaker

3 options. All use Pyannote community-1, because STT-A uses it, its weights are already in GCS and on the Modal Volume, and the scores of STT-A and STT-B are then comparable.

| Option | How | Good | Bad |
|---|---|---|---|
| A. Whole file, then join (recommended) | faster-whisper transcribes the whole file with `word_timestamps=True`. Pyannote gives the exclusive speaker turns. Each word gets the speaker of the turn that overlaps it the most. A word in no turn gets the nearest turn | 1 Whisper pass, so Whisper has the full context. Speakers per word in all 99 languages. Simple code | A word time error near a speaker change gives the wrong speaker to that word |
| B. Turns first (as STT-A) | Pyannote first. Whisper transcribes each turn as its own clip | The same pipeline as STT-A (`pipeline.py`) | Whisper hallucinates on short clips (under 1 to 2 s). Many small decodes are slower. Less context |
| C. WhisperX | WhisperX does ASR, wav2vec2 alignment and Pyannote | Better word times (forced alignment) | 1 alignment model per language (only some languages). Pins torch 2.8. More dependencies and more GPU memory. Less "own code" for a custom container example |

Option A is what WhisperX does without the alignment step. It needs about 30 lines of own code (the join), and STT-A `logic.py` already has most of the answer code (`label_speakers`, `build_response`).

## Contract: what the client sends

The card asks for the Vertex AI `instances` format through `:predict`. The repo has 1 client for STT: the STT API service and the UI, with the Gemini contract. 2 ways:

1. Gemini contract first (recommended). The same `POST /v1beta/interactions` body and answer as STT-A, so the STT API service, the UI tab, the evaluation and the compare page work for STT-B with no change. The custom options go in `transcription_config` (for example `mode.timestamp_granularities: ["word"]`, and a new field `vad`). Also serve `POST /predict` with `{"instances": [{"audio_uri": "gs://..."}], "parameters": {...}}` and `{"predictions": [...]}`: a thin wrapper of the same function. It is the Vertex AI example the card asks for.
2. Only the `instances` format, as the card says. Then the STT API service and the UI need a second adapter.

Routes on Vertex AI: `infra/modules/platform-vertex` has 2 modes. With `predict_route`, the proxy calls 1 fixed `:rawPredict` URL. Without it, the module sets `invokeRoutePrefix = "/*"`, and the proxy calls `<endpoint>/invoke/<path>`. With the `:invoke` mode, 1 image serves both `/v1beta/interactions` and `/predict` (as `:invoke/predict`). A true `:predict` call (with the `instances` body checked by Vertex AI) needs `predictRoute = "/predict"`. The shared public endpoint limits the body to 1.5 MB, so the audio goes as a `gs://` path. The module uses a dedicated endpoint, which has no such limit.

The card also names `/v1/audio/transcriptions` (OpenAI shape) "so one client works for STT-A and STT-B". STT-A does not serve that route now: it serves only the Gemini route. So the Gemini route is the shared client contract today, and `/v1/audio/transcriptions` is not needed.

## Weights

| Option | Cold start | Notes |
|---|---|---|
| Whisper in the image, Pyannote from the weights store (recommended) | Whisper is on local disk at once. Pyannote is small (about 30 MB) | The image grows by 1.6 GB. The Cloud Build step downloads Whisper from Hugging Face (MIT, not gated). The Pyannote weights are gated, so they stay where STT-A keeps them: GCS (`stt-a-qwen3-asr-diar/pyannote/`), the Modal Volume, the Runpod volume. STT-B reads the same copy, or a copy in its own folder |
| All from the weights store (as STT-A) | 1 more download of 1.6 GB at each Vertex AI start (STT-A copies from GCS to `/tmp/models`) | 3 platform copies to fill (GCS, Modal Volume, Runpod volume) |
| All in the image | Fastest | Puts gated Pyannote weights into the image. The build needs `HF_TOKEN`. The CC-BY-4.0 license allows it, but the gate terms are per user |

## Platform

All 3 platforms use the same image (the `model` facade). STT-A runs on Modal now because Modal had free GPUs. The card names Vertex AI first and allows Runpod or Modal. Proposal: `deploy.yaml` with `modal` first (serve) and `vertex` (serve, for the `:predict` example), Runpod with `serve: false` (no volume cost until it is needed). Scale to 0 on all, max 1 replica, idle time 300 s, as STT-A.

## Measurements to make (done criteria)

1. RTF: audio seconds divided by GPU seconds, per step (decode, Whisper, Pyannote, join), on 3 files (1 min, 10 min, 30 min), with and without `vad`. Report it in the answer (`run_seconds`, as STT-A) and in the README.
2. Cold start: from the first call at 0 replicas to the first 200, per platform.
3. Scale to 0: the replica count is 0 after the idle time (Modal dashboard, Vertex AI deployed model status).
4. Accuracy: WER, cpWER and DER on the files with a reference in the STT API (only when STT-B joins the STT-A files flow, see the open decisions).

## Decisions (user, 2026-11-28)

1. Contract: the Gemini contract (`POST /v1beta/interactions`, as STT-A) plus a thin `/predict` wrapper with the Vertex AI `instances` and `predictions` format. Rejected: only the `instances` format (a second adapter in the STT API and the UI).
2. Diarization: option A (Whisper on the whole file with word timestamps, Pyannote community-1 turns, each word gets the turn with the most overlap). Rejected: B (turns first, as STT-A: Whisper hallucinates on short clips) and C (WhisperX: pins torch 2.8, more dependencies).
3. Client side: STT-B joins the STT-A files flow. The STT API service and the UI tab get a model choice (STT-A or STT-B) next to the platform, so the files, versions, scores and the compare page are shared. Rejected: an own gateway only.
4. Weights: Whisper turbo inside the image (downloaded in Cloud Build). Pyannote from the STT-A copy (GCS, Modal Volume). Rejected: all weights from the store.
5. Platforms: `deploy.yaml` with `modal` first and `vertex` (both serve), `runpod` with `serve: false`.

## Sources

- [faster-whisper README (SYSTRAN)](https://github.com/SYSTRAN/faster-whisper)
- [faster-whisper on PyPI](https://pypi.org/project/faster-whisper)
- [faster-whisper v1.1.0 release (batched mode, turbo)](https://newreleases.io/project/github/SYSTRAN/faster-whisper/release/v1.1.0)
- [mobiuslabsgmbh/faster-whisper-large-v3-turbo (Hugging Face)](https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo)
- [CTranslate2 cuDNN 9 issue 1806](https://github.com/OpenNMT/CTranslate2/issues/1806)
- [faster-whisper cuDNN issue 1086](https://github.com/SYSTRAN/faster-whisper/issues/1086)
- [Best GPU for Whisper (Runpod, VRAM figures)](https://www.runpod.io/articles/guides/best-gpu-for-whisper)
- [Fast Whisper on Inference Endpoints (Hugging Face, L4)](https://huggingface.co/blog/fast-whisper-endpoints)
- [WhisperX (GitHub)](https://github.com/m-bain/whisperx)
- [Vertex AI custom container requirements](https://docs.cloud.google.com/vertex-ai/docs/predictions/custom-container-requirements)
- [Vertex AI endpoints.rawPredict](https://docs.cloud.google.com/vertex-ai/generative-ai/docs/reference/rest/v1/projects.locations.endpoints/rawPredict)
- [Pyannote speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1)
