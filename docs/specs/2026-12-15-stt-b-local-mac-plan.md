# STT-B on a MacBook Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run the STT-B engine on the MacBook (MPS) as a login service, reachable on `127.0.0.1:8080` and through a Cloudflare Tunnel with 1 key from `.env`, as the live STT backend of Meetily.

**Architecture:** The STT-B engine gets env switches (device, compute type, partial interval, host) and an optional key and CORS middleware. With no new env var set, it works as today on Modal. A new stdlib script `scripts/stt-b-local.py` makes the venv, downloads the weights, runs the server and manages 2 LaunchAgents (server and `cloudflared`).

**Tech Stack:** Python 3.12, FastAPI and Uvicorn (Starlette ASGI), faster-whisper 1.2.1 and CTranslate2 4.9.1 (MPS backend), pyannote.audio 4.1.1, torch 2.9.1, `uv`, launchd, `cloudflared`.

**Spec:** [`2026-12-15-stt-b-local-mac-design.md`](2026-12-15-stt-b-local-mac-design.md). Research and evidence: [`../research/18-stt-b-local-mac.md`](../research/18-stt-b-local-mac.md) (the command table is in "Install on a Mac", the gates are in "Gates before the build").

## Global Constraints

- The cloud does not change. Defaults: `STT_DEVICE=cuda`, `WHISPER_COMPUTE=float16`, `LIVE_PARTIAL_SECONDS=1.0`, `HOST=0.0.0.0`, no key middleware when `LOCAL_API_KEY` is not set.
- Mac values: `STT_DEVICE=mps`, `WHISPER_COMPUTE=float16`, `LIVE_PARTIAL_SECONDS=2`, `HOST=127.0.0.1`, port `8080`.
- Key forms: `x-api-key`, `Authorization: Bearer <key>`, `Authorization: Token <key>`. Compare with `hmac.compare_digest`. `LOCAL_API_KEY` has 32 characters or more.
- CORS headers (copy of `infra/modules/cors-proxy/cors_proxy.py`): `Access-Control-Allow-Origin: *`, `Access-Control-Allow-Methods: GET, POST, OPTIONS`, `Access-Control-Allow-Headers: content-type, x-api-key, authorization`, `Access-Control-Max-Age: 600`.
- Whisper weights: `dropbox-dash/faster-whisper-large-v3-turbo`, revision `0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf` (read it from the STT-B `Dockerfile`, do not copy it twice).
- Local folder: `.local/stt-b/` (`venv/`, `weights/whisper/`, `weights/pyannote/`, `logs/`). It is git-ignored.
- LaunchAgent labels: `com.custom-models.stt-b-local` (server) and `com.custom-models.stt-b-tunnel`. No secret in a plist. `PATH` in each plist includes `/opt/homebrew/bin`.
- Scripts: Python 3 stdlib only, load `.env` themselves (copy `load_env()` from `scripts/deploy.py`), never print a `.env` value.
- Docs prose in Simplified Technical English.
- Commit only when the user allows commits for this build. Otherwise leave each task's changes uncommitted and say which files changed.

Test commands:

- Engine: `cd deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine && uv run --with fastapi --with httpx --with numpy --with python-multipart python -m unittest discover -s tests -t .`
- Scripts: `python3 -m unittest scripts.tests.test_stt_b_local -v` (from the repo root).
- All: `./scripts/check.py`.

## Review Focus

1. An empty or unset `LOCAL_API_KEY` must never turn the check into "allow all". Unset means no middleware (cloud). The script refuses to start the server with a missing or short key.
2. A WebSocket to `/v1/listen` without the right key is closed before `accept`, so no audio reaches the model.
3. A browser preflight (`OPTIONS`) gets the CORS answer without a key. A `401` answer also has the CORS headers, so the browser shows the error.
4. launchd gives a minimal `PATH`. Without `/opt/homebrew/bin`, `ffmpeg` is not found and every file job fails.
5. The cloud path is not changed: with no new env var, `create_live_app` adds no middleware, and `RealModels` uses `cuda` and `float16`.

