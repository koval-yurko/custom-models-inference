---
name: model-ui
description: Add or update a model in the test UI (ui/, React, one tab per model). Use when a new deployment gets an API Gateway, when a deployment changes its routes, model name or features (streaming, voices, formats), when a new model type (for example STT) needs a panel, or after an apply or gateway-streaming.py run changed a gateway URL.
---

# Model test UI: add or update a model

The test UI is a static React app in `ui/`. It is served from the public bucket `<project_id>-ui` (`infra/core/ui.tf`). It has no backend: the browser calls the API Gateway of each model with the shared `x-api-key`. Read `infra/README.md`, section "Test UI", first.

How the UI knows the models:

```
deployments/<name>/outputs.tf  output "ui" {...}     (each model owns its UI entry)
        -> terraform output -json ui                  (needs an apply: a new output is in the state only after apply)
        -> scripts/ui-deploy.py -> models.json        (uploaded next to index.html, no cache)
        -> ui/src/App.tsx: 1 tab per entry, panel = ui/src/panels/index.ts[type]
```

Never hard-code a gateway URL in `ui/`. The URL changes when the gateway is replaced.

REST API documentation (`ui/api.html`, Swagger UI): a model on the `model` module with `api_docs` set also gets `api/<id>.json` from its `api_docs` output. When you change a route or a body field, edit its contract in `infra/api/` too (`infra/README.md`, "REST API documentation (Swagger UI)").

## The `ui` output

```hcl
# The test UI reads this output (scripts/ui-deploy.py -> models.json). Schema: .claude/skills/model-ui/SKILL.md.
output "ui" {
  description = "Tab of this model in the test UI."
  value = {
    id       = local.gateway_id                                            # unique, used in the URL: #/<id>
    title    = "STT-A Qwen3 ASR"                                           # tab name
    type     = "stt"                                                       # key in ui/src/panels/index.ts
    base_url = "https://${google_api_gateway_gateway.this.default_hostname}"
    model    = "qwen3-asr"                                                 # the "model" field of the request
    features = { stream = true }                                           # read by the panel (see below)
  }
}
```

### Platforms (deployments on `infra/modules/model`)

A deployment on the `model` module adds 1 key and changes `base_url`:

```hcl
    base_url  = module.model.ui_platforms[0].base_url   # <gateway>/<first platform>: the default platform
    platforms = module.model.ui_platforms               # [{ id, label, base_url = "<gateway>/<id>", cold_start }], in the order of local.platforms
```

- Add `status = module.model.ui_status` too: the Home page table reads it (`{ version, platforms = [{ id, serve, parked }] }`). A deployment without the model module writes it by hand, for example TTS-A: `status = { version = local.image, platforms = [{ id = "cloudrun", serve = true }] }`. `ui-deploy.py` moves it from the tab entry to `status` in `models.json`.
- `scripts/ui-deploy.py` drops a platform that is not deployed (`scripts/deploy.py status`), and the tab when no platform is left. Then `base_url` is the first platform that is left.
- The tab shows a platform picker when 2 or more platforms are left. The panel gets `base_url` and `cold_start` of the chosen platform; the panel code does not change. The choice stays in `localStorage` per model and in the hash `#/<tab>@<platform>` (an STT link is `#/<tab>[@<platform>]/<file id>[/<version id>|/ref/<view>?v=<version id>|/compare?a=<ref|version id>&b=<version id>]`, or `#/<tab>[@<platform>]/all`).
- Examples: `deployments/llm-a-gemma4-12b-vllm/outputs.tf`, `deployments/stt-a-qwen3-asr-diar/outputs.tf` (STT: the files paths get the same `/<platform>` prefix, so the panel works on each platform with no change). Mock: `llm-mock` and `stt-mock` in `ui/public/models.mock.json`; `ui/mock-server.mjs` accepts every route with a `/vertex`, `/runpod` or `/modal` prefix (`tts-b-mock` uses `/modal`).

`features` by type (the panel reads only these keys; add a key when you add a feature):

| type | key | meaning |
|---|---|---|
| all | `cold_start` | `retry-429` (Vertex AI, Runpod) or its old name `vertex-429`: the platform returns 429 at 0 replicas. The UI retries every 30 s, at most 60 times, on a real 429 only (not on a network error). The answer must pass the CORS proxy, or the browser hides the 429. `hold`: the platform holds the request until a replica is ready (no platform uses it now). The UI does not retry on 429 and shows a note under the picker. The LLM panels also send the chat again after a gateway time limit (504, or a network error after 30 s or more) on any platform that scales to 0. For a deployment on `infra/modules/model`, `cold_start` is in each platform entry, not in `features`. |
| `tts` | `stream` | Gateway streaming is on (`scripts/gateway-streaming.py`). Enables "Stream and play at once" (PCM). |
| `tts` | `voices`, `default_voice` | `GET /v1/audio/voices` exists and returns `{"voices": [...]}`. |
| `tts` | `formats`, `sample_rate` | `response_format` values; sample rate of `pcm` (16-bit mono). |
| `tts` | `clone` | No fixed voices (vLLM-Omni Base, TTS-B): the panel shows a clip upload and its transcript, and sends `ref_audio` (a data URL) and `ref_text` instead of `voice`. |
| `tts` | `stream_format` | Sent with `stream: true` (vLLM-Omni: `audio` gives raw PCM; without it the stream is SSE). |
| any | `wake` | A GET route that starts the model (`/health` with the model option `wake = true`; TTS-A: `/v1/audio/voices`). `App.tsx` shows the shared `WakeUp` control (`components.tsx`) under the platform picker of every tab that has it: a `Wake up` button, the cold-start time of the platform and the status. The status resets on a platform switch. A parked Runpod (status `parked`) shows a note instead. The user clicks it; the UI never calls it on open. For Vertex AI the proxy turns the GET into `POST {}`. The 429 retry of `cold_start` applies. |
| `llm` | `stream`, `max_tokens`, `max_context` | SSE on; default `max_tokens`; `--max-model-len`. |
| `stt` | `max_mb` | STT-A files service (panel folder `panels/stt/`, layout spec `docs/specs/2026-11-24-stt-ui-layout-design.md`): every file goes through `POST /v1beta/uploads` (signed `PUT`), then `POST /v1beta/files/<id>/transcribe`. The panel lists `GET /v1beta/files`, shows the versions of `GET /v1beta/files/<id>` as cards, the optional reference of the file (`GET`/`PUT .../reference`) with Edit, Evaluation and Speakers, and 2 versions side by side. Link: see the platform line above. `max_mb` is the inline limit of the direct `/v1beta/interactions` route, which the panel does not use. |
| `llm-routes` | `routes`, `max_tokens` | Own JSON routes of a FastAPI app (`/extract` returns `{data}`, `/generate` returns `{text}`), panel `LlmRoutes.tsx`. Default `max_tokens`. |

