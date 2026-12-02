# STT-B: Whisper large-v3-turbo with speakers, on Modal and Vertex AI

Speech to text with a speaker for each word: faster-whisper (Whisper large-v3-turbo, `float16`) and Pyannote `speaker-diarization-community-1` in 1 own FastAPI image on 1 L4. Design: [`docs/specs/2026-11-28-stt-b-design.md`](../../docs/specs/2026-11-28-stt-b-design.md). Plan: [`docs/specs/2026-11-28-stt-b-plan.md`](../../docs/specs/2026-11-28-stt-b-plan.md). Research: [`docs/research/13-stt-b-whisper-turbo.md`](../../docs/research/13-stt-b-whisper-turbo.md).

- Pipeline: Whisper transcribes the whole file with word times (optional VAD). Pyannote finds the speaker turns. Each word gets the speaker of the turn with the most overlap. Speakers per word work in all 99 Whisper languages. The speaker library of STT-A (`known_speakers`, `num_speakers`) works too: the STT-A code names the Pyannote clusters before the join.
- The image holds the STT-A package `speech_engine` too. STT-B uses its request checks, the audio URI allow-list, the answer shape and the HTTP app (`create_app`). So both models answer the same contract.
- Platforms (`deploy.yaml`): `modal` (serve, the default) and `vertex` (serve). `runpod` has `serve: false` (a template only, no volume). All scale to 0: max 1 replica, idle time 300 s.
- Weights: Whisper is in the image (`/opt/whisper`, `dropbox-dash/faster-whisper-large-v3-turbo` at a pinned commit, MIT). Pyannote is the STT-A copy: `gs://<project_id>-models/stt-a-qwen3-asr-diar/pyannote/` on Vertex AI (`AIP_STORAGE_URI`), the Modal Volume `stt-a-weights` on Modal.
- Clients: the STT tab of the test UI and the STT-A STT API service (`transcribe` with `"model": "stt-b"`), so the files, versions, scores and the compare page are shared with STT-A. STT-B has no own UI tab. Its own gateway `stt-b-whisper-turbo-fastapi` is for direct calls and the `/predict` example.

## Code layout

```
deployments/stt-b-whisper-turbo-fastapi/
  *.tf, deploy.yaml, tests/          Terraform: model facade (Modal, Vertex AI, Runpod, gateway, CORS proxy), alerts
  services/whisper_engine/
    whisper_engine/main.py           starts the STT-A app with the STT-B pipeline and the Whisper language codes
    whisper_engine/pipeline.py       decode, Whisper, Pyannote, join; timings per step
    whisper_engine/logic.py          pure rules: the join of words and turns, the language codes
    whisper_engine/models.py         the real models (faster-whisper, Pyannote); needs the GPU
    tests/, Dockerfile, cloudbuild.yaml, requirements.txt
```

Tests: `cd services/whisper_engine && uv run --with fastapi --with httpx --with numpy python -m unittest discover -s tests -t .` (`tests/__init__.py` puts the STT-A package on the path). `./scripts/check.py` runs `test_logic` and skips `test_main` without FastAPI.

| Route | Body | Answer |
|---|---|---|
| `GET /health` (private) | - | `200` when the models are loaded, `503` while they load |
| `POST /v1beta/interactions` | The STT-A body (Gemini Interactions). Extra: `transcription_config.vad` (bool) | `output_text`, `word_info` annotations with `speaker`, `language`, `audio_seconds`, `timings` (`decode`, `asr`, `diarize`, `join` in seconds), `setup` |
| `POST /predict` | `{"instances": [{"audio_uri": "gs://<project_id>-stt-audio/...", "language"?: "en"}], "parameters": {"diarization"?: true, "vad"?: false, "word_timestamps"?: true}}` | `{"predictions": [<the /v1beta/interactions answer>]}` |

Limits: 1 instance per request, 30 minutes of audio, 8 speakers. `audio_uri` and `file_uri` must be in the bucket `<project_id>-stt-audio` (`gs://` or a signed `https://storage.googleapis.com/` URL). A `gs://` path works only on Vertex AI: Modal and Runpod have no GCP credentials, so they need a signed URL.

