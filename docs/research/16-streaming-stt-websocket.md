# Research 16: Live STT for Meetily as a mode of STT-B

- Status: the live route is built in STT-B and the paid spike ran. Gates 4 and 5 passed; gates 3, 6 and 7 did not fully pass (gate 7 with live first: live finals pass, 1 file job of 10 hung) (see [Gates before the build](#gates-before-the-build)). Question 5 (route and key check) is decided: R1, and R1 is built (CORS proxy WebSocket pass-through, gateway paths `/v1/listen` and `/modal/v1/listen`). Question 7 (GPU sharing) is decided: live first. All other questions have a recommended option. The user approves before the rest of the build starts.
- Date: 2026-12-06. Build design: [`../specs/2026-12-07-stt-b-live-mode-design.md`](../specs/2026-12-07-stt-b-live-mode-design.md).
- Cost of this research: about $0.40 for the CPU spike and about $2.10 for the GPU spike (an estimate from the container run time on Modal L4, about 70 min, then about 22 min for the gate 7 run with live first).

This page has the system design (today and target) and the decision for each question, with the options, a recommendation and the evidence.

## Need

Meetily shows a live transcript while a meeting runs. Its contract (meetily-own `docs/architecture/model-interfaces.md`, commit `8379fc3`, sections 1, 2 and 6) needs:

| Need | Value |
|---|---|
| Transport | `wss://`, key in a header or a query token |
| Audio in | 16 kHz mono PCM, 16-bit or f32 (the adapter can convert f32 to 16-bit) |
| Results | Partial text, and final text that replaces it. Start and end times on each final |
| End of stream | An explicit message that sends the last finals |
| Language | A language setting, with auto-detect |
| Latency | First final about 1 s or less after a 3 s phrase |
| Connection | 1 hour or more |
| Timeouts | Connect 10 s. No result while speech is sent: 15 s. Finish: 10 s |

Facts from the contract that make the design simpler:

1. The Meetily sidecar sends only speech. Its VAD cuts the audio into speech chunks. The end of each chunk is a natural point for a final.
2. The streaming adapter is per vendor (`MEETILY_STT_STREAM_VENDOR`), and we write the adapter for our service. So the wire protocol is our choice.
3. The adapter already reconnects, and keeps up to 60 s of chunks in a queue while the connection is down.

Project rules that every option must keep:

- No public service.
- Min instances 0 (no keep-warm, unless it is an approved exception).
- 1 model per Terraform root.
- Reuse what exists: the models, the engine code, Modal, the gateways, the CORS proxy and the shared API key.

## System today

STT-A and STT-B are file only. Each takes 1 audio file per HTTP request and answers when the whole file is done. Nothing in the repo carries a WebSocket.

### The request path (STT-A and STT-B)

STT-A and STT-B have the same shape. Each has its own gateway, its own CORS proxy and its own GPU platforms.

```mermaid
flowchart LR
    subgraph pub["Public"]
        C["Client<br/>UI, curl, STT API"]
        GW["API Gateway"]
    end
    subgraph priv["Private, scale to zero"]
        P["CORS proxy<br/>Cloud Run, CPU"]
        M["Modal<br/>L4 or A10"]
        V["Vertex AI<br/>L4"]
        R["Runpod<br/>24 GB GPU"]
    end
    C -->|"POST + key"| GW
    GW -->|"ID token"| P
    P -->|"/modal/..."| M
    P -->|"/vertex/..."| V
    P -->|"/runpod/..."| R

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class C,GW public
    class P private
    class M,V,R cost
    style pub fill:#fffaf2,stroke:#d97706
    style priv fill:#f5f9ff,stroke:#2563eb
```

- The first path segment picks the platform. A path without a prefix goes to the first platform in `deploy.yaml` (Modal for both).
- Each platform has a `serve` switch in `deploy.yaml`. Modal serves STT-A. Modal and Vertex AI serve STT-B.
- The CORS proxy checks the API key (`x-api-key` or `Authorization: Bearer`) and adds the platform token.
- The CORS proxy (`infra/modules/cors-proxy/cors_proxy.py`) is a request and answer program (standard-library `http.server`). It cannot carry a WebSocket.

### The files flow

The STT API service (`stt-a-qwen3-asr-diar-api`, Cloud Run, CPU) keeps the audio files and the transcript versions. It calls STT-A or STT-B by the `model` field.

```mermaid
sequenceDiagram
    participant UI as Test UI
    participant API as STT API<br/>(Cloud Run)
    participant B as stt-audio bucket
    participant P as CORS proxy<br/>(STT-A or STT-B)
    participant E as GPU engine<br/>(Modal)
    UI->>API: POST /v1beta/uploads
    API-->>UI: signed PUT URL
    UI->>B: PUT audio
    UI->>API: POST /v1beta/files/{id}/transcribe (model)
    API->>P: /v1beta/interactions + signed GET URL
    P->>E: same request
    E->>B: GET audio
    E-->>API: text, words, speakers (through the proxy)
    API->>B: save the new version
    API-->>UI: version
```

The engine reads the whole file before it starts. So a file answer comes after the whole recording exists. This is the main reason the current STT cannot give a live transcript.

### The engines

```mermaid
flowchart LR
    A0["<b>STT-A</b>"] --> A1["decode"] --> A2["Pyannote<br/>speaker turns"] --> A3["Qwen3-ASR<br/>per turn"] --> A4["aligner<br/>word times"]
    B0["<b>STT-B</b>"] --> B1["decode"] --> B2["Whisper turbo<br/>whole file"] --> B3["Pyannote<br/>speaker turns"] --> B4["join words<br/>and turns"]

    classDef layer fill:#f8fafc,stroke:#475569,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    class A0,B0 layer
    class A1,A2,A3,A4,B1,B2,B3,B4 private
```

- STT-A finds the speaker turns first, then transcribes each turn. Word times come from the aligner in 11 languages. In the other languages they are estimates.
- STT-B transcribes the whole file first, then gives each word the speaker of the turn with the most overlap. Word times work in all 99 Whisper languages.
- Both images load all models at start. The STT-B image is 6.35 GB compressed (torch and Pyannote).

## Summary of the questions

| # | Question | Recommended option | Status |
|---|---|---|---|
| 1 | [Which model makes the live transcript?](#question-1-which-model-makes-the-live-transcript) | Whisper large-v3-turbo (the STT-B model) | Recommended |
| 2 | [Where does the live mode run?](#question-2-where-does-the-live-mode-run) | A WebSocket route in the STT-B image, in the same Modal function | Recommended |
| 3 | [How does the engine make partials and finals?](#question-3-how-does-the-engine-make-partials-and-finals) | Commit at each Meetily speech chunk, with LocalAgreement-2 for long chunks | Recommended |
| 4 | [Which platform carries the WebSocket?](#question-4-which-platform-carries-the-websocket) | Modal | Recommended |
| 5 | [Which route goes from Meetily to Modal, and where is the key checked?](#question-5-which-route-goes-from-meetily-to-modal-and-where-is-the-key-checked) | R1: extend the CORS proxy | **Decided** |
| 6 | [How does a session survive the GPU cold start?](#question-6-how-does-a-session-survive-the-gpu-cold-start) | The client wakes STT-B and keeps the audio | Recommended |
| 7 | [How do live sessions and file jobs share 1 GPU?](#question-7-how-do-live-sessions-and-file-jobs-share-1-gpu) | 1 container, live first: the file job waits while a live decode runs | **Decided** |
| 8 | [Which protocol goes over the WebSocket?](#question-8-which-protocol-goes-over-the-websocket) | A subset of the Deepgram live protocol | Recommended |
| 9 | [How does a session last 1 hour or more?](#question-9-how-does-a-session-last-1-hour-or-more) | The client reconnects and sends the open audio again | Recommended |
| 10 | [What does a recording hour cost?](#question-10-what-does-a-recording-hour-cost) | About $1.31, no keep-warm | Recommended |

## Target system

### Today and target in 1 table

| | STT-A | STT-B (files) | STT-B live mode (new) |
|---|---|---|---|
| Folder | `deployments/stt-a-qwen3-asr-diar/` | `deployments/stt-b-whisper-turbo-fastapi/` | The same folder and Modal function as STT-B |
| Mode | File: 1 request, 1 answer | File: 1 request, 1 answer | Live: 1 WebSocket session per meeting |
| Models | Qwen3-ASR-1.7B, Qwen3-ForcedAligner-0.6B, Pyannote community-1 | Whisper large-v3-turbo (faster-whisper), Pyannote community-1 | The same Whisper model, already loaded. Pyannote is not used |
| Speakers | Yes, per word | Yes, per word | No |
| Input | An audio file in the `stt-audio` bucket (signed URL or `gs://`) | The same | 16 kHz mono PCM frames, sent while the meeting runs |
| Output | 1 JSON answer: text, words with times and speakers | The same contract as STT-A | Many messages: partial text, then final text with word times |
| Contract | Gemini Interactions (`POST /v1beta/interactions`) | The same, plus `POST /predict` | A subset of the Deepgram live protocol (`/v1/listen`) |
| Platforms | Modal (serves); Vertex AI and Runpod (`serve: false`) | Modal and Vertex AI (serve); Runpod (`serve: false`) | Modal only (Vertex AI has no WebSocket) |
| Front path | API Gateway, then the CORS proxy | API Gateway, then the CORS proxy | The STT-B gateway (streaming, new WebSocket path), then the STT-B CORS proxy (WebSocket pass-through) |
| Work at once | 1 request per container, max 1 container | Today 1 request per container. Target: 3 inputs, max 1 container | Shared with STT-B files: up to 2 sessions and 1 file job per container |
| Longest job | 300 s gateway deadline per request | 30 min of audio per request | 1 hour per connection, then a reconnect |
| Cold start | The client retries (Modal: about 160 s for the first answer) | The client retries (Modal: 202.5 s) | The Meetily adapter wakes STT-B with `GET /modal/health`, shows "starting" and keeps the audio until STT-B is ready |
| Clients | Test UI (STT tab), STT API service | STT API service (`"model": "stt-b"`), direct calls | Meetily live adapter |
| Cost | GPU time per file (Modal L4 about $0.80 per hour) | The same | About $1.31 per recording hour (L4). A file job during a meeting costs no extra GPU time |

### The live path

```mermaid
flowchart LR
    subgraph pub["Public"]
        MT["Meetily<br/>live adapter"]
        GW["API Gateway<br/>streaming, WS path"]
    end
    subgraph priv["Private, scale to zero"]
        RL["CORS proxy<br/>key check, Modal token"]
        EN["STT-B on Modal<br/>/v1/listen"]
    end
    MT -->|"wss + key"| GW
    GW -->|"ID token"| RL
    RL -->|"wss + Modal token"| EN

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class MT,GW public
    class RL private
    class EN cost
    style pub fill:#fffaf2,stroke:#d97706
    style priv fill:#f5f9ff,stroke:#2563eb
```

- The gateway carries the WebSocket (section [Evidence: platform spike](#evidence-platform-spike)).
- The CORS proxy is the existing STT-B proxy. It checks our key (`x-api-key`, `Bearer` or `Token`), forwards the WebSocket opening request to Modal with the Modal proxy token (secret `modal-api-key`), and then copies the bytes both ways. Modal proxy auth stays on.
- The engine is the STT-B container itself: a new WebSocket route `/v1/listen` with a commit policy uses the Whisper model that is already loaded. A live decode does not wait for a file job: both run at the same time on the shared GPU.

### One live session

```mermaid
sequenceDiagram
    participant MT as Meetily
    participant P as Gateway and CORS proxy
    participant EN as STT-B engine
    MT->>P: GET /modal/health (wakes the GPU)
    Note over MT: shows "starting", keeps the audio
    P->>EN: health check
    EN-->>MT: OK (after the cold start)
    MT->>P: connect /v1/listen
    P->>EN: connect with the Modal token
    EN-->>MT: Status ready
    MT->>EN: kept audio, then live frames
    EN-->>MT: Results is_final false (partial)
    MT->>EN: Finalize (end of a VAD chunk)
    EN-->>MT: Results is_final true (words, times)
    MT->>EN: CloseStream
    EN-->>MT: last finals, then Metadata
```

- The engine sends partials about every 1 s, and a final at each `Finalize`, at `CloseStream`, or when the open audio is longer than 12 s.
- The gateway closes every connection at 3,600 s with code 1006, with no close message. A network drop looks the same. So the adapter always reconnects (question 9).

### What is different, and what is shared

| | STT-A and STT-B (file) | STT-B live mode |
|---|---|---|
| When text comes | After the whole file | While the person speaks: a partial about every 1 s, a final about 1 s after a phrase |
| Connection | 1 HTTP request per file | 1 WebSocket per meeting, up to 1 hour, then a reconnect |
| What a container does | 1 file at a time, then idle | Holds 1 or 2 meetings for their full length, and runs file jobs between the live decodes |
| Speakers | Yes | No. Meetily can get the speakers later from a file job on the full recording |
| Front service | CORS proxy (request and answer) | The same CORS proxy (WebSocket pass-through) |
| A drop in the middle | The client sends the request again | The adapter reconnects and sends the open audio again |

The live mode shares the image, the Modal function, the loaded Whisper model, the gateway, the shared API key (`gateway-api-key`) and the Modal proxy token (`modal-api-key`) with STT-B.

### What the build changes

```mermaid
flowchart LR
    core["<b>infra/core</b><br/>gateway API stt-b<br/>shared API key, secrets"]
    dep["<b>deployments/stt-b-...</b><br/>+ WS path, proxy timeout<br/>Modal max_inputs, timeout"]
    modal["<b>Modal app stt-b</b><br/>file routes<br/>+ /v1/listen"]
    core -->|"apply first"| dep
    dep -->|"post-apply"| modal

    classDef layer fill:#f8fafc,stroke:#475569,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class core,dep layer
    class modal cost
```

| Part | Change |
|---|---|
| `infra/core` | No change. The gateway API `stt-b-whisper-turbo-fastapi` and the shared API key exist |
| `deployments/stt-b-whisper-turbo-fastapi/main.tf` | Modal options `max_inputs = 3` and `timeout = 7200`. CORS proxy `timeout = 3600s`. A WebSocket path on the gateway to the CORS proxy |
| Gateway | Run `scripts/gateway-streaming.py` on the STT-B gateway (the README gets the step). The WebSocket path needs backend `protocol: http/1.1`, `deadline: 3600`, `path_translation: CONSTANT_ADDRESS` (the values that worked in the spike) |
| `infra/modules/cors-proxy/cors_proxy.py` | WebSocket pass-through and the `Authorization: Token` key form. Unit tests for the new code |
| `whisper_engine` (STT-B image) | New `/v1/listen` route with the commit policy. `WhisperModel` gets `num_workers=2`. New image version |
| `scripts/platforms/modal_app.py` | Check that `@modal.web_server` carries a WebSocket. Change it only if the test fails |
| `infra/api/` and `infra/modules/api-docs` | Add a contract entry for the new route, or exclude WebSocket routes from the check |
| `deployments/stt-b-whisper-turbo-fastapi/README.md` and `alerts.tf` | Live mode commands and test steps. Check that the "ready" and "down" alerts still match |
| STT-A | No change |
| Meetily (other repo) | A live adapter for the Deepgram subset: wake call, audio queue of up to 5 min, reconnect rules |

---

## Question 1: Which model makes the live transcript?

The first check is: is the limit in the model or in the infrastructure? If the model cannot stream with times, no infrastructure change helps. No source gives a measured time to first final for a 3 s phrase on an L4, so gate 3 measures it.

### Options

| Model | Used in | Streaming | Partials that finals replace | Word times live | UK, RU, PL with auto-detect | First final after a phrase | License, server | Fit |
|---|---|---|---|---|---|---|---|---|
| **Whisper large-v3-turbo (faster-whisper)** | STT-B | Not a streaming model. A commit policy makes it stream (question 3) | Yes | Yes, 99 languages | Yes | Estimate 0.1 to 0.4 s on L4 (not measured). Pure LocalAgreement-2: 3.3 s [W1] | MIT. No server that fits: we write a small one (WhisperLive has a custom protocol [W3], WhisperLiveKit a Deepgram-like one [W4]) | **Yes** |
| Qwen3-ASR 1.7B | STT-A | Only an experimental vLLM mode with fixed 5 s segments [Q1][Q2] | No | **No** | **No Ukrainian** (30 languages) | About 5 s | Apache-2.0, vLLM `/v1/realtime` | No |
| Qwen3-ForcedAligner 0.6B | STT-A | No. It needs the full text and audio of a turn | n/a | 11 languages only | Partly | n/a | Apache-2.0 | No |
| Pyannote community-1 | STT-A, STT-B | No. It groups speakers over the whole recording | n/a | n/a | n/a | n/a | n/a | No |
| Nemotron 3.5 ASR Streaming 0.6B | Not used | True streaming, 80 ms steps | Yes | Yes (NIM or Riva) | Yes. FLEURS WER at 1.12 s: UK 13.1, RU 9.2, PL 15.2 [N2] | Under 1.2 s | OpenMDW-1.1. NIM `/v1/realtime` [N4]. L4 support and NIM license not verified [N3] | Yes on paper |
| Parakeet TDT 0.6B v3 | Not used | Chunked inference only | No | Yes | 25 European languages | Chunk size | CC-BY 4.0. No server found [N5] | No |
| Voxtral Mini 4B Realtime | Not used | True streaming | Yes | No | No UK, no PL [V1] | About 0.5 s | Apache 2.0, stock vLLM `/v1/realtime` [V2] | No |
| Kyutai STT | Not used | True streaming | No (each word comes once) [K2] | Yes | EN and FR only [K1] | 0.5 to 2.5 s | CC-BY 4.0, `moshi-server` | No |
| A hosted vendor (for example Deepgram) | Not used | True streaming | Yes | Yes | Yes | Under 1 s | Not open-weight. The audio leaves our project | Not our service |

### Recommended: Whisper large-v3-turbo

Why:

- It meets every model need of the contract: partials, finals with word times, Ukrainian, Russian, Polish and English with auto-detect.
- The engine code (`deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/`), the image and the weights exist in STT-B. Only the serving part is missing.
- Whisper invents text on clips under 1 to 2 s. The commit policy joins short chunks (question 3).
- Nemotron is the challenger. Benchmark it only if Whisper misses the latency target (gate 3).

Result for the other questions: **STT-A cannot get a live mode**, because its model is the limit. **STT-B can get a live mode**, because only the infrastructure and the serving code are missing.

---

## Question 2: Where does the live mode run?

### Options

| Option | What it is | Good | Bad |
|---|---|---|---|
| A. Each speech chunk as 1 file request to STT-B | No new route. Meetily uploads each chunk | No new code in STT-B | Not the contract: no `wss://`, no partials. Upload and request per chunk, so the delay is above 1 s. STT-B runs Pyannote by default |
| **B. A WebSocket route `/v1/listen` in the STT-B image, in the same Modal function** | 1 image, 1 function, 1 container pool for files and live audio | Least packaging. A fix in the Whisper code reaches both modes. A live session warms the container for file jobs, and the other way round | Live sessions and file jobs share 1 GPU (question 7). The big STT-B image starts slowly (question 6) |
| C. A second Modal function in the STT-B folder, with a lean image | Same model, own image without Pyannote, own container pool | Live sessions and file jobs never share a GPU. A faster start. About $0.30 per hour less (2 cores and 8 GiB instead of 4 cores and 32 GiB) | A second image, a second function and a change to the shared Modal app file |
| D. A new deployment in its own folder | Own Terraform root, HCP workspace and gateway | Full isolation | Same model as STT-B, so it adds packaging and no capability |
| E. A live mode in STT-A | Streaming with Qwen3-ASR | None | The model cannot do it (question 1) |

```mermaid
flowchart TB
    subgraph C["Option C (fallback): 2 functions"]
        fc1["STT-B function<br/>file routes"]
        fc2["Live function<br/>/v1/listen, lean image"]
        gc1["L4 GPU"]
        gc2["L4 GPU"]
        fc1 --> gc1
        fc2 --> gc2
    end
    subgraph B["Option B (recommended): 1 function"]
        fb["STT-B Modal function<br/>file routes + /v1/listen"]
        gb["1 L4 GPU<br/>Whisper turbo"]
        fb --> gb
    end

    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    classDef layer fill:#f8fafc,stroke:#475569,color:#111
    class gb,gc1,gc2 cost
    class fb,fc1,fc2 layer
```

### Recommended: option B

Why:

- The live model is the STT-B model, so a second service adds only packaging.
- No new Terraform root, HCP workspace or gateway.
- 1 Whisper image serves files and live audio, so there is 1 code path to fix and test.

Option C is the fallback. Use it if gate 7 shows that file jobs slow down the live finals too much.

---

## Question 3: How does the engine make partials and finals?

Whisper decodes a block of audio, not a stream. A commit policy decides when the text of the open audio becomes final.

### Options

| Option | How it works | First final after a 3 s phrase | Fit |
|---|---|---|---|
| **Commit at each Meetily speech chunk** | Meetily cuts the audio with its VAD and sends `Finalize` at each chunk end. The engine decodes the open audio again about every 1 s (partial). At `Finalize`, it decodes once more and sends a final | Decode time plus network: about 0.5 to 1 s | **Yes** |
| Pure LocalAgreement-2 (whisper_streaming) | A word becomes final when 2 decodes in a row agree on it | About 3.3 s [W1] | No, too slow |
| Fixed windows (for example 5 s) | Decode each window once | 5 s or more, words cut at window edges | No |

Rules of the recommended option:

- If the open audio is longer than 12 s with no `Finalize`, LocalAgreement-2 makes the agreed words final.
- A chunk shorter than 1 s joins the next chunk, because Whisper invents text on very short clips. The engine also uses `no_speech_threshold`.
- Language: a fixed language, or `auto`. With `auto`, the engine detects the language on the first 3 s or more of speech and keeps it for the session.
- Times: word times from faster-whisper, in stream seconds. Meetily maps them to the recording time.

```mermaid
sequenceDiagram
    participant A as Meetily adapter
    participant E as STT-B engine
    A->>E: audio frames (16 kHz PCM)
    E-->>A: partial (every 1 s)
    A->>E: audio frames
    E-->>A: partial (text replaces the last partial)
    A->>E: Finalize (end of a VAD chunk)
    E-->>A: final with word times
```

### Recommended: commit at each Meetily speech chunk

Why: Meetily already cuts the audio into speech chunks, so the final comes right after the phrase ends. LocalAgreement-2 only covers long chunks.

---

## Question 4: Which platform carries the WebSocket?

### Options

| Platform | WebSocket | Longest connection | Private access | GPU and cold start | Price (L4) | Fit |
|---|---|---|---|---|---|---|
| **Modal** | Yes, RFC 6455, 2 MiB per message [M1]. Not cut at 150 s (spike) | The function `timeout`, up to 24 h [M3] | Proxy auth works on the WebSocket upgrade (spike) [M4] | L4, scale to 0. The request waits for the container [M5]. STT-B already runs there | $0.74 per hour GPU, plus CPU and memory [M6] | **Yes** |
| API Gateway (streaming gateway) | Yes, Public Preview, only on gateways made with streaming [G1][G2] | 3,600 s [G3] | API key in `x-api-key` or `?key=` [G4] | n/a (front only) | $3 per million calls | Front only (question 5) |
| Runpod load-balancing endpoint | Yes, `wss://<id>.api.runpod.ai/ws` [R1][R2] | A 5.5 min processing timeout may cut it (not verified) [R3] | The client would hold the Runpod account key | A request waits up to 2 min for a worker. 24 GB stock was often empty | 24 GB flex $0.75 per hour [R4] | No |
| Cloud Run with an L4 GPU | Yes [C1] | 60 min request timeout [C2] | IAM only, no plain API key [C4] | No Cloud Run GPU service and no checked L4 quota in the project | $0.67 per hour plus 4 vCPU and 16 GiB [C3][C5] | Later, maybe |
| Vertex AI | **No** (HTTP and gRPC only) [X1][X2] | n/a | IAM | n/a | n/a | No |

### Recommended: Modal

Why: it carries a WebSocket behind proxy auth (both proven in the spike), and STT-B already runs there. The live mode is Modal only. The same image also runs on Vertex AI, but the WebSocket route is not reachable there, so file calls on Vertex AI do not change.

---

## Question 5: Which route goes from Meetily to Modal, and where is the key checked?

**Status: decided. The route is R1.**

### What the route must do

1. **Key exchange.** Meetily sends our shared API key. Modal with proxy auth accepts only the Modal proxy token in its own headers. API Gateway cannot add headers, so the gateway alone cannot call a private Modal endpoint.
2. **Long connection.** The route must keep a WebSocket open up to 1 hour. API Gateway (streaming mode) carries a WebSocket and closes it at 3,600 s (spike).

In all options, the STT-B gateway gets streaming (`scripts/gateway-streaming.py`) and a new WebSocket path.

### Options

| | R1 | R2 | R3 |
|---|---|---|---|
| New service | No | No | Yes |
| Modal private (proxy auth on) | Yes | **No** | Yes |
| Key forms | `x-api-key`, `Bearer`, `Token` | `x-api-key`, `?key=` | `x-api-key`, `Bearer`, `Token`, `?key=` |
| Code to write | Proxy pass-through (about 40 lines) | Token check in the STT-B app | A new relay service |
| Cold start handled by | Meetily adapter | Meetily adapter | Relay |
| Not verified | `@modal.web_server` with a WebSocket | Gateway ID token to a host outside Google | Nothing new |
| Cost per recording hour | About $1.31 | About $1.31 | About $1.40 |

### Option R1: extend the CORS proxy (decided)

```mermaid
flowchart LR
    M["Meetily adapter"] -->|"wss + our key"| GW["API Gateway<br/>new WS path"]
    GW -->|"ID token"| CP["CORS proxy<br/>checks key, adds Modal token"]
    CP -->|"wss + Modal token"| MO["Modal STT-B<br/>proxy auth on"]

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class M,GW public
    class CP private
    class MO cost
```

- Key check: the proxy checks our key as it does today (`x-api-key`, `Authorization: Bearer`), plus `Authorization: Token` (the Deepgram form). Then it adds the Modal token.
- Change: the proxy forwards the WebSocket opening request to Modal. After the `101` answer, it copies the raw bytes both ways. It does not read WebSocket messages, so it stays standard-library Python (about 40 lines). The STT-B proxy `timeout` goes to 3600 s. The new code runs only for WebSocket requests, so file calls do not change.
- Good: no new service. Modal stays private. The same key forms as all other models.
- Risk: `@modal.web_server` in `scripts/platforms/modal_app.py` carrying a WebSocket is not verified (the spike tested `@modal.asgi_app`). A cheap CPU test checks it. Every model's proxy gets the WebSocket code, but only STT-B uses it.
- Limit: a browser cannot set headers on a WebSocket. A live tab in the test UI needs a query key form, which R1 does not have.

### Option R2: gateway directly to Modal

```mermaid
flowchart LR
    M["Meetily adapter"] -->|"wss + our key"| GW["API Gateway<br/>checks key"]
    GW -->|"Google ID token"| MO["Modal STT-B<br/>proxy auth off,<br/>app checks the token"]

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class M,GW public
    class MO cost
```

- Key check: the gateway checks the key at the connection start (spike: pass). Only `x-api-key` or `?key=` work, not `Bearer` or `Token`.
- Change: Modal proxy auth goes off, because the gateway cannot add the Modal token. The STT-B app checks the Google ID token that the gateway sends (`jwt_audience`), on all routes, because the same function serves the file calls.
- Good: the shortest path, no proxy code.
- Risk: the gateway sending its ID token to a host outside Google is not verified. The Modal URL is open to the internet, and only our own token check protects it. This is close to the anti-goal "no public services".

### Option R3: a new relay

```mermaid
flowchart LR
    M["Meetily adapter"] -->|"wss + our key"| GW["API Gateway<br/>new WS path"]
    GW -->|"ID token"| RL["New Cloud Run relay<br/>checks key, keeps audio"]
    RL -->|"wss + Modal token"| MO["Modal STT-B<br/>proxy auth on"]

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class M,GW public
    class RL private
    class MO cost
```

- Key check: the relay, with the same rules as the CORS proxy.
- Change: a new private Cloud Run service and a new module. The relay accepts the connection at once, sends `Status: starting` and keeps the audio in the cloud during the cold start (question 6).
- Good: Meetily needs no wake call and no long audio queue. The relay can later send to another engine with no change in Meetily.
- Bad: 1 more service to build and run. About $0.09 per recording hour more.

### Decision: R1

Why:

- It adds no service. The existing gateway and CORS proxy do the work.
- Modal stays private, so the anti-goal "no public services" holds.
- Meetily uses the same key forms as for all other models.
- The only unknown is cheap to test on CPU.

Other routes, not part of this choice:

| Route | Result | Why |
|---|---|---|
| Modal directly (the Modal proxy token as the Meetily key) | Rejected | Project rule: clients reach a model only through its gateway endpoint. Meetily would also need a second key, which works only on Modal and opens every Modal app of the workspace |
| Runpod directly | Rejected | The client would hold the Runpod account key, which controls the whole account |
| Public Cloud Run with its own key check | Rejected | Anti-goal "no public services" |

---

## Question 6: How does a session survive the GPU cold start?

Meetily waits 10 s for the connection and 15 s for the first message. The STT-B image is big (6.35 GB), and the first Modal answer came after about 200 s.

### Options

| Option | How it works | Cost | Fit |
|---|---|---|---|
| **a. The client wakes STT-B and keeps the audio** (with R1) | At the start of a meeting, the adapter calls `GET /modal/health`. It keeps up to 5 min of audio on the laptop (16 kHz × 2 bytes = 32 KB/s, so about 10 MB) and shows "starting". When the health check answers OK, it connects and sends the kept audio first | $0 extra | **Yes**. This follows the project rule "the client wakes the models itself" |
| b. The relay keeps the audio (with R3) | The relay accepts at once, sends `Status: starting` every 5 s and keeps the audio in memory. When the GPU is ready, it sends the backlog | Relay cost (about $0.09 per hour) | Yes, only with R3 |
| c. Keep-warm 09:00 to 18:00 on work days | 1 container always up in the window (Modal `min_containers = 1` from a schedule) | About $230 per month, with or without use | Breaks "min instances 0" |
| d. Longer idle time (20 min instead of 5 min) | A second meeting soon after the first finds a warm container | About $0.29 more per session | Helps only back-to-back meetings |

```mermaid
sequenceDiagram
    participant A as Meetily adapter
    participant P as Gateway and CORS proxy
    participant M as Modal STT-B
    A->>P: GET /modal/health (meeting starts)
    P->>M: health check
    Note over M: GPU cold start, about 200 s
    Note over A: shows "starting", keeps audio
    M-->>P: OK
    P-->>A: OK
    A->>P: open wss /v1/listen
    P->>M: open wss
    A->>M: kept audio first, then live audio
    M-->>A: partials and finals (catches up faster than real time)
```

### Recommended: option a

Why: it costs nothing, it keeps min instances at 0, and it uses the same code path as a reconnect (question 9), which the adapter needs in any case. Option b needs the relay of R3, which question 5 does not use. Options c and d stay exceptions for later.

---

## Question 7: How do live sessions and file jobs share 1 GPU?

With option B of question 2, a live session and a file job can run in the same container on the same GPU.

### Options

| Option | How it works | Good | Bad |
|---|---|---|---|
| 1 container, a live decode does not wait | Modal `max_inputs = 3` (up to 2 live sessions and 1 file job), `max_containers = 1`. A file job holds the `speech_engine` lock for its whole Whisper and Pyannote run. The live route does not take that lock: it calls the same `WhisperModel` from its own thread, with `num_workers=2`, so a live decode and a file decode run at the same time on the GPU | No extra GPU cost for a file job during a meeting. Live finals stay fast | A long file job takes longer during a meeting |
| **1 container, live first** | As the option above, and a file job also waits at its next step while any live decode runs. It checks before each Whisper window (about 30 s of audio) and each Pyannote batch. A live decode never waits | A live final waits for 1 file step at most. No extra GPU cost. The `speech_engine` package does not change | A file job takes longer during a meeting: it stops while a live decode runs (about 0.1 to 0.4 s every second) |
| 1 input per container (today) | `max_inputs = 1` | No change | A live session blocks all file jobs for the whole meeting |
| More containers | `max_containers = 2` or more | No sharing | A second GPU for each overlap. More cost |
| Second function (option C of question 2) | Own container pool for live | Full isolation | A second image and function |

Modal settings with the recommended option:

| Setting | Today | New |
|---|---|---|
| `max_inputs` | 1 | 3 |
| `timeout` | 600 s | 7200 s (2 h) |
| `max_containers` | 1 | 1 |
| Idle time | 5 min | 5 min |
| GPU list | `["L4"]` | `["L4"]` (add `"A10"` only if L4 starts are slow) |

### Decision: 1 container, live first

**Status: decided. The GPU sharing is live first.**

Why:

- Without a priority, gate 7 did not pass: with file jobs back to back, the median final was 0.79 s, but the slowest final took 8.4 s (see [Evidence: GPU spike](#evidence-gpu-spike)). Live finals are the product; a file job can wait.
- It keeps 1 image, 1 function and 1 GPU, so it costs no more than the option without a priority.
- Option C of question 2 isolates live fully, but it needs a second function and a second GPU for each overlap.

How it is built: `whisper_engine/priority.py` in STT-B. `live_asr` runs inside `LiveFirst.live()`. The file decode reads the Whisper segments through `paced()`, and the Pyannote pipeline runs with a hook (`Hooked`). Both call `LiveFirst.wait()` before each step. Gate 7 on image `0.2.4`: the slowest live final took 1.42 s (8.4 s without a priority), and the file jobs were not slower. 1 file job of 10 hung (see [Evidence: GPU spike](#evidence-gpu-spike), "Open after the spike").

---

## Question 8: Which protocol goes over the WebSocket?

### Options

| Option | Good | Bad |
|---|---|---|
| **A subset of the Deepgram live protocol (`/v1/listen`)** | 1 Meetily adapter talks to our service and to Deepgram, so a vendor comparison needs no second adapter. Known message shapes | We must follow field names that we do not own |
| An own minimal JSON protocol | Full control | A second adapter for any vendor comparison |

Messages of the recommended option:

| Direction | Message | Meaning |
|---|---|---|
| Client → server | binary frame | 16-bit little-endian PCM, 16 kHz mono |
| Client → server | `{"type":"Finalize"}` | End of a VAD chunk: make the open text final now |
| Client → server | `{"type":"CloseStream"}` | End of stream: send all finals, then `Metadata`, then close |
| Client → server | `{"type":"KeepAlive"}` | No audio for a while: keep the connection |
| Server → client | `{"type":"Results","is_final":false,...}` | A partial (`is_final: false`) or a final (`is_final: true`, with word times and `language`) |
| Server → client | `{"type":"Status","state":"ready"}` | Own message. The engine sends it when the session can take audio. The adapter then sends the kept audio |
| Server → client | `{"type":"Reconnect"}` | Own message. Open a new connection now (question 9) |
| Server → client | `{"type":"Metadata",...}` | After `CloseStream`: the last message before the close |
| Server → client | close code 4401 / 4400 | Wrong key / bad parameters |

Connect: `wss://<gateway>/v1/listen?encoding=linear16&sample_rate=16000&channels=1&language=<code|multi>&interim_results=true`. `language=multi` means auto-detect.

### Recommended: the Deepgram subset

Why: Meetily can compare our service with a hosted vendor through the same adapter. The 2 own messages are small: `Status` tells the adapter that the session is ready, and `Reconnect` handles the 1-hour limit (question 9).

---

## Question 9: How does a session last 1 hour or more?

API Gateway closes a WebSocket at 3,600 s with code 1006 and no close frame (spike). This looks the same as a network drop. A drop can also come from the network, a proxy restart or a Modal container move.

### Options

| Option | How it works | Fit |
|---|---|---|
| **The client reconnects and sends the open audio again** | The adapter keeps the audio that has no final yet. After any drop, it opens a new connection within 2 s and sends that audio first. It adds the time offset, and it drops a final that ends before the last final it has. The engine also sends `Reconnect` at 3,540 s, so the planned case loses no partial text | **Yes** |
| A longer gateway timeout | Not possible: 3,600 s is the gateway limit | No |
| Modal directly, with no gateway | No 1-hour cut, but a second key and no cold start help | Rejected (clients use only the gateway) |

```mermaid
sequenceDiagram
    participant A as Meetily adapter
    participant S as STT-B (through the route)
    A->>S: audio
    S-->>A: finals up to 3,530 s
    S-->>A: Reconnect (at 3,540 s)
    A->>S: open a new connection
    A->>S: audio with no final yet, then live audio
    S-->>A: finals (adapter adds the offset, drops doubles)
```

### Recommended: the client reconnects

Why: a drop can come at any time, so the reconnect must be a normal path in any case. The `Reconnect` message only makes the planned case smoother. The unplanned case must be correct without it (gate 6).

---

## Question 10: What does a recording hour cost?

Assumptions: 1 stream, Modal L4, the STT-B container with 4 cores and 32 GiB (module defaults), Modal prices of 2026-12-06 [M6], a 1-hour meeting, 1 cold start and 5 min of idle time after the session.

| Part (route R1) | Per hour of recording |
|---|---|
| Modal L4 GPU (3,600 s × $0.000206) | $0.74 |
| Modal CPU (4 cores) and memory (32 GiB) | $0.18 + $0.24 |
| Idle time after the session (5 min) and cold start (about 2 min) | $0.14 |
| CORS proxy (already running for the file calls), API Gateway (1 or 2 calls per session) | about $0.00 |
| Egress GCP → Modal (32 KB/s = 115 MB/h) | about $0.01 |
| **Total** | **about $1.31** |

| Case | Cost |
|---|---|
| 1 recording hour on L4 | About $1.31 |
| 1 recording hour on A10 (only if A10 is added) | About $1.71 |
| 15 min meeting on L4 | About $0.43 |
| A file job during a meeting | $0 extra |
| No meeting | $0 |

### Options

| Option | Cost |
|---|---|
| **No keep-warm, idle time 5 min** | About $1.31 per recording hour, $0 with no meeting |
| Idle time 20 min instead of 5 min | About $0.29 more per session |
| Keep-warm 09:00 to 18:00 on work days | About $230 per month |
| Lean image (option C of question 2) | About $0.30 per hour less |
| A new relay (R3) | About $0.09 per hour more |
| Hosted vendor (for example Deepgram) | About $0.46 to $0.55 per hour, about 2 times cheaper at 1 stream (price not verified) |

### Recommended: no keep-warm, idle time 5 min

Why: with min instances 0, you pay only while a meeting runs, plus up to 5 min of idle time. Our service is cheaper than a hosted vendor only with several streams on 1 GPU.

---

## Consequences

Good:

- No new Terraform root or HCP workspace. 1 Whisper image serves files and live audio.
- A fix in the Whisper code reaches files and live audio at once.
- The cold start does not lose audio.
- A live session can wake STT-B, and a later file job then finds a warm container (and the other way round).

Bad:

- Live sessions and file jobs share 1 GPU. A long file job can slow down the live finals. A live session keeps the container up as long as the meeting runs.
- The STT-B image is big. After a long idle time, the user sees "starting" in Meetily for up to about 4 min.
- The Meetily adapter has more work: a wake call, a wait and an audio queue of up to 5 min.
- The CORS proxy of every model gets the WebSocket code, but only STT-B uses it.
- The streaming gateway is a Public Preview, and its URL changes when it is made again.
- The live transcript has no speakers.

## Gates before the build

The paid spike runs first. The build continues only if these items pass. The results are in [Evidence: GPU spike](#evidence-gpu-spike).

| Gate | Pass rule | Result |
|---|---|---|
| 1. Gateway key check on a WebSocket and the 3,600 s cut | As in the CPU spike | **Passed** (CPU spike) |
| 2. Modal proxy auth on a WebSocket, no cut at 150 s | As in the CPU spike | **Passed** (CPU spike) |
| 3. Latency on Modal L4 | Commit to final 0.5 s or less for a 3 s phrase (warm) | **Not passed, near.** Median 0.52 s with `language=en` (0.46 to 0.56 s), 0.6 to 0.97 s with auto-detect. The card target (about 1 s) is met |
| 4. Cold start of the STT-B image | Request to "ready" 240 s or less, and the kept audio catches up with no lost words | **Passed.** Wake 22.9 s, "ready" 0.95 s after the connection, 22.9 s of kept audio caught up 4.5 s later |
| 5. Auto-detect | The right language on 4 test phrases (UK, RU, PL, EN) of 3 s or more | **Passed.** 4 of 4 |
| 6. Reconnect | 5 or more forced drops in a 10 min recording: connected again within 2 s, no lost word, no double final, times on the recording time line | **Partly passed.** No lost phrase and no double final. 4 of 6 connections were ready within 2 s; 2 took 2.9 s and 5.3 s |
| 7. File job and live session on 1 GPU | A 30 min file job during a live session: live finals stay at about 1 s or less, and the file job finishes | **Not passed** without a priority: live finals median 0.79 s, maximum 8.4 s. **Partly passed** with live first (image `0.2.4`): live finals median 0.78 s, maximum 1.42 s; 9 of 10 file jobs finished, 1 job hung and got HTTP 504 |

Also before the build: a CPU test that `@modal.web_server` carries a WebSocket (question 5): **passed** (fact 4 of the platform spike).

## Evidence: platform spike

Date: 2026-12-06, CPU only, no GPU. All resources were deleted after the test.

Setup:

- Modal: a FastAPI WebSocket echo app (`@modal.asgi_app(requires_proxy_auth=True)`, `timeout=1800`, `@modal.concurrent`, no GPU, region not pinned, it ran in `us-east`). Modal SDK 1.6.4.
- GCP: a private Cloud Run service with the public image `jmalloc/echo-server` (WebSocket echo on `/.ws`, `--no-allow-unauthenticated`, `--timeout=3600`, max 1 instance). A new API Gateway API and gateway, made with `STREAMING_MODE_ENABLED` (REST v1, as `scripts/gateway-streaming.py` does). The backend: `deadline: 3600`, `protocol: http/1.1`, `path_translation: CONSTANT_ADDRESS`, `jwt_audience` = the Cloud Run URL, and a gateway service account with `run.invoker`. A temporary API key restricted to the new API.
- Client: Python `websockets` from the laptop (Europe), with the key in a header or in the query.

| # | Fact | Test | Result |
|---|---|---|---|
| 1a | API Gateway checks the API key on a WebSocket upgrade | `/ws` with `x-api-key` in the header | **Pass.** No key: HTTP 401. Wrong key: HTTP 400. Right key: the connection opens and the echo works |
| 1b | The same with the key in the query | `/wsq` with `?key=` | **Pass.** No key: HTTP 401. Right key: open, echo works |
| 1c | A gateway path without a key check reaches the private Cloud Run service | `/wsopen` (`security: []`) | **Pass.** Open, echo works. So a service behind the gateway can check the key itself, as the CORS proxy does |
| 1d | The gateway closes a WebSocket at 3,600 s | 1 connection, 1 message every 30 s, up to 70 min | **Pass.** The gateway closes at 3,600 s: 3,604 s from a Cloud Build job in `us-central1` and 3,621 s from the laptop, both runs at the same time. The close has code 1006 and no close frame. A first laptop run dropped at 1,962 s while the GCP run went past that time, so that drop came from the laptop network. Cloud Run logged no end of the request |
| 2 | Modal proxy auth applies to a WebSocket upgrade | No token, a wrong token, `Modal-Key` + `Modal-Secret`, `Authorization: Bearer <id>.<secret>` | **Pass.** No token or a wrong token: HTTP 401. Both token forms open the connection. A query form was not tested (the docs name none) |
| 3 | Modal does not cut an open WebSocket at the 150 s HTTP limit | 2 connections for 10 min: 1 message every 20 s, and 1 message every 170 s | **Pass.** 606 s and 681 s, no close. A silent gap of 170 s did not close the connection either |
| 4 | `@modal.web_server` (the decorator of `modal_app.py`) carries a WebSocket | 2026-12-07, CPU app `stt-b-ws-check`: uvicorn in a subprocess, `@modal.web_server(8000, requires_proxy_auth=True)`, `@modal.concurrent(max_inputs=3)`. No token; `Modal-Key` + `Modal-Secret`; 1 message every 70 s for 281 s | **Pass, with 1 condition.** No token: HTTP 401. With the token: the echo works, and the connection stays open for 281 s. Condition: `permessage-deflate` must be off. When the client asks for it (the default of Python `websockets`) and uvicorn accepts it, Modal closes the connection with code 1000 at once, after the `101`. With `--ws-per-message-deflate false` on uvicorn, a default client works. Modal documents that it does not support RFC 7692 |

Other findings:

- Modal handshake time: 3.7 s on the first connection (a CPU container started), 0.5 s warm. The handshake waits for the container. With a GPU image it waits minutes, so the cold start needs its own answer (question 6).
- WebSocket compression: the STT-B engine turns `permessage-deflate` off in uvicorn (`ws_per_message_deflate=False`), so a client that asks for it still works on Modal (fact 4). The CORS proxy copies the handshake headers and the bytes, so this setting also covers the path through the proxy.
- Gateway handshake time: 0.3 to 0.7 s (the Cloud Run instance was warm after the first call).
- Gateway set-up time: the API config took about 4 min and the gateway about 3 min to be ACTIVE.
- A new service account needs about 20 s before an IAM binding accepts it.

Clean-up: deleted the gateway `ws-spike`, the API config `ws-spike-c1`, the API `ws-spike` (its managed service went with it), the temporary API key, the secret `ws-spike-key`, the Cloud Run service `ws-spike-echo`, the service account `ws-spike-gw`, and the local key files. The Modal app `ws-spike` was stopped. Cost: about $0.40 in total.

## Evidence: GPU spike

Date: 2026-12-08. STT-B image `0.2.3` (the live route `/v1/listen`) on Modal L4, 1 container (`max_inputs = 3`). Gate 6 ran on image `0.2.2`, which had no VAD in the live decode. The client was `spike/listen_client.py` on a laptop in Europe, straight to the Modal URL with the Modal proxy token. So each latency includes the network time from Europe to the Modal region.

Test audio:

- `phrase.wav`: 1 English phrase of about 3.5 s, then 2 s of silence (macOS voice "Samantha").
- 4 phrases of 5 to 7 s in UK, RU, PL and EN, each with 2 s of silence (macOS voices "Lesya", "Milena", "Zosia", "Samantha").
- `meeting.wav`: the first 10 min of a real English meeting with 2 to 4 speakers (121 speech chunks).
- For gate 7: 12 min of a second real English meeting (23 MB WAV), sent to `POST /v1/audio/transcriptions` with `diarize=true` through the STT-B gateway. This route runs the same file decode as a files flow job, and it writes nothing to the files bucket.

| Gate | Test | Result |
|---|---|---|
| 3 | `phrase.wav`, warm container, `language=en`, 6 runs with no file job | 0.459, 0.541, 0.499, 0.555, 0.491 s (median 0.52 s). The text was right in each run |
| 3 | The same with auto-detect, 5 runs | 0.691, 0.605, 0.605, 0.704, 0.965 s (median 0.69 s) |
| 3 | `meeting.wav`, 119 finals, no file job (image `0.2.2`) | Median 0.52 s, maximum 1.11 s |
| 4 | Cold container, `meeting.wav` | Wake (GET `/health` until 200) 22.9 s. The WebSocket sent "ready" 0.95 s after the connection started. The client sent the 22.9 s of kept audio at full speed, and the finals caught up with it 4.5 s after the connection |
| 5 | 4 phrases, auto-detect | `uk`, `ru`, `pl`, `en`: 4 of 4 right. The text was right in each language |
| 6 | `meeting.wav`, 5 network cuts (TCP cut, no close frame, so the engine sees code 1006) at random times, each time a new connection and the audio sent again from the end of the last final | 6 connections. Ready times: 0.92, 5.25, 1.75, 2.94, 0.64, 0.78 s. The text has 1,478 words; the run with no cut has 1,476 words. The 2 texts are 99.5% the same: 9 single-word differences (for example "allow" and "allowed"), no missing phrase, and no repeated phrase |
| 7 | `meeting.wav` live session, with 10 file jobs of 12 min back to back on the same GPU | The file jobs all finished with HTTP 200, each in 52 to 80 s (about 10 times faster than real time, with speakers). Live finals: 119, median 0.79 s, maximum 8.4 s. 2 more phrase runs during the last file job took 4.85 s and 2.6 s |
| 7, live first | The same test on image `0.2.4` (live first, question 7). The container was cold: wake 32 s, then the test | Live finals: 119, median 0.78 s, 90th percentile 1.08 s, maximum 1.42 s. 17 finals took more than 1 s, none took more than 2 s. File jobs 1 to 9: HTTP 200, 56 to 68 s each at the client (48 to 61 s in the engine), so live first did not make them slower. File job 10 started 70 s before the live session ended. It got HTTP 504 after 285 s, and the engine wrote no line for it. A file job alone 3 min later took 52 s. The live text has 1,458 words and is 86% the same as the run with no file job (88% on image `0.2.3`) |

Other findings:

- Text on silence. Without VAD, Whisper writes a phrase on silence and on quiet noise: "Thank you.", "Дякую.", "Продолжение следует...", "Dziękuję za uwagę.". A local CPU test with the same model (int8) gave `no_speech_prob` 0.000 for these segments, so a filter on that value does not stop them. With `vad_filter=True`, silence and noise give no text and no decode, and speech keeps the same words and word times. Image `0.2.3` uses VAD in the live decode. On `0.2.3`, no run had a phrase on silence.
- WebSocket library. The live route needs a WebSocket library in the image (`websockets`). Without it, uvicorn answers the upgrade with 404, and Modal returns HTTP 500 to the client. The image build now fails when the library is missing.
- File decode speed. A 12 min file with speakers took 52 to 80 s on 1 L4 while a live session ran.

Open after the spike:

- Gate 7: with live first, the slowest live final went from 8.4 s to 1.42 s. But 1 file job of 10 hung: the job that ran while the live session ended. The cause is not known. The same overlap with fake models (the real listen route and the real gate, with sleeps instead of the GPU) did not hang in 4 runs. So the cause is likely in the real model calls (CTranslate2 or Pyannote on the GPU). The engine logs no line per live session or per gate wait, so the Modal logs cannot show where the job stopped. 1 hang in 1 run is not enough to tell if it repeats.
- Gate 6: 2 of 6 new connections took more than 2 s. The cause is not known. The Modal handshake took 0.5 s warm in the CPU spike.
- Gate 3: the median is 0.02 s over the 0.5 s rule with a fixed language, and about 0.2 s over it with auto-detect.

## Sources

- [W1] whisper_streaming README (LocalAgreement-2, 3.3 s latency): https://raw.githubusercontent.com/ufal/whisper_streaming/main/README.md
- [W2] SimulStreaming (AlignAtt, TCP server): https://github.com/ufal/SimulStreaming
- [W3] WhisperLive: https://github.com/collabora/WhisperLive
- [W4] WhisperLiveKit (Deepgram-compatible WebSocket): https://pypi.org/project/whisperlivekit/
- [N1] nvidia/nemotron-speech-streaming-en-0.6b: https://huggingface.co/nvidia/nemotron-speech-streaming-en-0.6b
- [N2] nvidia/nemotron-3.5-asr-streaming-0.6b: https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b
- [N3] NIM speech support matrix (ASR): https://docs.nvidia.com/nim/speech/26.10.0/reference/support-matrix/asr.html
- [N4] NIM realtime ASR API: https://docs.nvidia.com/nim/speech/26.10.0/reference/api-references/asr/realtime-asr.html
- [N5] nvidia/parakeet-tdt-0.6b-v3: https://huggingface.co/nvidia/parakeet-tdt-0.6b-v3
- [V1] mistralai/Voxtral-Mini-4B-Realtime-2602: https://huggingface.co/mistralai/Voxtral-Mini-4B-Realtime-2602
- [V2] vLLM realtime API: https://docs.vllm.ai/en/latest/serving/online_serving/speech_to_text/#realtime-api
- [V3] Voxtral Realtime paper: https://arxiv.org/html/2602.11298
- [K1] Kyutai STT: https://kyutai.org/stt
- [K2] delayed-streams-modeling (moshi-server): https://github.com/kyutai-labs/delayed-streams-modeling
- [Q1] Qwen3-ASR: https://github.com/QwenLM/Qwen3-ASR
- [Q2] vLLM qwen3_asr_realtime: https://docs.vllm.ai/en/v0.32.0/api/vllm/model_executor/models/qwen3_asr_realtime/
- [Q3] NVIDIA Dynamo speech-to-text: https://docs.nvidia.com/dynamo/dev/speech/speech-to-text
- [G1] API Gateway, configure streaming: https://docs.cloud.google.com/api-gateway/docs/streaming-configure
- [G2] Streaming comes to API Gateway (Google blog): https://developers.googleblog.com/en/streaming-comes-to-api-gateway-real-time-and-ai-ready-apis-without-changing-your-spec/
- [G3] API Gateway quotas: https://docs.cloud.google.com/api-gateway/docs/quotas
- [G4] API Gateway API keys: https://docs.cloud.google.com/api-gateway/docs/authenticate-api-keys
- [M1] Modal web endpoints: https://modal.com/docs/guide/webhooks
- [M2] Modal request timeouts: https://modal.com/docs/guide/webhook-timeouts
- [M3] Modal timeouts: https://modal.com/docs/guide/timeouts
- [M4] Modal proxy auth: https://modal.com/docs/guide/webhook-proxy-auth
- [M5] Modal cold start: https://modal.com/docs/guide/cold-start
- [M6] Modal pricing: https://modal.com/pricing
- [R1] Runpod load balancing, build a worker: https://docs.runpod.io/serverless/load-balancing/build-a-worker
- [R2] runpod-workers/worker-lb-websocket: https://github.com/runpod-workers/worker-lb-websocket
- [R3] Runpod load balancing overview: https://docs.runpod.io/serverless/load-balancing/overview
- [R4] Runpod pricing: https://www.runpod.io/pricing
- [C1] Cloud Run WebSockets: https://docs.cloud.google.com/run/docs/triggering/websockets
- [C2] Cloud Run request timeout: https://docs.cloud.google.com/run/docs/configuring/request-timeout
- [C3] Cloud Run GPU: https://docs.cloud.google.com/run/docs/configuring/services/gpu
- [C4] Cloud Run service-to-service auth: https://docs.cloud.google.com/run/docs/authenticating/service-to-service
- [C5] Cloud Run pricing (L4 figures from search snippets, check the page): https://cloud.google.com/run/pricing
- [X1] Vertex AI dedicated endpoints: https://docs.cloud.google.com/vertex-ai/docs/predictions/using-dedicated-endpoints
- [X2] Vertex AI custom container requirements: https://docs.cloud.google.com/vertex-ai/docs/predictions/custom-container-requirements