---

### Task 1: Engine env switches

**Files:**
- Modify: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/logic.py`
- Modify: `.../whisper_engine/live.py` (line 25, `PARTIAL_SECONDS`)
- Modify: `.../whisper_engine/models.py`
- Modify: `.../whisper_engine/main.py`
- Create: `.../whisper_engine/requirements-mac.txt`
- Test: `.../tests/test_logic.py`, `.../tests/test_live.py`

**Interfaces:**
- Produces: `logic.device_of(environ: Mapping[str, str]) -> tuple[str, str]` (device, compute type). `live.PARTIAL_SECONDS: float` from `LIVE_PARTIAL_SECONDS`. `main` reads `HOST` (default `0.0.0.0`) and `AUDIO_BUCKET` (default `""`).

- [ ] **Step 1: Write the failing tests**

```python
# test_logic.py
def test_device_defaults_are_the_cloud(self):
    self.assertEqual(logic.device_of({}), ("cuda", "float16"))

def test_device_from_env(self):
    self.assertEqual(logic.device_of({"STT_DEVICE": "mps", "WHISPER_COMPUTE": "int8_float16"}), ("mps", "int8_float16"))

# test_live.py
def test_partial_seconds_from_env(self):
    with mock.patch.dict(os.environ, {"LIVE_PARTIAL_SECONDS": "2"}):
        self.assertEqual(importlib.reload(live).PARTIAL_SECONDS, 2.0)
    self.assertEqual(importlib.reload(live).PARTIAL_SECONDS, 1.0)
```

- [ ] **Step 2: Run the engine tests.** Expected: the 3 new tests fail (`device_of` not defined, `PARTIAL_SECONDS` stays 1.0).

- [ ] **Step 3: Implement**
  - `logic.device_of`: `STT_DEVICE` default `cuda`, `WHISPER_COMPUTE` default `float16`.
  - `live.PARTIAL_SECONDS = float(os.environ.get("LIVE_PARTIAL_SECONDS", "1.0"))`. `listen.py` imports the name, so it needs no change.
  - `models.RealModels.__init__`: use `device_of(os.environ)` for `WhisperModel(device=..., compute_type=...)` and `pipeline.to(torch.device(device))`. `self.gpu = torch.cuda.get_device_name(0)` only on `cuda`, else `self.gpu = device`. On a device other than `cuda`, run 1 warm-up decode: `self.whisper.transcribe(np.zeros(2 * 16000, np.float32), language="en", beam_size=5)` and consume the segments (VAD off, so the encoder runs).
  - `models.RealModels.diarize(self, audio, sr, num_speakers=None)`: call the STT-A `diarize`, then `self.torch.mps.empty_cache()` when the device is `mps`. Keep the return value.
  - `main.py`: `host=os.environ.get("HOST", "0.0.0.0")`, `os.environ.get("AUDIO_BUCKET", "")`.
  - `requirements-mac.txt`: `-r requirements.txt`, then `torch==2.9.1` and `torchaudio==2.9.1`, with 1 comment line: the cloud gets torch from the base image.

- [ ] **Step 4: Run the engine tests.** Expected: all pass.

- [ ] **Step 5: Commit** (see Global Constraints): `feat(stt-b): env switches for device, compute type, partial interval and host`

### Task 2: Key check and CORS in the engine

**Files:**
- Create: `.../whisper_engine/access.py`
- Modify: `.../whisper_engine/main.py`
- Test: `.../tests/test_main.py` (new class `AccessTest`; `check.py` already skips `test_main` without FastAPI)

**Interfaces:**
- Produces: `access.KeyCheck(app: ASGIApp, api_key: str)`, a pure ASGI middleware (it must see `websocket` scopes; `BaseHTTPMiddleware` does not). `access.client_key(headers: Mapping[str, str]) -> str`. `create_live_app(load, audio_bucket: str, api_key: str | None = None)`: when `api_key` is set, it wraps the app with `KeyCheck`. `main` passes `os.environ.get("LOCAL_API_KEY") or None`.
- Rules: `GET /health` and `GET /ping` need no key. `OPTIONS` on any path gets `204` with the CORS headers and no key. HTTP without the right key: `401`, JSON `{"error": "unauthorized"}`, with the CORS headers. WebSocket without the right key: send `websocket.close` with code `1008` before accept. Every HTTP answer gets the CORS headers.

- [ ] **Step 1: Write the failing tests** (in `AccessTest`, with `FakeLiveModels` and `create_live_app(lambda: m, "B", api_key=KEY)`, `KEY = "k" * 32`)

```python
def test_no_key_401_with_cors(self):
    r = c.post("/v1/audio/transcriptions")
    self.assertEqual(r.status_code, 401)
    self.assertEqual(r.headers["access-control-allow-origin"], "*")

