# Local Mac deploy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A merge to `master` updates the models on the local Mac with no manual step, behind 1 local Caddy gateway, with 1 CLI that starts and stops every model.

**Architecture:** 1 stdlib CLI `local-mac/mac.py` finds every `deployments/*/local-mac/model.json`, imports the model hooks from `model.py`, and manages 1 LaunchAgent per model plus the gateway (Caddy), the tunnel and (PR 2) the runner. `deploy` reconciles the Mac to the `model.json` files of a commit and rolls back on failure. PR 2 adds a self-hosted GitHub runner and a workflow that calls `mac.py deploy <sha>`.

**Tech Stack:** Python 3 standard library (`unittest`), `launchctl`, Caddy 2 (`brew install caddy`), `cloudflared`, `uv`, GitHub Actions.

**Spec:** [`2026-12-22-local-mac-deploy-design.md`](2026-12-22-local-mac-deploy-design.md) (approved). Background: [`../research/19-local-mac-deploy.md`](../research/19-local-mac-deploy.md). Read both before Task 1.

## Global Constraints

- Python 3 standard library only, in `local-mac/mac.py` and every `model.py`. Tests use `unittest` and load files with `importlib` (pattern: `scripts/tests/test_stt_b_local.py`).
- `mac.py` loads the repo `.env` itself (copy `load_env()` from `scripts/stt-b-local.py`). Never print a `.env` value, in output, logs, errors or tests.
- Ports: gateway (Caddy) `127.0.0.1:8687`. STT-B `127.0.0.1:8688`. Everything binds to `127.0.0.1`.
- Labels: `com.custom-models.<model>`, `com.custom-models.gateway`, `com.custom-models.tunnel`, `com.custom-models.runner`. Domain `gui/<uid>`.
- `launchctl`: only `bootstrap`, `bootout`, `kickstart -k`, `print`. Never `load` or `unload`.
- Plist: `RunAtLoad` true, `KeepAlive` true, `ThrottleInterval` 10, `ExitTimeOut` 30, argv, `WorkingDirectory`, `EnvironmentVariables` with `PATH` only. No secret.
- Caddy: `--envfile <deploy clone>/.env`, minimal process env (`PATH`, `HOME`), `{env.LOCAL_API_KEY}` (never `{$LOCAL_API_KEY}`), `admin off`, `persist_config off`. Gateway reload = rewrite the Caddyfile, then `kickstart -k`.
- Key forms: `x-api-key: <key>`, `Authorization: Bearer <key>`, `Authorization: Token <key>` (scheme case-insensitive). No key for `/health`, `/ping`, `/<model>/health`. Missing or wrong key: `401`.
- CORS on every answer: `access-control-allow-origin: *`, `access-control-allow-methods: GET, POST, PUT, DELETE, OPTIONS`, `access-control-allow-headers: content-type, x-api-key, authorization`, `access-control-max-age: 600`. `OPTIONS` answers `204` with no key.
- Deploy clone: `MAC_DEPLOY_DIR` in `.env`, default `~/custom-models-mac`. Every command that writes a plist, starts, stops or deploys exits 2 when `mac.py` runs from another clone. `run <model> --port`, `status`, `doctor`, `logs` work from any clone.
- State: `.local/deployed-sha`, `.local/Caddyfile`, `.local/logs/{gateway,tunnel,runner,deploy}.log`, `.local/<model>/` (`venv/`, `weights/`, `data/`, `logs/server.log`, `speakers/`).
- Memory: `deploy` fails before any restart when the sum of `memory_gb` of the served models is above `MAC_MEMORY_GB` (default 16).
- No change to cloud Terraform, the `model` module, API Gateway, the CORS proxy, the Modal app or the cloud images. No `pull_request` or `pull_request_target` trigger. No GitHub secret.
- Docs prose in Simplified Technical English. Docs go where CLAUDE.md, "Where docs go", says.

## Review Focus

1. A deploy clone `.env` line that Caddy rejects, for example `MAC_MEMORY_GB=   # note` (value starts with a space). Expected: `doctor` names the key (no value) and fails; `deploy` fails at the gateway health wait and rolls back. Test: Task 3, `test_caddy_env_problems`.
2. The tunnel sends the public hostname as `Host`. Expected: Caddy answers for any host on `127.0.0.1:8687`, not only for `127.0.0.1`. Test: Task 4, `test_any_host_header`.
3. A key with a lowercase scheme (`bearer <key>`), an empty `LOCAL_API_KEY`, and a WebSocket upgrade with no key. Expected: the lowercase scheme passes; an empty configured key lets nothing pass; the upgrade with no key gets `401`. Test: Task 4, `test_key_forms`, `test_empty_configured_key_allows_nothing`, `test_websocket_upgrade_without_key`.
4. A deploy clone with local edits. Expected: `deploy` exits with an error before the checkout, and nothing changes. Test: Task 6, `test_dirty_tree_stops_deploy`.
5. A model stopped by hand with `mac.py stop`, then a deploy that does not change it. Expected: the deploy starts it again (git is the desired state). Test: Task 6, `test_plan_starts_a_served_model_that_is_not_loaded`.