Vertex AI routes: the model uses `invokeRoutePrefix = "/*"`, so the gateway path `/vertex/predict` calls `<endpoint>/invoke/predict`. A native `:predict` call is not possible together with the invoke routes. Vertex AI rejected a model upload with both fields on 2026-11-30: "Only one of predict route and invoke route prefix can be used right now. This limitation will be lifted at GA of the invoke method."

## Deploy

Run the commands from the repo root. Do `infra/core` first: it makes the gateway API `stt-b-whisper-turbo-fastapi`. STT-A must be applied (this root reads the STT API service account `stt-a-qwen3-asr-diar-api`), and the STT-A Pyannote weights must be in GCS and on the Modal Volume (STT-A README, steps 0, 2 and 6).

1. Sync the HCP workspace `custom-models-stt-b-whisper-turbo-fastapi` and apply core. Check the L4 quota.
   ```sh
   ./scripts/hcp-sync.py
   cd infra/core && terraform init && terraform apply && cd ../..
   ./scripts/preflight.py --weights stt-a-qwen3-asr-diar/pyannote --l4
   ```
2. Build the image with Cloud Build. The context is `deployments/`, because the image also holds the STT-A package. The tag must be the same as `image_tag` in `variables.tf`.
   ```sh
   gcloud builds submit deployments \
     --config=deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/cloudbuild.yaml \
     --substitutions=_REGION=$GCP_REGION,_TAG=0.1.0 --region=$GCP_REGION
   ```
   The build fails early when CTranslate2 cannot find a CUDA or cuDNN library (Dockerfile, `ldd` check).
3. Check, then apply.
   ```sh
   ./scripts/check.py deployments/stt-b-whisper-turbo-fastapi
   cd deployments/stt-b-whisper-turbo-fastapi && terraform init && terraform apply && cd ../..
   ```
4. Deploy the Modal app and the Vertex AI model (up to 45 minutes on Vertex AI).
   ```sh
   ./scripts/deploy.py deploy deployments/stt-b-whisper-turbo-fastapi --platform modal
   ./scripts/deploy.py deploy deployments/stt-b-whisper-turbo-fastapi --platform vertex
   ```
5. Connect STT-B to the STT-A files flow: set `models: [stt-b]` in `deployments/stt-a-qwen3-asr-diar/deploy.yaml`, then follow the STT-A README, "Update an existing deployment" (engine image `0.2.8`, STT API image `0.6.1`). Apply STT-A before STT-B: the STT-B gateway routes the files paths to the STT-A STT API service. Then `./scripts/ui-deploy.py`.

## UI page

STT-B has its own tab "STT-B Whisper turbo + speakers" (`output "ui"`). It uses the same STT panel as STT-A. The files paths of the STT-B gateway (`deployments/stt-a-qwen3-asr-diar/files_paths.yaml`) go to the STT-A STT API service, so both tabs show the same files and the same speaker library. Each run on this tab uses `"model": "stt-b"`. The `Wake up` button calls `GET <gateway>/<platform>/health` and starts STT-B only. The STT-A tab runs only STT-A.

## Test

A GPU call starts a replica: Modal L4 about $0.80 per hour, Vertex AI `g2-standard-8` with an L4 about $1 per hour. A replica stops 300 s after the last call.

Vertex AI, with a `gs://` path:

```sh
KEY=$(cd infra/core && direnv exec . terraform output -raw api_key)
GW=$(cd deployments/stt-b-whisper-turbo-fastapi && direnv exec . terraform output -raw gateway_url)
curl -sS -X POST "$GW/vertex/predict" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"instances": [{"audio_uri": "gs://'$GCP_PROJECT_ID'-stt-audio/files/<file id>/audio"}], "parameters": {"vad": true}}'
```

Modal, with a signed URL from the STT-A STT API (it lasts 900 s):

