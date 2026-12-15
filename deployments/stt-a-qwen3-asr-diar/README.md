# STT-A: Qwen3-ASR with speaker diarization, on Modal, Vertex AI and Runpod

Speech to text with a speaker for each word, behind the Gemini 3.5 Transcribe contract. Design: [`docs/specs/2026-11-21-stt-a-design.md`](../../docs/specs/2026-11-21-stt-a-design.md). Research: [`docs/research/06-stt-diarization.md`](../../docs/research/06-stt-diarization.md).

- 1 own GPU image (`services/speech_engine/`, `FROM vllm/vllm-openai:v0.14.0`) runs 3 models: Qwen3-ASR-1.7B (text, 30 languages), Qwen3-ForcedAligner-0.6B (word times, 11 languages) and Pyannote `speaker-diarization-community-1` (speakers). `qwen-asr` 0.0.6 pins vLLM 0.14.0, so the base is older than LLM-B.
- Pipeline: Pyannote finds the speaker turns first. Then ASR runs on each turn, and each word gets the speaker of its turn. In the 19 languages without the aligner, the word times are estimates (by character count). The speaker is always from the turn.
- 3 GPU platforms with the same image (`modal`, `vertex`, `runpod` in `deploy.yaml`, module `infra/modules/model`). Each platform has a `serve` switch there. State on 2026-11-27: Modal serves (deployed); Vertex AI has `serve: false` (the endpoint stays, no deployed model); Runpod has `serve: false` (no endpoint, only the volume in EU-RO-1). All scale to zero (max 1 replica, idle time 300 s). 1 request at a time. Modal is the default (the first in the list): on 2026-11-25 it was the only platform with a free GPU.
  - Modal: app `stt-a-qwen3-asr-diar`, 1 L4, or an A10 when no L4 is free (`gpus = ["L4", "A10"]`, 24 GB, $0.80/h against $1.10/h), 4 cores, 32 GiB, no region pin. Modal pulls the image from the repo `models` with the `infra/core` pull key. `scripts/platforms/modal.py` deploys it (Modal has no Terraform provider). Research: [`docs/research/10-modal-stt-a.md`](../../docs/research/10-modal-stt-a.md).
  - Vertex AI: private endpoint in `us-central1`, `g2-standard-12`, 1 `NVIDIA_L4`.
  - Runpod: load balancing endpoint, 1 GPU of 24 GB (pools `AMPERE_24` and `ADA_24`: A5000, 3090, L4, 4090), only in `EU-RO-1`, the data center of its 1 network volume (1 copy only, because each copy bills $0.07/GB/month, see `docs/research/11-weights-storage-options.md`). Runpod pulls the image from the Artifact Registry repo `models` with the `infra/core` credential `gcp-models`.
- Weights: `gs://<project_id>-models/stt-a-qwen3-asr-diar/{asr,aligner,pyannote}/`. On Vertex AI, `speech_engine/models.py` copies them to `/tmp/models` at start. On Runpod, they are on the network volume at `/runpod-volume/stt-a-qwen3-asr-diar/` (env `MODEL`). `scripts/runpod-weights.py` copies them there from GCS, so both platforms load the same files. On Modal, they are on the Modal Volume `stt-a-weights` at `/models/stt-a-qwen3-asr-diar/` (env `MODEL`). `scripts/platforms/modal.py` fills it from the same Hugging Face repos.
- Public API Gateway `stt-a-qwen3-asr-diar` checks `x-api-key`. Each path is there once per platform that serves, plus the old path (the default platform, Modal): `/modal/...`, `/vertex/...` and, with Runpod `serve: true`, `/runpod/...`.
  - `POST /v1beta/interactions` goes to the CORS proxy `stt-a-qwen3-asr-diar-proxy`, then to the Modal web endpoint, Vertex AI `:rawPredict` or the Runpod endpoint. Deadline 300 s. A cold Modal call takes about 160 s: Modal answers 303 at 150 s, and the proxy follows it.
  - `POST /v1beta/uploads` and `/v1beta/files...` go to the CPU STT API service `stt-a-qwen3-asr-diar-api` (`services/stt_api/`, own small image). It gives signed `PUT` URLs (15 minutes, up to 500 MB) for `gs://<project_id>-stt-audio/files/<id>/audio`, lists the files, and keeps the transcript history. "Transcribe again" calls the GPU through the CORS proxy (`<proxy>/<platform>/v1beta/interactions`; the path prefix picks the platform) with a signed `GET` URL of the audio, and saves the answer as a new version. The files are the same on both platforms.