---

## PR 1: split, CLI, gateway, LaunchAgents (manual `mac.py deploy`)

Branch: the current card branch. The first commit holds research 19, the design, this plan and the `docs/README.md` row.

### Task 0: Commit the docs

**Files:** `docs/research/19-local-mac-deploy.md`, `docs/specs/2026-12-22-local-mac-deploy-design.md`, `docs/specs/2026-12-22-local-mac-deploy-plan.md`, `docs/README.md`

- [ ] **Step 1:** `python3 .claude/skills/research-doc/check.py docs/research/19-local-mac-deploy.md` prints `OK`.
- [ ] **Step 2: Commit**

```bash
git add docs/research/19-local-mac-deploy.md docs/specs/2026-12-22-local-mac-deploy-*.md docs/README.md
git commit -m "docs: research 19, design and plan for the local Mac deploy"
```

### Task 1: `mac.py` core (models, hooks, launchd, run)

**Files:**
- Create: `local-mac/mac.py`
- Test: `local-mac/tests/test_mac.py`, `local-mac/tests/fixtures/` (2 fake model folders for tests)

**Interfaces:**
- Produces (all in `local-mac/mac.py`):
  - `ROOT: Path` (repo root of this file), `GATEWAY_PORT = 8687`, `AGENTS = ~/Library/LaunchAgents`
  - `load_env() -> None` (as `stt-b-local.py`; process env wins)
  - `@dataclass Ctx: repo: Path; dir: Path; port: int; env: Mapping[str, str]` (`dir` = `<repo>/.local/<name>/`)
  - `load_models(root: Path) -> list[dict]`: each `deployments/*/local-mac/model.json`, plus key `"folder": Path` (the `local-mac/` folder). Sorted by name.
  - `validate(models: list[dict], root: Path, memory_limit_gb: float) -> list[str]`: errors for duplicate name, duplicate port, a port equal to `GATEWAY_PORT`, not exactly 1 `default` among served models when any is served (0 or 1 when none is served), a `watch` path that does not exist under `root`, a `memory_gb` sum of served models above the limit. Empty list = valid.
  - `hooks(model: dict) -> ModuleType`: imports `model["folder"] / "model.py"` by path. Must have `install`, `command`, `test`.
  - `ctx_for(model: dict, root: Path, port: int | None = None) -> Ctx`
  - `label(name: str) -> str` -> `"com.custom-models." + name`
  - `plist(label: str, args: list[str], log: Path, workdir: Path) -> bytes` (Global Constraints values)
  - `agent_loaded(label) -> bool`, `agent_start(label, args, log) -> None` (write plist, `bootstrap`; idempotent), `agent_stop(label) -> None` (`bootout`, wait until gone, delete plist; idempotent), `agent_restart(label) -> None` (`kickstart -k`), `agent_state(label) -> dict` (`state`, `pid`, `last exit code` only, never the env block)
  - `health_code(port: int, path: str) -> int | None`, `wait_healthy(port: int, path: str, timeout_s: float) -> bool`
  - `rotate(log: Path, max_bytes=50_000_000) -> None` (moved as is)
  - `require_deploy_clone() -> None` (exit 2 with a message when `ROOT` is not `MAC_DEPLOY_DIR`)
  - `cmd_run(model_name: str, port: int | None) -> NoReturn`: `load_env`, `hooks.command(ctx)` -> `(argv, env)`, rotate `ctx.dir/logs/server.log`, `os.execve(argv[0], argv, env)`
  - CLI skeleton with `argparse`; subcommands are added by later tasks.

- [ ] **Step 1: Write the failing tests** (fixtures: `fixtures/deployments/a/local-mac/{model.json,model.py}` and `.../b/...`)

