# Research: REST API documentation in Swagger UI

Date: 2026-12-02. Card: "REST API documentation".

## Goal

1. Document the REST API of every model (LLM, STT, TTS): routes, request and response bodies, platforms, auth, and the wake-up route.
2. Show the documentation in Swagger UI, with "Try it out" on the real gateways.
3. Keep one source for each fact. A change in a model must update the documentation, or a check must fail.

## Current state

Every model has a public API Gateway with an `x-api-key`. Terraform makes the gateway config from an OpenAPI 2.0 document in HCL:

- `infra/modules/gateway/main.tf` (`local.openapi`) for the 5 models on `infra/modules/model`.
- `deployments/tts-a-kokoro-cpu/gateway.tf` for TTS-A (its own gateway, Cloud Run).

This document has only paths, methods, the API key and the backend address. It has no request or response schema. Each route also gets a `/<platform><route>` copy (for example `/modal/v1/chat/completions`). The module output `openapi` exists, but only tests read it.

### Routes on the gateways

| Model | Routes (each also as `/<platform><route>`) | Contract | Schema in the code |
|---|---|---|---|
| LLM-A Gemma 4 12B (vLLM) | `POST /v1/chat/completions`, `GET /health` (wake) | OpenAI Chat Completions | vLLM serves `/openapi.json`, but only on a running GPU |
| LLM-B Qwen3.5 9B (own FastAPI) | `POST /generate`, `POST /extract`, `GET /health` (wake) | Own | Pydantic models in `image/app.py`. `app.openapi()` needs `vllm` installed (top-level import) |
| STT-A Qwen3-ASR + Pyannote | `POST /v1beta/interactions`, `GET /health` (wake), 16 STT API paths from `files_paths.yaml` | Gemini Interactions + own files API | `speech_engine` reads a raw `Request` (no schema). `stt_api` uses `http.server` (no schema) |
| STT-B Whisper turbo | `POST /v1beta/interactions`, `POST /predict`, `GET /health` (wake), the same 16 STT API paths | Same as STT-A | Same as STT-A (`create_app` of `speech_engine`) |
| TTS-A Kokoro (CPU) | `POST /v1/audio/speech`, `GET /v1/audio/voices` | OpenAI Speech + Kokoro voices | Kokoro-FastAPI serves `/openapi.json` (stock image `v0.10.0`) |
| TTS-B Qwen3-TTS (vLLM-Omni) | `POST /v1/audio/speech`, `GET /health` (wake) | OpenAI Speech + voice clone fields | vLLM-Omni serves `/openapi.json`, but only on a running GPU |

Shared facts that every model has: the `x-api-key` header, the platform prefix, the default platform (the first one that serves), the wake-up route (`GET <health_route>`, `429` while a platform starts, see `docs/gateway-and-streaming.md`), the 429 retry rule and SSE streaming.

### Facts that limit the design

- API Gateway accepts only OpenAPI 2.0. A new gateway document makes a new API config. After that, `scripts/gateway-streaming.py` and `scripts/ui-deploy.py` must run, and the URL can change. So documentation text must not go into the gateway config.
- `.terraformignore` excludes `docs/`. A file that Terraform reads must not be in `docs/`.
- Scripts are Python 3 with the standard library only. Python cannot read YAML without a package. Terraform can (`yamldecode`).
- `scripts/ui-deploy.py` already reads the outputs of each deployment, keeps only the deployed platforms and uploads to the public UI bucket. `scripts/deploy.py` runs it after each deploy and undeploy.
- The gateways answer `OPTIONS` (CORS) for the test UI. So Swagger UI "Try it out" from the UI bucket works with no new CORS work.
- Google API Gateway has no built-in developer portal. The documentation page is ours to host.

## Options

### A. Hand-written OpenAPI files, 1 per model

Write `<model>.openapi.yaml` by hand and show them in Swagger UI.

- Good: simple, no build step.
- Bad: each route is written again for each platform and each model. STT-A and STT-B repeat the same 16 files paths. A new route or platform in Terraform does not change the file, so the files drift. No check finds the drift.

### B. Schemas in the gateway config

Add schemas and descriptions to `local.openapi` of the gateway module. Swagger UI reads that document.

- Good: 1 document.
- Bad: each text change makes a new API config, a gateway-streaming run and maybe a new URL. OpenAPI 2.0 cannot describe an SSE answer or an `audio/*` answer well. Rejected.

### C. Fetch `/openapi.json` from each backend

- Good: the schema comes from the code.
- Bad: 3 of 6 backends need a warm GPU for it (cost, cold start). The STT engine and the STT API have no typed schema. The vLLM document has many routes that the gateway does not pass. Useful only as a reference when you write a contract.