## Steps: new deployment with a gateway (known type: `llm`, `tts`)

1. Do the gateway steps in `infra/README.md`, "Add a gateway to a new deployment". Also add `alerts.tf` ("Add scale alerts to a new deployment"); `check.py` fails without it.
2. In `gateway.tf`, give every path an `options` operation with `security = []` (the CORS preflight has no key). Copy the pattern from `deployments/tts-a-kokoro-cpu/gateway.tf`.
3. Check that the backend answers CORS: `OPTIONS` with `Access-Control-Allow-Origin` and `Access-Control-Allow-Headers` that allow `x-api-key`. Kokoro-FastAPI does it by default. Vertex AI does not (no `OPTIONS` answer, no CORS headers on any answer): call the module `infra/modules/cors-proxy` (see `deployments/llm-a-gemma4-12b-vllm/cors_proxy.tf`) and set the gateway backend to its URL. For a custom image on Cloud Run, add CORS middleware (FastAPI `CORSMiddleware`, origins `*`).
4. Copy `tests/gateway.tftest.hcl`; it checks the `options` operations. Run `terraform init -backend=false && terraform test`.
5. Add the `ui` output to `outputs.tf`.
6. Tell the user to apply (and run `scripts/gateway-streaming.py` if streaming). The agent does not apply.
7. After the apply: `./scripts/ui-deploy.py --config-only` adds the tab, with no rebuild.

## Steps: new model type (for example `stt`)

1. Add `ui/src/panels/<Type>.tsx`. Copy the structure of `Tts.tsx`: use `call()` and `curlFor()` from `api.ts` (key, 429 retry, CORS error text), and `Timings`, `Status`, `Curl` from `components.tsx`.
   - STT with the Gemini contract exists: `panels/stt/` (type `stt`). For an OpenAI-compatible STT (`POST /v1/audio/transcriptions`), add a new type: send `FormData` with `file` and `model`. Do not set `Content-Type` (the browser sets the multipart boundary). Inputs: file upload and a record button (`MediaRecorder`). On iOS Safari, `MediaRecorder` makes `audio/mp4`. Streaming (`stream=true`) returns SSE: use `readSse()` from `sse.ts`.
2. Register the panel in `ui/src/panels/index.ts`.
3. Add the type to the `features` table above.
4. Add the routes to `ui/mock-server.mjs`, so the panel works without GCP.
5. Add unit tests for new pure logic in `ui/src/*.test.ts`.
6. Build with `./scripts/ui-deploy.py` (full: new code needs a build).

## Steps: a changed feature or route

Change the `ui` output (and the panel if it needs a new key). After the apply, run `./scripts/ui-deploy.py` (full when `ui/` changed, else `--config-only`).

## Check (the agent runs these)

```sh
cd ui && npm install && npm test && npm run build
terraform fmt -recursive -check
cd deployments/<name> && terraform init -backend=false && terraform test
```

Local check in a browser:

```sh
cd ui && npm run mock                                              # terminal 1: fake gateways, key "test"
cd ui && cp public/models.mock.json public/models.json && npm run dev   # terminal 2
```

Open the printed URL and enter the key `test`. For a scripted run with evidence, use the `verify-ui` skill instead. `npm run dev` listens on all interfaces, so a phone on the same network can open `http://<mac-ip>:5173`. To test real deployments locally instead, run `./scripts/ui-deploy.py --local`.

## Pitfalls

- A new `ui` output is not in the state until the deployment is applied. `ui-deploy.py` then prints `skip <name>: Output "ui" not found`.
- A Vertex AI deployment (it has `output "vertex"`) gets a tab only while its endpoint has a deployed model. Else `ui-deploy.py` prints `skip <name>: no deployed model`. `vertex.py deploy` and `undeploy` run `ui-deploy.py --config-only` at the end, so the tabs follow. If the Vertex AI check fails, the script prints `warn` and keeps the tab. Cloud Run models (TTS-A) always get a tab.
- "Request ... failed. Most likely a wrong API key" in the UI: the gateway rejects a wrong key without CORS headers, so the browser hides the status. Check the key first (`terraform -chdir=infra/core output -raw api_key`). Else the preflight failed: check the `options` operation in `gateway.tf` and the backend CORS. For Vertex AI `:rawPredict`, see `infra/README.md`, "Test UI" (proxy fallback).
- Stream playback of TTS uses `response_format = "pcm"` and Web Audio, because `MediaSource` with MP3 does not work on iOS Safari. Keep `sample_rate` right, or the audio plays at the wrong speed.
- Browsers start audio only after a user gesture. Make a `PcmPlayer` in the click handler, before the first `await`.