- Files and versions are kept until a user deletes them (no automatic delete). The UI and `DELETE /v1beta/files/<id>`, `.../versions/<version_id>` and `.../reference` delete them. Only runs of `POST /v1beta/files/<id>/transcribe` are saved. A direct `/v1beta/interactions` call is not saved, so test scripts use `transcribe`.
- The test UI has a tab for it (type `stt`): the files list, the versions of a file, "Transcribe again" with a label, and 2 versions side by side.
- STT-B: `deploy.yaml` `models: [stt-b]` connects [STT-B (Whisper turbo)](../stt-b-whisper-turbo-fastapi/README.md) to this files flow. The STT API service then gets the STT-B proxy (`MODELS` env, from the STT-B `deploy.yaml` and the proxy found by name), STT-B has its own UI tab (STT-B README, "UI page"), so the STT-A tab runs only STT-A. Apply STT-B first, and apply STT-B again after an STT-A apply that changes `files_paths.yaml`. The speech engine also serves `POST /predict` (the Vertex AI `instances` format, see the STT-B README); on Vertex AI, STT-A has a fixed `:rawPredict` route, so `/predict` works there only through STT-B.
- Evaluation: see [Evaluation](#evaluation). A reference transcript per file gives each version a WER, cpWER and DER score, and the UI shows the mean per setup.

## Code layout

```
deployments/stt-a-qwen3-asr-diar/
  *.tf, tests/                     Terraform: model facade (Vertex AI, Runpod, gateway, CORS proxy), STT API service, alerts
  services/speech_engine/          speech engine (GPU, Vertex AI and Runpod): the main work, audio to text with speakers
    speech_engine/main.py          HTTP server: /health, /v1beta/interactions, the setup record
    speech_engine/pipeline.py      the work: decode, diarize, name known speakers, transcribe each turn, time each word
    speech_engine/speakers.py      known speakers: match clusters and turns with the sample embeddings (numpy only)
    speech_engine/logic.py         pure rules: request check, turns, language map, the answer shape
    speech_engine/models.py        the 3 real models (Qwen3-ASR, ForcedAligner, Pyannote); needs the GPU
    tests/, Dockerfile, cloudbuild.yaml, requirements.txt
  services/stt_api/                STT API (Cloud Run, CPU, standard library only): what the UI calls
    stt_api/server.py              HTTP server (CORS, JSON); __main__.py starts it
    stt_api/routes.py              the route table
    stt_api/files.py               uploads and transcript history: checks, file list, speaker names
    stt_api/speakers.py            the speaker library: known speakers, voice samples, the embedding cache
    stt_api/bucket.py              bucket layout: object names and id formats
    stt_api/gcp.py                 GCS store, signed URLs, the speech engine call (CORS proxy, ID token), tokens
    stt_api/evaluation/            extra: scores against a reference (reference.py, metrics.py, scoring.py)
    tests/, Dockerfile, cloudbuild.yaml
```

The main flow is upload, then transcribe: `stt_api` stores the file and calls `speech_engine`. The Cloud Run service is `stt-a-qwen3-asr-diar-api`. The evaluation package is an extra: it only reads stored versions and references.

| Route | Body | Answer |
|---|---|---|
| `GET /health` (private) | - | `200` when the 3 models are loaded. `503` while they load. |
| `POST /v1beta/interactions` | Gemini Interactions body: 1 audio item (`data` + `mime_type`, or `file_uri` `gs://<project_id>-stt-audio/...`), `transcription_config` with `language_codes` and `mode` | `output_text` and `steps[0].content[0].annotations[]` of type `word_info` (`text`, `speaker`, `start_offset`, `end_offset`) |
| `POST /v1/audio/transcriptions` | OpenAI multipart form: `file` (at most 25 MB), `model`, `language`?, `response_format` (`json` or `verbose_json`), `timestamp_granularities[]`?, `diarize`? (extension) | `text`, `language`, `duration`, `segments[]` (`start`, `end`, `text`; `speaker` with `diarize=true`). Not on Vertex AI (`:rawPredict` has 1 route) |
| `POST /v1beta/uploads` | `{"name": "a.mp3", "mime_type": "audio/mpeg", "size_bytes": 123}` | `id`, `upload_url`, `method`, `headers`, `file_uri`, `expires_in` |
| `GET /v1beta/files` | - | `{"files": [{"id", "name", "mime_type", "size_bytes", "created", "versions", "latest", "reference"}]}`, newest first |
| `GET /v1beta/files/<id>` | - | `{"file", "versions": [...]}`: version summaries, newest first |
| `GET /v1beta/files/<id>/versions/<version_id>` | - | 1 full version: `label`, `image_tag`, `settings`, `setup` (the models and the image tag that made the version), `run_seconds`, `response`, plus `names` (`{}` when none) |
| `PUT /v1beta/files/<id>/versions/<version_id>/names` | `{"spk_1": "Alice"}`: at most 8 keys `spk_<n>`, names 1 to 40 chars | `{"names": {...}}`. Replaces all names of that version. `{}` removes them |
| `GET /v1beta/files/<id>/audio` | - | `{"url", "mime_type", "expires_in": 900}`: a signed `GET` URL of the audio, for playback |
| `PUT /v1beta/files/<id>/reference` | `{"language": "en", "turns": [{"speaker": "Alice", "start"?: "00:00:00.0", "end"?: "00:00:04.9", "text": "..."}]}` | The stored reference. A new PUT replaces it |
| `GET /v1beta/files/<id>/reference` | - | The reference, or `404` when the file has none |
| `GET /v1beta/files/<id>/versions/<version_id>/score` | - | `wer`, `cpwer`, `mapping` (`{"spk_1": "Alice"}`), `der` (`{der, missed, false_alarm, confusion}` or `null`), `ref_speakers`, `hyp_speakers`, `speed`, `setup`. `404` without a reference |
| `GET /v1beta/scores` | - | `{"rows": [1 score per version of each file with a reference], "setups": [{setup, files, versions, wer, cpwer, der}]}` |
| `POST /v1beta/files/<id>/transcribe` | `{"language_codes"?: ["en"], "diarization"?: true, "label"?: "...", "speakers"?: true \| false \| ["<speaker id>"], "num_speakers"?: 1..8, "model"?: "stt-a" \| "stt-b", "vad"?: false}` | `201` with the new version. With `diarization`, the speaker library is used by default (`speakers: true`). `model` picks the GPU model (default `stt-a`; `stt-b` only with `models: [stt-b]` in `deploy.yaml`). A path platform that the model does not serve uses its first platform. A GPU `429` (cold start) or error comes back as is, and nothing is saved |
| `GET /v1beta/speakers` | - | `{"speakers": [{"id", "name", "created", "samples": [{"id", "file_id", "file_name", "version_id", "start", "end", "seconds", "created"}]}]}`. Only samples with a clip |
| `POST /v1beta/speakers` | `{"name": "Alice"}` (1 to 40 chars) | `201` with the new speaker |
| `PUT /v1beta/speakers/<id>` | `{"name": "Alice B."}` | The speaker with the new name |
| `DELETE /v1beta/speakers/<id>` | - | `{"deleted": "<id>"}`: the speaker and all its samples |
| `POST /v1beta/speakers/<id>/samples` | `{"file_id", "version_id"?, "start", "end", "size_bytes"}`: 1 to 30 s, a 16 kHz mono WAV | `201` with `sample`, `upload_url`, `method`, `headers`. The browser cuts the clip and sends it to the signed URL. At most 10 samples per speaker |
| `GET /v1beta/speakers/<id>/samples/<sample_id>/audio` | - | `{"url", "mime_type": "audio/wav", "expires_in": 900}` |
| `DELETE /v1beta/speakers/<id>/samples/<sample_id>` | - | `{"deleted": "<sample_id>"}` |

Extensions of the GPU route (`transcription_config`, set by the STT API service): `known_speakers` (`[{"id", "samples": [{"id", "uri"} | {"id", "embedding"}]}]`, at most 100 speakers and 10 samples each), `embedding_model` (must be the `SETUP_DIARIZATION` of the GPU service when a sample sends an `embedding`) and `num_speakers`. The answer then has `speaker_match`: `clusters` (`cluster`, `label`, `speaker`, `best`, `similarity`), `moved_turns`, `failed_samples`. A known speaker has the label `known:<speaker id>`. For chunks of 1 long recording, `speaker_vectors: true` adds `speakers` with voice vectors to the answer (in the code, not in image `0.2.9`: it needs a new build). See the STT-B README, [Long recordings in chunks](../stt-b-whisper-turbo-fastapi/README.md#long-recordings-in-chunks).

Limits: 30 minutes of audio, 20 MB inline, 8 speakers, 600 s of GPU time per request (Vertex AI endpoint timeout). Errors are HTTP 400 with `{"error": {"code", "message", "status"}}`.

## Deploy

Do `infra/core` first (see `infra/README.md`). It makes the gateway API `stt-a-qwen3-asr-diar`, the bucket `<project_id>-stt-audio` and the Runpod registry credential `gcp-models`. Run the commands from the repo root.

Before the first Runpod apply: make a Runpod S3 API key (Runpod console, Settings, "S3 API keys") and put it in `.env` as `RUNPOD_S3_ACCESS_KEY` and `RUNPOD_S3_SECRET_KEY`. The platforms and the Runpod settings are in `deploy.yaml` (see [deploy.yaml](../../infra/README.md#deployyaml-per-deployment)). Runpod uses 1 data center, EU-RO-1, because each data center is 1 more paid copy of the weights. A worker starts only in a data center with a volume. When 24 GB GPUs are out of stock there, the worker shows THROTTLED. A data center must have the S3 API (list: [Runpod S3 API](https://docs.runpod.io/serverless/storage/s3-api)). To add one, add it to `data_centers`, apply, and run the weights copy again. Runpod is out of service now (`serve: false`): set `serve: true` and apply to serve again.

Before the first Modal apply: do [Modal setup (once)](../../infra/README.md#modal-setup-once) (tokens, the proxy token `MODAL_PROXY_TOKEN_ID` and `MODAL_PROXY_TOKEN_SECRET`, `hcp-sync.py`, apply `infra/core`). The STT-A workspace needs `modal_workspace` (from `MODAL_PROFILE`).

0. Accept the user conditions of [pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) with the Hugging Face account of `HF_TOKEN`. Without it, the Pyannote copy in step 1 fails.
1. Sync the HCP workspace `custom-models-stt-a-qwen3-asr-diar-vertex` (the old name of this folder; it keeps the state). Apply core again for the bucket and the gateway API. Then check the L4 quota. The weights check fails until step 2 is done.
   ```sh
   ./scripts/hcp-sync.py
   cd infra/core && terraform init && terraform apply && cd ../..
   ./scripts/preflight.py --weights stt-a-qwen3-asr-diar --l4
   ```
2. Copy the weights: 3 runs into 1 folder. Skip a run when its folder already has files.
   ```sh
   gcloud storage ls gs://$GCP_PROJECT_ID-models/stt-a-qwen3-asr-diar/
   gcloud run jobs execute weights-copy --wait --update-env-vars HF_REPO=Qwen/Qwen3-ASR-1.7B,TARGET_DIR=stt-a-qwen3-asr-diar/asr
   gcloud run jobs execute weights-copy --wait --update-env-vars HF_REPO=Qwen/Qwen3-ForcedAligner-0.6B,TARGET_DIR=stt-a-qwen3-asr-diar/aligner
   gcloud run jobs execute weights-copy --wait --update-env-vars HF_REPO=pyannote/speaker-diarization-community-1,TARGET_DIR=stt-a-qwen3-asr-diar/pyannote
   ```
3. Build the 2 images with Cloud Build. They go to the `models` repo. Each tag must be the same as in `variables.tf`: `image_tag` for the GPU service, `stt_api_image_tag` for the STT API service. The files image takes about 1 minute.
   ```sh
   gcloud builds submit deployments/stt-a-qwen3-asr-diar/services/speech_engine \
     --config=deployments/stt-a-qwen3-asr-diar/services/speech_engine/cloudbuild.yaml \
     --substitutions=_REGION=$GCP_REGION,_TAG=0.2.9 --region=$GCP_REGION
   gcloud builds submit deployments/stt-a-qwen3-asr-diar/services/stt_api \
     --config=deployments/stt-a-qwen3-asr-diar/services/stt_api/cloudbuild.yaml \
     --substitutions=_REGION=$GCP_REGION,_TAG=0.6.1 --region=$GCP_REGION
   ```
4. Apply. Step 1 (`hcp-sync.py`) made the Runpod secrets `slack_bot_token` and `slack_channel` (see [Runpod (own images: Slack from the container)](../../infra/README.md#runpod-own-images-slack-from-the-container)). Without them, the worker sends no Slack message. The apply makes the Vertex AI endpoint, the Runpod volume, template and endpoint, the gateway, the CORS proxy, the STT API service and the Slack alerts.
   ```sh
   cd deployments/stt-a-qwen3-asr-diar && terraform init && terraform apply && cd ../..
   ```
5. Copy the weights to the Runpod volume in EU-RO-1 (about 6.6 GB, from the GCS folder of step 2). `--cloud` runs the copy in Cloud Build (21 minutes measured; a copy from a laptop with a slow upload takes hours). Run it with `--dry-run` first. A second run copies only what is missing.
   ```sh
   ./scripts/runpod-weights.py deployments/stt-a-qwen3-asr-diar --dry-run
   ./scripts/runpod-weights.py deployments/stt-a-qwen3-asr-diar --cloud
   ```
6. Deploy the Modal app and the Vertex AI model. Modal: the script fills the Volume `stt-a-weights` from Hugging Face (files already there are skipped), then runs `modal deploy` (the first image pull takes about 4 minutes). Vertex AI: model upload and deploy, up to 45 minutes. Runpod needs no step: its endpoint is ready after apply. At the end, the script updates the test UI config.
   ```sh
   ./scripts/deploy.py deploy deployments/stt-a-qwen3-asr-diar --platform modal
   ./scripts/deploy.py deploy deployments/stt-a-qwen3-asr-diar --platform vertex
   ```
7. Update the test UI (new panel code).
   ```sh
   ./scripts/ui-deploy.py
   ```

### Update an existing deployment

Use these steps after a code change. Run the commands from the repo root. The speaker library (images 0.2.7 and 0.5.0) also needs an apply of `infra/core` first: the audio bucket must allow `GET` from the browser (CORS), so the UI can cut a sample from the file audio. Raise the tag in `variables.tf` for each image that changed (`image_tag` for `services/speech_engine`, `stt_api_image_tag` for `services/stt_api`), and use the same tags in step 1. A change only in `services/stt_api` needs steps 1, 3 and 5 only (no GPU step: Cloud Run starts the new revision).

1. Build the 2 images. Do this before step 3: without the `stt-a-qwen3-asr-diar-api` image, the new service does not start.
   ```sh
   gcloud builds submit deployments/stt-a-qwen3-asr-diar/services/speech_engine \
     --config=deployments/stt-a-qwen3-asr-diar/services/speech_engine/cloudbuild.yaml \
     --substitutions=_REGION=$GCP_REGION,_TAG=0.2.9 --region=$GCP_REGION
   gcloud builds submit deployments/stt-a-qwen3-asr-diar/services/stt_api \
     --config=deployments/stt-a-qwen3-asr-diar/services/stt_api/cloudbuild.yaml \
     --substitutions=_REGION=$GCP_REGION,_TAG=0.6.1 --region=$GCP_REGION
   gcloud artifacts docker images list $GCP_REGION-docker.pkg.dev/$GCP_PROJECT_ID/models --include-tags \
     --filter="package~stt-a-qwen3-asr-diar" --format="table(package,tags)"
   ```
   Expected: `stt-a-qwen3-asr-diar` with tag `0.2.9` and `stt-a-qwen3-asr-diar-api` with tag `0.6.1`.
2. Undeploy the GPU model. The model upload holds the image tag, so a new image needs a new upload.
   ```sh
   ./scripts/deploy.py undeploy deployments/stt-a-qwen3-asr-diar
   ```
3. Check, then apply.
   ```sh
   ./scripts/check.py deployments/stt-a-qwen3-asr-diar
   cd deployments/stt-a-qwen3-asr-diar && terraform init && terraform apply && cd ../..
   ```
4. Upload and deploy the model with the new image. It takes up to 45 minutes. A new GPU image tag changes the Runpod template, so the apply of step 3 replaces the Runpod endpoint (the proxy gets the new URL in the same apply). The volume and its weights stay.
   ```sh
   ./scripts/deploy.py deploy deployments/stt-a-qwen3-asr-diar
   ```
5. Deploy the test UI (new panel code), then compare the gateway URL in the deployed `models.json` with the Terraform output.
   ```sh
   ./scripts/ui-deploy.py
   curl -s https://storage.googleapis.com/$GCP_PROJECT_ID-ui/models.json | grep -o 'https://stt-a-qwen3-asr-diar[^"]*'
   cd deployments/stt-a-qwen3-asr-diar && terraform output -raw gateway_url && cd ../..
   ```
6. Test the new routes through the gateway: see [Test](#test) and [Evaluation](#evaluation).

## Next plan after the vertex-model merge (2026-11-24)

The code of `infra/modules/vertex-model` moved into `infra/modules/platform-vertex` (its `moved.tf`). So the next plan shows 3 moves, from `module.model.module.vertex[0].module.engine.<resource>` to `module.model.module.vertex[0].<resource>`: the endpoint, its service account and the bucket IAM member. Nothing is added, changed or destroyed for them. If the plan shows a replace of `google_vertex_ai_endpoint`, stop and check `moved.tf` against `terraform state list`.

## First plan after the move to Runpod (2026-11-23)

This deployment moved from `vertex-model`, `gateway.tf` and `cors_proxy.tf` to the module `infra/modules/model` (plan: [`docs/specs/2026-11-23-stt-a-runpod-plan.md`](../../docs/specs/2026-11-23-stt-a-runpod-plan.md)). `moved.tf` keeps every resource. Read the first plan before you apply. Expected:

- Moves only for the Vertex AI endpoint, its service account, the CORS proxy, the gateway service account, the API config, the gateway and the Slack alerts.
- A new API config (new paths `/vertex/...` and `/runpod/...`) and an in-place update of the gateway.
- In-place updates of the proxy service (`args`, env `TARGETS`) and of the STT API service (env `TARGET`, `PLATFORMS`, new image).
- New: the Runpod volume, template and endpoint, the `run.invoker` member of the STT API service on the proxy, the Runpod Slack alerts.
- Removed: `google_project_iam_member.stt_api_predict` (the STT API service calls the proxy now, not Vertex AI).
- No replace of `google_vertex_ai_endpoint`, `google_api_gateway_gateway` or a service account. If the plan shows one, stop and check `moved.tf` against `terraform state list`.

## Speaker library

Known speakers make the labels stable across files, and they fix some speaker errors. Design: [`docs/specs/2026-11-28-stt-speaker-library-design.md`](../../docs/specs/2026-11-28-stt-speaker-library-design.md). Research: [`docs/research/14-stt-speaker-samples.md`](../../docs/research/14-stt-speaker-samples.md).

1. In a transcript, click ＋ on a turn of 1 voice ("Save as speaker sample"). Pick a known speaker or type a new name. Trim the range to 3 to 30 s, listen, and save. The browser cuts a 16 kHz mono WAV clip from the file audio.
2. The page "🗣 Speaker library" (in the files column) lists the speakers and their samples. Play, rename and delete them there.
3. Each new run with speakers sends the library to the GPU service. The "＋ New run" box can turn it off, pick a subset of the known speakers (useful with 20 or more speakers), and set the number of speakers.

How the GPU service uses the samples (`speech_engine/speakers.py`):

- Each known speaker gets 1 centroid: the mean of its sample embeddings. The embedding model is the one inside the Pyannote pipeline, so the vectors are in the same space as the Pyannote cluster centroids.
- Clusters and known speakers pair 1 to 1, best cosine first, if the cosine is at least 0.5 and at least 0.05 above the next known speaker. A near tie between 2 known speakers gives no name.
- A cluster left over joins the known speaker it is nearest to, if the cosine is at least 0.6 (1 person split in 2 clusters).
- Each turn of 1.5 s or more gets its own embedding, and moves to another speaker of the file that is at least 0.1 nearer.

These values are start values. Tune them with the Evaluation page: `speaker_match` in each version shows the cosine of each cluster. The STT API service caches each sample embedding in the object metadata of the sample, tagged with the diarization model in the `setup` of the GPU answer, so a run downloads and embeds only new samples. A large library costs 1 list call per run. To see the cache, read `custom_fields` (keys `emb` and `emb_model`) in `gcloud storage objects describe gs://$GCP_PROJECT_ID-stt-audio/speakers/<speaker id>/samples/<sample id>.json --format=json`.

Verified on 2026-11-28 (images 0.2.7 and 0.5.0, Modal) through the gateway. The test file had 4 turns of 2 macOS `say` voices (A B A B, 23 s):

1. A run without the library (`"speakers": false`) gave `spk_1`, `spk_2`, `spk_1`, `spk_2` (cold start 129 s, NVIDIA A10).
2. 1 sample for each voice (the first turn of each, about 5 s) was saved with `POST /v1beta/speakers/<id>/samples` and a `PUT` of the WAV clip.
3. The next run named all 4 turns `known:<id>` of the right speaker: cosine 0.963 and 0.905, `moved_turns` 0, `failed_samples` empty. The cache got both embeddings.
4. A run after that used the cached embeddings (3 s warm) and gave the same names.
5. `GET .../samples/<id>/audio` gave a signed URL. A `GET` on it with an `Origin` header returned the WAV with `Access-Control-Allow-Origin: *`.

## Evaluation

Compare model setups on your own files. A setup is what made a version: the GPU service adds `setup` (`asr`, `aligner`, `diarization`, `image_tag`, `platform`, `gpu`) to each answer, from the `SETUP_*` env in `main.tf` and of the platform adapter, and the GPU name at run time. The STT API service saves it with the version. So the scores separate Vertex AI and Runpod, and the Runpod GPU types (an A5000 and an L4 give different speeds). A version without a `setup` shows as `unknown`.

1. Pick a stored file. In the UI, open "Reference" under the versions table.
2. Write the correct transcript, 1 turn per line: `[00:00:00.0 - 00:00:04.9] Alice: Hello.` The times are optional. Without them, there is no DER. JSON in the route format is also accepted.
3. To start from a model answer, tick a version and press "Draft from version". Correct the words and the speaker names, then press "Save reference". So each reviewed transcript becomes test data.
4. Each version of that file now shows cpWER, WER, DER, speed and the speaker mapping. "use as names" saves the mapping as the speaker names of that version.
5. To test a change (a new model, a new setting): change the `SETUP_*` values in `main.tf` with it, raise `image_tag`, deploy, then "Transcribe again" on the files with a reference. "Accuracy per setup" shows the mean scores of each setup side by side.

The metrics (all computed on read in `services/stt_api/stt_api/evaluation/`, standard library only). The text of both sides is normalized first: lowercase, no punctuation, single spaces.

- WER: word errors (substitutions + deletions + insertions) / reference words. Text only.
- cpWER (CHiME-6): the words of each speaker are joined, and each model speaker maps to the 1 reference speaker that gives the fewest errors (Hungarian method). Text and speakers. This is the main score.
- DER: 10 ms frames, a 0.25 s collar around each reference turn boundary. Missed speech + false alarm + speaker confusion, as a share of the reference speaker time. Only when every reference turn has times.
- Speed: audio seconds / run seconds of the version.

Limit: the words are split on spaces, so WER and cpWER do not fit Chinese, Japanese or Thai (no spaces between words).

## Test

At 0 replicas the first call returns HTTP 429. The loop sends the call again every 30 s, for at most 30 minutes. It prints the time to the first `200`: this is the cold start. Use a short recording of 2 people (`/tmp/two.wav`, 20 MB or less).

```sh
cd deployments/stt-a-qwen3-asr-diar
GW=$(terraform output -raw gateway_url)
KEY=$(terraform -chdir=../../infra/core output -raw api_key)
python3 -c "import base64,json; print(json.dumps({'input':[{'type':'audio','mime_type':'audio/wav','data':base64.b64encode(open('/tmp/two.wav','rb').read()).decode()}],'generation_config':{'transcription_config':{'mode':{'type':'verbatim','diarization_mode':'speaker','timestamp_granularities':['word']}}}}))" > /tmp/stt-body.json
start=$(date +%s)
for i in $(seq 1 60); do
  code=$(curl -s -o /tmp/out.json -w '%{http_code}' -X POST "$GW/v1beta/interactions" \
    -H "x-api-key: $KEY" -H "Content-Type: application/json" -d @/tmp/stt-body.json)
  [ "$code" != 429 ] && break
  sleep 30
done
echo "$code after $(( $(date +%s) - start )) s"; python3 -m json.tool /tmp/out.json | head -40
```

Expected: `200`, the text in `output_text`, and `word_info` items with `spk_1` and `spk_2`.

Runpod: the same loop with `$GW/runpod/v1beta/interactions`. Runpod holds the call while a worker starts. When no answer comes in 280 s, the proxy answers `429`, and the loop sends the call again. The answer `setup` shows `"platform": "runpod"` and the GPU name.

OpenAI file transcription (`POST /v1/audio/transcriptions`, the Meetily batch STT contract): a multipart form, Bearer key, segments with times. Wake the model first: a cold start takes longer than the 120 s that Meetily waits. A 10-minute 16 kHz mono WAV is 19.2 MB (the limit is 25 MB). Add `-F diarize=true` for a `speaker` on each segment.

```sh
ffmpeg -y -loglevel error -i /tmp/two.wav -ar 16000 -ac 1 /tmp/two-16k.wav
until [ "$(curl -s -o /dev/null -w '%{http_code}' "$GW/modal/health" -H "x-api-key: $KEY")" = 200 ]; do sleep 30; done
curl -sS "$GW/modal/v1/audio/transcriptions" -H "Authorization: Bearer $KEY" -F file=@/tmp/two-16k.wav \
  -F model=qwen3-asr -F response_format=verbose_json -F 'timestamp_granularities[]=segment' | python3 -m json.tool | head -30
GW=$GW KEY=$KEY uv run --with openai python - <<'PY'
import os, openai
c = openai.OpenAI(api_key=os.environ["KEY"], base_url=os.environ["GW"] + "/modal/v1", timeout=300)
r = c.audio.transcriptions.create(model="qwen3-asr", file=open("/tmp/two-16k.wav", "rb"),
                                  response_format="verbose_json", timestamp_granularities=["segment"])
print(r.language, r.duration, [(s.start, s.end, s.text) for s in r.segments])
PY
```

Expected: `200`, `language`, `duration`, `text` and `segments[]` with `start`, `end` and `text` in seconds from the file start. A bad `language` (for example `xx`) or a file that does not decode gives `400` with an OpenAI error body. Contract: `infra/api/openai-transcriptions.yaml`.

Stored file and transcript history (any size, up to 500 MB). Use this for tests after a change: every run is saved as a version.

```sh
F=/tmp/long.mp3; SIZE=$(wc -c < $F | tr -d ' ')
curl -s -X POST "$GW/v1beta/uploads" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d "{\"name\":\"$(basename $F)\",\"mime_type\":\"audio/mpeg\",\"size_bytes\":$SIZE}" > /tmp/up.json
ID=$(python3 -c "import json; print(json.load(open('/tmp/up.json'))['id'])")
URL=$(python3 -c "import json; print(json.load(open('/tmp/up.json'))['upload_url'])")
curl -s -X PUT "$URL" -H "Content-Type: audio/mpeg" -H "x-goog-content-length-range: 0,$SIZE" --data-binary @$F -w '%{http_code}\n'
curl -s -X POST "$GW/v1beta/files/$ID/transcribe" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"diarization": true, "label": "first run"}' -w '\n%{http_code}\n' | tail -c 300
curl -s "$GW/v1beta/files/$ID" -H "x-api-key: $KEY" | python3 -m json.tool | head -40
```

Expected: `200` for the `PUT`, `201` for `transcribe`, and 1 version in the file. For Runpod, send `transcribe` to `$GW/runpod/v1beta/files/$ID/transcribe`: the file and its versions are the same. At 0 replicas, `transcribe` returns `429` first: send it again every 30 s, as in the loop above. To test a change later, send only the `transcribe` call with the same `ID` and a new label, then compare the versions in the UI.

Evaluation. Use the same `GW`, `KEY` and `ID`. Write the correct transcript of the file in the reference, not the text below.

```sh
curl -s -X PUT "$GW/v1beta/files/$ID/reference" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"language": "en", "turns": [{"speaker": "Alice", "start": "00:00:00.0", "end": "00:00:04.9", "text": "Hello, this is the first speaker."}, {"speaker": "Bob", "start": "00:00:05.0", "end": "00:00:09.0", "text": "Hi, I am the second speaker."}]}' -w '\n%{http_code}\n'
V=$(curl -s "$GW/v1beta/files/$ID" -H "x-api-key: $KEY" | python3 -c "import json,sys; print(json.load(sys.stdin)['versions'][0]['id'])")
curl -s "$GW/v1beta/files/$ID/versions/$V" -H "x-api-key: $KEY" | python3 -c "import json,sys; print(json.load(sys.stdin).get('setup'))"
curl -s "$GW/v1beta/files/$ID/versions/$V/score" -H "x-api-key: $KEY" | python3 -m json.tool
curl -s "$GW/v1beta/scores" -H "x-api-key: $KEY" | python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin)['setups'], indent=1))"
```

Expected: `200` for the `PUT`. The newest version has a `setup` with `image_tag` `0.2.9` and `platform`. The score has `wer`, `cpwer`, `der`, `mapping` (`spk_1` to `Alice`) and `speed`. `scores` has 1 row per setup.

Delete a stored file with all its versions and its reference: `curl -s -X DELETE "$GW/v1beta/files/$ID" -H "x-api-key: $KEY"`. Expected: `200` and `{"deleted": "<id>"}`. The same works for `.../versions/$V` and `.../reference`. There is no undo.

Verified on 2026-11-21 (image 0.1.2): through the gateway, `transcribe` on a stored 2-speaker file returned HTTP 201 with the exact text, 37 `word_info` items, and the turns `spk_1`, `spk_2`, `spk_1` in the right places. The version was saved, and the live test UI showed it, made a second version with a label, and showed both side by side. `models ready` is in the Vertex AI logs. The 3 models fit on the L4 with `GPU_MEMORY_UTILIZATION=0.5` and `MAX_MODEL_LEN=16384`. The aligner words have no punctuation (`output_text` keeps it).

Verified on 2026-11-22 (image 0.1.3): `transcribe` on the same stored `two.wav` through the gateway returned HTTP 201 after a scale-up from 0. The version `20261122T134028Z-4b20` (label `0.1.3 check`, `image_tag` 0.1.3) has the same `output_text` as the 0.1.2 version, 37 `word_info` items and the turns `spk_1` 0.03-4.91 s, `spk_2` 5.04-8.96 s, `spk_1` 9.06-12.58 s. GPU run 8.4 s (first request after the start).

Checks only a real deploy can do (write the results here):

1. The 3 models fit on the 24 GB L4 (vLLM `gpu_memory_utilization=0.5`). If the load fails with CUDA out of memory, lower it in `speech_engine/models.py`.
2. The log line `models ready` is in the Vertex AI logs after the cold start.
3. If you have Gemini 3.5 Transcribe access: compare the field names of a real answer (`steps[].type`, `content[].type`) with this service.
4. "Transcribe again" on a stored file makes a new version: `GET /v1beta/files/<id>` shows 1 more version.
5. A long file (more than 300 s of processing): the gateway returns `504`. Press Refresh in the UI after a few minutes, and write down if the version still appears (Cloud Run keeps the request running) or not. A run over 600 s of GPU time fails on the Vertex AI side.

## Cold start and speed

| Date | Image tag | Event | Time | Notes |
|---|---|---|---|---|
| 2026-11-21 | 0.1.2 | First deploy (`vertex.py deploy`: model upload, node start, image pull, weights copy, model load) | 24 min (17:23 to 17:47 UTC) | Node and image pull about 18 min (first container log 17:41). Weights copy (6.5 GB to `/tmp/models`) and the load of the 3 models about 4 min: `models ready` at 17:45:01. vLLM: KV cache 3.5 GiB, `torch.compile` 41 s. |
| 2026-11-21 | 0.1.3 | Deploy, attempt 1 (`vertex.py deploy`) | Failed after 28.5 min (22:41:31 to 23:10:05 UTC) | Node and image pull 24 min (first container log 23:05:27). The container was healthy: weights copy 67 s, `models ready` at 23:08:57, `/health` 200. Then the operation failed with code 13 "System error. Please try this operation again" and Vertex AI stopped the container. Slack got "scaled to 0" from that stop. No cause in the logs. |
| 2026-11-21 | 0.1.3 | Deploy, attempt 2 (same command, the uploaded model is reused) | 12 min (23:10:38 to 23:22:43 UTC) | First container log after 6.4 min (the node probably had the image). Weights copy 63 s, `models ready` 3 min 42 s after the container start. |
| 2026-11-22 | 0.1.3 | Scale up from 0 (first `transcribe` call to HTTP 201) | 7 min 19 s (13:33:18 to 13:40:37 UTC) | Container start after 3 min 14 s, weights copy 69 s, `models ready` at 13:40:12 (6 min 54 s). A try on 2026-11-21 reached `models ready` in 7 min 3 s, but the next call got no answer (the connection closed after 75 s, no log in the STT API service). A new gateway config went live a few minutes before. |
| 2026-11-24 | 0.2.1, 0.2.2 | Runpod scale up from 0 (`/runpod/v1beta/files/<id>/transcribe`, first call 13:26:45 UTC, retry every 30 s; again at 14:18:44 with 0.2.2) | failed: `429` for 25 min, then stopped by hand | RTX 4090, EU-RO-1, network volume `ygncm7cg2c`. GPU wait (THROTTLED, INITIALIZING) 4 min with 0.2.1 and 10 min with 0.2.2. Container start to `models ready`: 78 s with 0.2.1 (13:30:34 to 13:31:52), 65 s with 0.2.2 (14:29:24 to 14:30:29). The load balancer never routed a call, and Runpod stopped the container every 9 to 10 min. 0.2.2 listens on `[::]:8080` and logs each health code change: no health request reached the container. LLM-A (stock vLLM, A5000, CA-MTL-1, no volume) answered `200` after 266 s on the same day. |
| 2026-11-25 | 0.2.4 | Modal spike, scale up from 0 (`POST /v1beta/interactions` direct to the Modal URL, inline `two.wav`), 4 cold starts | 157.5 to 169.0 s to HTTP 200 (3 starts); 354.8 s with 2 engine crashes | GPU (A10G) 4 to 7 s after the request. Container start to `models ready` 130 to 153 s: imports 32 s, vLLM engine start 53 s, `torch.compile` 26 s, graphs 6 s, aligner and Pyannote 10 s. Modal answered 303 at 150 to 161 s; 1 redirect, then 200. The 2 crashes (SIGSEGV) came with the vLLM compile cache on a Volume, which is removed. Warm call 3.1 s. Details: `docs/research/10-modal-stt-a.md` |
| 2026-11-25 | 0.2.3 | Modal through the gateway (`/modal/v1beta/files/<id>/transcribe`) | failed first: 5 of 5 container starts ended with SIGSEGV after vLLM was ready, proxy `429` at 281 s and 592 s. Then 1 start (A10G) was good: warm `transcribe` `201` in 9 s, with `diarization: true` `201` in 3 s (`spk_1`, `spk_2`, 37 words) | The cause of the crash is open (not the compile cache). `PYTHONFAULTHANDLER=1` is on. Details: `docs/research/10-modal-stt-a.md`, section "Integration test" |
| 2026-11-25 | 0.2.5 | Modal through the gateway, cold (`transcribe` with `diarization: true`, retry every 30 s), GPU list L4 then A10 | `201` after about 940 s (3 tries got `429`) | 7 starts: A10 6 crashed (SIGSEGV), L4 1 crashed, A10G good. Answer: `spk_1` 23 and `spk_2` 14 words. Slack "ready" and "scaled to 0" work from 0.2.5 (0.2.3 had no Slack code). After this run: L4 only |
| 2026-11-25 | 0.2.5 | Modal through the gateway, cold, `gpus = ["L4"]`, after the thread stack fix in `modal_app.py` | `201` after 1058 s (3 tries got `429`) | GPU wait about 15 min (no free L4: call 17:40:38, container start 17:55:48). Container start to `models ready`: 132.9 s, no crash. Scale to 0 (Slack "scaled to 0") 5 min 48 s after the answer. Before the fix, 3 of 3 L4 starts that afternoon ended in SIGSEGV. See `docs/research/10-modal-stt-a.md`, section "Crash cause". |
| 2026-11-25 | 0.2.6 | Runpod scale up from 0 through the gateway (`/runpod/v1beta/files/<id>/transcribe` with `diarization: true`, retry every 30 s) | `201` after 448 s (1 try got `429` at 285 s) | First Runpod answer. RTX 4090, EU-CZ-1, network volume. GPU wait (THROTTLED) about 5 min (call 23:32:10 UTC, worker start 23:37:27). Container start to `models ready`: 101 s (uvicorn 23:37:48, `models ready` 23:39:29). The probe sent `GET /ping` from 23:37:49 (`204`), then `200`. Warm `transcribe` `201` in 3.8 s. Setup `platform` `runpod`, `gpu` `NVIDIA GeForce RTX 4090`. Cause of the 2026-11-24 failure: the engine listened on `[::]` (IPv6 only, asyncio sets `IPV6_V6ONLY`), the probe comes over IPv4, and the probe asks `/ping`, not `HEALTH_CHECK_PATH`. 0.2.6 listens on `0.0.0.0` and answers `/ping`. |

Runpod: the proxy answers `429` every 280 s while the worker starts, so count from the first try. Most of the Runpod cold start is the wait for a free 24 GB GPU (see the 2026-11-25 row).

Weights copy (from the container start to the first vLLM log line): 89 s with 0.1.2 (1 file at a time), 63 to 67 s with 0.1.3 (`transfer_manager`, 16 threads). The gain is about 25 s. The node start and the image pull take most of the cold start, and the weights copy does not change them. The 0.1.3 log shows `Connection pool is full ... Connection pool size: 10`: 16 threads share 10 connections.

Real-time factor (processing time / audio length) through the gateway, warm:

| Date | Audio | Language | Speakers | Time | RTF |
|---|---|---|---|---|---|
| 2026-11-21 | `two.wav`, 12.6 s, macOS `say` voices | English (auto) | 2 | 8.4 s (first request after the deploy) | 0.67 |
| 2026-11-21 | same file | English (`en`) | 2 | 1.0 s (warm) | 0.08 |

OpenAI `POST /v1/audio/transcriptions` through the gateway (`/modal/v1`, openai SDK 2026-12-06, image `0.2.9`, no speakers). The test file: 600 s of 16 kHz mono WAV (19.2 MB, 2 macOS `say` voices, English).

| Call | Time | Result |
|---|---|---|
| `GET /modal/health` (wake from 0) | 202.9 s | `200` |
| 1 s of silence | 7.0 s | `segments: []`, `text: ""`, `language: ""` |
| 10 min WAV, warm (2 runs, upload included) | 22.4 s, 19.7 s | 147 segments of 0.7 to 7.5 s, `language: en`, `duration: 600.0`. The segments keep the sentence punctuation of `output_text` (the aligner words have none) |
| `language=xx` | at once | `400`, `invalid_request_error` |

The warm time stays far below the 120 s that Meetily waits for 1 part. The cold wake (203 s) is above it, so a client calls `GET /modal/health` first.

## Check scale to zero

Send no requests for about 15 minutes (idle time 300 s plus the check interval). Then the replica count must be `0`: open the endpoint in the console (Vertex AI > Online prediction > Endpoints) and look at the replica chart. The next call must return `429` first.

Slack: after a cold start, the channel gets `🟢 STT-A Qwen3 ASR + speakers is ready`. After the scale down, it gets `⚪ STT-A Qwen3 ASR + speakers scaled to 0`. For Runpod, the container itself posts `🟢 STT-A Qwen3 ASR + speakers on Runpod is ready` after the 3 models load, and `⚪ STT-A Qwen3 ASR + speakers on Runpod scaled to 0` at its shutdown. It needs the Runpod secrets `slack_bot_token` and `slack_channel`. See [Scale notifications (Slack)](../../infra/README.md#scale-notifications-slack). The STT API service is CPU only and has no alerts.

## Destroy

Undeploy first. Vertex AI does not delete an endpoint that has a deployed model.

```sh
./scripts/deploy.py undeploy deployments/stt-a-qwen3-asr-diar
cd deployments/stt-a-qwen3-asr-diar && terraform destroy
```

Destroy deletes the Runpod volume and the weights on it. The GCS weights, the image and the audio bucket (in core) stay. Delete the 2 images with `gcloud artifacts docker images delete $GCP_REGION-docker.pkg.dev/$GCP_PROJECT_ID/models/stt-a-qwen3-asr-diar --delete-tags` and the same command for `stt-a-qwen3-asr-diar-api`. Delete the empty HCP workspace `custom-models-stt-a-qwen3-asr-diar-vertex` in the HCP UI.

## Local checks (no GCP)

```sh
./scripts/check.py deployments/stt-a-qwen3-asr-diar        # Terraform + Python unit tests
cd deployments/stt-a-qwen3-asr-diar/services/speech_engine && uv run --with fastapi --with httpx --with numpy --with python-multipart python -m unittest discover -s tests -t .
cd deployments/stt-a-qwen3-asr-diar/services/stt_api && python3 -m unittest discover -s tests -t .
```
