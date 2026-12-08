# Research: TTS-B, Qwen3-TTS-1.7B on vLLM-Omni on Modal

Date: 2026-11-28. Card: "6. TTS-B: Qwen3-TTS-1.7B on vLLM-Omni on Modal". Status: research done, decisions made on 2026-11-28, spike done on 2026-11-28 (see "Spike results").

Sources: the vLLM-Omni docs, the vLLM recipe, the vLLM-Omni releases page, Docker Hub, the Qwen3-TTS model cards and the Modal CUDA guide, read on 2026-11-28 (list at the end). This research found no measurements. All numbers are claims of the vendors, or estimates from the STT-A Modal spike in `10-modal-stt-a.md`.

## Summary

TTS-B fits the Modal adapter that STT-A uses (`infra/modules/platform-modal`, `scripts/platforms/modal.py`, `scripts/platforms/modal_app.py`). vLLM-Omni has an official image, an OpenAI `/v1/audio/speech` route, voice cloning and HTTP audio streaming for Qwen3-TTS.

Recommendation: **go.** The spike passed: cloned speech, a live stream past 150 s, and a cold start of about 135 s (see "Spike results"). The user decisions are in "Decisions". Before the spike, these were the 3 questions:

1. Does the `Qwen3-TTS-12Hz-1.7B-Base` pipeline (2 stages) start on 1 L4 (24 GB) with the memory settings below?
2. Does an HTTP audio stream pass the Modal web server, the CORS proxy and the API Gateway without buffers?
3. What are the cold start time and the time to first audio?

Changes that the integration needs:

- A thin own image `tts-b-qwen3-tts-vllm-omni:<tag>` (`FROM vllm/vllm-omni:v0.34.0`), because `platform-modal` accepts only own images (see "Image").
- 1 checkpoint per server: use **Base** (voice cloning). The 9 fixed voices of CustomVoice are not available on the same server (see "Checkpoint").
- WebSocket streaming was not possible through our gateway (since 2026-12-08 it is: see "Streaming"). HTTP streaming (`stream_format: "audio"`) is the streaming path (see "Streaming").

## vLLM-Omni facts

### Versions and image

| Item | Value | Source |
|---|---|---|
| Latest release | `v0.34.0`, 2026-11-22. It is rebased onto vLLM 0.34.0. | [3] |
| Image | `vllm/vllm-omni:v0.34.0` on Docker Hub (also `latest`, `-x86_64`, `-aarch64`). About 11.4 GB compressed (amd64). | [4] |
| CUDA | PyTorch 2.14.0, CUDA 13.0. | [5] |
| Modal driver | 580.95.05, CUDA Driver API 13.0. This matches the image. | [8] |
| Breaking change in v0.34.0 | "Model Runner V2 is required." Qwen3-TTS on CUDA uses V2. Only the ROCm and MUSA overrides were V1. | [3] |
| Not stated | The image ENTRYPOINT and CMD, and if the image has `python` or only `python3`. The vLLM base images have only `python3` (`10-modal-stt-a.md`). | [4] |

### Serve command

From the Speech API doc [1]:

```sh
vllm serve Qwen/Qwen3-TTS-12Hz-1.7B-Base \
  --deploy-config vllm_omni/deploy/qwen3_tts.yaml \
  --omni --port 8091 --trust-remote-code \
  --stage-overrides '{"0":{"enforce_eager":true},"1":{"enforce_eager":true}}'
```

- `--omni` is required. The recipe also finds the deploy config from `model_type=qwen3_tts` without `--deploy-config` [2].
- There are 2 stages: "0" is the talker (the 1.7B LLM), "1" is the codec decoder. Both share 1 CUDA GPU [2].
- The bundled deploy config asks for `gpu_memory_utilization: 0.3` per stage. Its header names 8 × H200 [2]. On an L4 (22 GB usable), 0.3 is about 6.6 GB per stage. The weights are about 3.9 GB (talker) and about 0.7 GB (speech tokenizer) [6]. So 0.3 per stage can be enough, but this is an estimate. The spike must find the value. Set it in `--stage-overrides` (for example `{"0":{"enforce_eager":true,"gpu_memory_utilization":0.45},"1":{"enforce_eager":true,"gpu_memory_utilization":0.3}}`).
- `enforce_eager: true` turns off CUDA graphs and `torch.compile`. This makes the cold start shorter (STT-A lost 26 s to `torch.compile`) but the generation can be slower. Keep it in the first version.
- No doc names a health route. vLLM-Omni builds on the vLLM API server, which has `GET /health`. The spike must confirm it. `GET /v1/audio/voices` is a second choice.

