# Research 20: TTS on the local Mac as Qwen3-TTS 1.7B Base on MLX, behind a thin own server

- Status: decided, built and deployed to the Mac (PR #21, merge commit `684ce5a`, 2026-12-23). Gates 2, 3 and 5 pass (section "Evidence: deploy and tunnel checks"). Gates 1 and 4 are open. Decided: question 1 A (Qwen3-TTS 1.7B Base), question 2 R1 (`mlx-audio`), question 3 W2 (thin own server), question 5 K1 (keep Modal), question 6 U1 (no UI change). Question 4 has a recommended option (P1). A build card uses the decided options.
- Date: 2026-12-23.
- Cost of this research: $0 (web research, a code read of `mlx-audio` 0.6.13 and a local spike on the developer Mac, no cloud call).

This page has the system design (today and target) and the decision for each question, with the options, a recommendation and the evidence.

## Need

The developer wants a text-to-speech (TTS) model on the local Mac, next to STT-B, at no cloud cost. Requirement source: the Kanban card "TTS to local Mac" ("which TTS model can run on the local Mac, which one is better, which changes do we need").

| Need | Value |
|---|---|
| Model | 1 TTS model that runs on Apple Silicon. Quality at least as good as a cloud TTS of this repo |
| Speed | Faster than real time: real-time factor (RTF, generation time divided by audio time) below 1 |
| Time to first audio | Below 1 s on a warm server, for a streamed answer |
| API | The same API as the cloud model it replaces, so a client changes only the base URL and the key |
| Memory | All Mac models together stay inside `MAC_MEMORY_GB` (default 16). STT-B uses 5 |
| Cost | $0 cloud cost |

Project rules that every option must keep:

- The local Mac run is the approved exception to "clients use the API Gateway only". The Cloudflare Tunnel goes to the Caddy gateway on `127.0.0.1:8687`, which checks `LOCAL_API_KEY` (research 19, [`19-local-mac-deploy.md`](19-local-mac-deploy.md)).
- Every server on the Mac binds to `127.0.0.1` and checks no key itself. The model gets only an allow-listed environment, never a `.env` secret.
- 1 model = 1 folder `deployments/<name>/local-mac/` with `model.json`, `model.py` (hooks `install`, `command`, `test`), `README.md` and tests. `mac.py` and `model.py` are Python 3 standard library only.
- The workflow `paths` of `.github/workflows/local-mac.yml` equal the `watch` lists of the `model.json` files.
- Reuse what exists: `local-mac/mac.py`, the Caddy gateway, the tunnel, the runner, and the TTS API of TTS-B (research 13, [`13-tts-b-qwen3-tts-vllm-omni-modal.md`](13-tts-b-qwen3-tts-vllm-omni-modal.md)).

## System today

2 TTS models run in the cloud. TTS-A (Kokoro-82M, stock `kokoro-fastapi-cpu`) runs on Cloud Run CPU, scales to 0 and costs cents per hour of use. TTS-B (Qwen3-TTS 1.7B Base, voice clone, stock vLLM-Omni) runs on Modal on 1 L4 or A10: about $1.55/h while a container runs, and a cold start of 2.5 to 3.5 minutes. The Mac runs only STT-B. vLLM-Omni needs CUDA, so the TTS-B server cannot run on a Mac as it is.

### The local Mac path (from `local-mac/README.md`)

```mermaid
flowchart LR
    C["Client<br/>(Meetily, UI, curl)"] -->|"HTTPS / WSS<br/>+ LOCAL_API_KEY"| CF["Cloudflare Tunnel<br/>(cloudflared agent)"]
    CF --> GW["Gateway (Caddy)<br/>127.0.0.1:8687<br/>key check, CORS"]
    GW -->|"/stt-b/* (prefix removed)<br/>and every other path"| S["STT-B engine<br/>127.0.0.1:8688"]

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    class C,CF public
    class GW,S private
```

- `/<model>/*` goes to that model with the prefix removed. A new model gets its prefix from `name` in its `model.json`. `mac.py` needs no change for a new model.
- The test UI has no tab for a Mac model today. Its 1 stored key is the gateway API key, not `LOCAL_API_KEY`.

## Summary of the questions

| # | Question | Recommended option | Status |
|---|---|---|---|
| 1 | [Which TTS model runs on the Mac?](#question-1-which-tts-model-runs-on-the-mac) | A. Qwen3-TTS 1.7B Base (the TTS-B model) | **Decided** |
| 2 | [Which runtime runs it?](#question-2-which-runtime-runs-it) | R1. `mlx-audio` (MLX on Metal) | **Decided** |
| 3 | [Which server answers the HTTP calls?](#question-3-which-server-answers-the-http-calls) | W2. A thin own server on the `mlx-audio` Python API | **Decided** |
| 4 | [Which API does the Mac model give?](#question-4-which-api-does-the-mac-model-give) | P1. The TTS-B HTTP API, without the WebSocket route | Recommended |
| 5 | [What happens to TTS-B on Modal?](#question-5-what-happens-to-tts-b-on-modal) | K1. Keep it, unchanged | **Decided** |
| 6 | [Does the test UI get a Mac tab?](#question-6-does-the-test-ui-get-a-mac-tab) | U1. No UI change in this build | **Decided** |

## Target system

### Today and target in 1 table

| | TTS-B on Modal (today) | TTS-B on the Mac (target) |
|---|---|---|
| Model | `Qwen/Qwen3-TTS-12Hz-1.7B-Base` | The same weights, MLX `bf16` conversion `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16` |
| Runtime | vLLM-Omni on CUDA | `mlx-audio` 0.6.13 on Metal |
| Address | API Gateway + gateway API key | Tunnel hostname `/tts-b/...` + `LOCAL_API_KEY` |
| Cold start | 2.5 to 3.5 min | None: the LaunchAgent keeps the model loaded |
| First audio (warm, stream) | About 1.3 s | About 0.2 s (spike, M4 Max) |
| Cost | About $1.55/h while a container runs | $0 |
| Parallel requests | 10 per container | 1 at a time (clone requests do not batch, question 3) |

### The new path

```mermaid
flowchart LR
    C["Client"] -->|"HTTPS + LOCAL_API_KEY"| CF["Cloudflare Tunnel"]
    CF --> GW["Gateway (Caddy)<br/>127.0.0.1:8687"]
    GW -->|"/stt-b/* and the default"| S["STT-B engine<br/>127.0.0.1:8688"]
    GW -->|"/tts-b/*"| T["TTS-B server (own, W2)<br/>127.0.0.1:8689<br/>mlx-audio, 1 pinned model"]

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    class C,CF public
    class GW,S,T private
```

### A streamed clone request

```mermaid
sequenceDiagram
    participant C as Client
    participant G as Caddy gateway
    participant T as TTS-B server (Mac)
    C->>G: POST /tts-b/v1/audio/speech (x-api-key, ref_audio data URL, ref_text, stream)
    G->>G: check LOCAL_API_KEY, remove /tts-b
    G->>T: POST /v1/audio/speech
    T->>T: reject a ref_audio that is not a data URL, decode the clip
    T-->>C: 200, raw PCM 16-bit mono 24 kHz in chunks (first chunk about 0.2 s)
    T-->>C: end of stream
```

### What the build changes

| Part | Change |
|---|---|
| `deployments/tts-b-qwen3-tts-vllm-omni/local-mac/model.json` | New. `name` `tts-b`, `serve` `true`, `default` `false`, `port` 8689, `memory_gb` 7, `health` `/health`, `health_timeout_s` 300, `watch` = this folder |
| `deployments/tts-b-qwen3-tts-vllm-omni/local-mac/model.py` | New hooks. `install`: `uv venv --python 3.12`, `requirements.txt`, `snapshot_download` of the pinned MLX repo and revision to `.local/tts-b/weights/`. `command`: the server on `127.0.0.1:<port>`, `HF_HUB_OFFLINE=1`, allow-listed env. `test`: a `say` clip as `ref_audio`, 1 WAV request, check a 24 kHz WAV with audio |
| `deployments/tts-b-qwen3-tts-vllm-omni/local-mac/server.py` | New. The thin server of question 3: `POST /v1/audio/speech`, `GET /health`. It runs in the model venv, so it can import FastAPI and `mlx-audio` |
| `deployments/tts-b-qwen3-tts-vllm-omni/local-mac/requirements.txt` | New. `mlx-audio[server]==0.6.13` (the server extra adds `fastapi` and `uvicorn`) |
| `deployments/tts-b-qwen3-tts-vllm-omni/local-mac/README.md`, `tests/test_model.py` | New. Install, test call through the tunnel, unit tests of the hooks and of the request checks |
| `.github/workflows/local-mac.yml` | Add `deployments/tts-b-qwen3-tts-vllm-omni/local-mac/**` to `paths` |
| `deployments/tts-b-qwen3-tts-vllm-omni/README.md` | New section "Local Mac" with a link to the folder README |
| `CLAUDE.md` | The local Mac bullet says "today STT-B and TTS-B". The script rule names `server.py` as model code that runs in the model venv (not standard library only) |
| `local-mac/mac.py`, Caddy, tunnel, runner | No change |
| Terraform, `infra/api/`, the UI | No change (questions 5 and 6) |

---

## Question 1: Which TTS model runs on the Mac?

The model must run on Apple Silicon at RTF below 1, and give at least the quality of a cloud model of this repo. `mlx-audio` 0.6.13 supports more than 40 TTS models [M1][M2], so the list below keeps only the models that match a cloud model of this repo or that the roundups name often.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **A. Qwen3-TTS 1.7B Base (TTS-B)** | The TTS-B model, MLX `bf16`. Voice clone from a clip and its transcript, 10 languages [Q1] | Same model and API as TTS-B, so the UI panel and clients work. Spike: RTF 0.29, first chunk 0.22 s, peak 6.2 GB. Apache 2.0 | No fixed voices: each request sends a clip. 4.2 GB of weights | **Yes** |
| B. Qwen3-TTS 0.6B Base | The small Base model, MLX `bf16` | Spike: RTF 0.23, peak 4.1 GB | Lower quality than 1.7B [Q1]. The cloud has no 0.6B, so clients see a different voice quality | No |
| C. Kokoro-82M (TTS-A) | 82M parameters, 54 fixed voices [M1][K1] | Spike: RTF 0.02, peak 2.7 GB. The TTS-A API | No voice clone. TTS-A on Cloud Run CPU already costs cents per hour, so a Mac copy saves almost nothing | No, as the only model |
| D. A and C in 1 server | 1 process with 2 pinned models | Both APIs from the Mac. Spike: 5.2 GB RSS with both loaded | 2 APIs in 1 server, and a Kokoro install needs `misaki` and a spaCy fix (see "Evidence") | Later, if a client needs it |
| E. Other models (Chatterbox, VoxCPM2, OmniVoice, MOSS-TTS, Higgs Audio) | In `mlx-audio` [M1] | Some clone in more languages | No cloud copy and no client in this repo. Not measured here. Quality claims come from roundups only, not verified [L1] | No |

### Decision: option A

**Status: decided. The Mac TTS model is option A, Qwen3-TTS 1.7B Base.**

Why:

- TTS-B is the expensive cloud model: a GPU at about $1.55/h with a cold start of 2.5 to 3.5 minutes. The Mac removes both. Kokoro on Cloud Run is already cheap and fast to start.
- It is the best quality model of this repo, and it clones voices. The same weights on the Mac give the same voice.
- The spike shows enough speed: RTF 0.29 and a first chunk after 0.22 s on the M4 Max.

---

## Question 2: Which runtime runs it?

vLLM-Omni, the TTS-B cloud runtime, needs CUDA. The Mac needs a runtime that uses the Metal GPU.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **R1. `mlx-audio` (MLX)** | Apple MLX ports of the models, Python package, MIT [M1][M2] | Runs Qwen3-TTS Base clone, Kokoro and others. Streams audio chunks [M4]. Measured in the spike. One guide gives MLX as about 6x faster than the transformers version [Q2] | Fast-moving project (0.6.x): pin the version. Python 3.11 or later | **Yes** |
| R2. PyTorch on MPS (official `qwen-tts` package, or `Kokoro-FastAPI` with `start-gpu_mac.sh`) | The CUDA code paths with `device="mps"` [K1] | The upstream code | Slower than MLX [Q2]. Not measured here. 1 report of an MPS crash with Kokoro, not verified [L1] | No |
| R3. vLLM-Omni | The cloud server | Same server as the cloud | CUDA only. Does not run on a Mac | No |

### Decision: option R1

**Status: decided. The runtime is option R1, `mlx-audio`, because the server of question 3 (W2) is built on it.**

Why:

- It is the only runtime that the spike ran end to end on the Mac, for both Qwen3-TTS and Kokoro.
- It keeps the Mac GPU path that research 18 picked for MLX-class workloads, with no CUDA code.

---

## Question 3: Which server answers the HTTP calls?

`mlx-audio` has a stock server, `mlx_audio.server` [M3]. The code read and the spike show 4 problems for a server behind the tunnel:

1. The `model` field takes any Hugging Face repo ID. A client with the key can make the Mac download and load any model (disk and memory).
2. `ref_audio` takes a local file path: the server calls `os.path.isfile(value)` and then opens the file. The spike sent `/etc/hosts` and the server tried to decode it.
3. The server also opens `POST /v1/models`, `DELETE /v1/models`, STT, separation and 2 realtime WebSocket routes.
4. It has no `/health` route (`404`). A failure after the first byte ends the stream with a `200` status and a cut body.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| W1. Stock `mlx_audio.server` | `mlx_audio.server --host 127.0.0.1 --port 8689` | No own code | All 4 problems above. Any client with the key can read Mac files into a voice and fill the disk | No |
| **W2. Thin own server** | About 100 lines of FastAPI in `local-mac/server.py`. It loads 1 pinned model at start, calls `model.generate(...)` of `mlx-audio`, and accepts only the TTS-B fields | Only 2 routes. `model` is ignored or must match. `ref_audio` must be a `data:audio/...;base64,` URL. A real `/health`. Errors before the first byte get a real status | Own code to test and keep. It copies the PCM chunk loop of the stock server | **Yes** |
| W3. Stock server + Caddy path filter | Caddy passes only `/v1/audio/speech` to the model | Little code | Needs a per-model path list in `mac.py`. Does not fix problems 1 and 2, which are in the body | No |

### Decision: option W2

**Status: decided. The server is option W2, a thin own server.**

Why:

- Problems 1 and 2 are in the request body, so only a server that reads the body can stop them. The key alone is not enough: the key also goes to clients such as Meetily.
- The own code is small: the model API (`load_model`, `generate(text, ref_audio, ref_text, stream=True)`) does the work. The STT-B engine follows the same idea: own server code, stock model code.
- Requests run 1 at a time. The stock server also does not batch clone requests (`ref_audio` turns batching off), so W2 loses nothing.

---

## Question 4: Which API does the Mac model give?

A client of TTS-B must change only the base URL and the key.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **P1. The TTS-B HTTP API, no WebSocket** | `POST /v1/audio/speech` with `input`, `ref_audio` (data URL), `ref_text`, `language`, `response_format` (`wav`, `pcm`), `stream`, `stream_format: "audio"`. Stream = raw PCM 16-bit mono 24 kHz | The UI TTS panel and the TTS-B README calls work. `mlx-audio` gives 24 kHz, the same rate (spike). The server maps `language` to `lang_code` of `generate` (default `auto`) | No `/v1/audio/speech/stream` WebSocket for text that arrives in parts | **Yes** |
| P2. P1 plus the WebSocket route | Also the vLLM-Omni WebSocket protocol (`session.config`, `input.text`, `input.done`) | Full TTS-B API | More own code. No client of this repo uses it today | Later |
| P3. The stock `mlx-audio` fields | `voice`, `lang_code`, `streaming_interval` and the other stock fields | No mapping code | Clients of TTS-B must change their bodies | No |

### Recommended: option P1

Why:

- The HTTP route is what the UI panel and the README tests use. P2 can come in a later card without a change to P1.

---

## Question 5: What happens to TTS-B on Modal?

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **K1. Keep it, unchanged** | Modal keeps `serve: true`. The Mac is a second place for the same model | Modal scales to 0, so it costs $0 when nobody calls it. It stays the fallback when the Mac sleeps or is offline | 2 places to keep in step (the weights revision) | **Yes** |
| K2. Set `serve: false` on Modal | `deploy.yaml` takes the Modal platform out of service | 1 place | No TTS when the Mac sleeps. The UI tab of TTS-B goes away | No |

### Decision: option K1

**Status: decided. TTS-B on Modal is option K1, kept unchanged.**

Why:

- The cloud copy costs nothing at idle, and the Mac is not always awake.

---

## Question 6: Does the test UI get a Mac tab?

The UI reads `models.json` from the Terraform `ui` outputs, and stores 1 key, the gateway API key. A Mac tab needs a second key field and a tab that does not come from Terraform.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **U1. No UI change** | Test with `curl` through the tunnel (folder README) and with the `test` hook | No UI work. Same as STT-B on the Mac today | No browser test of the Mac model | **Yes** |
| U2. A "Mac" platform in the UI | A platform entry with its own base URL and key, for STT-B and TTS-B | Browser test of every Mac model | A separate design: key storage, CORS of the Caddy gateway, where `models.json` gets the tunnel URL | Later card |

### Decision: option U1

**Status: decided. The UI is option U1, no change in this build.**

Why:

- A Mac entry in the UI is the same work for STT-B and TTS-B, so it belongs in its own card.

---

## Cost of a local run

Assumptions: the Mac is on anyway. The prices of TTS-B on Modal come from research 13.

| Part | Per hour of use |
|---|---|
| Cloud | $0 |
| Electricity of the Mac GPU | Not measured, small |
| Unified memory | About 6.2 GB peak (Metal), 4.7 GB RSS, for the 1.7B Base model |
| Disk | 4.2 GB of weights + about 1.2 GB of venv |
| **Total** | **$0 cloud** |

| Exception or alternative | Cost |
|---|---|
| TTS-B on Modal (A10) | About $1.55/h while a container runs, $0 at idle |
| Memory budget | STT-B 5 + TTS-B 7 = 12 of `MAC_MEMORY_GB` 16 |

- The 2 models fit the default budget of 16 GB with 4 GB to spare.

## Consequences

Good:

- The best TTS of the repo runs with no cold start and no GPU bill, next to STT-B, behind the same key and hostname.
- No change to `mac.py`, Caddy, the tunnel, the runner or Terraform.

Bad:

- Own server code (`server.py`) to keep in step with `mlx-audio`, which moves fast.
- STT-B and TTS-B share 1 Metal GPU. A long TTS request can slow a live STT session, and the opposite (gate 4).
- 1 TTS request at a time on the Mac. Modal stays the place for parallel load.
- A client must switch between the Mac and the cloud URL by hand.

## Gates before the build

| Gate | Pass rule |
|---|---|
| 1. Speed on the deploy Mac | The spike ran on an M4 Max. Research 18 names an M4 Pro with 24 GB as the developer Mac: when the deploy Mac is an M4 Pro, run the spike there. RTF of the 1.7B Base clone below 0.7, first chunk below 1 s |
| 2. Voice quality | The user listens to 3 clips of the same text and clip from the Mac and from Modal. The voices sound the same |
| 3. Server checks | Unit tests: a `ref_audio` path gets `400`, an unknown `model` gets `400`, a bad base64 gets `400` before any audio, and `/health` is `200` only after the model loads |
| 4. Shared GPU | A live STT-B session runs while TTS-B makes 60 s of audio. STT-B `latency_p50` stays below 2 s |
| 5. Deploy by merge | A merge that adds the folder starts `com.custom-models.tts-b`, the `test` hook passes, and `mac.py status` shows both models healthy |

## Evidence: spikes 1 to 3 on the developer Mac

Date: 2026-12-23. Cost: $0. Machine: Apple M4 Max, 48 GB unified memory, macOS 26.6.1. Python 3.12 (uv), `mlx-audio` 0.6.13, `mlx` 0.33.0. Text: 3 sentences, about 10 s of speech. Clone clip: macOS `say`, 24 kHz, with its transcript. Each test ran twice. The table gives the second (warm) run.

Setup facts for the build:

- Weights: `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16`, revision `a6eb4f68e4b056f1215157bb696209bc82a6db48` (4.2 GB).
- Install: `uv pip install "mlx-audio[server]==0.6.13"`. The server extra adds `uvicorn` and `fastapi`. Without it, `mlx_audio.server` fails with `No module named 'uvicorn'`.
- Kokoro only: it needs `misaki[en]`. Its extra `spacy-curated-transformers` breaks with torch 2.16 (`torch.jit has no attribute 'script'`). Uninstall `spacy-curated-transformers`, `curated-transformers` and `curated-tokenizers`. Option A does not need Kokoro.

| # | Fact | Test | Result |
|---|---|---|---|
| 1 | Qwen3-TTS 1.7B Base clones faster than real time | Python API, `generate(stream=True, streaming_interval=0.5)` with `ref_audio` and `ref_text` | **Pass.** First chunk 0.22 s, 2.97 s for 10.2 s of audio (RTF 0.29). First run after load: first chunk 0.50 s, RTF 0.32. Peak Metal 6.15 GB, RSS 4.72 GB |
| 2 | Qwen3-TTS 0.6B Base | Same as 1 | **Pass.** First chunk 0.17 s, RTF 0.23. First run: first chunk 4.0 s (compile), RTF 0.63. Peak Metal 4.13 GB |
| 3 | Kokoro-82M | Same as 1, voice `af_heart` | **Pass.** RTF 0.02 (1 chunk for the whole text). Peak Metal 2.70 GB |
| 4 | Stock server clone over HTTP | `POST /v1/audio/speech`, `ref_audio` as a data URL, `wav` | **Pass.** `200`, 24 kHz 16-bit mono WAV. 4.1 s on the first call, 1.8 s warm |
| 5 | Stock server stream | Same, `response_format: "pcm"`, `stream: true` | **Pass.** `200`, raw PCM with no header, 303,360 bytes (6.3 s at 24 kHz), 1.86 s in total |
| 6 | Stock server reads a local path in `ref_audio` | `ref_audio: "/etc/hosts"` | **Fail for W1.** `200`, then the body ends with an error: the server opened the file |
| 7 | Stock server health route | `GET /health` | **Fail for W1.** `404` |
| 8 | 2 models in 1 server | Qwen3-TTS 1.7B Base and Kokoro loaded | RSS 5.2 GB |

Clean-up: the spike server is stopped. The spike scripts, the venv and the Kokoro weights are deleted. The Qwen3-TTS weights were in the Hugging Face cache before the spike, so they stay.

## Evidence: deploy and tunnel checks

Date: 2026-12-23. Cost: $0. Deploy clone `~/custom-models-mac`, merge commit `684ce5a` of PR #21.

| Gate | Check | Result |
|---|---|---|
| 5 | GitHub Actions run `local-mac` 51380938199 (event `push`) | **Pass.** The job installed the venv, downloaded the weights, started `tts-b`, ran the `test` hook (3.7 s of audio, 24 kHz mono; a file path in `ref_audio` got `400`), reloaded the gateway and wrote `deployed 684ce5a` |
| 5 | `local-mac/mac.py status` in the deploy clone | **Pass.** `stt-b` and `tts-b` running, health `200`. Gateway running, health `200`. `deployed-sha` is `684ce5a`. The tunnel row shows "not loaded", because the Mac runs its own system `cloudflared` daemon |
| 5 | Tunnel `GET /tts-b/health` | `200`, model `Qwen/Qwen3-TTS-12Hz-1.7B-Base` |
| 5 | Tunnel `POST /tts-b/v1/audio/speech`, clone, `wav` | `200`, `audio/wav`, 4.5 s of audio, 24 kHz mono, 1.8 s in total |
| 5 | Same, `stream: true`, `pcm` | `200`, `audio/pcm`, 4.5 s of audio, 1.6 s in total |
| 5 | Same, `ref_audio: "/etc/hosts"` | `400`, "ref_audio must be a data URL" |
| 5 | Same, no key or a wrong key | `401` from the Caddy gateway |
| 2 | The user listened to the tunnel WAV clip | **Pass** by the user decision. Limit: 1 clip from the Mac, no side-by-side compare with Modal |

Cloudflare blocks the default Python `urllib` user agent with `403` ("error code: 1010"). A script client must send its own `User-Agent` header.

## Sources

- [M1] `mlx-audio` README (model list, server): https://github.com/Blaizzy/mlx-audio
- [M2] `mlx-audio` 0.6.13 on PyPI: https://pypi.org/project/mlx-audio/
- [M3] `mlx-audio` server code (`mlx_audio/server.py`, read in version 0.6.13): https://github.com/Blaizzy/mlx-audio/blob/main/mlx_audio/server.py
- [M4] Qwen3-TTS in `mlx-audio` (clone only on Base models, streaming): https://github.com/Blaizzy/mlx-audio/tree/main/mlx_audio/tts/models/qwen3_tts
- [Q1] Qwen3-TTS technical report: https://arxiv.org/abs/2601.15621
- [Q2] `qwen-tts-cli` (MLX backend, about 6x faster than transformers): https://pypi.org/project/qwen-tts-cli/
- [K1] Kokoro-FastAPI README (native MPS with `start-gpu_mac.sh`): https://github.com/remsky/Kokoro-FastAPI
- [L1] Kokoro, XTTS and Chatterbox comparison (roundup, not verified): https://localaimaster.com/blog/kokoro-vs-xtts-vs-chatterbox