```python
def test_load_models_sorted_with_folder(self):
    ms = m.load_models(FIX)
    self.assertEqual([x["name"] for x in ms], ["a", "b"])
    self.assertEqual(ms[0]["folder"], FIX / "deployments/a/local-mac")

def test_validate_rejects_duplicate_port_gateway_port_two_defaults_missing_watch_and_memory(self):
    base = {"serve": True, "memory_gb": 5, "health": "/health", "watch": ["deployments/a/"]}
    a = {**base, "name": "a", "port": 8688, "default": True}
    self.assertEqual(m.validate([a], FIX, 16), [])
    self.assertTrue(any("port" in e for e in m.validate([a, {**base, "name": "b", "port": 8688}], FIX, 16)))
    self.assertTrue(any("8687" in e for e in m.validate([{**a, "port": 8687}], FIX, 16)))
    self.assertTrue(any("default" in e for e in m.validate([a, {**a, "name": "b", "port": 8689}], FIX, 16)))
    self.assertTrue(any("watch" in e for e in m.validate([{**a, "watch": ["nope/"]}], FIX, 16)))
    self.assertTrue(any("memory" in e for e in m.validate([a], FIX, 4)))
    self.assertEqual(m.validate([{**a, "serve": False, "default": False}], FIX, 16), [])  # nothing served: no default needed

def test_plist_values_and_no_secret(self):
    p = plistlib.loads(m.plist("com.custom-models.a", ["/x/mac.py", "run", "a"], Path("/l/server.log"), Path("/r")))
    self.assertEqual((p["KeepAlive"], p["ThrottleInterval"], p["ExitTimeOut"], p["RunAtLoad"]), (True, 10, 30, True))
    self.assertEqual(set(p["EnvironmentVariables"]), {"PATH"})

def test_hooks_import_by_path(self):
    h = m.hooks(m.load_models(FIX)[0])
    self.assertTrue(all(callable(getattr(h, n)) for n in ("install", "command", "test")))

def test_require_deploy_clone_exits_2_elsewhere(self):
    with mock.patch.dict(os.environ, {"MAC_DEPLOY_DIR": "/nowhere"}), self.assertRaises(SystemExit) as e:
        m.require_deploy_clone()
    self.assertEqual(e.exception.code, 2)

def test_agent_stop_is_idempotent(self):  # launchctl mocked: print returns 113 (not loaded)
    ...  # agent_stop on a missing label returns without error and calls no bootstrap
```

Plus `test_rotate_*` moved from `scripts/tests/test_stt_b_local.py`.

- [ ] **Step 2:** Run `cd local-mac && python3 -m unittest tests.test_mac -v`. Expected: FAIL (`mac.py` missing).
- [ ] **Step 3:** Implement the Interfaces above in `local-mac/mac.py`. Move `plist`, `domain`, `agent_*`, `health_code`, `rotate`, `load_env`, `run` from `scripts/stt-b-local.py`; add `ExitTimeOut`. `launchctl` and HTTP calls go through 2 small functions (`launchctl(*args) -> CompletedProcess`, `http_status(url) -> int | None`) so tests can mock them.
- [ ] **Step 4:** Run the tests again. Expected: PASS.
- [ ] **Step 5: Commit** `git add local-mac && git commit -m "feat(local-mac): mac.py core: models, hooks, launchd, run"`

### Task 2: STT-B model folder

**Files:**
- Create: `deployments/stt-b-whisper-turbo-fastapi/local-mac/model.json` (the JSON of the design, `port` 8688, `memory_gb` 5, `health_timeout_s` 300)
- Create: `deployments/stt-b-whisper-turbo-fastapi/local-mac/model.py`
- Move: `services/whisper_engine/requirements-mac.txt` -> `local-mac/requirements.txt` (`git mv`; the `-r` path inside it becomes `../services/whisper_engine/requirements.txt`)
- Create: `deployments/stt-b-whisper-turbo-fastapi/local-mac/README.md` (each Mac switch of the engine: `STT_DEVICE`, `WHISPER_COMPUTE`, `LIVE_PARTIAL_SECONDS`, `SPEAKERS_DIR`, `HF_HUB_OFFLINE`, with its cloud default and its Mac value)
- Test: `deployments/stt-b-whisper-turbo-fastapi/local-mac/tests/test_model.py`

**Interfaces:**
- Consumes: `Ctx` (Task 1).
- Produces (`model.py`): `install(ctx) -> int`, `command(ctx) -> tuple[list[str], dict]`, `test(ctx) -> int`. Moved helpers: `whisper_revision`, `pyannote_revision`, `gcs_files`, `gcloud`, `gcloud_env(repo)`, `pyannote_ready(dir)`, `two_voice_wav(dir)`, `multipart`.
- `command(ctx)` env: the `server_env` keys of today with `PORT=str(ctx.port)` and paths under `ctx.dir`, `PYTHONPATH` = whisper_engine and speech_engine folders under `ctx.repo`, and **no `LOCAL_API_KEY`**. argv: `[ctx.dir/venv/bin/python, -m, whisper_engine.main]`.
- `test(ctx)` posts to `http://127.0.0.1:{ctx.port}/v1/audio/transcriptions` with no key (the engine has no key check after Task 7) and returns 1 unless there are words from 2 speakers.