### Request API (`POST /v1/audio/speech`)

OpenAI fields: `input` (required), `model`, `voice` (default `vivian`), `response_format` (`wav`, `mp3`, `flac`, `pcm`, `opus`; default `wav`), `speed` (0.25 to 4.0) [1].

vLLM-Omni fields that TTS-B uses [1]:

| Field | Use |
|---|---|
| `task_type` | `CustomVoice`, `VoiceDesign` or `Base`. When `ref_audio` or `ref_text` is in the request, the server selects `Base`. |
| `ref_audio` | The voice to clone: an `https://` URL, a base64 data URL (`data:audio/wav;base64,...`), or `file://` (needs `--allowed-local-media-path`). |
| `ref_text` | The transcript of `ref_audio`. Required for the best quality (ICL mode). |
| `x_vector_only_mode` | `true` uses only the speaker embedding. Then `ref_text` is not needed, but "cloning quality may be reduced" [6]. |
| `language` | `Auto` (default) or 1 of the 10 languages: Chinese, English, Japanese, Korean, German, French, Russian, Portuguese, Spanish, Italian. |
| `instructions` | Style text. The model card lists no instruction control for Base [6]. |
| `sample_rate` | `24000` (native) or `8000`. |
| `max_new_tokens` | Default 2048. |
| `stream`, `stream_format` | See "Streaming". |

The answer is audio bytes with a `Content-Type` header. Token counts come in `x-vllm-omni-*` headers. A cut answer has `x-audio-truncated` [1].

Saved voices [1]:

- `POST /v1/audio/voices` (multipart): `audio_sample` (max 10 MB), `name`, `consent` (a consent recording ID), optional `ref_text`. Then a request uses `"voice": "<name>"`. This needs the Base checkpoint.
- `GET /v1/audio/voices` lists them. `DELETE /v1/audio/voices/{name}` deletes 1.
- The server keeps the files in `SPEAKER_SAMPLES_DIR` (default `~/.cache/vllm-omni/speakers`). On Modal this is the container disk, so a saved voice is lost at scale to zero. To keep them, point `SPEAKER_SAMPLES_DIR` at a Modal Volume.
- Our CORS proxy sends every POST as JSON (`upstream_headers` in `infra/modules/cors-proxy/cors_proxy.py`). So the multipart upload does not pass the proxy today. Clone with `ref_audio` as a data URL in the JSON body in the first version.

### Streaming

HTTP (`POST /v1/audio/speech`) [1]:

- `stream: true` with `stream_format: "audio"` streams raw bytes: 16-bit signed little-endian PCM, mono, 24 kHz.
- `stream: true` without `stream_format`, or with `"sse"`, streams SSE events (`speech.audio.delta` with base64 audio, then `speech.audio.done`).
- Both modes need `response_format` `pcm` or `wav`, and `speed` 1.0.
- The recipe example sends `stream: true` with `pcm` and no `stream_format` [2]. By the rule above, that gives SSE, not raw PCM. Always set `stream_format`.
- For Base, `non_streaming_mode` defaults to `false`, so the talker streams its codec frames. For CustomVoice it defaults to `true`.

WebSocket (`/v1/audio/speech/stream`) [1]: the client sends `session.config`, then `input.text` parts, then `input.done`. The server sends `audio.start`, binary audio frames and `audio.done` per sentence. This is the path for an LLM that writes text bit by bit. Our path (API Gateway, then the CORS proxy on Cloud Run) is HTTP only, so WebSocket works only on the Modal URL directly. Leave it out of the first version. Update (2026-12-08): the CORS proxy now carries a WebSocket (research 16, route R1). The route is on the gateway with the API key (`websocket_routes`), as the STT-B `/v1/listen`. The server needs `--disable-websocket-compression`. See the deployment README, "Test", steps 5 to 7. Measured on 2026-12-08: the server closes a connection after 30 s without a message, and an empty `input.text` every 20 s keeps it open. On the first request after a cold start, Modal closed the connection during the compile (about 35 s with no data) in 3 of 4 tests. The proxy logs each WebSocket close with its side and code.

Latency: the model card says "end-to-end synthesis latency as low as 97ms" [6]. It names no hardware and no model size. vLLM-Omni gives no Qwen3-TTS time to first audio. The spike measures it.

### Checkpoint