def test_wrong_key_401(self):
    self.assertEqual(c.post("/v1/audio/transcriptions", headers={"x-api-key": "x" * 32}).status_code, 401)

def test_three_key_forms_pass_the_check(self):
    for h in ({"x-api-key": KEY}, {"authorization": f"Bearer {KEY}"}, {"authorization": f"Token {KEY}"}):
        self.assertNotEqual(c.post("/v1/audio/transcriptions", headers=h).status_code, 401)

def test_health_and_ping_need_no_key(self):
    self.assertNotEqual(c.get("/health").status_code, 401)
    self.assertNotEqual(c.get("/ping").status_code, 401)

def test_options_preflight_needs_no_key(self):
    r = c.options("/v1/listen")
    self.assertEqual(r.status_code, 204)
    self.assertEqual(r.headers["access-control-allow-headers"], "content-type, x-api-key, authorization")

def test_websocket_without_key_is_closed_before_accept(self):
    with self.assertRaises(WebSocketDisconnect) as e:
        with c.websocket_connect("/v1/listen"):
            pass
    self.assertEqual(e.exception.code, 1008)

def test_websocket_with_token_key_gets_ready(self):
    with c.websocket_connect("/v1/listen", headers={"authorization": f"Token {KEY}"}) as ws:
        ...  # same first message as the existing ListenTest ready test

def test_no_api_key_no_middleware(self):
    c = TestClient(create_live_app(lambda: m, "B"))
    self.assertNotEqual(c.post("/v1/audio/transcriptions").status_code, 401)
```

- [ ] **Step 2: Run the engine tests.** Expected: the new tests fail (`api_key` is not a parameter).
- [ ] **Step 3: Implement `access.py` and the `create_live_app` change.** `client_key`: `x-api-key`, else the value after `Bearer` or `Token` (scheme not case-sensitive) in `authorization`. The check fails when the key or the client key is empty.
- [ ] **Step 4: Run the engine tests.** Expected: all pass, the old `ListenTest` and `AppTest` too.
- [ ] **Step 5: Commit**: `feat(stt-b): optional key check and CORS in the engine (LOCAL_API_KEY)`

### Task 3: `scripts/stt-b-local.py`: doctor, install, start, test

**Files:**
- Create: `scripts/stt-b-local.py`
- Test: `scripts/tests/test_stt_b_local.py` (load the module as `scripts/tests/test_runpod_weights.py` does)

**Interfaces:**
- Produces (pure, tested): `check_key(value: str | None) -> str | None` (an error text, or `None` when the key is good). `whisper_revision(dockerfile_text: str) -> str` (the `revision='...'` of the faster-whisper `snapshot_download`). `server_env(environ: Mapping[str, str], root: Path, port: int) -> dict[str, str]`: a copy of `environ` plus `STT_DEVICE=mps`, `WHISPER_COMPUTE=float16`, `LIVE_PARTIAL_SECONDS=2`, `HOST=127.0.0.1`, `PORT=<port>`, `WHISPER_DIR=<root>/weights/whisper`, `MODEL=<root>/weights/pyannote`, `HF_HUB_OFFLINE=1`, `PYTHONPATH` with the `whisper_engine` and STT-A `speech_engine` service folders.
- Commands as in research 18, "Install on a Mac": `doctor`, `install`, `start [--port 8080]`, `test [--live]`. `start` calls `check_key` first and exits with code 2 and the error when it fails. `install` downloads the Pyannote folder from `gs://<GCP_PROJECT_ID>-models/stt-a-qwen3-asr-diar/pyannote` with `gcloud storage cp`, 1 file at a time, when `GCP_PROJECT_ID` is set; else from Hugging Face with `HF_TOKEN` (`pyannote/speaker-diarization-community-1`). A second run skips what exists. `test --live` runs `deployments/stt-b-whisper-turbo-fastapi/spike/listen_client.py --url ws://127.0.0.1:<port>/v1/listen --wav <wav> --gate 3` with `GATEWAY_API_KEY` set to `LOCAL_API_KEY` in the child env only.

