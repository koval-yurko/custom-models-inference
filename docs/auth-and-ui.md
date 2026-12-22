# Keys, tokens and the test UI

## Who trusts whom

```mermaid
flowchart LR
    U["User or UI"] -->|"API key<br/>(x-api-key or Bearer)"| G["API Gateway"]
    G -->|"Google ID token<br/>(gateway service account)"| B["Cloud Run<br/>(TTS, CORS proxy)"]
    B -->|"service account<br/>of the model, read-only"| W[("Weights bucket")]
    B -->|"access token<br/>(proxy service account)"| V["Vertex AI endpoint"]
    V -->|"service account<br/>of the model, read-only"| W

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef store fill:#ecfdf3,stroke:#059669,color:#111
    class U,G public
    class B,V private
    class W store
```

Edge 1, API key: it is the only thing a client needs. Send it as `x-api-key: <key>`, or as `Authorization: Bearer <key>` on the model routes (an OpenAI SDK client sets `api_key=<key>`). The CORS proxy checks it on the model routes; the gateway checks `x-api-key` on the STT files routes and on TTS-A.

Edge 2, ID token: the gateway SA has `run.invoker` on the Cloud Run backend. For the LLM, the backend is the CORS proxy. The proxy SA has `aiplatform.user` and calls Vertex AI with its own access token. The gateway never calls Vertex AI itself.

Edge 3: the model SA can read the weights bucket only.

## Secrets

| Secret | Lives in | Used by | Never |
|---|---|---|---|
| API key | Terraform state (`infra/core`), secret `gateway-api-key` | Clients, the UI, the CORS proxies | Print it or commit it |
| Service account key (JSON file) | Outside the repo. `.env` holds the path. | gcloud, scripts, HCP variable `GOOGLE_CREDENTIALS` | Put it in the repo |
| `TF_TOKEN_app_terraform_io` | `.env` | Terraform, `hcp-sync.py`, `preflight.py` | Commit it |
| `HF_TOKEN` | `.env`, then secret `hf-token` (write-only) | `weights-copy` job | Put it in the state |
| Access token (1 hour) | `gcloud auth print-access-token` | `vertex.py`, `preflight.py` | Reuse it after it expires |

All secrets are in the git-ignored `.env` (template: `.env.example`). Get the API key:

```sh
cd infra/core && terraform output -raw api_key
```

The local Mac run has no API Gateway. A local Caddy gateway on the Mac checks its own key `LOCAL_API_KEY`. See [`local-mac/README.md`](../local-mac/README.md) and the STT-B [Local Mac](../deployments/stt-b-whisper-turbo-fastapi/README.md#local-mac) section.

## Test UI

URL: <https://storage.googleapis.com/custom-models-inference-ui/index.html>

```mermaid
flowchart LR
    O["deployments/*<br/>output ui"] --> S["ui-deploy.py"]
    S --> M["models.json"]
    S --> BLD["npm build"]
    M --> UB[("gs://project-ui<br/>public bucket")]
    BLD --> UB
    UB --> BR["Browser"]
    BR -->|"x-api-key"| GW["Gateways"]
```

```text
+--------------------------------------------------+
| Model tests  [LLM tab] [TTS tab]   API key [***] |
+--------------------------------------------------+
| Input (chat or text)   |  Output + HTTP, timing   |
| [Send] [Stop]          |  "Request as curl"       |
+--------------------------------------------------+
```

- One tab for each model. Tabs come from `models.json`.
- A model on several platforms (Vertex AI, Runpod) has a platform picker above the panel. The panel then calls `<gateway>/<platform><route>`. The picker shows only the deployed platforms, and only when there are 2 or more. The choice stays in the browser and in the link (`#/<tab>@<platform>`).
- The browser keeps the key. It is sent only to the gateways.
- On a Vertex AI or Runpod cold start (HTTP 429), the UI retries every 30 s (up to 30 minutes). Runpod often holds the request until a worker is ready. The gateway waits at most 300 s, then answers 504 without CORS headers, so the browser sees a network error. The LLM panels treat a 504, a 502 or a network error after 30 s or more as a gateway time limit and send the chat again 2 s later (up to 30 minutes in total). The STT panel does not, because a second POST starts a second run.
- While an LLM panel waits for the first token, it shows the time, the platform, the attempt and the reason (cold start, HTTP 429, gateway time limit).
- Local work: `cd ui && npm test && npm run build`. Mock backend: `npm run mock` and `npm run dev`.
- To add a model tab, use the `model-ui` skill (`.claude/skills/model-ui/SKILL.md`).
- To prove a UI change in a real browser against the mock, use the `verify-ui` skill (`.claude/skills/verify-ui/SKILL.md`).

## Common errors

| Symptom | Likely cause | Fix |
|---|---|---|
| UI: "Failed to fetch", voices do not load | Wrong or missing key (the gateway sends a 4xx without CORS headers), old gateway URL, or CORS (LLM: the proxy is not applied) | Enter the key, click Reload voices, run `ui-deploy.py --config-only` |
| HTTP 401 from the gateway or the proxy (`invalid_api_key`) | Wrong API key, or the secret `gateway-api-key` has an old key | Get the key again. After a key rotation, see `infra/README.md`, "Get the API key". |
| HTTP 429 from the LLM | Cold start (0 replicas) | Wait. The UI retries every 30 s. |
| `ACCESS_TOKEN_EXPIRED` in `vertex.py` | Operation longer than 1 hour | Run it again (the script refreshes the token) |
| Plan shows the wrong region | Stale shell or old HCP variable | `direnv reload`, `./scripts/hcp-sync.py` |
| 401 or 403 on the LLM `POST` | The gateway SA has no `run.invoker` on the proxy, or the proxy SA has no `aiplatform.user` | Apply the deployment again. Check both roles. |
| 502 on the LLM `POST`, body `proxy: ...` | The proxy cannot reach Vertex AI (token or network) | Read the text after `proxy:`. Check the Cloud Run logs of the `-proxy` service. |