1 server serves 1 checkpoint. Each task type has its own repo [1][6]:

| Repo | Voices | Clone |
|---|---|---|
| `Qwen/Qwen3-TTS-12Hz-1.7B-Base` | No fixed voices. Saved voices (`POST /v1/audio/voices`) act as fixed voices. | Yes |
| `Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice` | 9 fixed voices: Vivian, Serena, Uncle_Fu, Dylan, Eric (Chinese), Ryan, Aiden (English), Ono_Anna (Japanese), Sohee (Korean). Style through `instructions`. | No |
| `Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign` | A voice from a text description. | No |

The card asks for voice cloning, so use **Base**. To also serve the 9 fixed voices, a second deployment with CustomVoice is necessary: its own Modal app, its own URL and its own container. The 2 apps do not run all the time. Each one starts only when a request comes for it, and scales to 0 after it. Only when both get requests at the same time do 2 GPUs bill. The first version has only Base.

License: Apache 2.0 for all 3 repos [6].

Weights: the Base repo is 4.54 GB: `model.safetensors` 3.86 GB (BF16) and a `speech_tokenizer/` folder [6]. The model card also lists a separate repo `Qwen/Qwen3-TTS-Tokenizer-12Hz`. It does not say if the folder in the Base repo is enough. The spike must check that the server starts with `HF_HUB_OFFLINE=1` and only the Base repo on the Volume. If not, add the tokenizer repo to `hf_repos`.

## Fit with the Modal adapter

The STT-A integration made a generic Modal adapter. TTS-B needs a new deployment folder `deployments/tts-b-qwen3-tts-vllm-omni/` (one folder and one state per model) with the same shape as `deployments/stt-a-qwen3-asr-diar/main.tf`:

| Spec item | TTS-B value |
|---|---|
| `spec.image` | `{ own = "tts-b-qwen3-tts-vllm-omni:${var.image_tag}" }` |
| `spec.port` / `spec.health_route` | `8080` / `/health` (to confirm) |
| `spec.routes` | `["/v1/audio/speech"]`, later `/v1/audio/voices` |
| `spec.max_replicas` / `spec.idle_seconds` | `1` / `300` |
| `spec.weights.gcs_dir` | `tts-b-qwen3-tts` (the Volume folder; `MODEL=/models/tts-b-qwen3-tts`) |
| `options.command` | `["vllm", "serve", "/models/tts-b-qwen3-tts/base", "--omni", "--host", "0.0.0.0", "--port", "8080", "--trust-remote-code", "--stage-overrides", "<json>"]`. Do not use `--deploy-config vllm_omni/deploy/...`: that path is relative to the source tree. Let the server find it from `model_type`. |
| `options.hf_repos` | `{ base = "Qwen/Qwen3-TTS-12Hz-1.7B-Base" }` (and maybe the tokenizer repo) |
| `options.gpus` | `["L4", "A10"]` (as STT-A) |
| `options.volume` | `tts-b-weights` |
| `deploy.yaml` | `platforms: [{ id: modal, serve: true }]` first. The deployment must also support Vertex AI and Runpod (decision 2026-11-28): the image and the spec stay platform-neutral, and a later change adds their entries. |

### Image

`platform-modal` builds the image URL from `spec.image.own` in the repo `models` and pulls with the read-only key `registry_pull_key` of `infra/core`. A stock image is not allowed (precondition in `infra/modules/platform-modal/outputs.tf`). There are 2 ways:

| | A. Thin own image (recommended) | B. Stock image through the `dockerhub` proxy repo |
|---|---|---|
| What | `image/Dockerfile`: `FROM vllm/vllm-omni:v0.34.0`, add the `python` link, Cloud Build to `models/tts-b-qwen3-tts-vllm-omni:<tag>`. | Change `platform-modal` to accept `spec.image.stock` with the `dockerhub_repo` prefix of `infra/core`. |
| Pro | No module change. Room for a small start script (Slack, see below) and a pinned digest. | No image build. |
| Con | A Cloud Build of an 11 GB image (once per tag). | A module change and tests. The pull key must also read the repo `dockerhub`. |

Modal Image notes from STT-A that apply: `.entrypoint([])` and the `python` link are already in `modal_app.py`. The first image pull at deploy took 243 s for STT-A; for an 11 GB image, expect more. It is a deploy cost, not a cold start cost.

### Known Modal pitfalls that apply

