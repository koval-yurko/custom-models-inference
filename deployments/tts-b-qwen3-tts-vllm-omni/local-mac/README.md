# TTS-B on the local Mac

This folder holds the Mac run of TTS-B: Qwen3-TTS 1.7B Base on `mlx-audio` (Apple MLX, Metal GPU). The shared CLI `local-mac/mac.py` reads it. Setup, every command and the deploy are in [`local-mac/README.md`](../../../local-mac/README.md). Decisions and evidence: [research 20](../../../docs/research/20-tts-local-mac.md).

| File | Does |
|---|---|
| `model.json` | The settings: port 8689 (gateway prefix `/tts-b/`), 7 GB memory, the health path, and the watched path of the deploy |
| `model.py` | The hooks: `install` (venv and weights), `command` (the server argv and env), `test` (a voice clone to `/v1/audio/speech`, then a file path in `ref_audio` must get `400`) |
| `server.py` | The server. It runs in the venv, so it imports FastAPI and `mlx-audio`. It loads 1 pinned model and takes only the TTS-B fields |
| `requirements.txt` | `mlx-audio[server]` (pinned). The server extra adds FastAPI and uvicorn |
| `tests/test_model.py` | Unit tests of the hooks and of the request checks. `scripts/check.py` runs them |

The cloud TTS-B runs the stock vLLM-Omni server on CUDA. vLLM-Omni does not run on a Mac, so the Mac has its own small server. The stock `mlx_audio.server` is not used: it loads any model that a caller names, and it opens a local file path sent in `ref_audio` (research 20, question 3).

## API

The same body as the cloud TTS-B, on `https://<tunnel host>/tts-b/v1/audio/speech` with `LOCAL_API_KEY`:

| Field | Value |
|---|---|
| `input` | The text, 5,000 characters at most |
| `ref_audio` | The voice clip as a data URL: `data:audio/wav;base64,...` (10 MB at most). A path or a web URL gets `400` |
| `ref_text` | The words of the clip. Required |
| `language` | `Auto` (default), `English`, `Chinese`, `German`, `Italian`, `Portuguese`, `Spanish`, `Japanese`, `Korean`, `French` or `Russian`, in any case |
| `response_format` | `wav` (default), `mp3`, `flac`, `opus` or `pcm` |
| `stream`, `stream_format` | `true` and `"audio"`: raw 16-bit mono PCM at 24 kHz, in chunks. A stream takes only `pcm` |
| `model` | Empty, or `Qwen/Qwen3-TTS-12Hz-1.7B-Base`. Any other value gets `400` |

The server ignores the other fields (`speed`, `max_new_tokens`). A `voice` gets `400`, because the Base model has no fixed voices. A bad request gets `400` before the first byte of audio. Requests run 1 at a time. `GET /health` (no key) answers `200` after the model is loaded. Its field `busy` is `true` while a request holds the GPU.

Each request writes 2 lines to `server.log` (`local-mac/mac.py logs tts-b`):

```text
INFO:     tts stream start: 92 chars, ref 4.0 s, GPU free
INFO:     tts stream end: client gone, audio 0.5 s in 0.2 s (lock wait 0.0 s)
```

The end line gives `done`, `client gone` or `error <type>: <message>`. A start line without an end line, or `busy: true` for a long time, means a stuck request. Restart the model with `local-mac/mac.py restart tts-b`.

The server has no WebSocket route (`/v1/audio/speech/stream` of the cloud TTS-B).

## Mac values

| Variable | Value | Why |
|---|---|---|
| `MODEL_DIR` | `.local/tts-b/weights/qwen3-tts` | `mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16`, the MLX conversion of the cloud weights. `model.py` pins the revision |
| `SERVED_MODEL` | `Qwen/Qwen3-TTS-12Hz-1.7B-Base` | The model name of the cloud TTS-B, so a client body works on both |
| `HF_HUB_OFFLINE` | `1` | The weights are in `.local/tts-b/weights/`. The server never downloads |
| `HOST`, `PORT` | `127.0.0.1`, `8689` | Only the gateway reaches the server |

The server gets no `.env` secret: `command` passes only `PATH`, `HOME`, `TMPDIR`, `LANG` and `LC_ALL` from the environment. The weights repo is public, so `install` needs no token.

## Commands

Run them from the deploy clone (`~/custom-models-mac`, or `MAC_DEPLOY_DIR`):

```sh
local-mac/mac.py install tts-b          # venv and 4.2 GB of weights in .local/tts-b/
local-mac/mac.py run tts-b --port 8689  # foreground, from a developer clone
local-mac/mac.py test tts-b             # the test hook against 127.0.0.1:8689
local-mac/mac.py logs tts-b
```

A clone through the tunnel. `say` makes a test clip:

```sh
say -o /tmp/ref.wav --data-format=LEI16@24000 "Hello, my name is Sam. I am testing a new voice model today."
printf '{"input":"Hello from the Mac.","ref_audio":"data:audio/wav;base64,%s","ref_text":"Hello, my name is Sam. I am testing a new voice model today.","language":"English","response_format":"wav"}' \
  "$(base64 -i /tmp/ref.wav)" > /tmp/tts-b-mac.json
curl -sS -X POST "https://<tunnel host>/tts-b/v1/audio/speech" -H "x-api-key: $LOCAL_API_KEY" \
  -H "Content-Type: application/json" --data @/tmp/tts-b-mac.json -o /tmp/tts-b-mac.wav -w '%{http_code} %{time_total}s\n'
```

Measured on an M4 Max (2026-12-23): the first streamed audio after 0.23 s, and 6.9 s of audio in 2.0 s.
