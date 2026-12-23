# TTS-B: Qwen3-TTS-12Hz-1.7B-Base on vLLM-Omni, on Modal

Text to speech with voice cloning and streamed audio. The server is the stock `vllm/vllm-omni:v0.34.0` in a thin own image (`image/`). It runs on Modal through the model facade (`infra/modules/model`, platform `modal`). Research, spike and measurements: [docs/research/13-tts-b-qwen3-tts-vllm-omni-modal.md](../../docs/research/13-tts-b-qwen3-tts-vllm-omni-modal.md).

- API: OpenAI `POST /v1/audio/speech` with the vLLM-Omni fields. The Base checkpoint has no fixed voices: each request clones the voice of `ref_audio` (a `data:audio/wav;base64,...` URL) with its transcript `ref_text`.
- Streaming: `"stream": true, "stream_format": "audio", "response_format": "pcm"` gives raw 16-bit mono PCM at 24 kHz. The gateway has streaming (`scripts/gateway-streaming.py`). A stream can run up to 3600 s (the gateway deadline, the proxy timeout and the Modal function timeout).
- WebSocket: `wss://<gateway host>/v1/audio/speech/stream` (or `/modal/v1/audio/speech/stream`), the stock vLLM-Omni route for text that arrives in parts (for example from an LLM). The client sends `session.config`, `input.text` parts and `input.done`; the server sends `audio.start`, binary PCM frames, `audio.done` and `session.done`. The protocol is in `infra/api/speech-stream.yaml` (Swagger UI). Use the gateway API key, as for the HTTP routes (`x-api-key` or `Authorization: Bearer`). The CORS proxy checks the key and passes the connection to Modal (`websocket_routes`, as the STT-B `/v1/listen`). The gateway closes a connection at 3,600 s. The server closes a connection after 30 s without a message. The server runs with `--disable-websocket-compression`, because Modal closes a WebSocket at once when the server accepts `permessage-deflate`.
- Wake-up: `GET /health` on the gateway. When a container runs, it answers at once. When none runs, Modal starts one and the call waits (2.5 to 3.5 minutes). The UI calls it only when the user clicks `Wake up` on the TTS-B tab, and shows the status there.
- Parallel requests: 1 container takes 10 requests at the same time (`max_inputs = 10`). 10 streams stayed faster than real time on 1 A10.
- GPU: L4 first, then A10 or A10G. About $1.10/h on an A10 with 4 cores and 32 GiB (about $1.55/h in total). It scales to 0 after 300 s without a request.
- Limits: `max_new_tokens` is at most 4096, so 1 request makes at most about 328 s of audio. A cold call passes the 150 s Modal limit, so the first call after a cold start comes back as 1 buffered answer, not as a stream. Call the wake-up route first to get a live stream. Slack on Modal: the stock server has no Slack code, so `scripts/platforms/modal_app.py` posts "TTS-B Qwen3-TTS on Modal is ready" and "... scaled to 0" (`slack_title`, since 2026-12-02).

## Deploy