- Thread stack: Modal gives each thread only 2 MB of stack. `modal_app.py` already starts the command with `RLIMIT_STACK` = 64 MB, so vLLM-Omni gets it too (memory fe382e50).
- The 150 s limit: a request without answer headers after 150 s gets HTTP 303. The CORS proxy follows it, and answers 429 after 280 s (`COLD_WAIT`). The engine opens its port only when it is ready, and `@modal.enter` waits for the health route, so a cold request waits for the container. TTS answers are short, so a warm call is far below 150 s. Not known: what happens to a stream that starts before 150 s and runs past it. The spike must test a long text.
- Used GPU memory: STT-A saw a GPU with memory still in use by an earlier container. vLLM then stops with "Free memory on device". With 2 stages at a fixed `gpu_memory_utilization`, this risk is higher. Watch the start log.
- Slack: the STT-A engine posts "ready" and "scaled to 0" itself. The stock vLLM-Omni server does not. Way A can add a small wrapper later. The first version has no Slack messages for TTS-B.

### Gateway and UI

- The API Gateway needs streaming on: run `scripts/gateway-streaming.py deployments/tts-b-qwen3-tts-vllm-omni` after apply, as for TTS-A.
- The CORS proxy streams good answers in 8 KB parts (`r.read1(8192)`), so raw PCM can pass. The spike measures if the gateway adds a delay.
- TTS-A and TTS-B both use `/v1/audio/speech`, so the UI TTS panel can serve both (skill `model-ui`). The UI needs a voice-clone input (a file to a data URL, and `ref_text`) and a PCM player for the stream.

## GPU, cold start and cost

| Item | Estimate | Basis |
|---|---|---|
| GPU | L4 first, A10/A10G as the fallback | The model is about 2B parameters in BF16. STT-A on Modal (`10-modal-stt-a.md`) |
| Cold start to ready | 60 to 120 s | STT-A: 32 s of imports and 53 s of vLLM start, but no `torch.compile` with `enforce_eager`, and 4.5 GB of weights against 6.6 GB. Not measured. |
| Rate | L4 $0.80/h, A10 $1.10/h, per second | Modal pricing in `10-modal-stt-a.md` |
| Idle | $0 | Scale to zero, `min_containers = 0` |
| 1 test session | About $0.10 to $0.20 | 1 cold start plus 5 minutes idle (`idle_seconds = 300`) on an L4 |
| Spike total | Below $2 | STT-A spike was $0.67. The free credit ($30 per month) pays for it. |

## Spike plan

1. Fill the Volume `tts-b-weights` with the Base repo (`modal run modal_app.py::fill`).
2. Build the thin image (way A) and deploy it with `max_containers = 1`.
3. Call `/health`, then `/v1/audio/speech` with a short text and `ref_audio` as a data URL (a 5 to 10 s clip) plus `ref_text`. Save the WAV and listen to it.
4. Call it again with `stream: true`, `stream_format: "audio"`, `response_format: "pcm"`. Measure the time to the first byte on the Modal URL, then through the gateway.
5. Send a long text as a stream (more than 150 s of generation). Check that the stream does not stop at 150 s, and find the limit that stops it (see "Stream time limits").
6. Write down: GPU type, cold start, time to first audio, real-time factor, the `gpu_memory_utilization` values that work, and the cost.

## Spike results (2026-11-28)

Setup: the thin image `tts-b-qwen3-tts-vllm-omni:0.1.0` (Cloud Build, 4 min 37 s), the shared `scripts/platforms/modal_app.py` with a hand-made spec (no Terraform), the Volume `tts-b-weights`, `gpus = ["L4", "A10"]`, 4 cores, 32 GiB, `max_containers = 1`, `idle_seconds = 300`, `timeout = 3600`. The command was `vllm serve /models/tts-b-qwen3-tts/base --omni --host 0.0.0.0 --port 8080 --trust-remote-code --served-model-name Qwen/Qwen3-TTS-12Hz-1.7B-Base --stage-overrides '{"0":{"enforce_eager":true,"gpu_memory_utilization":0.4},"1":{"enforce_eager":true,"gpu_memory_utilization":0.3}}'`. The calls went from the laptop to the Modal URL directly, with the Modal proxy token. The reference voice was a 6.2 s clip from the macOS `say` command, with its text as `ref_text`.

