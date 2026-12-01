# Design: STT-B, Whisper large-v3-turbo with speakers (faster-whisper + FastAPI)

Date: 2026-11-28. Card: "5. STT-B: Whisper large-v3-turbo in own faster-whisper + FastAPI image". Status: approved by the user on 2026-11-28 ("start implementation"). Deployed on Modal and Vertex AI on 2026-11-30; numbers in the STT-B README, "Measurements". Research: [`docs/research/13-stt-b-whisper-turbo.md`](../research/13-stt-b-whisper-turbo.md).

## Intent

STT-B is the second STT model. It shows an own speech container on the model facade, and it gives a second setup to compare with STT-A on the same files. Each word in the answer has a speaker ID.

## Decisions (user, 2026-11-28)

| Item | Decision | Rejected |
|---|---|---|
| Contract | The Gemini contract of STT-A (`POST /v1beta/interactions`), plus a thin `POST /predict` with the Vertex AI `instances` / `predictions` format | Only the `instances` format |
| Diarization | Whisper on the whole file with word timestamps. Pyannote community-1 gives the exclusive turns. Each word gets the speaker of the turn with the most overlap | Turns first (as STT-A); WhisperX |
| Client side | STT-B joins the STT-A files flow: the STT API service and the STT tab get a model choice | An own gateway and tab without the files flow |
| Weights | Whisper turbo in the image (Cloud Build downloads it). Pyannote from the STT-A copy | All weights from the store |
| Platforms | `modal` (serve) and `vertex` (serve). `runpod` with `serve: false` | Vertex AI only |

## Names

- Folder and model name: `deployments/stt-b-whisper-turbo-fastapi/` (the name of the card). Gateway ID and API ID: `stt-b-whisper-turbo-fastapi`. Proxy: `stt-b-whisper-turbo-fastapi-proxy`. Image: `models/stt-b-whisper-turbo-fastapi:<tag>`. HCP workspace: `custom-models-stt-b-whisper-turbo-fastapi`.
- Model ID in the STT API and the UI: `stt-b`. STT-A gets the ID `stt-a`.
- Answer `model` field: `whisper-turbo-diar`.

## Components

```
deployments/stt-b-whisper-turbo-fastapi/
  main.tf, deploy.yaml, variables.tf, outputs.tf, backend.tf, alerts.tf, README.md, tests/
  services/whisper_engine/
    whisper_engine/pipeline.py   decode (from STT-A), Whisper on the whole file, Pyannote, the join
    whisper_engine/logic.py      pure rules: the join of words and turns, the /predict mapping
    whisper_engine/models.py     the real models (faster-whisper, Pyannote); needs the GPU
    whisper_engine/main.py       starts the STT-A app (create_app) with the STT-B pipeline
    tests/, Dockerfile, cloudbuild.yaml, requirements.txt
```

### Reuse of STT-A code

The STT-B image also holds the STT-A package `speech_engine` (without its models). STT-B imports `parse_request`, `build_response`, `label_speakers`, `error_body`, `decode` and `create_app` from it. So the request checks, the audio URI allow-list (SSRF guard), the answer shape, `/health` and `/ping`, the Slack messages and the GPU lock are the same code for both models.

- The Cloud Build context is `deployments/`, so the Dockerfile can copy both packages.
- STT-A change 1: `create_app(load, audio_bucket, run=transcribe)`. STT-B passes its own `run`.
- STT-A change 2: `create_app` gets the `POST /predict` route (see Contract). STT-A gets the route too, at no cost.
- STT-A change 3: `parse_request` reads 1 new option `vad` (bool, default `false`) into `Job.vad`. STT-A ignores it.

### Pipeline (STT-B)