Do `infra/core` first (see `infra/README.md`). Do [Modal setup (once)](../../infra/README.md#modal-setup-once) first (tokens, the proxy token, `hcp-sync.py`). Run the commands from the repo root.

1. Sync the HCP workspaces. This makes the workspace `custom-models-tts-b-qwen3-tts-vllm-omni` and gives it `project_id`, `region` and `modal_workspace` (from `MODAL_PROFILE`).
   ```sh
   ./scripts/hcp-sync.py --dry-run
   ./scripts/hcp-sync.py
   ```
2. Apply `infra/core`. The plan adds the gateway API `tts-b-qwen3-tts` and updates the restrictions of the shared API key (in place). Read the plan before you apply. Merge master into the branch first. If the plan destroys the gateway API of another deployment, stop: another branch applied that API and it is not in master yet. Add its name to `local.gateway_apis` too (seen 2026-11-30 with `stt-b-whisper-turbo-fastapi`).
   ```sh
   ./scripts/check.py
   cd infra/core && terraform init && terraform plan && terraform apply && cd ../..
   ```
3. Build the image. Tag `0.1.0` is already in the `models` repo (built on 2026-11-28). Build only for a new tag, and use the same tag as `image_tag` in `variables.tf`.
   ```sh
   gcloud artifacts docker images list $GCP_REGION-docker.pkg.dev/$GCP_PROJECT_ID/models --include-tags \
     --filter="package~tts-b-qwen3-tts-vllm-omni" --format="table(package,tags)"
   gcloud builds submit deployments/tts-b-qwen3-tts-vllm-omni/image \
     --config=deployments/tts-b-qwen3-tts-vllm-omni/image/cloudbuild.yaml \
     --substitutions=_REGION=$GCP_REGION,_TAG=0.1.0 --region=$GCP_REGION
   ```
4. First apply, with a 600 s deadline. A gateway without streaming rejects a deadline above 600 s, and Terraform makes the gateway without streaming. The apply makes the CORS proxy, the gateway service account, the API config and the gateway. It costs nothing until a call starts a GPU.
   ```sh
   ./scripts/check.py deployments/tts-b-qwen3-tts-vllm-omni
   cd deployments/tts-b-qwen3-tts-vllm-omni && terraform init && terraform plan -var deadline=600 && terraform apply -var deadline=600 && cd ../..
   ```
   HCP Terraform accepts `-var` in these remote runs (checked on 2026-11-30).
5. Deploy the Modal app. The script fills the Volume `tts-b-weights` from Hugging Face (the files are already there from the spike, so it skips them), then runs `modal deploy`. The app name is `tts-b-qwen3-tts-vllm-omni`, the same as the spike app, so the deploy replaces it. At the end, the script also runs `ui-deploy.py --config-only`. It writes `models.json` from the deployments of this checkout only, so a model that exists only on another branch loses its tab until that branch runs `ui-deploy.py` again.
   ```sh
   ./scripts/deploy.py deploy deployments/tts-b-qwen3-tts-vllm-omni
   ./scripts/deploy.py status deployments/tts-b-qwen3-tts-vllm-omni   # modal: deployed
   ```
6. Turn on streaming on the gateway. The script deletes the gateway and makes it again with streaming, with the same ID. The gateway URL changes (a streaming gateway has the form `<gateway_id>-<project_number>.<region>.gateway.dev`).
   ```sh
   ./scripts/gateway-streaming.py deployments/tts-b-qwen3-tts-vllm-omni   # add --yes to skip the prompt
   ```
7. Second apply, with the default deadline of 3600 s. The plan makes a new API config and updates the gateway in place. Check that the plan does not replace the gateway.
   ```sh
   cd deployments/tts-b-qwen3-tts-vllm-omni && terraform plan && terraform apply && cd ../..
   ```
8. Update the test UI. It adds the tab "TTS-B Qwen3-TTS (voice clone)" (the TTS panel with a clip upload, PCM stream and the `Wake up` button), and builds the new panel code. Run it again after each gateway recreate: the URL changes.
   ```sh
   ./scripts/ui-deploy.py
   ```

### Update the image

1. Raise `image_tag` in `variables.tf`, then build with the same tag (step 3).
2. Apply (step 7), then deploy the Modal app again (step 5). Modal uses the new image at the next container start.

## Test

A call starts a GPU container when none runs: about $1.55/h, billed per second, until 300 s after the last request. A cold start takes 2.5 to 3.5 minutes. Scale to 0 comes about 6.5 minutes after the last request. Run from the repo root.

```sh
GW=$(terraform -chdir=deployments/tts-b-qwen3-tts-vllm-omni output -raw gateway_url)
KEY=$(terraform -chdir=infra/core output -raw api_key)   # shared key for all gateways; do not print it
```

1. No key: `401` or `403`, and no GPU starts.
   ```sh
   curl -sS -o /dev/null -w '%{http_code}\n' "$GW/health"
   ```
2. Wake up. Cold: `200` after 150 to 210 s (206 s through the gateway on 2026-11-30) (or `429` after 280 s: call again). Warm: `200` in less than 1 s.
   ```sh
   curl -sS -o /dev/null -w '%{http_code} %{time_total}s\n' -H "x-api-key: $KEY" "$GW/health"
   ```
3. Clone a voice into a WAV file. `ref.wav` is a clip of 5 to 10 s with clear speech; `ref_text` is what it says. The macOS command `say` can make a test clip.
   ```sh
   say -o /tmp/ref.wav --data-format=LEI16@24000 "Hello, my name is Sam. I am testing a new voice model today."
   printf '{"input":"This is the second text-to-speech model of our project.","ref_audio":"data:audio/wav;base64,%s","ref_text":"Hello, my name is Sam. I am testing a new voice model today.","language":"English","response_format":"wav"}' \
     "$(base64 -i /tmp/ref.wav)" > /tmp/tts-b-body.json
   curl -sS -X POST "$GW/v1/audio/speech" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
     --data @/tmp/tts-b-body.json -o /tmp/tts-b.wav -w '%{http_code} %{time_total}s\n'
   afplay /tmp/tts-b.wav
   ```
4. Stream raw PCM. `time_starttransfer` is the time to the first audio (warm: about 1.3 s on Modal, plus the gateway time).
   ```sh
   sed 's/"response_format":"wav"/"response_format":"pcm","stream":true,"stream_format":"audio"/' /tmp/tts-b-body.json > /tmp/tts-b-stream.json
   curl -sS -N -X POST "$GW/v1/audio/speech" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
     --data @/tmp/tts-b-stream.json -o /tmp/tts-b.pcm -w '%{http_code} first byte %{time_starttransfer}s, total %{time_total}s\n'
   ```
   The first call after a cold start is 1 buffered answer (see the limits above). Call the wake-up route first.
5. WebSocket through the gateway. The test client sends the text word by word with `split_granularity: sentence`, and writes the audio to `/tmp/tts-b-ws.wav`. It reads the key from the env `GATEWAY_API_KEY` and does not print it. Expected: `audio.start`, `audio.done` with `"error": false` for each sentence, then `session.done`, and exit code 0. Call the wake-up route first: a cold connection waits for the container. Measured on 2026-12-08: warm, the first audio came 1.5 s after `session.config`. On the first request after a cold start, it came after 38 s (the model compiles once per container).
   ```sh
   GATEWAY_API_KEY=$KEY uv run --with websockets python deployments/tts-b-qwen3-tts-vllm-omni/ws_client.py \
     --url "${GW/https/wss}/modal/v1/audio/speech/stream" --ref /tmp/ref.wav --ref-text "Hello, my name is Sam. I am testing a new voice model today."
   afplay /tmp/tts-b-ws.wav
   ```
6. WebSocket idle time. The server closes a connection after 30 s without a message (see the contract, "Keep-alive"). With `--idle 45`, the client waits 45 s after `session.config` before the text. Expected: `--keepalive none` gets `Idle timeout` and exit code 1. `--keepalive empty` (an empty `input.text` every 20 s) gets the audio and exit code 0.
   ```sh
   for k in none empty; do GATEWAY_API_KEY=$KEY uv run --with websockets python deployments/tts-b-qwen3-tts-vllm-omni/ws_client.py \
     --url "${GW/https/wss}/modal/v1/audio/speech/stream" --ref /tmp/ref.wav \
     --ref-text "Hello, my name is Sam. I am testing a new voice model today." --idle 45 --keepalive $k; done
   ```
7. A WebSocket closed early (the client prints `closed early: code ...`). Read the proxy logs. The line `websocket closed` shows which side ended first, and the close code and reason of each side (`infra/README.md`, "CORS proxy").
   ```sh
   gcloud logging read 'resource.labels.service_name="tts-b-qwen3-tts-proxy" AND textPayload:"websocket"' --freshness=1h --format='value(timestamp,textPayload)'
   ```
   On the first request after a cold start, Modal can close the connection while the model compiles (about 35 s). Then connect again and send the text again.

## Check scale to zero

About 6 minutes after the last answer, no container runs.

```sh
uvx --from modal==1.6.4 modal container list
```

## Other platforms

The deployment must support Vertex AI and Runpod too (decision 2026-11-28). Only Modal serves now. To add a platform:

- Add its entry to `deploy.yaml` and its options to `platform_options` in `main.tf`.
- Vertex AI and Runpod run the image ENTRYPOINT, and the stock image has none. Add `ENTRYPOINT ["vllm", "serve"]` to `image/Dockerfile` (Modal ignores it) and move the arguments of the Modal `command` to `spec.args`, with `{model}` as the weights path.
- Weights: Vertex AI needs a weights copy to `gs://<project_id>-models/tts-b-qwen3-tts/` and a local copy at start (vLLM-Omni cannot read `gs://`). Runpod needs a network volume (`scripts/runpod-weights.py`).
- The wake-up route (`wake = true`) works on targets that append the path (Modal, Runpod), not on a fixed Vertex AI `:rawPredict` URL.

## Local Mac

The same model runs on an Apple Silicon Mac at no GPU cloud cost: Qwen3-TTS 1.7B Base on `mlx-audio`, behind the local gateway (Caddy) as `/tts-b/`, with `LOCAL_API_KEY`. vLLM-Omni needs CUDA, so the Mac runs a small own server with the same HTTP body (no WebSocket route). Modal stays the place for parallel load and for the time when the Mac is offline. Decisions and evidence: [research 20](../../docs/research/20-tts-local-mac.md).

This is an exception to the rule "clients reach a model only through its API Gateway". See the STT-B README, section [Local Mac](../stt-b-whisper-turbo-fastapi/README.md#local-mac), for the path.

- Setup, the deploy clone, the tunnel and every `mac.py` command: [`local-mac/README.md`](../../local-mac/README.md).
- The Mac files of TTS-B, the API, the Mac values and the test calls: [`local-mac/README.md`](local-mac/README.md) of this deployment.

## Destroy

1. Stop the Modal app (a stopped app answers 404).
   ```sh
   ./scripts/deploy.py undeploy deployments/tts-b-qwen3-tts-vllm-omni
   ```
2. Destroy the proxy, the API config and the gateway.
   ```sh
   cd deployments/tts-b-qwen3-tts-vllm-omni && terraform destroy && cd ../..
   ```
3. Optional: delete the Modal Volume (4.5 GB of weights) and the image. The HCP workspace `custom-models-tts-b-qwen3-tts-vllm-omni` stays empty: delete it in the HCP UI. Remove `tts-b-qwen3-tts` from `local.gateway_apis` in `infra/core/gateways.tf` and apply `infra/core` to delete the gateway API.
   ```sh
   uvx --from modal==1.6.4 modal volume delete tts-b-weights
   ```