- [ ] **Step 1: Write the failing tests** (move the 6 pure tests of `scripts/tests/test_stt_b_local.py`, adapted to `ctx`), plus:

```python
def test_command_env_has_no_secret_and_the_mac_values(self):
    ctx = Ctx(repo=Path("/r"), dir=Path("/r/.local/stt-b"), port=8688,
              env={"LOCAL_API_KEY": "k" * 32, "HF_TOKEN": "x", "PATH": "/bin"})
    argv, env = model.command(ctx)
    self.assertEqual(argv, ["/r/.local/stt-b/venv/bin/python", "-m", "whisper_engine.main"])
    self.assertEqual((env["HOST"], env["PORT"], env["STT_DEVICE"]), ("127.0.0.1", "8688", "mps"))
    self.assertNotIn("LOCAL_API_KEY", env); self.assertNotIn("HF_TOKEN", env)

def test_real_model_json_is_valid(self):
    models = mac.load_models(ROOT)
    self.assertEqual(mac.validate(models, ROOT, 16), [])
    self.assertEqual([x["port"] for x in models if x["name"] == "stt-b"], [8688])
```

- [ ] **Step 2:** Run `cd deployments/stt-b-whisper-turbo-fastapi/local-mac && python3 -m unittest tests.test_model -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `model.py` from the `install`, `two_voice_wav`, `test` and `server_env` code of `scripts/stt-b-local.py`. Replace the module constants `LOCAL`, `ENGINE`, `SPEECH`, `STT_B` with paths from `ctx`.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(stt-b): local-mac model folder (model.json, hooks, requirements)"`

### Task 3: Model commands and `doctor`

**Files:** Modify `local-mac/mac.py`; Test `local-mac/tests/test_mac.py`

**Interfaces:**
- Consumes: Task 1, Task 2.
- Produces: subcommands `install|start|stop|restart|test|logs <model>`, `run <model> [--port]`, `status`, `doctor`, `uninstall [<model>]`. Function `caddy_env_problems(text: str) -> list[str]` (items `"line N: KEY: <reason>"`, never a value).
- `start` = `require_deploy_clone`, `agent_start(label, [mac.py, "run", name], log)`, `wait_healthy(port, health, health_timeout_s)`; exit 1 when not healthy. `stop` = `agent_stop`. `restart` = `agent_restart` + health wait (start when not loaded).
- `status`: 1 line per model (`serve`, loaded, pid, health code, port), then gateway, tunnel, runner, and `deployed-sha`.
- `doctor` checks: arm64, `uv`, `ffmpeg`, `caddy`, `cloudflared`, 10 GB free disk, `LOCAL_API_KEY` 32+ characters (`check_key` moved), `caddy_env_problems(.env)` empty, `validate(...)` empty, the old agents `com.custom-models.stt-b-local` and `com.custom-models.stt-b-tunnel` not loaded (fix text: `launchctl bootout gui/<uid>/<label>` and delete the plist).
- `uninstall <model>` = stop and delete `.local/<model>/`. `uninstall` = all models, gateway, tunnel, runner, then `.local/`.

- [ ] **Step 1: Write the failing tests**

```python
def test_caddy_env_problems(self):
    text = "# c\n\nexport A=1\nB=\"x # y\"\nC=v # note\nD=   SECRETD # note\nE\nF G=SECRETF\nH=\n"
    p = m.caddy_env_problems(text)
    self.assertEqual([x.split(":")[0] for x in p], ["line 6", "line 7", "line 8"])
    self.assertNotIn("SECRET", " ".join(p))  # a key name and a reason, never a value

def test_start_waits_for_health_and_fails_when_unhealthy(self): ...  # agent_start mocked, wait_healthy -> False => exit 1
def test_status_never_prints_env_block(self): ...  # launchctl print output with an env block; output has no "KEY="
```

- [ ] **Step 2:** Run the tests. Expected: FAIL.
- [ ] **Step 3:** Implement. `caddy_env_problems` follows the Caddy rules in the design (section "Gateway"): skip empty and `#` lines; strip `export `; error on no `=`, empty key, key with a space, value that starts with a space or tab.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(local-mac): model commands, status and doctor"`