| Call | Result |
|---|---|
| Cold 1: `GET /health` | 200 after 138.5 s. Container start 5 s after the request, engine ready 133.2 s after the container start |
| First `POST /v1/audio/speech` (clone, WAV) | 200, 6.6 s of audio at 24 kHz, in 28.1 s. vLLM-Omni compiles its code predictor at the first request (`torch.compile`, 18.7 s) |
| Warm stream (`stream_format: "audio"`, PCM) | First byte after 1.22 to 1.29 s, real-time factor 0.70 to 0.74 (4 calls) |
| Long stream (`max_new_tokens` 4096) | 200, first byte after 1.37 s, 320.6 s of audio in 172.1 s (real-time factor 0.54). The stream did not stop at 150 s |
| Scale to zero | The container was gone 6 min 13 s after the last answer (`idle_seconds = 300`) |
| Cold 2: stream as the first request | 200, but the first byte came after 158.9 s and all 6.6 s of audio came in 2 s. Engine ready 135 s after the request, then the first request needed 23.7 s (compile), so the answer passed 150 s and Modal sent the 303. The client got the finished result, not a live stream |
| 2 warm streams at the same time | The second waited for the first (first byte after 5.26 s). The Modal app took 1 request at a time per container. Fixed on 2026-11-29, see "Parallel streams" |

Other findings:

- GPU: both containers got a plain **NVIDIA A10** (24 GB, $1.10/h), never the L4 that is first in the list.
- Cold start parts (cold 1): 39 s of Python and API server start, 62 s for the talker stage (process start, 6 s of weights, 20 s of engine init), 32 s for the decoder stage. The weights read from the Volume is fast (3.7 s for the talker).
- Memory: `gpu_memory_utilization` 0.4 and 0.3 work on the A10. The talker uses 4.1 GB for weights and 4.6 GB for the KV cache: 42,496 tokens, so about 10 requests of 4096 tokens fit.
- Health route: `GET /health` works. `GET /v1/audio/voices` also answers.
- `max_new_tokens` above 4096 gets HTTP 400 ("max_new_tokens cannot exceed 4096"). So 1 request makes at most about 328 s of audio. A longer text needs a split on the client.
- The Base repo alone is enough (its `speech_tokenizer/` folder). It starts with `HF_HUB_OFFLINE=1`. The Volume fill took 23 s for 4.5 GB.
- The stock server sends no Slack messages. The STT-A engine posts them itself.
- Bug found and fixed in the shared `scripts/platforms/modal_app.py`: the Modal image build drops the backslashes of the spec JSON in the image env, so a spec with a quote inside a string (the `--stage-overrides` JSON) crashed every container at import. The images now keep the spec as base64 (`MODAL_SPEC_B64`). STT-A is not affected: its spec has no such quote.
- Order: `modal run modal_app.py::fill` also builds the engine image. So build the image in Artifact Registry before the fill.
- Cost (estimate from the run times, not a bill): about 18 GPU minutes at about $1.55/h (A10 with 4 cores and 32 GiB) is about $0.45, plus about $0.07 of Cloud Build. The Modal free credit pays for the Modal part.

What the integration must handle:

1. A cold call passes 150 s, so a cold stream becomes a buffered answer through the 303. Correction (2026-11-29): a warm-up request in `@modal.enter` does not fix it. It moves the 19 s compile into the start, so the first byte still comes at about 155 s. Decision (user, 2026-11-29): no automatic warm-up. The gateway gets a wake-up route instead (`GET /health`, facade option `wake`), which the UI calls only on a click. After the wake-up, streams are live.
2. 1 request at a time: done on 2026-11-29. `modal_app.py` has `@modal.concurrent(max_inputs=...)`, from the new `platform-modal` option `max_inputs` (default 1, so STT-A does not change). TTS-B sets `max_inputs = 10`. See "Parallel streams".
3. The stream limits of 3600 s: done on 2026-11-28. `platform-modal` has the new option `deadline` (default 300). TTS-B sets `deadline = 3600` and `timeout = 3600` in its Modal options. The model facade then sets the gateway deadline and the proxy timeout from it.
4. The A10 fallback is used every time. Keep `["L4", "A10"]`, and plan the cost with $1.10/h.

## Parallel streams (2026-11-29)

Setup: the spike app again, with `max_inputs = 10`, warm, on an A10. Each stream was a clone request of about 28 s of audio (`stream_format: "audio"`, PCM).

| Parallel streams | First byte | Real-time factor per stream | Audio per second, all streams |
|---|---|---|---|
| 1 | 1.28 s | 0.56 | 1.8 s |
| 5 | 1.68 to 2.06 s | 0.81 to 0.99 | 5.0 s |
| 10 | 1.69 to 2.36 s | 0.84 to 0.86 | 11.1 s |