- [ ] **Step 1: Write the failing tests**

```python
def test_check_key(self):
    self.assertIsNotNone(m.check_key(None))
    self.assertIsNotNone(m.check_key(""))
    self.assertIsNotNone(m.check_key("k" * 31))
    self.assertIsNone(m.check_key("k" * 32))

def test_whisper_revision_from_the_real_dockerfile(self):
    text = (ROOT / "deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/Dockerfile").read_text()
    self.assertEqual(m.whisper_revision(text), "0a363e9161cbc7ed1431c9597a8ceaf0c4f78fcf")

def test_server_env(self):
    env = m.server_env({"LOCAL_API_KEY": "k" * 32}, pathlib.Path("/r/.local/stt-b"), 8080)
    self.assertEqual((env["STT_DEVICE"], env["LIVE_PARTIAL_SECONDS"], env["HOST"], env["PORT"]), ("mps", "2", "127.0.0.1", "8080"))
    self.assertEqual(env["WHISPER_DIR"], "/r/.local/stt-b/weights/whisper")
    self.assertEqual(env["LOCAL_API_KEY"], "k" * 32)
```

- [ ] **Step 2: Run the script tests.** Expected: fail (module not found).
- [ ] **Step 3: Implement the script** with `argparse` subcommands. `start` runs `<venv>/bin/python -m whisper_engine.main` with `server_env(...)` and replaces the process (`os.execve`), so launchd sees the server process.
- [ ] **Step 4: Run the script tests.** Expected: pass.
- [ ] **Step 5: Run on this Mac:** `./scripts/stt-b-local.py doctor`, `install`, `start`, then in a second shell `test` and `test --live`. Expected: words with 2 speakers, and live finals. Reuse the weights in `.local/stt-b-spike/weights/` by copy, to skip the download.
- [ ] **Step 6: Commit**: `feat(stt-b): scripts/stt-b-local.py doctor, install, start and test`

### Task 4: LaunchAgents for the server and the tunnel

**Files:**
- Modify: `scripts/stt-b-local.py`
- Test: `scripts/tests/test_stt_b_local.py`

**Interfaces:**
- Produces: `plist(label: str, args: list[str], log: Path) -> bytes` (`plistlib.dumps`): `Label`, `ProgramArguments`, `RunAtLoad: true`, `KeepAlive: true`, `ThrottleInterval: 10`, `StandardOutPath` and `StandardErrorPath` = `log`, `WorkingDirectory` = repo root, `EnvironmentVariables: {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}`.
- Commands: `service install|status|restart|logs|uninstall`, `tunnel install|run|status|uninstall`, `uninstall`, as in research 18. `service install` writes `~/Library/LaunchAgents/com.custom-models.stt-b-local.plist` with `args = [<repo>/scripts/stt-b-local.py, "start"]` and runs `launchctl bootstrap gui/<uid> <plist>`. `tunnel run` reads `CLOUDFLARE_TUNNEL_TOKEN` and runs `cloudflared tunnel run` with the token in the env `TUNNEL_TOKEN` (not in argv, so `ps` does not show it). `tunnel install` stops when `cloudflared` or the token is missing.