1. Decode the audio to 16 kHz mono (`speech_engine.pipeline.decode`). Check the duration (30 minutes at most).
2. Whisper: `WhisperModel.transcribe(audio, language=..., word_timestamps=True, vad_filter=job.vad, beam_size=5)`. The model is `/opt/whisper` in the image, `device="cuda"`, `compute_type="float16"`.
3. Pyannote: the exclusive speaker turns (`exclusive_speaker_diarization`, `max_speakers=8`, or `num_speakers` when the request sets it), only when `diarization_mode == "speaker"`. With `known_speakers` (the speaker library of master, 2026-11-28), the STT-A step `_identify` names the clusters and moves turns before the join. The answer then has `speaker_match`, as in STT-A. Both models use the same Pyannote model, so the cached sample embeddings are valid for both.
4. Join (pure, in `logic.py`): each word gets the speaker of the turn with the most overlap. A word in no turn gets the nearest turn. Consecutive words of 1 speaker make 1 turn. Without diarization, Whisper segments are the turns, with no speaker.
5. Answer: `build_response(turns, texts, words, label_speakers(turns), job)`, plus `audio_seconds`, `setup` and `timings` (seconds per step: `decode`, `asr`, `diarize`, `join`). `timings` gives the RTF.

Language: `language_codes` of 1 code goes to Whisper as is (`en`, `pl`). No code: Whisper detects it. STT-B accepts the 99 Whisper codes, not only the 30 of Qwen3-ASR. So `parse_request` gets a parameter for the language check: STT-A keeps its map, STT-B passes the Whisper code list.

### Contract

`POST /v1beta/interactions`: the STT-A body and answer. New in `transcription_config`: `vad` (bool). Whisper word times work in every language, so STT-B never estimates word times.

`POST /predict` (the Vertex AI example of the card), in `create_app`, for both models:

```json
{"instances": [{"audio_uri": "gs://<project_id>-stt-audio/files/<id>/audio", "language": "en"}],
 "parameters": {"diarization": true, "vad": true, "word_timestamps": true}}
```

The route maps each instance to an Interactions body and returns `{"predictions": [<Interactions answer>, ...]}`. At most 1 instance per request (1 GPU, 1 lock). `audio_uri` follows the same allow-list as `file_uri`.

Vertex AI routes: `predict_route` is not set, so the module uses `invokeRoutePrefix = "/*"`. The proxy calls `<endpoint>/invoke/v1beta/interactions` and `<endpoint>/invoke/predict`. A native `:predict` call also needs `predictRoute = "/predict"`. Vertex AI rejected a model upload with both fields on 2026-11-30 ("Only one of predict route and invoke route prefix can be used right now"), so `:invoke/predict` (gateway `/vertex/predict`) is the example.

### Weights

- Whisper: `mobiuslabsgmbh/faster-whisper-large-v3-turbo` (MIT, 1.62 GB), pinned to 1 commit. Cloud Build downloads it into `/opt/whisper` in the image. No Hugging Face token: the repo is not gated.
- Pyannote: the STT-A copy. Vertex AI: `weights.gcs_dir = "stt-a-qwen3-asr-diar/pyannote"`, so `AIP_STORAGE_URI` points at only that folder (about 30 MB). Modal: the STT-A Volume `stt-a-weights`, at `/models/stt-a-qwen3-asr-diar/pyannote`. Runpod (later): the STT-A volume in EU-RO-1.
- `whisper_engine/models.py` copies the Pyannote folder from GCS to `/tmp/models/pyannote` (as STT-A `copy_weights`), or reads the local path from `MODEL`.

### Image

- Base: `pytorch/pytorch` with CUDA 12 and cuDNN 9, torch 2.8 or 2.9 (the exact tag is pinned in the plan, task 1). CTranslate2 4.5+ needs cuDNN 9; torch 2.4+ brings it.
- Packages (pinned): `faster-whisper==1.2.1`, `ctranslate2` (the version that pip picks, pinned after the first build), `pyannote.audio==4.1.1`, `fastapi`, `uvicorn`, `google-cloud-storage`, `soundfile`. `ffmpeg` from apt.
- 1 Uvicorn worker. `host="0.0.0.0"`. `PORT`, then `AIP_HTTP_PORT`, then 8080 (STT-A `port()`).
- A build check: `python3 -c "import ctranslate2, torch; ..."` loads both libraries. A missing `libcudnn_ops.so.9` stops the build there, not at the first start.

### Platforms (`deploy.yaml`)

| Platform | Serve | Settings |
|---|---|---|
| `modal` | true (first, the default) | 1 L4, 4 cores, 32 GiB. Volume `stt-a-weights` (read only). `command = ["python3", "-m", "whisper_engine.main"]` |
| `vertex` | true | `g2-standard-8`, 1 L4, `us-central1`, dedicated private endpoint, invoke routes |
| `runpod` | false | The settings of STT-A, for later |