### D. Generated document: paths from Terraform, schemas from shared contract files (recommended)

Split each fact by its owner:

| Fact | Source (written once) |
|---|---|
| Paths, methods, platforms, default platform, wake-up route, API key | Terraform: the same locals that make the gateway config |
| Gateway URL, deployed platforms | `scripts/ui-deploy.py` (it already filters them for `models.json`) |
| Request and response schemas, examples, descriptions | 1 YAML contract file per API contract, shared by every model that serves it |
| Common text (API key, 429 retry, wake-up, platform choice) | 1 shared fragment |

How it works:

1. A new module `infra/modules/api-docs` takes the gateway OpenAPI 2.0 object, the serving platforms and a list of contract files. It returns an OpenAPI 3.0 document:
   - Paths without the platform prefix. Each serving platform becomes 1 entry in `servers` (`<gateway>/modal`, `<gateway>/runpod`, and the gateway root for the default). The Swagger UI server list then picks the platform, and no path is written twice.
   - Operations come from the contract files, keyed by path and method.
   - An `output` precondition fails when a gateway path has no operation in the contracts, or when a contract operation has no gateway path. `terraform test` in `scripts/check.py` then fails on drift, offline, in every deployment.
2. Contract files in `infra/api/` (not in `docs/`, because HCP does not upload `docs/`):
   - `common.yaml`: the API key, the wake-up route, error and 429 answers.
   - `openai-chat.yaml` (LLM-A), `llm-generate.yaml` (LLM-B), `gemini-interactions.yaml` (STT-A and STT-B, also `/predict`), `stt-files.yaml` (the 16 STT API paths, both STT gateways), `openai-speech.yaml` (TTS-A and TTS-B, with the extra fields of each model as named parts).
3. The `model` module calls `api-docs` and gives an `api_docs` output. TTS-A calls `api-docs` from its `gateway.tf`. Each deployment adds `output "api_docs"`. It is only an output: the apply changes no resource and makes no new API config.
4. `scripts/ui-deploy.py` reads `api_docs` next to `ui`, sets the real gateway URL, drops the platforms that are not deployed, and writes `api/<id>.json` plus `api/index.json` (the list for the Swagger UI picker).
5. Swagger UI: 1 static page `ui/api.html` (a second Vite entry) with the npm package `swagger-ui-dist`. It loads `api/index.json` and shows 1 document per model in the "Select a definition" list. The Home page links to it. "Authorize" takes the API key.

## Sync after a model change

| Change | What updates the documentation | What fails if you forget |
|---|---|---|
| New or removed route (`routes`, `files_paths.yaml`, `wake`) | Paths come from Terraform | The `api_docs` precondition: no contract operation for the path |
| New or removed platform, `serve: false` | `servers` come from Terraform and `ui-deploy.py` | Nothing to forget |
| New gateway URL (gateway-streaming) | `ui-deploy.py`, which you already run after it | Nothing new |
| New request field or answer field | Edit the contract file | Not found by the precondition. Add unit tests that send each contract example through the real parser (`parse_request` of `speech_engine`, the Pydantic models of LLM-B, `check_request` of `stt_api`) |
| New model | Pass its contract files to the module | The precondition fails on its routes |

Publish: `./scripts/ui-deploy.py` (no flag or `--config-only`) uploads the documents with `models.json`. `deploy.py` already runs it, so the published documentation follows each deploy.

Repo rules to add: `model-ui` skill and `CLAUDE.md`: "When you add or change a route or a body field, edit the contract in `infra/api/`."

## Rejected

- Hand-written files per model (A): repeated paths, no drift check.
- Schemas in the gateway config (B): a new API config for each text change.
- Runtime `/openapi.json` (C): needs a warm GPU, and 2 backends have no schema.
- Merge in a Python script: it needs a YAML package (stdlib-only rule) or contracts in JSON. Terraform reads YAML and tests offline.
- Redoc, Scalar: the card asks for Swagger UI. Swagger UI also has "Try it out".
- Swagger UI from a CDN: the page would load code from a third party next to the API key field. Bundle `swagger-ui-dist` with Vite instead.

## Decisions (user, 2026-12-02)

1. Approach: option D.
2. Publish: the UI bucket (`ui/api.html`, uploaded by `scripts/ui-deploy.py`). The documents have the gateway URLs but no key.
3. First step: LLM-A and STT-A (with the STT API files paths). Add LLM-B, STT-B, TTS-A and TTS-B after that (done 2026-12-02; TTS-A calls the module directly, because it has no `model` module).
4. Format: OpenAPI 3.0.3 (widest Swagger UI and tool support).
