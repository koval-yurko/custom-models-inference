# Design: STT-B on a MacBook as the live STT backend of Meetily

- Status: approved. No code is built.
- Date: 2026-12-15.
- Plan: [`2026-12-15-stt-b-local-mac-plan.md`](2026-12-15-stt-b-local-mac-plan.md).
- Source: [`../research/18-stt-b-local-mac.md`](../research/18-stt-b-local-mac.md). That file has the options of each question, the spike evidence, the install steps and the sources. This spec has only what the build needs. "Question N" in this spec means a question in that file.
- Live contract: [`2026-12-07-stt-b-live-mode-design.md`](2026-12-07-stt-b-live-mode-design.md) and `infra/api/live-listen.yaml`. The local run does not change it.

## Intent

The user wants live captions in their own meetings in Meetily, at no cost per hour and with no cold start. STT-B on Modal costs money for each GPU hour and needs about 25 s to 200 s to wake. The MacBook (M4 Pro, 24 GB) can run the same engine all the time at no extra cost.

Meetily runs on another machine. It reaches the Mac through a Cloudflare Tunnel. Clients on the Mac use `http://127.0.0.1:8687`. Both paths use 1 key from `.env` (`LOCAL_API_KEY`).

Success: Meetily connects to `wss://<tunnel hostname>/v1/listen` with the key, at any time the Mac is on. It gets partials every 2 s and finals with word times, and the connection stays open through long silence.

## Goals

| # | Goal | Measured by |
|---|---|---|
| G1 | The same `/v1/listen` wire contract as on Modal (messages, key forms `x-api-key`, `Bearer`, `Token`) | Engine tests, gate 8 |
| G2 | Whisper and Pyannote on the Mac GPU (MPS), the same words as Modal | Gate 1 (spike 2: WER 10.59 %, the same as Modal) |
| G3 | Partials every 2 s, finals about 1.3 s after `Finalize` | Gate 2 |
| G4 | The server and the tunnel start at login and restart after a crash | Gate 6 |
| G5 | Requests without the right key get HTTP 401 (WebSocket: closed before accept) | Engine tests, gate 7 |
| G6 | The live connection through the tunnel stays open through 5 min of silence with `KeepAlive` | Gate 8 |
| G7 | File jobs work. During a meeting they can wait; they finish after the live session ends | Gate 10 |

## Non-goals

- No change to the test UI. The separate task "WebSocket mode in the TTS-B and STT-B UI tabs" covers it.
- No API Gateway, no CORS proxy and no Terraform for the Mac (question 6, option M3).
- No Docker image for the Mac (question 4).
- No change to the Meetily repo in this build (see "Meetily repo").

## Anti-goals

- A port open on the Mac. The server binds to `127.0.0.1` only. `cloudflared` connects out.
- A secret in a plist file, in a log or in git.
- A change in the cloud behaviour. With no new env vars set, the engine works as today on Modal.

## Approaches

| Approach | Trade-off | Result |
|---|---|---|
| Our engine on the Mac, Cloudflare Tunnel straight to it, key and CORS in the engine | Same code and contract as Modal. 1 public hostname with 1 key | **Chosen** |
| The Mac as a platform behind API Gateway and the CORS proxy | Same key and URL as the cloud, but more external parts and Terraform | Rejected by the user (question 6) |
| Docker on the Mac | No GPU in the container: Whisper and Pyannote on the CPU, too slow | Rejected (question 4) |
| mlx-whisper | Faster live decode, but no beam search: WER 18.5 % | Rejected (question 1, spike 2) |

## Design

### Engine (`deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/`)

| Change | Rule |
|---|---|
| `STT_DEVICE` (default `cuda`) | The device of faster-whisper and of Pyannote. `mps` on the Mac. `torch.cuda.get_device_name` only on `cuda` |
| `WHISPER_COMPUTE` (default `float16`) | The CTranslate2 compute type |
| `LIVE_PARTIAL_SECONDS` (default `1.0`) | The partial interval. `2` on the Mac (question 8) |
| `LOCAL_API_KEY` (not set on Modal) | When set: a middleware checks the key on every route except `GET /health` and `GET /ping` (`x-api-key`, `Authorization: Bearer`, `Authorization: Token`, compare with `hmac.compare_digest`), and adds the CORS headers of `infra/modules/cors-proxy/cors_proxy.py`. `OPTIONS` gets the CORS answer with no key |
| Warm-up | On `mps`, 1 short decode at start, so the first live decode is fast |
| Memory | On `mps`, `torch.mps.empty_cache()` after each file job (gate 5) |
| `AUDIO_BUCKET` | A default, so a local run needs no bucket |
| `requirements-mac.txt` | `-r requirements.txt`, plus `torch==2.9.1` and `torchaudio==2.9.1` |

Unit tests: the env defaults, the key middleware (no key, wrong key, the 3 key forms, `OPTIONS`, `/health` open, the WebSocket closed without the key), and `LIVE_PARTIAL_SECONDS`.

### Script `scripts/stt-b-local.py` (Python 3 stdlib, loads `.env`)

The commands are in research 18, "Install on a Mac" (`doctor`, `install`, `start`, `test`, `service install|status|restart|logs|uninstall`, `tunnel install|run|status|uninstall`, `uninstall`). The rules for this build:

- `install` stops when `LOCAL_API_KEY` is not in `.env` or is shorter than 32 characters.
- The Whisper weights are `dropbox-dash/faster-whisper-large-v3-turbo` at the revision of the STT-B `Dockerfile`. The Pyannote folder comes from the GCS copy, or from Hugging Face with `HF_TOKEN`.
- The LaunchAgents (server and tunnel) have `RunAtLoad`, `KeepAlive`, `ThrottleInterval`, a `PATH` with `/opt/homebrew/bin` and logs in `.local/stt-b/logs/`. Each plist calls this script (`start`, `tunnel run`), and the script reads `.env`. So no secret is in a plist.
- `tunnel run` uses `CLOUDFLARE_TUNNEL_TOKEN` from `.env`.

The tunnel and its public hostname are made by hand in the Cloudflare dashboard (question 7, option C2). The README gives the steps.

### Docs

- The STT-B README: a section "Local Mac" with install, service, tunnel, test and remove steps, and the gate results.
- `CLAUDE.md`: an exception for the local Mac run to the rules "no public services" and "clients reach a model only through the API Gateway". The Mac hostname is protected by `LOCAL_API_KEY`.
- `.env.example`: `LOCAL_API_KEY` and `CLOUDFLARE_TUNNEL_TOKEN`.
- `docs/scripts.md`: 1 row for `stt-b-local.py`.

### Meetily repo (not in this build)

For the user's task list in `meetily-own`:

- The live adapter takes a full base URL (`https://<tunnel hostname>` or `https://<gateway>/modal`) and the key. The local server has no `/modal` prefix.
- The adapter sends `{"type":"KeepAlive"}` during silence (at least every 30 s), because Cloudflare closes an idle WebSocket after about 100 s.
- The wake call (`GET <base>/health`) can stay. On the Mac, it answers at once.

## Gates

The gates are in research 18, "Gates before the build". The build is done when gates 1 to 10 pass on this Mac. Gate 8 (spike 7: live through the tunnel, with 5 min of silence and `KeepAlive`) needs the user's go, because it makes a public hostname.

## Left to the builder

- The exact log text that the server writes when the models are loaded (for `service status`).
- The location of the middleware (`main.py` or a small new module).
- The test structure, which follows the existing engine tests.