All: `max_replicas = 1`, `idle_seconds = 300`, so each platform scales to 0.

### STT API and UI (the STT-A files flow)

- `deployments/stt-a-qwen3-asr-diar/stt_api.tf`: a new env `MODELS`, JSON `{"stt-b": {"target": "<STT-B proxy URL>", "platforms": ["modal", "vertex"]}}`. `TARGET` and `PLATFORMS` stay for `stt-a`.
- STT-A reads the STT-B proxy URL with `data "google_cloud_run_v2_service"` (name `stt-b-whisper-turbo-fastapi-proxy`). STT-B gives `run.invoker` on its proxy to the STT API service account with `data "google_service_account"` (`stt-a-qwen3-asr-diar-api`). No cross-state outputs. A switch in the STT-A `deploy.yaml` (`models: [stt-b]`) turns the data source on, so STT-A applies without STT-B.
- Apply order: STT-B first (it needs the STT API service account, which exists), then STT-A.
- `POST /v1beta/files/<id>/transcribe` gets `"model": "stt-a" | "stt-b"` (default `stt-a`) and `"vad": bool`. The STT API picks the proxy of that model. A path platform that the model does not serve falls back to its first platform. The version stores `model` in `settings`.
- The scores need no change: `setup_label` groups by the `setup` record, and STT-B sets `SETUP_ASR = "whisper-large-v3-turbo"`, no `SETUP_ALIGNER` (the engine reads it as `""`; Runpod drops an empty env value), `SETUP_DIARIZATION = "pyannote/speaker-diarization-community-1"`.
- UI: the STT tab gets a model select and a "VAD" checkbox in the "Transcribe again" form, from a new `features.models` list in the STT-A `ui` output (`[{id, label}]`). The history shows the model of each version. STT-B gets no own tab (its `outputs.tf` has no `ui` output).
- Shortcut: the platform picker of the tab lists the STT-A platforms. A run with STT-B uses the same platform when STT-B serves it, else the first STT-B platform. Upgrade when the 2 models serve on different platforms for a long time.

### Gateway

The `model` facade makes a gateway `stt-b-whisper-turbo-fastapi` with `/v1beta/interactions` and `/predict` (and `/<platform>/...`). It is for direct test calls and the `:predict` example. `infra/core/gateways.tf` gets the API ID. The shared API key covers it.

### Slack and alerts

`alerts.tf` calls `scale-alerts` with `ready_text = "models ready"` (the STT-A `create_app` line). On Modal, the engine posts "ready" and "scaled to 0" itself (`SLACK_TITLE = "STT-B Whisper turbo + speakers on Modal"`).

## Measurements (done criteria of the card)

1. A test call with a `gs://` audio path and `vad: true` returns text with speakers (`/vertex/predict` through the gateway, and `transcribe` with `model: stt-b`).
2. The image builds in Cloud Build.
3. RTF from `timings`, on 3 files (about 1, 10 and 30 minutes), with and without VAD, on Modal and on Vertex AI. In the README.
4. Cold start per platform: from the first call at 0 replicas to the first 200. In the README.
5. Scale to 0: 0 replicas after 300 s idle (Modal app page; Vertex AI deployed model). In the README.

## Non-goals

- No `/v1/audio/transcriptions` (OpenAI shape). STT-A does not serve it, so it does not join the 2 models.
- No batched Whisper (`BatchedInferencePipeline`). Add it if the RTF is too low.
- No word alignment model (wav2vec2). Whisper DTW word times only.
- No new evaluation code.

## Risks

1. cuDNN: torch and CTranslate2 in 1 image. Check: the build step in "Image".
2. Pyannote 4.1.1 and the torch version of the base. STT-A runs it on torch 2.9 (vLLM 0.14 base). Pin the same torch line.
3. Word times near a speaker change: a time error gives the wrong speaker to 1 word. The DER and cpWER scores show it.
4. Cross-root data sources: a wrong name fails the plan, not the run. `terraform test` mocks them.
5. Vertex AI L4 stock in `us-central1` (project memory). Modal is the default for this reason.
