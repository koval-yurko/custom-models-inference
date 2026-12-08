# Design: live mode of STT-B (streaming STT over WebSocket for Meetily)

- Status: approved. No code is built.
- Date: 2026-12-07.
- Plan (up to the paid spike gate): [`2026-12-07-stt-b-live-mode-plan.md`](2026-12-07-stt-b-live-mode-plan.md).
- Source: [`../research/16-streaming-stt-websocket.md`](../research/16-streaming-stt-websocket.md). That file has the system today, the options for each question, the evidence and the sources. This spec has only what the build needs. "Question N" in this spec means a question in that file.
- Requirement: Meetily `docs/architecture/model-interfaces.md` (meetily-own, commit `8379fc3`), sections 1, 2 and 6.

## Intent

Meetily shows a live transcript while a meeting runs. Today no model in this repo can do that. All STT routes take 1 file and give 1 answer, and the front path (API Gateway, Vertex AI) was built for request and answer.

STT-B already loads Whisper large-v3-turbo on Modal. The model can make a live transcript with a commit policy. What STT-B does not have is the serving part: a WebSocket route, a WebSocket pass-through in the CORS proxy and a WebSocket path on the gateway. This design adds those parts to STT-B. It adds no new model and no new service.

Success: Meetily connects to 1 `wss://` URL with our API key. It gets partials and finals with word times about 1 s after each phrase, for a meeting of 1 hour or more, and it loses no audio during a cold start or a drop.

## Goals

Each goal comes from contract section 2.2.

| # | Goal | Measured by |
|---|---|---|
| G1 | `wss://` with the API key in a header (`x-api-key`, `Authorization: Bearer`, `Authorization: Token`) | Unit tests of the proxy, gate 1 |
| G2 | 16 kHz mono PCM in, 16-bit little-endian | Engine tests |
| G3 | Partials that a final replaces. Start and end times on each final | Engine tests |
| G4 | An explicit end-of-stream message that sends the last finals | Engine tests |
| G5 | A language setting, with auto-detect. Ukrainian, Russian, Polish and English work | Gate 5 |
| G6 | First final 1 s or less after a 3 s phrase (warm) | Gate 3 |
| G7 | A session of 1 hour or more, with no lost or doubled final across a drop | Gate 6 |
| G8 | A cold start loses no audio and does not fail the 10 s connect timeout | Gate 4 |

## Non-goals

- Speakers in the live transcript. Meetily can get them later from a file job on the full recording.
- A live mode in STT-A. The Qwen3-ASR model cannot do it (question 1).
- A live tab in the test UI. A browser cannot set headers on a WebSocket, and R1 has no query key form (question 5).
- f32 audio in. The Meetily adapter converts f32 to 16-bit.
- Several containers or a second GPU for overlap. `max_containers` stays 1.

## Anti-goals

A build fails if it does one of these, even if live audio works:

- It makes a public service. Modal proxy auth stays on, and the CORS proxy stays private.
- It sets min instances above 0, or adds keep-warm. Keep-warm is only an exception that the user approves (question 10).
- It adds a new Terraform root, a new deployment folder or a new HCP workspace. The live mode is part of the STT-B root.
- It changes the request or the answer of the file routes of STT-B or STT-A, or slows them down when no meeting runs.

## Constraints

- Modal is the only platform that carries the WebSocket. Vertex AI routes only `:invoke` (question 4).
- API Gateway closes a WebSocket at 3,600 s with code 1006 and no close frame. A network drop looks the same (evidence, gate 1).
- The STT-B image is 6.35 GB. A cold start on Modal takes about 200 s to the first answer.
- The CORS proxy is standard-library Python. It must stay so.
- 1 L4 GPU is shared by live sessions and file jobs.
- Meetily timeouts: connect 10 s, no result 15 s, finish 10 s (contract section 6).

## Approaches

The route from Meetily to Modal and the key check were the main choice (question 5). The user decided R1.

| Approach | Trade-off | Result |
|---|---|---|
| **R1: extend the CORS proxy** | The existing STT-B proxy checks our key, adds the Modal token and copies the WebSocket bytes. No new service. Every model's proxy gets the code, but only STT-B uses it | **Decided** |
| R2: gateway directly to Modal | No proxy change, but Modal proxy auth must go off. Then the Modal URL is open to the internet | Rejected: close to the anti-goal "no public service" |
| R3: a new Cloud Run relay | Full control of the session, but 1 more service and module, and about $0.09 per hour more | Rejected: R1 does the same job with what exists |

The packaging was the second choice (question 2). A route in the STT-B image and Modal function wins over a separate live service, because the model and the code are the same. The fallback is a second Modal function with a lean image in the STT-B folder (question 2, option C), if gate 7 fails.

## Design

### The live path

```mermaid
flowchart LR
    MT["Meetily<br/>live adapter"] -->|"wss + key"| GW["STT-B gateway<br/>streaming, WS path"]
    GW -->|"ID token"| CP["STT-B CORS proxy<br/>key check, Modal token"]
    CP -->|"wss + Modal token"| EN["STT-B on Modal<br/>/v1/listen"]

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class MT,GW public
    class CP private
    class EN cost
```

### Part 1: the engine route `/v1/listen` (package `whisper_engine`)

A new WebSocket route in the STT-B app. It uses the Whisper model that is already loaded. Commit policy (question 3):