```sh
GWA=$(cd deployments/stt-a-qwen3-asr-diar && direnv exec . terraform output -raw gateway_url)
URL=$(curl -sS "$GWA/v1beta/files/<file id>/audio" -H "x-api-key: $KEY" | python3 -c "import json,sys; print(json.load(sys.stdin)['url'])")
curl -sS -X POST "$GW/modal/predict" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"instances": [{"audio_uri": "'"$URL"'"}], "parameters": {"vad": true}}'
```

Expected: `predictions[0].output_text`, and `word_info` annotations with `speaker` (`spk_1`, `spk_2`). A `429` means a cold start: retry after 30 s.

The files flow: `POST $GW/modal/v1beta/files/<file id>/transcribe` (or `$GWA`) with `{"diarization": true, "model": "stt-b"}` (STT-A README, "Test").

## Measurements

Measured on 2026-11-30 with image `0.1.0` (1 L4, `float16`, `beam_size=5`, speakers on). The real-time factor (RTF) is `audio_seconds / sum(timings)` of an answer: 17 means 1 minute of audio takes about 3.5 s. The bucket had 2 files with a reference: `two.wav` (12.6 s, 2 speakers) and a Zoom meeting (16.5 min, 5 speakers in the reference). There was no 30-minute file.

| Platform | Cold start (first call at 0 replicas to 200) | RTF 12.6 s | RTF 16.5 min | RTF 16.5 min with VAD | Scale to 0 |
|---|---|---|---|---|---|
| Modal (L4) | 202.5 s | 6.1 (warm) | 17.0 (asr 27.6 s, diarize 26.1 s) | 14.5 (asr 37.4 s) | Yes: 0 containers about 5 min 20 s after the last call |
| Vertex AI (L4) | 1313 s (21 min 53 s, 43 tries with `429`, see below) | 14.2 (warm) | 17.0 (asr 28.2 s, diarize 27.4 s) | 14.4 (asr 38.8 s) | Yes: server shutdown 5 min 16 s after the last call, then 0 replicas |

- Short files: `decode` (about 1.4 s on Modal for the signed URL download, 0.25 s on Vertex AI for `gs://`) is most of the time, so the RTF of a 12.6 s file says little.
- VAD (`vad_filter`, Silero on the CPU) makes Whisper slower on this meeting (37 s against 28 s) and gives the same speakers. Use it for files with long silence.
- Vertex AI deploy: 31 minutes. Container start to `models ready`: 25.6 s (Whisper from the image, Pyannote from `AIP_STORAGE_URI`). The Modal cold start includes the pull of the 6.35 GB image (compressed).
- Vertex AI scale up from 0 on 2026-11-30: call at 22:52:53 UTC, container start 23:13:31 (20 min 38 s for the node and the image), `models ready` 23:14:15 (44 s), first `200` at 23:14:46 (the next retry). At 23:13 the deployed model status said "System error. Please try this operation again.", but the replica then started. Most of the cold start is the wait for an L4 node, not the model load. Read the deployed model status when a `429` lasts more than 10 minutes.
- Image build (Cloud Build, `E2_HIGHCPU_8`): 11 min 32 s in total, of which the Docker build was about 3.5 min.

Scores through the files flow (STT API `transcribe`, Modal, the speaker library on, the 16.5-minute meeting):

| Model | WER | cpWER | DER | Speakers (reference 5) | Run time |
|---|---|---|---|---|---|
| STT-B (Whisper turbo + Pyannote) | 10.6 % | 13.4 % | 9.9 % | 4 | 70 s |
| STT-A (Qwen3-ASR + aligner + Pyannote) | 11.9 % | 13.2 % | 15.0 % | 4 | 200 s (with a cold start) |

## Destroy

Set `models: []` in the STT-A `deploy.yaml` and apply STT-A first. Then undeploy and destroy STT-B.

```sh
./scripts/deploy.py undeploy deployments/stt-b-whisper-turbo-fastapi
cd deployments/stt-b-whisper-turbo-fastapi && terraform destroy && cd ../..
```