- All 10 streams ran at the same time. Each one stayed faster than real time (real-time factor below 1), so a player does not wait for audio.
- The margin is small at 10 (0.86). More than about 10 parallel streams on 1 A10 will be slower than real time. With `max_containers = 1`, Modal holds request 11 until a place is free. For more load, raise `max_containers` (each container is 1 more GPU).
- The 5-stream run was slower than the 10-stream run. 1 run per size is a small sample.
- `enforce_eager` is on (no CUDA graphs). CUDA graphs can make each step faster, but they make the start longer. Not tested.
- Cost of this test: about 6 GPU minutes, about $0.15 (estimate).

## Decisions (user, 2026-11-28)

1. Checkpoint: Base only in the first version. CustomVoice can come later as a second deployment (see "Checkpoint").
2. Image: way A, a thin own image `FROM vllm/vllm-omni:v0.34.0`.
3. Platforms: the deployment must support all platforms (Modal, Vertex AI, Runpod). Deploy only to Modal now.
4. Streaming: a stream must not stop at a fixed time limit. The spike tests it (see "Stream time limits").
5. Cold start and time to first audio: measure them in the spike.
6. Saved voices (`POST /v1/audio/voices`): later (no decision yet). Clone with `ref_audio` per request first.

## Stream time limits

A stream with no limit at all is not possible on our path. Each hop has its own limit:

| Hop | Limit today | Highest value |
|---|---|---|
| API Gateway (streaming on) | `deadline` per platform, 300 s for Modal | 3600 s for a streaming gateway [11] |
| CORS proxy (Cloud Run) | `TIMEOUT` 300 s and the Cloud Run request timeout | 3600 s (Cloud Run) |
| Modal web server | 150 s to the answer headers, then 303. Measured: a stream that started before 150 s ran on for 172 s without a cut [12] | No limit found after the first byte |
| Modal Function | `options.timeout` 600 s (`platform-modal`) | 24 h |

So the highest stream time through the gateway is 60 minutes. Set the 3 limits of TTS-B to 3600 s. 1 request also has a model limit: `max_new_tokens` is 2048 codec frames by default, and at 12.5 frames per second that is about 164 s of audio. Long texts need more `max_new_tokens`, or a split into parts on the client.

## Risks

- vLLM-Omni moves fast: 4 releases in 1 month, and v0.34.0 has breaking changes. Pin the image tag and the digest.
- The memory settings for 2 stages on 24 GB are not documented. The bundled config is for H200.
- The release notes of v0.34.0 name voice cloning only for another model (Ming-3.0-TTS). The Speech API doc of the same release documents Base cloning for Qwen3-TTS. The spike confirms it.
- An older NVIDIA Dynamo page says streaming and Base are "not yet supported". That page is about Dynamo, not about vLLM-Omni, and it is older [9].
- The Qwen3-TTS GitHub README says that vLLM support is "only offline inference" [7]. This text is older than the vLLM-Omni serve docs [1][2]. The spike confirms online serving.

## Sources

1. [vLLM-Omni Speech API (stable)](https://docs.vllm.ai/projects/vllm-omni/en/stable/serving/speech_api/)
2. [vLLM recipe: Qwen3-TTS-12Hz-1.7B-CustomVoice](https://recipes.vllm.ai/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice.md)
3. [vLLM-Omni releases](https://github.com/vllm-project/vllm-omni/releases)
4. [Docker Hub: vllm/vllm-omni tags](https://hub.docker.com/r/vllm/vllm-omni/tags)
5. [vLLM-Omni installation](https://docs.vllm.ai/projects/vllm-omni/en/stable/getting_started/installation/)
6. [Qwen3-TTS-12Hz-1.7B-Base model card](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base) and [CustomVoice model card](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice)
7. [Qwen3-TTS GitHub README](https://github.com/QwenLM/Qwen3-TTS)
8. [Using CUDA on Modal](https://modal.com/docs/guide/cuda)
9. [NVIDIA Dynamo: text to speech](https://docs.nvidia.com/dynamo/zh-CN/dev/speech/text-to-speech)
10. [vLLM-Omni text-to-speech examples](https://docs.vllm.ai/projects/vllm-omni/en/stable/user_guide/examples/online_serving/text_to_speech/)
11. [API Gateway: configure streaming](https://docs.cloud.google.com/api-gateway/docs/streaming-configure)
12. [Modal: request timeouts](https://modal.com/docs/guide/webhook-timeouts)