- [ ] **Step 1: Write the failing tests**

```python
def test_plist_has_no_secret_and_has_homebrew_path(self):
    data = plistlib.loads(m.plist("com.custom-models.stt-b-local", ["/r/scripts/stt-b-local.py", "start"], pathlib.Path("/r/l.log")))
    self.assertTrue(data["RunAtLoad"] and data["KeepAlive"])
    self.assertIn("/opt/homebrew/bin", data["EnvironmentVariables"]["PATH"])
    self.assertEqual(list(data["EnvironmentVariables"]), ["PATH"])
    self.assertEqual(data["ProgramArguments"], ["/r/scripts/stt-b-local.py", "start"])
```

- [ ] **Step 2: Run the script tests.** Expected: fail.
- [ ] **Step 3: Implement `plist` and the commands.**
- [ ] **Step 4: Run the script tests.** Expected: pass.
- [ ] **Step 5: Run on this Mac:** `service install`, then `service status` (health `200`). Log out and log in, then `service status` again (gate 6). Do not run `tunnel install` yet (Task 6).
- [ ] **Step 6: Commit**: `feat(stt-b): LaunchAgents for the local server and the Cloudflare tunnel`

### Task 5: Docs

**Files:**
- Modify: `deployments/stt-b-whisper-turbo-fastapi/README.md` (new section "Local Mac": the steps of research 18 "Install on a Mac" with real values, the tunnel steps, the Meetily values `https://<tunnel hostname>` and `wss://<tunnel hostname>/v1/listen`, remove steps)
- Modify: `CLAUDE.md` (Conventions: the exception for the local Mac run to "no public services" and "gateway only", protected by `LOCAL_API_KEY`; link the README section)
- Modify: `.env.example` (`LOCAL_API_KEY`, `CLOUDFLARE_TUNNEL_TOKEN`, each with 1 comment line)
- Modify: `docs/scripts.md` (1 row for `stt-b-local.py`)
- Modify: `docs/research/18-stt-b-local-mac.md` (move the install command table to a link to the README section, so the commands are in 1 file only)

- [ ] **Step 1: Write the docs.**
- [ ] **Step 2: Run** `python3 .claude/skills/research-doc/check.py docs/research/18-stt-b-local-mac.md` and `./scripts/check.py`. Expected: OK.
- [ ] **Step 3: Commit**: `docs(stt-b): local Mac run, CLAUDE.md exception, .env.example`

### Task 6: Gates on this Mac

Run the gates of research 18 and write each result in the README section "Local Mac" (table: gate, date, result). Use the Zoom file and `two.wav` in `.local/stt-b-spike/data/`.

- [ ] **Step 1: Gates 1 to 5, 7 and 10** on `127.0.0.1`. Gate 5: peak memory (Activity Monitor or `footprint <pid>`) after 1 file job and 1 live session, with `torch.mps.empty_cache()`. Gate 7: the `AccessTest` tests and 1 `curl` without a key (`401`).
- [ ] **Step 2: Ask the user for the go of gate 8**, because the tunnel makes a public hostname. After the go: the user makes the tunnel in the dashboard and puts the token in `.env`. Run `tunnel install`, then gate 8 (live through the tunnel, 5 min of silence with `KeepAlive` every 30 s) and gate 9 (file job through the tunnel, the longest file under 100 s).
- [ ] **Step 3: Write the results** in the README and in research 18 (status line: built, gates passed). Delete `.local/stt-b-spike/` after the user agrees.
- [ ] **Step 4: Commit**: `docs(stt-b): local Mac gate results`