### Task 4: Gateway (Caddyfile, `gateway run|reload`)

**Files:** Modify `local-mac/mac.py`; Test `local-mac/tests/test_mac.py`, `local-mac/tests/test_gateway_caddy.py` (runs only when `caddy` is on the PATH)

**Interfaces:**
- Consumes: `load_models`, `agent_*`, `wait_healthy`.
- Produces:
  - `caddyfile(models: list[dict], listen: int = GATEWAY_PORT) -> str` (served models only)
  - `gateway_run() -> NoReturn`: `execve` of `caddy run --config <ROOT>/.local/Caddyfile --adapter caddyfile --envfile <ROOT>/.env` with env `{"PATH", "HOME"}` only
  - `gateway_reload(models) -> bool`: write `.local/Caddyfile` when the text differs; `agent_start` when not loaded, else `agent_restart`; then `wait_healthy(GATEWAY_PORT, "/gateway/health", 30)`. Returns health.
- Caddyfile rules (the exact text is the builder's):
  - Global options: `admin off`, `persist_config off`, `auto_https off`.
  - Site `:8687` with `bind 127.0.0.1` (any `Host`).
  - `/gateway/health`: `respond 200`, no key (my call: the gateway's own health path; the model health paths go to the models).
  - `OPTIONS`: `204` with the CORS headers. Every other answer gets the CORS headers.
  - No key for `/health`, `/ping`, `/<model>/health`.
  - Key check: 1 `expression` matcher that is true only when `{env.LOCAL_API_KEY}` is not empty and the request carries it in 1 of the 3 forms (scheme case-insensitive); otherwise `respond 401` with `{"error":"unauthorized"}`.
  - `handle_path /<model>/*` -> `reverse_proxy 127.0.0.1:<port>` per served model; then a last `handle` -> the default model.

- [ ] **Step 1: Write the failing tests**

```python
def test_caddyfile_routes_and_no_key(self):
    t = m.caddyfile([{"name": "stt-b", "port": 8688, "serve": True, "default": True},
                     {"name": "x", "port": 8690, "serve": False, "default": False}])
    for s in ("admin off", "persist_config off", "bind 127.0.0.1", ":8687", "{env.LOCAL_API_KEY}",
              "handle_path /stt-b/*", "reverse_proxy 127.0.0.1:8688", "PUT, DELETE"):
        self.assertIn(s, t)
    self.assertNotIn("{$LOCAL_API_KEY}", t); self.assertNotIn("8690", t)

def test_gateway_run_env_is_minimal(self): ...  # os.execve mocked: env keys == {"PATH", "HOME"}, argv has --envfile <ROOT>/.env
```

`test_gateway_caddy.py` (`@unittest.skipUnless(shutil.which("caddy"), ...)`): start a stdlib `http.server` stub on a free port that echoes the path, write a temp `.env` with a test key, start `caddy run` on a free port with `caddyfile(...)` (listen port as a parameter), then:

```python
def test_key_forms(self):           # x-api-key, "Bearer k", "bearer k", "Token k" -> 200; wrong -> 401; none -> 401
def test_any_host_header(self):     # Host: example.trycloudflare.com -> 200
def test_prefix_removed_and_default(self):  # /stt-b/v1/x -> stub sees /v1/x; /v1/x -> stub sees /v1/x
def test_open_paths_and_options(self):      # /health, /stt-b/health, /gateway/health no key -> 200; OPTIONS -> 204 + CORS
def test_delete_passes_with_key(self):      # DELETE /v1beta/speakers/1 -> stub sees DELETE
def test_websocket_upgrade_without_key(self):  # Upgrade: websocket, no key -> 401
def test_empty_configured_key_allows_nothing(self):  # .env with LOCAL_API_KEY= -> every keyed path 401
```

- [ ] **Step 2:** Run `cd local-mac && python3 -m unittest -v`. Expected: FAIL. (Install Caddy for the integration file: `brew install caddy`.)
- [ ] **Step 3:** Implement `caddyfile`, `gateway_run`, `gateway_reload`, and the subcommands `gateway run|reload`.
- [ ] **Step 4:** Run the tests with Caddy installed. Expected: PASS (no skips).
- [ ] **Step 5: Commit** `git commit -m "feat(local-mac): Caddy gateway with key check, CORS and prefix routes"`

### Task 5: Tunnel

**Files:** Modify `local-mac/mac.py`; Test `local-mac/tests/test_mac.py`

**Interfaces:** Produces `tunnel install|run|status|uninstall`, moved from `scripts/stt-b-local.py` `tunnel()`. Label `com.custom-models.tunnel`, log `.local/logs/tunnel.log`. `run` keeps the token in `TUNNEL_TOKEN` (env, not argv). The origin stays in the Cloudflare dashboard (`http://127.0.0.1:8687`); no repo change.

- [ ] **Step 1:** Test: `tunnel run` calls `os.execvpe` with argv `[cloudflared, "tunnel", "--no-autoupdate", "run"]` and the token only in the env; `tunnel install` exits 2 without `CLOUDFLARE_TUNNEL_TOKEN`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Move and adapt the code.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(local-mac): tunnel agent"`

### Task 6: `deploy` with roll back

**Files:** Modify `local-mac/mac.py`; Test `local-mac/tests/test_mac.py`

**Interfaces:**
- Consumes: Tasks 1, 3, 4.
- Produces:
  - `changed_models(models, files: list[str], first: bool) -> set[str]`: names whose `watch` paths, or whose `local-mac/model.json` or `model.py`, appear in `files`; all served models when `first`.
  - `plan(models, loaded: set[str], changed: set[str]) -> tuple[list[str], list[str], list[str]]`: `(stop, start, restart)`. `serve` false and loaded -> stop. `serve` true and not loaded -> start. `serve` true, loaded and changed -> restart.
  - `cmd_deploy(sha: str | None) -> int`: `require_deploy_clone`; fail when `git status --porcelain` is not empty; `git fetch origin master` and `git checkout --detach <sha>` when a SHA is given; then `execve` of the new `local-mac/mac.py apply <sha> --from <deployed-sha or "">`.
  - `cmd_apply(sha, from_sha, force: set[str], rollback: bool) -> int` (hidden subcommand): `load_env`; files = `git diff --name-only <from_sha> <sha>` (first deploy when `from_sha` is empty); changed = `changed_models(...)` plus `force`; `validate` (memory limit from `MAC_MEMORY_GB`, default 16); `plan`; for stop: `agent_stop`; for start and restart: `install` hook, start or restart, health wait, `test` hook; `gateway_reload` when the Caddyfile text changes, `local-mac/` changed, or the stop or start list is not empty. Pass: write `sha` to `.local/deployed-sha` (not on a roll back), exit 0. Fail and not `rollback` and `from_sha`: `git checkout --detach <from_sha>`, then `execve` of that commit's `mac.py apply <from_sha> --from "" --force <every touched model> --rollback`. Fail in a roll back: print the models that are not healthy, keep `deployed-sha`, exit 1. A roll back that passes also exits 1 (the deploy failed).
  - Every step prints 1 line and appends it to `.local/logs/deploy.log`.

- [ ] **Step 1: Write the failing tests**

```python
def test_changed_models(self):
    ms = [{"name": "a", "serve": True, "watch": ["deployments/a/"], "folder": ROOT / "deployments/a/local-mac"}]
    self.assertEqual(m.changed_models(ms, ["deployments/a/x.py"], False), {"a"})
    self.assertEqual(m.changed_models(ms, ["docs/x.md"], False), set())
    self.assertEqual(m.changed_models(ms, [], True), {"a"})

def test_plan_starts_a_served_model_that_is_not_loaded(self):
    ms = [{"name": "a", "serve": True}, {"name": "b", "serve": False}, {"name": "c", "serve": True}]
    self.assertEqual(m.plan(ms, loaded={"b", "c"}, changed=set()), (["b"], ["a"], []))
    self.assertEqual(m.plan(ms, loaded={"a", "c"}, changed={"c"}), ([], [], ["c"]))

def test_dirty_tree_stops_deploy(self): ...       # git status mocked non-empty: exit 1, no checkout call
def test_memory_over_limit_fails_before_restart(self): ...  # MAC_MEMORY_GB=4: exit 1, no agent call
def test_failed_test_hook_rolls_back_with_force(self): ...  # test hook -> 1: checkout <from>, execve args contain
                                                             # "--rollback" and "--force" with the touched model
def test_failed_rollback_keeps_deployed_sha(self): ...       # rollback=True and a failure: deployed-sha unchanged, exit 1
def test_first_deploy_restarts_all_served(self): ...         # from_sha "" -> every served model in start/restart
```

- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(local-mac): deploy with reconcile and roll back"`

### Task 7: Remove the key check from the engine

**Files:**
- Delete: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/access.py`
- Modify: `.../whisper_engine/main.py` (`create_live_app(load, audio_bucket, speakers_dir="")`, no `api_key`, no `LOCAL_API_KEY`, no `KeyCheck`)
- Modify: `.../whisper_engine/tests/test_main.py` (delete `AccessTest`; `LocalLibraryTest` builds the app with no key and sends no key header)

- [ ] **Step 1:** Edit the tests first. Run `cd deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine && uv run --with fastapi --with httpx --with numpy --with python-multipart python -m unittest tests.test_main`. Expected: FAIL (`create_live_app` still takes `api_key`, or the import of `access` stays).
- [ ] **Step 2:** Edit `main.py` and delete `access.py`.
- [ ] **Step 3:** Run the same command. Expected: PASS. `grep -rn "access\b\|KeyCheck\|LOCAL_API_KEY" whisper_engine/` finds nothing.
- [ ] **Step 4: Commit** `git commit -m "refactor(stt-b): key check and CORS move to the local Mac gateway"`

### Task 8: Remove the old script, wire the checks, update the docs

**Files:**
- Delete: `scripts/stt-b-local.py`, `scripts/tests/test_stt_b_local.py`
- Modify: `scripts/check.py` (run `local-mac/tests` like `scripts/tests`; add `d / "local-mac"` to the folders of `py_tests`)
- Modify: `.terraformignore` (add `local-mac/` and `**/local-mac/`)
- Create: `local-mac/README.md` (tools; the deploy clone and its `.env` template with no inline comments: `LOCAL_API_KEY`, `CLOUDFLARE_TUNNEL_TOKEN`, `HF_TOKEN` or `GCP_PROJECT_ID`, `MAC_MEMORY_GB`, `MAC_DEPLOY_DIR`; the move from the old run (design, "Move from the current Mac run"); every command of `mac.py`; how to add a model)
- Modify: `deployments/stt-b-whisper-turbo-fastapi/README.md` section "Local Mac" (keep the anchor; short text; STT-B commands with real values: `mac.py install stt-b`, `test stt-b`, the local call to `127.0.0.1:8687`; link to both `local-mac/README.md` files)
- Modify: `CLAUDE.md` (script rule: exception `local-mac/`; the local Mac bullet names the Caddy gateway on 8687, `local-mac/README.md` and, in PR 2, the workflow)
- Modify: `docs/scripts.md` (replace the `stt-b-local.py` row with a `local-mac/mac.py` row), `.env.example` (`LOCAL_API_KEY` comment says "key of the local Mac gateway"; add `MAC_MEMORY_GB=16` and `MAC_DEPLOY_DIR=` with their comments), `docs/research/19-local-mac-deploy.md` (question 10: a note that Caddy listens on 8687 and STT-B on 8688, see the design)

- [ ] **Step 1:** Delete and edit the files.
- [ ] **Step 2:** Run `./scripts/check.py`. Expected: `All checks passed.` and the lines `python tests (local-mac)` for STT-B and the shared `local-mac` tests.
- [ ] **Step 3:** Run `grep -rn "stt-b-local.py\|requirements-mac" --exclude-dir=.git . | grep -v "docs/research/18\|docs/specs/2026-12-15"`. Expected: no output (gate 9).
- [ ] **Step 4:** Run `python3 .claude/skills/research-doc/check.py docs/research/19-local-mac-deploy.md`. Expected: `OK`.
- [ ] **Step 5: Commit** `git commit -m "chore(local-mac): remove stt-b-local.py, wire checks, update docs"`

### Task 9: Move the Mac and run the PR 1 gates (on the Mac, by the developer or with the developer's go)

No code. Follow `local-mac/README.md`, "Move from the current Mac run". If a step is wrong, fix the README first.

- [ ] **Step 1:** Make the deploy clone at the PR 1 branch, its `.env`, and move `.local/stt-b/` from the developer clone. `brew install caddy`. `local-mac/mac.py doctor` passes.
- [ ] **Step 2:** Remove the old agents. `mac.py tunnel install`, then `mac.py deploy`. Expected: exit 0; `mac.py status` shows STT-B healthy on 8688 and the gateway, the tunnel and `deployed-sha`.
- [ ] **Step 3: Gate 6:** through the tunnel hostname: `/stt-b/v1/listen` and `/v1/listen` both stream (`tools/listen_client.py`); a call with no key gets `401`; `OPTIONS` gets the CORS headers; a `DELETE` on the speaker library works. The local call to `127.0.0.1:8687` with the key works.
- [ ] **Step 4: Gate 3 and 4 by hand:** a commit that changes `whisper_engine/` -> `mac.py deploy <sha>` exits 0 and `status` shows the new SHA. A commit that breaks the STT-B start -> exit 1, and STT-B answers `200` on the old SHA.
- [ ] **Step 5: Gate 7:** `MAC_MEMORY_GB=4 mac.py deploy` fails before any restart.
- [ ] **Step 6:** Write the gate results in research 19 (a short "Evidence" section, no key or hostname). Commit, push, open PR 1.

---

## PR 2: runner and workflow

Branch: from `master` after PR 1 is merged.

### Task 10: Runner agent

**Files:** Modify `local-mac/mac.py`, `local-mac/README.md`; Test `local-mac/tests/test_mac.py`

**Interfaces:** Produces `runner install|status|uninstall`. Label `com.custom-models.runner`. The plist runs `~/actions-runner/run.sh` (`RUNNER_DIR` constant; `install` exits 2 with the README step when `~/actions-runner/.runner` is missing, which means `config.sh` did not run). Log `.local/logs/runner.log`. `status` and the root `status` include it.

- [ ] **Step 1:** Test: the runner plist argv is `[<home>/actions-runner/run.sh]` and `WorkingDirectory` is the runner folder; `install` exits 2 without `.runner`.
- [ ] **Step 2:** Run. Expected: FAIL.
- [ ] **Step 3:** Implement. README: the 4 manual runner steps of research 19, question 6 (registration token used once, `./config.sh --url <repo URL> --token <token> --labels local-mac --unattended`), and the fork approval setting.
- [ ] **Step 4:** Run. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -m "feat(local-mac): runner agent"`

### Task 11: Workflow and paths check

**Files:**
- Create: `.github/workflows/local-mac.yml` (the YAML of the design; `paths` as a block list, 1 quoted path per line, each watch folder as `<folder>**`, plus `"local-mac/**"` and `".github/workflows/local-mac.yml"`; the job step runs `"$MAC_DEPLOY_DIR/local-mac/mac.py" deploy "$GITHUB_SHA"` with `MAC_DEPLOY_DIR` defaulting to `$HOME/custom-models-mac` in the step)
- Test: `local-mac/tests/test_mac.py`
- Modify: `CLAUDE.md` (the local Mac bullet names the workflow), `docs/scripts.md` (1 line for the workflow), `local-mac/README.md` ("How a merge deploys")

**Interfaces:** Produces `workflow_paths(text: str) -> list[str]` (the quoted items under `paths:`) and `expected_paths(models) -> list[str]` (sorted union of `<watch>**` plus the 2 fixed entries).

- [ ] **Step 1: Write the failing tests**

```python
def test_workflow_paths_match_watch_lists(self):
    text = (ROOT / ".github/workflows/local-mac.yml").read_text()
    self.assertEqual(sorted(m.workflow_paths(text)), m.expected_paths(m.load_models(ROOT)))

def test_workflow_is_safe(self):
    text = (ROOT / ".github/workflows/local-mac.yml").read_text()
    for bad in ("pull_request", "secrets.", "actions/checkout"):
        self.assertNotIn(bad, text)
    for good in ("branches: [master]", "workflow_dispatch", "cancel-in-progress: false", "contents: read",
                 "[self-hosted, macOS, ARM64, local-mac]"):
        self.assertIn(good, text)
```

- [ ] **Step 2:** Run. Expected: FAIL (no workflow file).
- [ ] **Step 3:** Write the workflow and the 2 functions.
- [ ] **Step 4:** Run `./scripts/check.py`. Expected: `All checks passed.`
- [ ] **Step 5: Commit** `git commit -m "feat(local-mac): deploy workflow on the self-hosted Mac runner"`

### Task 12: Runner setup and the PR 2 gates (on the Mac and GitHub, with the developer)

- [ ] **Step 1: Gate 1:** the repo setting "Require approval for all external contributors" is on. Then register the runner (README) and run `mac.py runner install`; `mac.py status` shows it.
- [ ] **Step 2:** Merge PR 2. Expected: the workflow runs on the Mac and is green (it deploys the merge commit).
- [ ] **Step 3: Gate 2:** a docs-only merge starts no job. A change in `speech_engine/` starts a job that restarts STT-B only (`deploy.log`).
- [ ] **Step 4: Gates 3 and 4** through the workflow (as Task 9, step 4).
- [ ] **Step 5: Gate 5:** a merge with `"serve": false` for STT-B stops it and removes its route; after a reboot and login it is still stopped. Set `"serve": true` again by merge.
- [ ] **Step 6: Gate 8:** after a reboot and login, `mac.py status` shows the runner, the gateway, the tunnel and STT-B up with no manual step.
- [ ] **Step 7:** Add the PR 2 gate results to research 19 and update its status line. Commit and open a PR.
