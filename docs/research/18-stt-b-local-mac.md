# Research 18: STT-B on a MacBook, with live streaming and speakers, as a local run of the same engine

- Status: built on branch `stt-b-local-mac`; local gates 1 to 5, 6 (`kill -9`) and 7 (`127.0.0.1`) pass, gate 10 is accepted with a live latency of 1.41 s during a file job (limit 1.3 s, accepted by the user); gates 7, 8 and 9 pass through the Cloudflare tunnel, and gate 11 passes except its memory check; gate 6 (login) and the gate 11 memory peak are open (see [Evidence: build gates](#evidence-build-gates-on-the-m4-pro)). Design: [`../specs/2026-12-15-stt-b-local-mac-design.md`](../specs/2026-12-15-stt-b-local-mac-design.md) (approved). Spikes 1 to 5 ran on 2026-12-15 (see [Evidence](#evidence-spikes-1-to-5-on-the-m4-pro)). All questions are decided: A2 (faster-whisper on the CTranslate2 MPS backend), S1 (our engine, the device from the env), P1 (Pyannote on MPS), K1 (native Python virtual environment). L1 (launchd LaunchAgent, started at login), M3 (Cloudflare Tunnel straight to the Mac, the engine checks `LOCAL_API_KEY` from `.env` and adds CORS; no API Gateway, no CORS proxy). C2 (the tunnel is made by hand in the dashboard), G3 (live first, partials every 2 s on the Mac). A build card uses the decided options.
- Date: 2026-12-15.
- Cost of this research: $0 (web research and a code read, no run).

This page has the system design (today and target) and the decision for each question, with the options, a recommendation and the evidence.

## Need

A developer runs STT-B on the own MacBook, with no GPU cloud cost, and keeps the 2 functions that STT-B adds over a plain Whisper: live streaming and a speaker for each word. Requirement source: the STT-B contract ([`../../deployments/stt-b-whisper-turbo-fastapi/README.md`](../../deployments/stt-b-whisper-turbo-fastapi/README.md)) and research 16 ([`16-streaming-stt-websocket.md`](16-streaming-stt-websocket.md)).

| Need | Value |
|---|---|
| Machine | MacBook Pro, Apple M4 Pro, 24 GB unified memory, macOS |
| Memory | The models and the process use 8 GB or less, so the Mac stays usable |
| File transcription | Words with times and a speaker for each word, as `POST /v1beta/interactions` and `POST /v1/audio/transcriptions` |
| Live streaming | `WebSocket /v1/listen` with the same Deepgram-shaped `Results` (partials, finals, word times) |
| Live latency | First final about 1 s or less after a 3 s phrase (the same value as research 16) |
| File speed | 1 hour of audio in 10 min or less (real-time factor 6 or more) |
| Languages | The 99 Whisper languages, with auto-detect |
| Cost | $0 per hour |
| Reach from outside | Clients outside the Mac call the tunnel hostname with 1 predefined key from `.env` (`LOCAL_API_KEY`). No GCP part in the path |

Project rules that every option must keep:

- The local server listens on `127.0.0.1` only. The Mac opens no port: `cloudflared` connects out to Cloudflare.
- Exception for the local Mac run (question 6): the tunnel hostname is public, and clients call it without the API Gateway. Every route except `/health` and `/ping` needs `LOCAL_API_KEY`. The cloud deployments keep the rules "no public service" and "clients use the gateway only".
- The cloud deployment does not change. The CUDA image and the L4 settings stay the default.
- Reuse what exists: `whisper_engine` (live commit policy, LocalAgreement-2, live first, Deepgram-shaped results), `speech_engine` (HTTP app, speaker join, OpenAI route), and the Pyannote community-1 weights.
- Clients that use the gateway (UI, Meetily adapter) keep the same wire contract, so a client can point at the local URL for a test.

## System today

STT-B runs only on Modal (1 L4, 24 GB VRAM, 4 cores, 32 GiB RAM). The image is `linux/amd64` with CUDA 12.8. `RealModels` (`whisper_engine/models.py`) loads faster-whisper with `device="cuda"`, `compute_type="float16"` and moves Pyannote to `cuda`. On a Mac, this code fails at `torch.cuda.get_device_name(0)`.

### The STT-B engine and its model calls

```mermaid
flowchart LR
    subgraph app["whisper_engine process (1 Uvicorn worker)"]
        H["HTTP routes<br/>speech_engine.create_app"]
        L["WebSocket /v1/listen<br/>listen.py, live.py"]
        P["pipeline.py<br/>words + turns join"]
        RM["RealModels<br/>models.py"]
    end
    subgraph gpu["NVIDIA L4 (CUDA)"]
        W["faster-whisper<br/>turbo float16"]
        D["Pyannote<br/>community-1"]
    end
    H --> P
    P -->|"asr()"| RM
    P -->|"diarize()"| RM
    L -->|"live_asr()"| RM
    RM --> W
    RM --> D

    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class H,L,P,RM private
    class W,D cost
    style app fill:#f5f9ff,stroke:#2563eb
    style gpu fill:#fff5f5,stroke:#dc2626
```

- Only `RealModels` touches the hardware. The live commit policy, the speaker join and the routes call 3 methods: `asr()`, `live_asr()` and `diarize()`. The unit tests already use fake models for this interface.
- Memory on the L4: Whisper turbo `float16` uses about 2.0 to 2.7 GB of VRAM [W1]. Pyannote community-1 is about 30 MB of weights. Its run memory is about 0.5 to 1 GB (not verified).
- `live_asr()` needs a VAD (`vad_filter=True`). Without it, Whisper writes "Thank you." on silence (comment in `models.py`, measured on CPU with turbo `int8`).
- `/predict` and `/v1beta/interactions` read audio from `gs://`. `POST /v1/audio/transcriptions` takes a multipart upload and needs no bucket.

## Summary of the questions

| # | Question | Recommended option | Status |
|---|---|---|---|
| 1 | [Which Whisper runtime runs on the Mac?](#question-1-which-whisper-runtime-runs-on-the-mac) | A2. faster-whisper on the CTranslate2 MPS backend, `float16`, beam 5 | **Decided** |
| 2 | [Which stack gives live streaming and speakers?](#question-2-which-stack-gives-live-streaming-and-speakers) | S1. Our engine, the device from the env | **Decided** |
| 3 | [Where does Pyannote run?](#question-3-where-does-pyannote-run) | P1. PyTorch on MPS, CPU as fallback | **Decided** |
| 4 | [How is the local run packaged?](#question-4-how-is-the-local-run-packaged) | K1. Native Python virtual environment (comparison with Docker in question 4) | **Decided** |
| 5 | [How does the server keep running after a restart?](#question-5-how-does-the-server-keep-running-after-a-restart) | L1. launchd LaunchAgent, managed by `stt-b-local.py service` | **Decided** |
| 6 | [How do clients outside the Mac reach it?](#question-6-how-do-clients-outside-the-mac-reach-it) | M3. Cloudflare Tunnel straight to the engine, key check and CORS in the engine | **Decided** |
| 7 | [Who makes the Cloudflare parts?](#question-7-who-makes-the-cloudflare-parts) | C2. Tunnel made by hand in the Cloudflare dashboard | **Decided** |
| 8 | [How do live sessions and file jobs share the Mac GPU?](#question-8-how-do-live-sessions-and-file-jobs-share-the-mac-gpu) | G3. Live first, with a longer partial interval on the Mac | **Decided** |

## Target system

### Today and target in 1 table

| | Today (Modal) | Target (MacBook) |
|---|---|---|
| Whisper runtime | faster-whisper, CUDA, `float16`, beam 5 | The same, on the CTranslate2 MPS backend (option A2) |
| Pyannote device | `cuda` | `mps`, fallback `cpu` |
| VAD for live | faster-whisper Silero VAD | No change |
| Partials | Every 1 s | Every 2 s (`LIVE_PARTIAL_SECONDS=2`, question 8) |
| Process | Docker image, Modal | `uv` virtual environment, `python3 -m whisper_engine.main` |
| Address | Gateway, CORS proxy, Modal | `https://<tunnel hostname>` from outside, `http://127.0.0.1:8687` on the Mac. Both need `LOCAL_API_KEY` |
| Key check and CORS | CORS proxy (Cloud Run) | The engine itself (`whisper_engine/access.py`), only when `LOCAL_API_KEY` is set |
| Audio input | `gs://`, multipart, WebSocket | Multipart and WebSocket. `gs://` only with local gcloud credentials |
| Memory | L4 24 GB VRAM, 32 GiB RAM | About 3 to 5 GB of unified memory (not verified) |
| Cost | About $0.80 per hour on Modal L4 | $0 |

### The local path

```mermaid
flowchart LR
    C["Client on the Mac<br/>curl, UI dev, Meetily adapter"]
    subgraph app["whisper_engine process, 127.0.0.1"]
        R["Routes and /v1/listen<br/>no change"]
        MM["RealModels<br/>STT_DEVICE=mps"]
    end
    subgraph metal["M4 Pro: Metal GPU and CPU"]
        W["faster-whisper<br/>CTranslate2 MPS, float16"]
        D["Pyannote<br/>MPS"]
        V["Silero VAD<br/>CPU, in faster-whisper"]
    end
    C -->|"HTTP / WebSocket"| R
    R --> MM
    MM --> W
    MM --> D
    MM --> V

    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef local fill:#ecfdf5,stroke:#059669,color:#111
    class C,R,MM private
    class W,D,V local
    style app fill:#f5f9ff,stroke:#2563eb
    style metal fill:#f0fdf4,stroke:#059669
```

### The path from outside (question 6)

```mermaid
flowchart LR
    subgraph pub["Public"]
        C["Client<br/>Meetily, curl"]
        CF["Cloudflare edge<br/>tunnel hostname"]
    end
    subgraph mac["MacBook, no open port"]
        T["cloudflared<br/>LaunchAgent"]
        S["STT-B server 127.0.0.1:8687<br/>key check + CORS"]
    end
    C -->|"HTTPS or WSS + LOCAL_API_KEY"| CF
    T -.->|"outbound tunnel"| CF
    CF --> T
    T --> S

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef local fill:#ecfdf5,stroke:#059669,color:#111
    class C,CF public
    class T,S local
    style pub fill:#fffaf2,stroke:#d97706
    style mac fill:#f0fdf4,stroke:#059669
```

### A live session on the Mac

```mermaid
sequenceDiagram
    participant C as Client
    participant L as /v1/listen (no change)
    participant M as RealModels (STT_DEVICE=mps)
    participant W as faster-whisper (MPS, VAD on CPU)
    C->>L: WebSocket, 16 kHz PCM frames
    loop every 2 s (LIVE_PARTIAL_SECONDS)
        L->>M: live_asr(open audio)
        M->>W: transcribe(vad_filter, beam 5, word times)
        alt only silence
            W-->>M: no segments
        else speech
            W-->>M: segments with words
        end
        M-->>L: words, language
        L-->>C: Results (partial, or final by LocalAgreement-2)
    end
    C->>L: Finalize
    L->>M: live_asr(open audio)
    M-->>L: words
    L-->>C: Results (final)
```

### What the build changes

| Part | Change |
|---|---|
| `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/models.py` | `STT_DEVICE` (default `cuda`): the device of faster-whisper and of Pyannote, and the GPU name (`torch.cuda.get_device_name` only on `cuda`). `WHISPER_COMPUTE` (default `float16`). After each file job on `mps`, `torch.mps.empty_cache()` (gate 5). The cloud sets neither, so it does not change |
| `.../whisper_engine/live.py` | `PARTIAL_SECONDS` from `LIVE_PARTIAL_SECONDS` (default 1.0) (question 8) |
| `.../whisper_engine/main.py` | `AUDIO_BUCKET` gets a default, so a local run needs no bucket |
| `.../whisper_engine/requirements-mac.txt` | New. `-r requirements.txt` plus `torch==2.9.1` and `torchaudio==2.9.1` (the cloud gets them from the base image). `torchcodec` stays: it does not load with FFmpeg 9 and is not used |
| `.../whisper_engine/tests/test_logic.py`, `test_live.py` | 1 test each: the device and compute from the env with the defaults (`device_of`), and `LIVE_PARTIAL_SECONDS` |
| `scripts/stt-b-local.py` | New CLI, Python 3 stdlib, loads `.env` itself. Subcommands `doctor`, `install`, `start`, `test`, `uninstall` (see "Install on a Mac") |
| `scripts/tests/test_stt_b_local.py` | New. Tests of the `doctor` checks and of the plist text (keys, absolute paths, `PATH` with `/opt/homebrew/bin`) |
| `.gitignore` | Add `.local/` (virtual environment, weights, logs) |
| `deployments/stt-b-whisper-turbo-fastapi/README.md` | New section "Local Mac" with the commands below |
| `docs/scripts.md` | 1 row for `scripts/stt-b-local.py` |
| `.../whisper_engine/access.py` | New. 1 ASGI middleware, on only when `LOCAL_API_KEY` is set: the key check of the CORS proxy (`x-api-key`, `Authorization: Bearer`, `Authorization: Token` for the WebSocket, `hmac.compare_digest`, `401` with the same JSON body) for HTTP and WebSocket, except `GET /health`, `GET /ping` and `OPTIONS`. The same CORS headers as the proxy, added by the middleware itself (`*`, `GET, POST, OPTIONS`, `content-type, x-api-key, authorization`) |
| `.../whisper_engine/tests/test_main.py` | New class `AccessTest`. No key, a wrong key, each of the 3 key forms, `OPTIONS` with no key, `/health` with no key, a WebSocket with no key (closed) |
| `.../whisper_engine/main.py` | Also adds `access.py` when `LOCAL_API_KEY` is set. The cloud image does not set it, so the cloud path does not change |
| `scripts/stt-b-local.py` | Subcommands `start` and `tunnel run` load `.env` and start the server or `cloudflared`. The LaunchAgents call them, so no secret is in a plist. New subcommands `tunnel install`, `tunnel status`, `tunnel uninstall`. `doctor` fails when `LOCAL_API_KEY` is missing or shorter than 32 characters. `test` sends the key |
| `.env.example` | `LOCAL_API_KEY` (make it with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`) and `CLOUDFLARE_TUNNEL_TOKEN`. `hcp-sync.py` does not sync them: it syncs only the values that it names |
| `CLAUDE.md` | 1 bullet: the exception for the local Mac run (no gateway), and a pointer to it on the "no public services" line |
| `docs/scripts.md`, STT-B `README.md` | The new script and the section "Local Mac" with the tunnel steps and limits (100 s, 100 MB, Mac asleep) |
| Terraform, API Gateway, CORS proxy, Secret Manager, HCP, UI, `Dockerfile`, `requirements.txt` | No change |

### Install on a Mac

The commands and the steps are in 1 place: the section [Local Mac](../../deployments/stt-b-whisper-turbo-fastapi/README.md#local-mac) of the STT-B README. The CLI `scripts/stt-b-local.py` follows the repo rules: Python 3 stdlib, no shell script, and it loads `.env` itself. It calls `uv` for the Python environment, so the Mac needs no special Python version.

---

## Question 1: Which Whisper runtime runs on the Mac?

faster-whisper (CTranslate2) has no Metal backend, so on a Mac it runs only on the CPU. The other runtimes use the Metal GPU or the Neural Engine. The runtime must give word times, because the speaker join and LocalAgreement-2 need them.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **A2. faster-whisper on the CTranslate2 MPS backend** | The same library and model as the cloud. `device="mps"`, `compute_type="float16"`, beam 5. CTranslate2 4.9.1 has an MPS backend that it calls experimental | Measured: WER 10.59 %, the same as Modal. Whisper on the 16.5 min file in 91 s (86 s with VAD). Live decode 1.0 to 1.25 s with a fixed language. Built-in VAD, lazy segments, so the live-first gate works as in the cloud. The change is the device and the compute type | "Experimental" backend: a CTranslate2 upgrade can change it. Live decode slightly over the 1 s of gate 2 | **Yes** |
| A. faster-whisper on CPU, `int8` | The same library. `device="cpu"`, `compute_type="int8"` | Measured: WER 11.6 % with beam 5 | Measured: real-time factor 3.7 (268 s for Whisper alone on 16.5 min). Too slow for live | No |
| B. mlx-whisper on Metal | Apple MLX port of Whisper. `mlx-community/whisper-large-v3-turbo` [X1]. `transcribe(word_timestamps=True)` | The fastest Python option on Apple Silicon: 1.02 s on the same M4 clip [B1], 2x faster than whisper.cpp on long audio with turbo [B2]. Python, so it fits our engine | No built-in VAD (use the Silero VAD of faster-whisper on the CPU). Gives a full result, not lazy segments, so the "live first" pause per segment does not apply. 2 MLX decodes on 2 threads at the same time are not verified, so a lock is safer. Measured: no beam search (`NotImplementedError`). Greedy decode loops (1 phrase 11 times) and drops 28 s of speech: WER 18.5 %; 14.6 % without previous text; 13.6 % with VAD, against 10.6 % on Modal. Faster live decode: 0.8 to 0.9 s | Live only |
| C. whisper.cpp with Metal and Core ML | C++ server or Python binding (`pywhispercpp`). `ggml-large-v3-turbo` | Fast (1.23 s on the M4 clip [B1]). Small memory with `q5_0`. Has a stream tool and a server | No Pyannote. Our engine would call it over HTTP or a binding with fewer word options. 2x slower than MLX on long audio [B2] | Partly |
| D. WhisperKit (Swift, Core ML, Neural Engine) | Argmax open-source SDK. Local server with the OpenAI audio API and SSE [K1] | Runs on the Neural Engine, low power. SpeakerKit gives Pyannote-based speakers in Swift [K2] | Swift, not Python. The open-source server has no speakers and no full-duplex streaming; that is the paid Pro server [K1]. A second engine to keep | No |
| E. Another model: Parakeet or Voxtral Realtime (mlx-audio, FluidAudio) | mlx-audio has a WebSocket realtime route and Voxtral Realtime 4B [A1]. FluidAudio has Parakeet streaming on Core ML [F1] | Made for streaming | Not Whisper: other words, other languages (Parakeet v3: 25 European languages [A1]). Results differ from the cloud STT-B | No |
| F. llama.cpp with an audio model | `llama-server` audio input through `mtmd` (Voxtral Mini) [L1] | 1 tool for LLM and audio | The docs call audio "highly experimental" [L1]. No Whisper, no word times, no speakers | No |

### Decision: option A2

**Status: decided. Whisper on the Mac is faster-whisper on the CTranslate2 MPS backend, `float16`, beam 5 (option A2).**

Why:

- A2 gives the same words as the cloud (WER 10.59 % on both), because it is the same library, model and beam search.
- It is fast enough for files (gate 1) and close to gate 2 for live.
- The build change is smaller than B: the device and the compute type in `RealModels`, no new Whisper code, no second VAD path.
- B is faster for live (0.8 to 0.9 s), but loses about 3 points of WER, because mlx-whisper has no beam search. A second runtime only for live is possible, but it doubles the Whisper code and memory.
- A lost on speed. It stays the only Whisper runtime inside a container on a Mac (question 4, option K2).
- C and D are good engines, but they bring a second language or a second server, and none gives speakers together with our contract.
- Measured speed on this Mac is not known. Gate 1 measures it.

---

## Question 2: Which stack gives live streaming and speakers?

The value of STT-B is the live commit policy and the speaker for each word. A local stack must give both with the same wire contract, or the clients need a second adapter.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **S1. Our engine, the device from the env** | `whisper_engine` without change. `RealModels` takes the device from `STT_DEVICE` (question 1, option A2) | Same routes, same Deepgram-shaped `Results`, same speaker join as the cloud. Unit tests cover the logic already. Local results compare with Modal results 1 to 1 | We keep the Mac class. Live first works per call, not per segment (question 1, option B) | **Yes** |
| S2. WhisperLiveKit | Open-source server: SimulStreaming or LocalAgreement, mlx-whisper backend on macOS, diarization with Sortformer or diart [WL1] | Ready to use. Streaming and speakers in 1 package | Other wire protocol. Sortformer needs NVIDIA NeMo, and the docs show only a CUDA install [WL1]. diart is "not recommended" by the project [WL1]. No Mac proof for speakers | Partly |
| S3. FluidAudio or Argmax SDK (Swift) | A Swift app: streaming ASR plus streaming diarization (Sortformer on Core ML) [F1] [F2] | Neural Engine, low power, streaming speakers | Swift app, not our engine. Parakeet, not Whisper. A full rewrite | No |
| S4. mlx-audio server | `/v1/realtime` and `/v1/audio/transcriptions/realtime` WebSocket [A1] | Ready OpenAI-style realtime | No speakers. Default PCM rate 24 kHz [A1]. Other protocol | No |

### Decision: option S1

**Status: decided. The local stack is our engine, with the device from the env (option S1).**

Why:

- Only S1 keeps the contract that the UI, Swagger and the Meetily adapter use, so a local test proves the same code that runs on Modal.
- The change is small, because only `RealModels` touches the hardware. With option A2, it is the device and the compute type.
- S2 is the best ready tool if somebody wants a demo with no code. Its speaker part on a Mac is not proven.

---

## Question 3: Where does Pyannote run?

Pyannote community-1 is PyTorch. PyTorch on macOS has the MPS backend for the Metal GPU.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **P1. PyTorch on MPS** | `pipeline.to(torch.device("mps"))` | Same weights and same speakers as the cloud. About 24x real time on an M4 Pro in 1 third-party test [P2] | Some PyTorch operations have no MPS kernel (not verified for community-1). Set `PYTORCH_ENABLE_MPS_FALLBACK=1` | **Yes** |
| P2. PyTorch on CPU | `pipeline.to("cpu")` | Always works | Slower. On an M4 CPU, the segmentation step had a real-time factor of 1.84 at stride 1 [P1] | Fallback |
| P3. Core ML port of community-1 | Converted model on CPU and Neural Engine [P3], or a Rust port [P2] | Very fast (529x in the Rust port [P2]) | Third-party ports. Not our pipeline code. Speaker embeddings for the speaker library (`embed()`) not verified | No |

### Decision: option P1, with P2 as fallback

**Status: decided. Pyannote runs on MPS, with the CPU as fallback (option P1).**

Why:

- P1 keeps the exact pipeline of the cloud, so speakers match.
- Pyannote runs once per file, after Whisper. It is not in the live path, so its speed matters less than Whisper speed.

---

## Question 4: How is the local run packaged?

The cloud runs a Docker image. On a Mac, a container has no Metal access. So the packaging decides if the decisions of questions 1 and 3 (faster-whisper and Pyannote on MPS) can work at all.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **K1. Native Python virtual environment** | `uv` environment from `requirements-mac.txt`, started by a stdlib script | Full Metal and MPS access. Fast start. No image build | Not the same OS as the cloud. A second requirements file | **Yes** |
| K2. Docker Desktop, `linux/arm64` image | A CPU-only image (no CUDA base) | Same OS as the cloud | Docker has no Metal passthrough for containers [DK1]. CPU only, so option A speed. The current image is `amd64` CUDA, so it needs a second Dockerfile | No |
| K3. Podman with libkrun and Vulkan | GPU through virtio-gpu, Vulkan, MoltenVK [PD1] | Some GPU in a container | Vulkan compute only [PD1]. PyTorch, MLX and CTranslate2 do not use Vulkan here. It helps llama.cpp, not this stack | No |
| K4. Docker Model Runner | Docker runs models on the host (llama.cpp, vllm-metal) [DK1] | Docker commands | LLM runners. No Whisper or speaker pipeline found [DK1] | No |

### Native run against Docker, with the decisions of questions 1 to 3

K2 is the realistic Docker option: K3 and K4 do not run this stack (table above). The `amd64` CUDA image of the cloud also runs on the Mac only in emulation, on the CPU, so it is not in the table.

| | K1. Native Python virtual environment | K2. Docker Desktop, `linux/arm64`, CPU |
|---|---|---|
| Whisper runtime (question 1) | A2. faster-whisper on MPS, as decided | A. faster-whisper on the CPU: Linux in a container has no MPS |
| Pyannote (question 3) | P1. MPS, as decided | P2. CPU only |
| Our engine (question 2) | S1, no change | S1, no change |
| New code | Env switches in `models.py` and `live.py`, `requirements-mac.txt`, `scripts/stt-b-local.py` | An env switch in `models.py` (`cpu`, `int8`), `Dockerfile.cpu`, a run script |
| File speed | Measured: Whisper 91 s and Pyannote 35 s on 16.5 min (real-time factor 7.8) | Measured on the host CPU (a container is not faster): Whisper 268 s, Pyannote 801 s (real-time factor 0.9) |
| Live latency (about 1 s) | Measured: 1.0 to 1.25 s per decode | Not likely. Each live decode runs Whisper again on the open audio, on the CPU |
| Memory | Only the process, about 3 to 5 GB (not verified) | The process plus the Docker Desktop VM, which keeps its memory limit while it runs |
| Same code as the cloud | The same code and library. Only the device differs | Same library as the cloud (faster-whisper), on the CPU. Same OS (Linux) |
| Start | Seconds after the first setup | Image build first (the cloud build takes about 3.5 min in Docker [STT-B README]), then seconds |
| Isolation | Packages in `.venv`, the process on the host | Full container. Nothing installed on the host but Docker |
| Network | Bind to `127.0.0.1` | Publish only `127.0.0.1:8080:8080` |
| Secrets | `HF_TOKEN` from `.env` (the script loads it) | `HF_TOKEN` only at the weights step, not in the image |
| Upkeep | 1 more requirements file for macOS | 1 more Dockerfile for CPU |

### Decision: option K1

**Status: decided. The local run is a native Python virtual environment (option K1).**

Why:

- Only K1 keeps the decisions of questions 1 and 3. K2 forces the rejected options A (Whisper on the CPU) and P2 (Pyannote on the CPU).
- Only a native process gets the Metal GPU on a Mac.
- The engine is pure Python with pinned packages, so a virtual environment is enough.
- The script follows the repo rule: Python 3 stdlib, in `scripts/`, loads `.env` itself (for `HF_TOKEN`).

---

## Question 5: How does the server keep running after a restart?

The server must start again after a restart of the Mac and after a crash, with no command from the user. It needs the Metal GPU, so it runs as a native process (question 4, option K1). On macOS, launchd starts and watches such processes.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **L1. launchd LaunchAgent (user)** | A plist in `~/Library/LaunchAgents` with `RunAtLoad` and `KeepAlive`. `stt-b-local.py service install` writes and loads it | No root. Runs in the user session, as the `start` command does, so Metal and the files of the user work as in the test. Starts again after a crash (`ThrottleInterval` 10 s) | Starts at login, not at boot. With automatic login on, this is the same as boot | **Yes** |
| L2. launchd LaunchDaemon (system) | A plist in `/Library/LaunchDaemons` with `UserName`, loaded with `sudo` | Starts at boot, before any login | Needs `sudo` to install and change. Metal access of the MPS backends before login is not verified | Only if the server must run with nobody logged in |
| L3. Docker with `--restart unless-stopped` | The container starts again with Docker Desktop | 1 Docker flag | No Metal (question 4). Docker Desktop must start at login too | No |
| L4. `brew services` | Homebrew writes a LaunchAgent for a formula | Known commands | Needs a Homebrew formula for this repo. The result is L1 with more parts | No |
| L5. Manual `start` in a terminal | The user runs `start` after each login | No new code | Does not meet the need | No |

Facts that the plist must handle (L1 and L2):

- launchd gives a minimal `PATH`. The plist sets `PATH` with `/opt/homebrew/bin`, because the engine runs `ffmpeg`.
- The plist holds absolute paths to the repo. After the repo moves, run `service install` again.
- No secret in the plist. The server runs with `HF_HUB_OFFLINE=1` and needs no `HF_TOKEN`.
- A repo under `~/Documents`, `~/Desktop` or `~/Downloads` needs a macOS privacy approval for a launchd job (not verified for this setup). Keep the repo in another folder, for example `~/dev`.
- macOS shows a "Background item added" message. If the user turns the item off in System Settings, Login Items, launchd does not start it.
- The server stops while the Mac sleeps and continues after wake. It keeps the models in memory (about 3 to 5 GB, not verified) all the time. The scale-to-zero rule of the cloud does not apply to this local process.

### Decision: option L1

**Status: decided. The server runs as a launchd LaunchAgent and starts at user login (option L1).**

Why:

- L1 meets the need with no root, and runs the process the same way as the tested `start` command.
- L2 is needed only for a Mac that runs with nobody logged in. Automatic login with L1 gives the same result with less risk.
- L3 and L4 lose the GPU or add parts with no gain.

---

## Question 6: How do clients outside the Mac reach it?

The user exposes the Mac server with Cloudflare Tunnel and wants as few external parts as possible: no API Gateway, no CORS proxy, 1 predefined key in `.env` for all clients. In the cloud, the CORS proxy does 2 things that a direct path still needs: it checks the key and it adds the CORS headers. The other proxy work (platform tokens, the Modal 303, the 429 cold start, the platform prefix) has no use on the Mac.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| M1. Platform `mac` behind the gateway | Gateway, CORS proxy, tunnel hostname locked with Cloudflare Access, Mac. The proxy adds the Access token | Keeps the cloud rules. Same gateway URL and key | Depends on API Gateway, Cloud Run, Secret Manager, HCP and a Terraform apply for each change. A new platform adapter and a proxy change | No |
| M2. Direct tunnel hostname with Cloudflare Access | Clients send an Access service token [CF2] | No code | Cloudflare makes the token, so the key is not the predefined `.env` value. A browser preflight (`OPTIONS`) has no token and needs an extra Access setting (not verified) | No |
| **M3. Direct tunnel hostname, key check and CORS in the engine** | A small middleware in the engine does what the proxy does: the same 3 key forms and the same CORS headers. The key is `LOCAL_API_KEY` from `.env` | 0 GCP parts in the path. 1 predefined key for all clients. The same key forms as the gateway path, so clients change only the URL and the key. Works the same on `127.0.0.1`. Unit tests in the engine | The hostname is public, protected by 1 key: a leaked key lets anyone use the Mac until the key changes. An exception to 2 project rules for the local run | **Yes** |
| M4. Direct tunnel hostname, key check in a Cloudflare WAF rule | A custom rule blocks requests without the right `x-api-key` | No engine code | The key is in the dashboard, not in `.env`. Extra rules for `OPTIONS` and the `Authorization: Token` form. No check on `127.0.0.1`. CORS still needs the engine | No |

Facts for M3:

- The middleware is on only when `LOCAL_API_KEY` is set. The cloud image does not set it, so Modal, Vertex AI and Runpod keep the proxy check.
- `/health` and `/ping` need no key, so `service status` and monitors work. They give no model data.
- To change the key: edit `.env`, then `./scripts/stt-b-local.py service restart`.
- The cloud gateway key is a key that Google makes, so it cannot be the `.env` value (not verified). A client that uses both the cloud and the Mac keeps 2 keys.
- Cloudflare Tunnel carries WebSockets, so `wss://<tunnel hostname>/v1/listen` works [CF1].
- On the Free, Pro and Business plans, Cloudflare answers `524` when the origin sends no answer headers in about 100 s [CF3]. One Cloudflare page says 120 s (not verified). The file routes answer only at the end, so long files can fail through the tunnel. Long files stay on Modal, or the client calls `127.0.0.1` on the Mac.
- The upload limit is 100 MB on the Free and Pro plans [CF3]. A 16 kHz mono WAV of 1 hour is about 115 MB, so send a compressed format (mp3, m4a, opus).
- `cloudflared service install` without `sudo` makes a LaunchAgent that starts at login [CF4]. `stt-b-local.py tunnel install` writes its own LaunchAgent, so the CLI manages the server and the tunnel the same way, and no token is in a plist.
- While the Mac sleeps or is logged out, Cloudflare answers with an error (`530` or `502`, not verified).
- The deployed test UI lists only gateway URLs, so it does not show the Mac.

### Decision: option M3

**Status: decided. Clients reach the Mac through Cloudflare Tunnel with no API Gateway and no CORS proxy. The engine checks `LOCAL_API_KEY` from `.env` and adds CORS (option M3).**

Why:

- M3 has the fewest external parts: Cloudflare Tunnel only.
- It keeps the 2 useful functions of the proxy, the key check and CORS, in about 30 lines that unit tests cover.
- Clients use the same key forms as on the gateway path, so only the URL and the key change.
- M1 lost on dependencies, M2 and M4 because the key is not the `.env` value.

---

## Question 7: Who makes the Cloudflare parts?

M3 needs 1 tunnel with 1 public hostname on a Cloudflare zone. No Access app and no Secret Manager secret.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| C1. Terraform `cloudflare` provider | An apply makes the tunnel and the DNS record | Infra in code | A new provider, a Cloudflare API token, an HCP workspace or a local state for 1 tunnel | No |
| **C2. Tunnel made by hand in the Cloudflare dashboard** | The user makes the tunnel and the hostname, and puts the tunnel token in `.env` | No new provider, no cloud state | 1 manual step. The README lists it | **Yes** |

### Decision: option C2

**Status: decided. The tunnel is made by hand in the Cloudflare dashboard (option C2).**

Why:

- 1 tunnel with 1 hostname does not need a provider and a state.
- The README step can be done again on a new Mac.

---

## Question 8: How do live sessions and file jobs share the Mac GPU?

The engine runs live first (research 16, question 7): a file job waits at its next Whisper segment or Pyannote batch while a live decode runs. On the L4, a live decode takes about 0.3 s, so a file job gets most of the GPU. On the Mac, a live decode takes about 1.2 s, and the live path asks for 1 partial each second (`PARTIAL_SECONDS = 1.0`). In spike 4, a file job did not finish in 10 min while a live session ran (alone: about 127 s).

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| G1. Live first, as in the cloud | No change | No code | File jobs starve while a live session runs | No |
| G2. 1 job type at a time | While a live session is open, a file job gets `503` with `Retry-After` | Clear for the client | A file job fails during each meeting. Meetily batch STT fails during a live session | No |
| **G3. Live first, longer partial interval on the Mac** | `PARTIAL_SECONDS` from the env var `LIVE_PARTIAL_SECONDS`, 2.0 on the Mac. Finals do not change: they come at `Finalize` | About 40 % of the GPU stays for file jobs (estimate). 1 line in `live.py` and 1 env var | Partials come every 2 s, not every 1 s. A file job during a live session is slower, about 5 min for 16.5 min of audio (not verified) | **Yes** |
| G4. File jobs to Modal | The client sends file jobs to the cloud | The Mac does only live | 2 base URLs and 2 keys in the client | No |

### Decision: option G3

**Status: decided. The Mac keeps live first, with 1 partial every 2 s (`LIVE_PARTIAL_SECONDS=2`) (option G3).**

Why:

- Live stays first, and file jobs still finish.
- The cloud keeps `PARTIAL_SECONDS = 1.0` (no env var set).
- Gate 10 measures the file job time during a live session with the new interval.

---

## Cost of a local run

Assumptions: the MacBook exists. Modal L4 is about $0.80 per hour (STT-B README, 2026-11-30). A local run calls no GCP or Modal resource. A run with a `gs://` audio path reads from the bucket with local gcloud credentials (cents per GB, not counted).

| Part | Per hour of use |
|---|---|
| GPU platform | $0 |
| Gateway, CORS proxy | $0 (not used) |
| Weights download (1 time, about 1.7 GB) | $0 |
| Cloudflare Tunnel | $0 (not verified) |
| **Total** | **about $0** |

| Exception or alternative | Cost |
|---|---|
| The same test on Modal L4 | About $0.80 per hour, plus about $0.13 for each cold start (estimate) |

Local runs remove the GPU cost from development and from UI tests with real models.

## Consequences

Good:

- Developers test the live mode and speakers with real models at $0.
- Only 1 class is new. The routes, the live policy and the speaker join are the same code as on Modal.
- Memory is small: about 3 to 5 GB of the 24 GB (not verified).

Bad:

- Local words can differ a little from the cloud words (the MPS backend of CTranslate2 is experimental). Spike 2 gave the same WER as Modal (10.59 %).
- A second requirements file and a few env switches to keep.
- No test on the real Mac runtime in CI (the repo has no CI). The gates are manual.
- The tunnel hostname is public and protected by 1 key. Keep the key long (32 characters or more) and change it when it leaks.
- Long file jobs through the tunnel can fail at the Cloudflare limit of about 100 s.

## Gates before the build

| Gate | Pass rule |
|---|---|
| 1. File speed, faster-whisper on MPS with word times, on the M4 Pro | 16.5 min Zoom file in 165 s or less (real-time factor 6 or more) |
| 2. Live latency through `/v1/listen` on `127.0.0.1` | `latency_p50` 1.3 s or less with `deployments/stt-b-whisper-turbo-fastapi/tools/listen_client.py` (spike 3: 1.0 to 1.25 s per decode with option A2) |
| 3. Pyannote on MPS | Same speaker count and turns as CPU on `two.wav`, no MPS error |
| 4. Quality against Modal | Word error rate on `two.wav` and the Zoom file within 1 point of the Modal result |
| 5. Memory | Process peak 8 GB or less (Activity Monitor or `/usr/bin/time -l`) |
| 6. Restart | After a Mac restart and login, `service status` shows the process and `/health` answers. After `kill -9` of the process, launchd starts it again in 30 s or less |
| 7. Key lock | Through the tunnel hostname: no key or a wrong key gets `401`, each of the 3 key forms gets `200`, `OPTIONS` gets the CORS headers with no key, `/health` answers with no key |
| 8. Live through the tunnel | `deployments/stt-b-whisper-turbo-fastapi/tools/listen_client.py --url wss://<tunnel hostname>/v1/listen` with the key gets `Status ready` and finals. The connection stays open through 5 min of silence with `KeepAlive` every 30 s |
| 10. File job during live | With `PARTIAL_SECONDS=2`, live latency stays within gate 2 while a file job runs, and the file job of 16.5 min finishes in 3 min or less after the live session ends Accepted on 2026-12-16: a live `latency_p50` of 1.41 s while a file job runs |
| 9. Cloudflare limit | A file job of 10 min audio through the tunnel answers before 100 s, or the README states the longest file that passes |
| 11. Live speakers on MPS | `/v1/listen/speakers` (Nemotron 3 Diarization, research 17) gives speakers on the Mac with no MPS error, live latency within gate 2, and the gate 5 memory peak with Nemotron loaded stays at 8 GB or less |

### Spike before the build

Spikes 1 to 5 ran on 2026-12-15 (see [Evidence](#evidence-spikes-1-to-5-on-the-m4-pro)). 3 spikes are open. They do not change the runtime decisions, so the build can start first and run them as gates. Gates 6 and 7 (launchd restart, key lock) need the built code and unit tests, not a spike.

| Order | Spike | Gates | If it fails |
|---|---|---|---|
| 6 | Peak memory of 1 file job and 1 live session in 1 process with option A2, with `torch.mps.empty_cache()` after the file job | 5 | Unload Pyannote between file jobs |
| 7 | Quick tunnel (`cloudflared tunnel --url`, no account) to a throwaway FastAPI app with a key check: a WebSocket echo with timing, a POST that answers after 110 s, a 100 MB upload | 8, 9 | Document the limits. Long files go to Modal or `127.0.0.1` |
| 8 | A LaunchAgent that runs a 5 s faster-whisper decode on MPS at login: Metal works, `ffmpeg` is on `PATH` | 6 | A different launchd session type (not likely) |

Warning: a quick tunnel makes a public URL at once. In spike 7, run only the throwaway app with its key check, and stop the tunnel after the test.

## Evidence: spikes 1 to 5 on the M4 Pro

Date: 2026-12-15. MacBook Pro M4 Pro, 24 GB, macOS. $0 (local only). Data: the Zoom meeting (16.5 min, 5 speakers in the reference) and `two.wav` from the files bucket, Pyannote weights from the STT-A copy in GCS. Scores: the repo scoring code (`stt_api.evaluation.scoring.score`) against the same reference as the stored Modal STT-B version `20261130T223510Z-d4a8` (WER 10.59 %, cpWER 13.37 %, DER 9.9 %, asr 28.8 s, diarize 35.4 s on the L4). The spikes ran the real `whisper_engine.pipeline.transcribe` and `RealModels` code. The only change was `device="mps"` in place of `cuda` (a subclass), which is the planned env switch of the build. `PYTHONPATH` held `speech_engine`, `whisper_engine` and `stt_api`. The throwaway spike scripts are deleted; this section keeps their results.

Setup:

- Whisper weights: `dropbox-dash/faster-whisper-large-v3-turbo` at revision `0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf` (the revision of the STT-B image), 4 min download with no HF token. Pyannote weights: `gs://<project_id>-models/stt-a-qwen3-asr-diar/pyannote`. Copy large files 1 at a time: `gcloud storage cp` with several files skipped `embedding/pytorch_model.bin`.
- Python 3.12 (uv), torch 2.9.1, torchaudio 2.9.1, pyannote.audio 4.1.1, faster-whisper 1.2.1, CTranslate2 4.9.1, mlx 0.32.5, mlx-whisper 0.4.3, the rest of `requirements.txt`. Homebrew FFmpeg 9.0.2.

| # | Fact | Test | Result |
|---|---|---|---|
| 1 | 1 environment holds all packages | `uv pip install -r requirements.txt torch torchaudio mlx-whisper`, then import of all parts and the engine modules | **Pass.** 25 s install, 1.3 GB venv. MPS and the MLX GPU are available. `torchcodec` 0.8.1 does not load (FFmpeg 9 is newer than its versions 4 to 8). The engine does not use it: Pyannote gets a waveform. Pyannote shows only a warning |
| 2 | mlx-whisper turbo, word times, the Zoom file | Full pipeline with Pyannote on MPS | **Speed pass, quality fail.** 95.6 s in total (asr 59.5 s, diarize 35.4 s), real-time factor 10.3. WER 18.5 %, cpWER 20.4 %, DER 13.1 %. 1 phrase 11 times, 28 s of speech with no words. No beam search in mlx-whisper |
| 2 | mlx-whisper fixes | Whisper only | No previous text: WER 14.6 %, 37.5 s. VAD path: WER 13.6 %, 37.7 s |
| 2 | faster-whisper on the CPU | Whisper only, `int8`, beam 5 | WER 11.6 %, 268 s (real-time factor 3.7) |
| 2 | **faster-whisper on the CTranslate2 MPS backend** | Whisper only, beam 5 | **Pass.** `float16`: WER 10.59 %, 91.3 s. `int8_float16`: WER 10.59 %, 89.6 s. `float16` with VAD: WER 9.9 %, 85.5 s. With Pyannote (35 s) about 127 s for the file, real-time factor 7.8 (gate 1: 165 s or less) |
| 3 | Live decode time | `live_asr` on 7 to 25 clips per length, language fixed (`en`), as after `DETECT_SECONDS` | faster-whisper MPS beam 5: 0.98 s (1 to 3 s of audio), 1.04 s (6 s), 1.14 to 1.25 s (8 to 12 s), 1.32 s (20 s), 2.39 s (30 s). mlx-whisper: 0.76 to 0.90 s (1 to 12 s), 1.10 s (30 s). Gate 2 (1 s): mlx passes, faster-whisper is 0.1 to 0.25 s over |
| 3 | Live decode with auto-detect | The same, `language=None` | faster-whisper about 2.0 s, mlx about 1.3 s: language detection runs the encoder again. Greedy (beam 1) does not help: 1.9 to 2.1 s |
| 4 | Live and file job in 1 process | Real `RealModels` code (live-first gate, `num_workers=2`), device `mps`, 1 live decode per second during the Zoom file job | **No crash, no hang** (stack dumps at 6 and 12 min: the file thread in Whisper, then waiting at the gate in Pyannote). Live decodes during the file job: median 1.85 s, 90th percentile 3.7 s, max 8.3 s. **The file job did not finish in 10 min**: the gate was held almost all the time. Stopped by hand. See question 8 |
| 4 | Solo decode in the spike 4 process | 25 clips before the file job | Median 2.4 s. The same clips in a new process: 1.14 s (with `num_workers=2` and Pyannote loaded) and 1.25 s through `RealModels.live_asr`. Cause not found; thermal throttling after about 40 min of GPU load is possible (not verified) |
| 5 | Pyannote on MPS against the CPU | `diarize()` and `embed()` of the STT-A code on the Zoom file | **Pass.** MPS 35.3 s, CPU 801.1 s. Same result: 4 speakers, 272 turns, 767.5 s of speech, DER 0.0 between the 2. `embed()` works on MPS, cosine 1.0 against the CPU |
| 6 | Memory (partial) | The mlx-whisper run of spike 2 | Process RSS 2.5 GB, MLX peak 2.9 GB, but the torch MPS driver held 10.5 GB after Pyannote. Gate 5 needs a full run with option A2 and `torch.mps.empty_cache()` after each file job |

Clean-up: no cloud resource made. The spike scripts are deleted. The local data, weights and venv in `.local/stt-b-spike/` are deleted.

## Evidence: build gates on the M4 Pro

Date: 2026-12-16. MacBook Pro M4 Pro, 24 GB. $0 (local only). The built code ran as the LaunchAgent `com.custom-models.stt-b-local` on `127.0.0.1:8080` (`STT_DEVICE=mps`, `WHISPER_COMPUTE=float16`, `LIVE_PARTIAL_SECONDS=2`). File jobs used `POST /v1beta/interactions` (verbatim, speakers, word times). Live sessions used `deployments/stt-b-whisper-turbo-fastapi/tools/listen_client.py --gate 3 --language en`. Scores: the repo scoring code against the same references as the spikes. Baselines: Modal STT-B versions `20261130T223510Z-d4a8` (Zoom) and `20261202T074559Z-5f70` (`two.wav`). The stored `two.wav` reference has the times and the speaker in the text, so the scores below use a clean copy (speaker and text only). The throwaway measurement scripts are deleted.

| Gate | Test | Result |
|---|---|---|
| 1 | Zoom file (988.9 s) through the server | **Pass.** 125.0 s: asr 89.8 s, diarize 34.4 s, decode 0.6 s. Real-time factor 7.9 (limit: 165 s) |
| 2 | Live, 3 min of the Zoom audio (from 60 s) at real time; `two.wav` | **Pass.** 36 finals: `latency_p50` 1.03 s, p90 1.46 s, max 1.81 s. `two.wav`: 1 final, 1.17 s |
| 3 | Pyannote on `two.wav`, MPS and CPU, the weights of the build; the server log | **Pass.** Both: 2 speakers, 3 turns, the same times (difference 0.00 s). MPS 1.35 s, CPU 0.75 s. Log: only the known `torchcodec` warning and the CTranslate2 "MPS backend is experimental" warning |
| 4 | WER, cpWER and DER against Modal | **Pass.** Zoom: WER 10.44 % (Modal 10.59 %), cpWER 12.68 % (13.37 %), DER 10.3 % (9.9 %), 4 speakers found (5 in the reference). `two.wav`: WER 2.70 % and cpWER 2.70 %, the same as Modal |
| 5 | `footprint -p <pid>` of the server process after 3 file jobs (2 Zoom) and 3 live sessions | **Pass.** `phys_footprint_peak` 7,368 MB (limit: 8 GB), reached in the first Zoom job. 2.8 to 3.2 GB between jobs |
| 6 | `kill -9` of the server process, then `service status` and `/health` | **Pass.** New process after 0.7 s, `/health` `200` after 6.1 s (model load included; the first start after install took about 65 s). Logout and login: open |
| 7 | Key lock on `127.0.0.1`; `AccessTest` (8 unit tests) | **Pass.** No key or a wrong key: `401` with the CORS headers. The 3 key forms: `400` for an empty body (past the lock). `OPTIONS`: `204` with the CORS headers. `/health`, `/ping`: `200`. WebSocket with no key or a wrong key: `403` on the handshake, with the key: `Status ready`. The tunnel part: open |
| 10 | 10 min live session at real time, the Zoom file job from second 10 | **Accepted (latency over the limit).** The file job took 189.7 s (asr 134.6 s, diarize 54.3 s) and ended 401 s before the live session ended: this part passes. **Accepted** (1.41 s, decided 2026-12-16). Live during the file job: 37 finals, `latency_p50` 1.41 s, p90 2.12 s, max 2.39 s (limit: p50 1.3 s). After the file job: 80 finals, p50 1.00 s |
| 7, 8, 9, 11 | Through the Cloudflare tunnel, from another network (2026-12-16) | **Pass.** Key lock as on `127.0.0.1`. Live: final 1.05 s (`/v1/listen`) and 1.28 s (`/v1/listen/speakers`, speakers 0 and 1 on 2 voices). The connection stayed open through 5 min of silence with `KeepAlive` every 30 s. A 10 min file with `diarize=true` answered in 50 s (limit about 100 s). Gate 11: the memory peak with Nemotron is not measured |
| Install | `install` with the marker removed and 1 small Pyannote file deleted | Lists the GCS Pyannote folder, copies only the missing file, skips the rest and writes `.install-complete`. The output shows `<project>` in place of the project ID. A run with the marker prints a skip line |

## Sources

- [W1] Runpod, best GPU for Whisper (VRAM figures): https://www.runpod.io/articles/guides/best-gpu-for-whisper
- [B1] mac-whisper-speedtest (M4 MacBook Pro 24 GB, short clip): https://github.com/anvanvan/mac-whisper-speedtest
- [B2] Bill Mill, mlx_whisper against whisper.cpp benchmark (2026): https://notes.billmill.org/dev_blog/2026/01/updated_my_mlx_whisper_vs._whisper.cpp_benchmark.html
- [X1] mlx-community/whisper-large-v3-turbo: https://huggingface.co/mlx-community/whisper-large-v3-turbo
- [K1] WhisperKit local server: https://mintlify.wiki/argmaxinc/WhisperKit/advanced/local-server
- [K2] Argmax SpeakerKit: https://www.argmaxinc.com/blog/speakerkit
- [A1] mlx-audio web UI and API server: https://blaizzy.github.io/mlx-audio/guides/web-ui-api-server/
- [F1] FluidAudio: https://github.com/FluidInference/FluidAudio
- [F2] Streaming Sortformer on Core ML: https://huggingface.co/FluidInference/diar-streaming-sortformer-coreml
- [L1] llama.cpp multimodal (audio input): https://github.com/ggml-org/llama.cpp/blob/master/docs/multimodal.md
- [WL1] WhisperLiveKit README: https://raw.githubusercontent.com/QuentinFuxa/WhisperLiveKit/main/README.md
- [P1] Diarization stride test on Apple M4 (arXiv 2606.08505): https://arxiv.org/html/2606.08505
- [P2] speakrs README (Pyannote community-1 on MPS and Core ML, M4 Pro): https://docs.rs/crate/speakrs/0.4.1/source/README.md
- [P3] Pyannote community-1 Core ML port: https://huggingface.co/aufklarer/Pyannote-Community-1-CoreML
- [DK1] Docker Model Runner with vllm-metal on macOS: https://www.docker.com/blog/docker-model-runner-vllm-metal-macos/
- [PD1] Podman Desktop GPU container access: https://podman-desktop.io/docs/podman/gpu
- [CF1] Cloudflare, using Cloudflare with WebSockets: https://developers.cloudflare.com/support/network/using-cloudflare-with-websockets/
- [CF2] Cloudflare Access service tokens: https://developers.cloudflare.com/cloudflare-one/access-controls/service-credentials/service-tokens/
- [CF3] Cloudflare connection limits: https://developers.cloudflare.com/fundamentals/reference/connection-limits/
- [CF4] Cloudflare Tunnel, run as a service on macOS: https://developers.cloudflare.com/tunnel/advanced/local-management/as-a-service/macos/
