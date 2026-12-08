# API Gateway and streaming

## What the gateway does

The gateway is the only public door. A request without a valid API key never reaches a GPU platform. The key comes as `x-api-key: <key>` or, on the model routes, as `Authorization: Bearer <key>` (OpenAI SDK clients). API Gateway can read a key only from 1 named header, so on the paths to the CORS proxy the proxy checks the key. On the other paths (the STT files paths, TTS-A) the gateway checks `x-api-key`.

```mermaid
sequenceDiagram
    participant C as Client
    participant G as API Gateway
    participant B as Private backend<br/>(LLM: CORS proxy)
    C->>G: POST /v1/... + x-api-key or Authorization: Bearer
    G->>B: Same request + Google ID token of the gateway SA<br/>(client Authorization moves to X-Forwarded-Authorization)
    B->>B: Check the key
    alt key is wrong
        B-->>C: 401 (no GPU platform called)
    else key is valid
        B->>B: Call the GPU platform
        B-->>G: Response
        G-->>C: Response
    end
```

## Who creates what

```mermaid
flowchart LR
    subgraph core["infra/core/gateways.tf"]
        direction TB
        API["API<br/>1 per name in local.gateway_apis"]
        KEY["1 shared API key"]
    end
    subgraph dep["gateway module or gateway.tf"]
        direction TB
        SA["gateway<br/>service account"]
        CFG["API config<br/>OpenAPI 2.0 spec"]
        GWY["gateway"]
    end
    BE["private backend<br/>TTS or CORS proxy"]
    KEY -.->|"restricted to"| API
    API -->|"has"| CFG
    CFG -->|"used by"| GWY
    SA -->|"identity of"| CFG
    SA -->|"run.invoker on"| BE
```

- The OpenAPI spec lists the paths that reach the backend. All other paths return 404.
- `deadline` is the time limit for the whole response (300 s by default; TTS-B uses 3600 s for long streams). A gateway without streaming rejects a deadline above 600 s when the gateway is made, so TTS-B applies with 600 s first, then turns on streaming, then applies with 3600 s (its README, "Deploy").
- Each path also has an `options` operation without a key. It answers the browser CORS preflight. For Vertex AI, the CORS proxy answers it.
- A config cannot change in place, so Terraform makes the new config first (`create_before_destroy`).

## Platform paths

A deployment on the `model` module (LLM-A) can run on several platforms. Its gateway has 2 paths per route:

| Path | Goes to |
|---|---|
| `/vertex/v1/chat/completions` | The `vertex` target. The CORS proxy removes `/vertex` |
| `/v1/chat/completions` (old path) | The default platform: the first one in `local.platforms` |

With `wake = true` on the `model` module (LLM-A, LLM-B, STT-A, TTS-B), the gateway also has `GET <health_route>` and `GET /<platform><health_route>`. Vertex AI routes no GET, so for a Vertex AI target the proxy sends `POST {}` instead: any POST at 0 replicas starts the scale-up. It answers `429` while Vertex AI starts a replica and `200` when a replica answers (tested 2026-12-01). It is a wake-up call: a warm container answers at once, and a cold platform starts a container first. The UI calls it only on a click.

The gateway sends the full path to the CORS proxy (`APPEND_PATH_TO_ADDRESS`). The proxy picks the target by the first path segment. Details: `infra/README.md`, sections "Module: gateway" and "CORS proxy".

## Streaming

Terraform creates a gateway without streaming. The provider has no field for it. Streaming can be set only when a gateway is created (Public Preview).

```mermaid
flowchart LR
    A["terraform apply<br/>gateway without streaming"] --> B["gateway-streaming.py"]
    B --> C["delete gateway,<br/>create it again with streaming<br/>(same ID)"]
    C --> D["import into state,<br/>refresh"]
    D --> E["new URL: run ui-deploy.py"]
```

Warning: the gateway URL changes, and the gateway is down for some minutes. The script asks before it deletes (flag `--yes` skips the question). It does nothing when the gateway already streams.

```mermaid
flowchart LR
    subgraph N["Without streaming"]
        direction LR
        N1["Server makes all audio<br/>(about 2 min)"] --> N2["Client gets the whole file at once"]
    end
    subgraph S["With streaming"]
        direction LR
        S1["Chunk 1<br/>(first byte after about 3 s)"] --> S2["Chunk 2"] --> S3["Last chunk<br/>(about 2 min)"]
    end
```

| Model | Stream format | Where |
|---|---|---|
| LLM | SSE (`stream: true`) | `ui/src/panels/Llm.tsx` |
| TTS | raw PCM chunks, played at once | `ui/src/panels/Tts.tsx` |

Limits: the `deadline` ends the stream when it passes. It must not be longer than the Cloud Run request timeout. Streaming gateways have no custom domain during the preview.

## WebSocket (measured 2026-12-06)

A streaming gateway also carries a WebSocket (Public Preview). A CPU spike measured it: research `docs/research/16-streaming-stt-websocket.md`, section "Evidence: platform spike". STT-B uses it for the live route `/v1/listen`, and TTS-B for `/v1/audio/speech/stream` (`websocket_routes` of the `model` module).

| Item | Result |
|---|---|
| Backend settings that worked | `protocol: http/1.1`, `deadline: 3600.0`, `path_translation: CONSTANT_ADDRESS`, `jwt_audience` = the Cloud Run URL |
| API key on the upgrade | Checked in the `x-api-key` header and in `?key=`. No key: HTTP 401. Wrong key: HTTP 400 |
| Backend | A private Cloud Run service (`run.invoker` for the gateway service account). A path with `security: []` also works, so the backend can check the key itself |
| Handshake | 0.3 to 0.7 s with a warm Cloud Run instance |
| Connection length | The gateway closes the connection at 3,600 s |

Warning: the close at 3,600 s has code 1006 and no close frame. A client sees the same thing as a network drop. So a client must reconnect after every close, and must not lose or repeat data.

The path of a model: client, then the gateway (`security: []`, `protocol: http/1.1`, `deadline: 3600`, `APPEND_PATH_TO_ADDRESS`), then the CORS proxy, then the platform. The CORS proxy (`infra/modules/cors-proxy/`) checks the API key (`x-api-key`, `Authorization: Bearer` or `Token`) on the upgrade. Then it sends the upgrade to the platform with the platform credential and copies the raw bytes both ways. Clients never call the platform URL. See `infra/README.md`, "CORS proxy".