- Partial: the engine decodes the open audio again about every 1 s and sends it with `is_final: false`.
- Final: at each `Finalize`, at `CloseStream`, or when the open audio is longer than 12 s. In the last case, LocalAgreement-2 makes final only the words that 2 decodes agree on and that end 1 s or more before the buffer end.
- A chunk shorter than 1 s joins the next chunk. The engine also uses `no_speech_threshold`.
- Language: a fixed code, or `multi` (auto). With `multi`, the engine detects the language on the first 3 s or more of speech and keeps it for the session.
- Times: word times from faster-whisper, in seconds from the start of the connection.
- GPU sharing (question 7): a file job holds the lock of `speech_engine` for its whole Whisper and Pyannote run, up to 30 min of audio. So the live route does not take that lock. It calls the same `WhisperModel` from its own thread, and the model gets `num_workers=2`, so 2 `transcribe` calls run at the same time on the GPU. Live first (`whisper_engine/priority.py`): the file job waits before each Whisper window and each Pyannote batch while a live decode runs. The shared `speech_engine` package does not change. Gate 7 measures the live latency during a file job.
- At 3,540 s of connection time, the engine sends the finals of the open audio and then `{"type":"Reconnect"}`.

### Part 2: the protocol (a subset of the Deepgram live protocol)

The message table and the connect URL are in question 8. The builder checks the field names against the Deepgram docs. Our own messages are `Status` (`ready`) and `Reconnect`. Close codes: 4401 for a wrong key, 4400 for bad parameters.

### Part 3: the CORS proxy (`infra/modules/cors-proxy/cors_proxy.py`)

- Key check as for all proxy paths: `x-api-key`, or the key in the `Authorization` header of the client. The gateway moves that header to `X-Forwarded-Authorization`. The key is the env var `API_KEY` from the secret `gateway-api-key`, which `infra/core` writes. This check is in `master` (commit `8591afa`), so the build branch starts from `master`. New: accept `Token <key>` next to `Bearer <key>` in that header.
- The WebSocket path on the gateway has no gateway key check (`security: []`), as all other proxy paths.
- For a WebSocket opening request: forward it to the Modal URL with the Modal proxy token (secret `modal-api-key`). After the `101` answer, copy the raw bytes both ways. Do not read WebSocket messages.
- The new code runs only for WebSocket requests. File calls do not change.
- Unit tests for the new code.

### Part 4: STT-B deployment (`deployments/stt-b-whisper-turbo-fastapi/`)

| Setting | Today | New |
|---|---|---|
| Modal `max_inputs` | 1 | 3 (up to 2 live sessions and 1 file job) |
| Modal `timeout` | 600 s | 7200 s |
| Modal `max_containers` | 1 | 1 |
| Modal idle time | 5 min | 5 min |
| Modal GPU list | `["L4"]` | `["L4"]`. Add `"A10"` only if L4 starts are slow |
| CORS proxy `timeout` | as today | 3600 s |
| Gateway | no streaming, no WS path | streaming (`scripts/gateway-streaming.py`) and a WS path to the CORS proxy: backend `protocol: http/1.1`, `deadline: 3600`, `path_translation: CONSTANT_ADDRESS` |

Also:

- `infra/api/` and `infra/modules/api-docs`: add a contract entry for the new route, or exclude WebSocket routes from the check.
- The STT-B README gets the live mode steps and the test steps. Check that the "ready" and "down" alerts in `alerts.tf` still match.
- `scripts/platforms/modal_app.py`: check that `@modal.web_server` carries a WebSocket. Change it only if the test fails.

### Part 5: the Meetily adapter (other repo, the contract for it)

- Wake: at the start of a meeting, call `GET /modal/health`. Show "starting" and keep up to 5 min of audio (about 10 MB) until the call answers OK (question 6).
- Connect, wait for `Status ready`, send the kept audio, then the live audio.
- Send `Finalize` at each VAD chunk end and `CloseStream` at the end of the meeting.
- Reconnect after any close (question 9): open a new connection within 2 s, send the audio that has no final yet, add the time offset, and drop a final that ends before the last final it has.

## Cost

About $1.31 per recording hour on L4, $0 with no meeting. A file job during a meeting costs no extra GPU time. Breakdown and alternatives: question 10.

## Build order and gates

1. CPU test: `@modal.web_server` carries a WebSocket (question 5).
2. Paid spike (about $2) on Modal L4 with the engine route (part 1) and a test adapter. Stop before it: the user approves the cost first. The build continues only if gates 3 to 7 pass. The pass rules are in research 16, section "Gates before the build". Gates 1 and 2 passed in the CPU spike.
3. Build parts 1 to 4 in this repo. Part 5 goes to the Meetily repo.

If a gate fails, stop and report to the user. The fallbacks need the user's decision: for gate 3, a benchmark of Nemotron 3.5 ASR Streaming (question 1). For gate 7, option C of question 2 (a second Modal function).

## Left to the builder

- The code structure of the route, the thread for the live decodes and the commit policy inside `whisper_engine`.
- The exact Deepgram field names and the `Metadata` content.
- How the proxy detects a WebSocket request and copies the bytes, within the standard library.
- The name of the gateway WebSocket path.
- The test adapter for the spike, and the test recordings for gates 5 and 6.
