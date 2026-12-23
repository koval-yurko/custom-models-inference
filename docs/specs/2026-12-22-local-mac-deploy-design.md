# Design: automatic deploy of several models on the local Mac

- Status: draft, waiting for approval. No code is built.
- Date: 2026-12-22.
- Reference: (see Reference)(https://caddyserver.com/docs/extending-caddy/placeholders) (`{$VAR}` is filled in at parse time, `{env.VAR}` at run time), [Caddy global options](https://caddyserver.com/docs/caddyfile/options) (`admin off`, `persist_config`; the config persists by default).
- Source: [`../research/19-local-mac-deploy.md`](../research/19-local-mac-deploy.md). That file has the options of each question, the reasons and the sources. This spec has only what the build needs. "Question N" in this spec means a question in that file.
- Earlier design: [`2026-12-15-stt-b-local-mac-design.md`](2026-12-15-stt-b-local-mac-design.md) (STT-B on the Mac, research 18). This design keeps its wire contract and its tunnel, and replaces its script `scripts/stt-b-local.py`.

## Intent

The developer runs STT-B on the MacBook behind a Cloudflare Tunnel. Today each change needs `git pull`, `install` and a restart by hand. The developer wants a merge to `master` to update the Mac with no manual step.

The developer also wants the Mac to serve more than 1 model later, all loaded at the same time, behind 1 hostname and 1 key. 1 CLI starts and stops every model, and the LaunchAgents run the same CLI code. A model stops when a merge marks it off.

The code and the docs must show clearly which parts run only on the Mac.

Success: a merge that changes the STT-B engine updates the Mac in a few minutes. The current clients (Meetily and the clients on the Mac) see no change in address, key or contract.

## Goals

| # | Goal | Measured by |
|---|---|---|
| G1 | A merge to `master` that changes a watched path deploys to the Mac, with no manual step | Gates 2 and 3 |
| G2 | Only the models whose watched paths changed restart | Gate 2 |
| G3 | A failed deploy goes back to the last good commit, and the job is red | Gate 4 |
| G4 | 1 hostname and 1 key reach all served models. STT-B also answers on the paths without a prefix | Gate 6 |
| G5 | `"serve": false` in `model.json`, merged, stops a model, and it stays stopped after a reboot | Gate 5 |
| G6 | 1 CLI (`local-mac/mac.py`) starts, stops and checks every model, the gateway, the tunnel and the runner | Unit tests, gate 8 |
| G7 | All Mac-only code is in folders named `local-mac/` (plus the 1 workflow file) | Gate 9 |

## Non-goals

- No change to the cloud: Terraform, the `model` module, API Gateway, the CORS proxy, the Modal app and the cloud images stay as they are.
- No second local model in this build. The parts support several models, but only STT-B gets a `model.json`.
- No change to the STT-B wire contract or to the test UI.
- No Slack message for a Mac deploy. The GitHub failure message is enough (question 5).

## Anti-goals

- A port open on the Mac. The gateway and the engines bind to `127.0.0.1`. `cloudflared` and the runner connect out.
- A secret in a plist, in the Caddyfile, in a log, in git or in a GitHub secret. Caddy gets the key only from an env file, not from the global environment (user rule).
- A workflow that runs code from a pull request on the Mac: no `pull_request` or `pull_request_target` trigger.
- An automatic change to the developer clone. The servers run from a separate deploy clone.
- A change in what the current clients send or get.

## Approaches

Research 19 compared the ways for each part. 1 sensible way is left:

| Part | Chosen | Rejected, and why |
|---|---|---|
| How a merge reaches the Mac | Self-hosted GitHub runner on the Mac (question 1, B) | A pull loop (5 min wait, log only on the Mac). A push over SSH (needs a way into the Mac) |
| Mac in the cloud stack | No. The Mac stays outside the `model` module and the GCP gateway | A `mac` platform in `deploy.yaml` and the facade (research 18, M1, and question 8, W2): the gateway cannot reach the Mac without a way in, and Python has no YAML reader in the standard library |
| Local gateway | Caddy (question 10, G2) | Reuse of the cloud CORS proxy (changes every cloud proxy). An own proxy (about 150 lines to write). Path rules in `cloudflared` (no prefix removal, key check in each engine) |
| Start and stop | 1 LaunchAgent per model, 1 CLI (question 9, P1) | 1 supervisor process (a second process manager). `brew services` or pm2 (1 more tool, not made for a venv server) |
| Model list | `local-mac/model.json` in each model (question 8, W1) | A `deploy.yaml` entry (YAML, Terraform check). 1 root list (settings far from the model) |

Delivery: the developer chose **2 pull requests**. PR 1 builds the split, the CLI, the gateway and the LaunchAgents, and the developer runs `mac.py deploy` by hand. PR 2 adds the runner and the workflow. A runner problem does not block PR 1.

## Design

### Folders (question 7, S4)

```
local-mac/                                  # shared, Mac only (new)
  mac.py                                    # the CLI, Python 3 standard library, loads .env
  tests/test_mac.py
  README.md                                 # Mac setup: tools, .env lines, deploy clone, tunnel, runner, fork setting
deployments/stt-b-whisper-turbo-fastapi/
  local-mac/                                # STT-B, Mac only (new)
    model.json
    model.py                                # hooks install(ctx), command(ctx), test(ctx)
    requirements.txt                        # moved from services/whisper_engine/requirements-mac.txt
    README.md                               # the Mac switches of STT-B, its cloud default and its Mac value
    tests/test_model.py
.github/workflows/local-mac.yml             # PR 2 (the only Mac file outside a local-mac/ folder)
```

Removed: `scripts/stt-b-local.py`, `scripts/tests/test_stt_b_local.py`, `services/whisper_engine/requirements-mac.txt`, `whisper_engine/access.py` and its use in `main.py` (with its tests). The other Mac switches of the engine stay (`STT_DEVICE`, `WHISPER_COMPUTE`, `LIVE_PARTIAL_SECONDS`, `SPEAKERS_DIR`, `local_library.py`).

`mac.py` finds the models with `deployments/*/local-mac/model.json` and imports each `model.py` by path. A model has no other link to the shared part.

### Ports (my call, a change to research 19)

Research 19 put Caddy on port 8680 and needed 1 change of the tunnel origin in the Cloudflare dashboard. This design puts **Caddy on `127.0.0.1:8687`**, the port the tunnel and the Mac clients use today, and moves **STT-B to `127.0.0.1:8688`**. The tunnel origin, the Mac client settings and the key do not change. The clients already send the key, so they work through Caddy with no change. Research 19, question 10 gets a note about this.

### `model.json` (question 8, W1)

```json
{
  "name": "stt-b",
  "serve": true,
  "default": true,
  "port": 8688,
  "memory_gb": 5,
  "health": "/health",
  "health_timeout_s": 300,
  "watch": [
    "deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/",
    "deployments/stt-a-qwen3-asr-diar/services/speech_engine/",
    "deployments/stt-b-whisper-turbo-fastapi/local-mac/"
  ]
}
```

- `default: true` on exactly 1 served model gives it the paths without a prefix. Changed 2026-12-24: the field is removed, there is no default model, and a path without a model prefix gets `404`. The hostname is `models.kovalchuk.win`.
- `memory_gb` is an estimate of the peak memory. `deploy` fails before any restart when the sum over served models is above `MAC_MEMORY_GB` (`.env`, default 16).
- `health_timeout_s` is the wait for `200` on `health` after a start or restart (my call: the first STT-B start loads 3 models).

### Which clone `mac.py` acts on (my call, after the review)

- The agents (`com.custom-models.*`), ports 8687 and 8688, and `.local/` belong to the deploy clone. Its path is `MAC_DEPLOY_DIR` in `.env`, default `~/custom-models-mac`.
- Every command that writes a plist, starts, stops or deploys stops with an error when `mac.py` runs from another clone. This prevents a silent switch of an agent to the developer clone.
- `mac.py run <model> --port <port>` in the foreground works from any clone, with that clone's `.local/`. This is the pre-merge test on the Mac (for example STT-B on port 8689). `status`, `doctor` and `logs` are read-only and work from any clone.

### Model hooks (`model.py`)

Each hook is a plain function that gets `ctx`: `ctx.repo` (deploy clone root), `ctx.dir` (`.local/<model>/`), `ctx.port`, `ctx.env` (the loaded `.env`).

| Hook | Does | STT-B |
|---|---|---|
| `install(ctx)` | Makes the venv and gets the weights. Skips what exists | The current `install` of `stt-b-local.py` |
| `command(ctx)` | Returns `(argv, env)`: the server argv and its env allow-list | `[venv python, -m, whisper_engine.main]` with `HOST=127.0.0.1`, `PORT`, `STT_DEVICE=mps` and the other current values. No `LOCAL_API_KEY` |
| `test(ctx)` | Returns 0 when the server answers correctly on `127.0.0.1:<port>` | The 2-voice WAV to `/v1/audio/transcriptions`, 2 speakers expected |

### CLI `local-mac/mac.py` (question 9, P1)

| Command | PR | Does |
|---|---|---|
| `doctor` | 1 | Read-only: Apple Silicon, `uv`, `ffmpeg`, `caddy`, `cloudflared`, disk, ports, `.env` keys, memory sum, old `stt-b-local` agents |
| `run <model>` | 1 | Loads `.env`, calls `command`, rotates the log, `execve`. The LaunchAgent runs this |
| `install\|start\|stop\|restart\|test\|logs <model>` | 1 | 1 model |
| `status` | 1 | Each model: `serve` in git, agent state, pid, health, port. Also gateway, tunnel, runner, deployed SHA |
| `deploy [<sha>]` | 1 | The reconcile below. No SHA: the current `HEAD` |
| `gateway run\|reload` | 1 | Caddy, see below |
| `tunnel install\|run\|status\|uninstall` | 1 | As today. The origin stays `http://127.0.0.1:8687` |
| `runner install\|status\|uninstall` | 2 | The LaunchAgent `com.custom-models.runner` for `~/actions-runner/run.sh` |
| `uninstall [<model>]` | 1 | Stop and delete the files of 1 model, or of the whole Mac run |

Note (2026-12-22, PR 2, developer request): the runner lives in `local-mac/actions-runner/runner/` of the deploy clone (git-ignored), like the runners of the other repos on the Mac, not in `~/actions-runner/`. `mac.py runner register` downloads and registers it, the agent starts `runsvc.sh` (with `ACTIONS_RUNNER_SVC=1`), and a job-started hook (`local-mac/actions-runner/job-started.sh` -> `mac.py runner guard`) refuses every job that is not the owner's `local-mac.yml` run on `master`. No `caffeinate`. See `local-mac/README.md`, "Runner".

launchd rules (all 12 rules of question 9 apply). The main ones:

- Labels: `com.custom-models.<model>`, `com.custom-models.gateway`, `com.custom-models.tunnel`, `com.custom-models.runner`. Domain `gui/<uid>`.
- Only `bootstrap`, `bootout`, `kickstart -k`, `print`. Never `load` or `unload`.
- Start = write the plist, `bootstrap`, wait for health. Stop = `bootout`, delete the plist. Restart = `kickstart -k`, wait for health.
- Every command is idempotent and exits 0 when the state is already right.
- Plist: `KeepAlive` true, `ThrottleInterval` 10, `ExitTimeOut` 30, argv, work folder, `PATH`. No secret.
- Log per process in `.local/<model>/logs/server.log` (or `.local/logs/<name>.log`), rotated at each start.

### `deploy` (question 5, F1)

1. Stop with an error when the deploy clone has local changes.
2. With a SHA: `git fetch origin master`, `git checkout --detach <sha>`.
3. Read every `model.json`. Check: unique names and ports, 0 or 1 default, memory sum.
4. For each model with `serve: false` that has an agent: stop it.
5. For each model with `serve: true` that is new, has a changed `model.json`, or has a changed `watch` path (`git diff --name-only <deployed-sha> <sha>`): `install`, start or restart, health wait, `test`.
6. Write `.local/Caddyfile` and reload the gateway when the file changed or `local-mac/` changed.
7. Pass: write the SHA to `.local/deployed-sha`. Fail: roll back (below), then exit 1.

With no `.local/deployed-sha` (the first deploy), every served model counts as changed.

My calls on details, after the review:

- **Same code as the commit.** After `git checkout` in step 2, `deploy` replaces itself (`execve`) with the `mac.py` of the new commit, which runs steps 3 to 7. So a change to `mac.py` takes effect in the same deploy.
- **A failure** is any of: a check in step 3, `install`, a start or restart, a health wait, `test`, the Caddyfile write or the gateway restart.
- **Roll back** = `git checkout --detach <deployed-sha>`, `execve` of that commit's `mac.py`, and a deploy with a forced list: every model that the failed attempt started, restarted or stopped is reconciled again (the models stopped in step 4 start again when the old commit serves them), and the gateway restarts. The other models are not touched.
- **A failed roll back** leaves `deployed-sha` unchanged, prints the models that are not healthy, and exits 1. `status` shows the difference. The next deploy or `workflow_dispatch` tries again.

### Gateway (question 10, G2)

- Caddy reads the deploy clone `.env` itself (developer request, 2026-12-22). `mac.py gateway run` calls `execve` for `caddy run --config .local/Caddyfile --adapter caddyfile --envfile <deploy clone>/.env` with a minimal process environment (`PATH`, `HOME`). There is no copy of the key in another file.
- Why this is safe: the deploy clone `.env` has only the Mac lines (section "Deploy clone"), so Caddy gets no cloud key. Caddy does not overwrite a variable that the process environment already has, and the minimal environment has no `LOCAL_API_KEY`, so the value always comes from `.env`.
- Caddy's env file rules (from the Caddy source, `cmd/main.go`, `parseEnvFile`): full-line `#` comments, empty lines, `export ` and quoted values are allowed. In an unquoted value, Caddy cuts the value at the first `#`. A line with no `=`, a key with a space, or a value that starts with a space stops Caddy. So a value with `#` must be in quotes. `mac.py doctor` checks `.env` against these rules and names a bad key, with no value in the output. A bad line also makes the gateway health wait fail, so `deploy` fails and rolls back.
- The Caddyfile is generated from the served `model.json` files. It uses the runtime placeholder `{env.LOCAL_API_KEY}`, not the parse-time form `{$LOCAL_API_KEY}` (my call, after the review). Caddy fills `{$...}` in once at load and keeps the real key in its running config. `{env....}` is read from the process environment at each request, so the key is never in the config (see Reference).
- Global options: `admin off` (no admin API on `localhost:2019`) and `persist_config off` (no `autosave.json`). With no admin API, `caddy reload` is not possible, so **`gateway reload` = write the Caddyfile, then `launchctl kickstart -k` of the gateway agent**, then wait until `/health` answers. A gateway restart closes the open connections for about 1 s. It happens only when the route set or `local-mac/` changes.
- Caddy listens on `127.0.0.1:8687`.
- Key check: an `expression` matcher (CEL) compares the request to `{env.LOCAL_API_KEY}`, and is false when that value is empty. It accepts the same 3 forms as the cloud gateway and today's engine: `x-api-key: <key>`, `Authorization: Bearer <key>`, `Authorization: Token <key>`. A WebSocket upgrade uses the same headers. Wrong or missing key: `401` before the upgrade. Today `access.py` closes the WebSocket before accept, so a client with a bad key also gets a failed handshake today. Clients with the right key see no change.
- No key for `/<model>/health` and `/gateway/health` (`/health` and `/ping` were open until 2026-12-24).
- `OPTIONS` answers `204` with the CORS headers, and every answer gets the CORS headers. The values are the ones of `access.py` today, with 1 change (my call): the allowed methods are `GET, POST, PUT, DELETE, OPTIONS`, because the speaker library has `PUT` and `DELETE` routes and gate 6 tests a `DELETE`.
- `/<model>/*` goes to that model with the prefix removed (`handle_path`). Other paths get `404` (until 2026-12-24 they went to the default model).
- When the gateway agent is not running, `reload` starts it.

### Workflow (PR 2, questions 2 and 3)

```yaml
on:
  push:
    branches: [master]
    paths: [<union of the watch lists>, "local-mac/**", ".github/workflows/local-mac.yml"]
  workflow_dispatch:
concurrency: { group: local-mac, cancel-in-progress: false }
permissions: { contents: read }
jobs:
  deploy:
    runs-on: [self-hosted, macOS, ARM64, local-mac]
    steps:
      - run: ~/custom-models-mac/local-mac/mac.py deploy "$GITHUB_SHA"
```

- No checkout step and no secret. The job runs only the deploy clone.
- Before the runner registers, the repo setting "Require approval for all external contributors" is on (gate 1).

### Deploy clone (question 4, D2)

- `~/custom-models-mac/`, a normal clone of the repo.
- Its `.env` has only the Mac lines: `LOCAL_API_KEY`, `CLOUDFLARE_TUNNEL_TOKEN`, `MAC_MEMORY_GB` (optional), and `HF_TOKEN` for the weights.
- State in `.local/`: `deployed-sha`, `Caddyfile`, `logs/`, and `.local/<model>/` (`venv/`, `weights/`, `data/`, `logs/`).
- The current weights in the developer clone can be moved (not downloaded again). `local-mac/README.md` gives the step.

### Move from the current Mac run (PR 1)

`local-mac/README.md` lists the steps in order:

1. Make the deploy clone and its `.env`. Move `.local/` from the developer clone.
2. `brew install caddy`. Run `mac.py doctor`.
3. Remove the old agents: `scripts/stt-b-local.py service uninstall` and `tunnel uninstall` (or `launchctl bootout` of `com.custom-models.stt-b-local` and `com.custom-models.stt-b-tunnel`, then delete the plists). `doctor` warns while they exist.
4. `mac.py tunnel install`, then `mac.py deploy`.
5. Check with `mac.py status` and a call through the tunnel.

### Checks and docs

- `scripts/check.py`: run `local-mac/tests/` and every `deployments/*/local-mac/tests/`. Check unique ports and names, 0 or 1 default, each `watch` path exists. In PR 2: the workflow `paths` equal the union of the `watch` lists plus the 2 fixed entries.
- `.terraformignore`: add `local-mac/` and `**/local-mac/`.
- The STT-B `Dockerfile`: confirm that it does not copy `local-mac/` (it copies only `services/whisper_engine/`).
- `CLAUDE.md`: the script rule gets the `local-mac/` exception. The local Mac bullet names the gateway, `local-mac/README.md` and the workflow.
- `docs/scripts.md`, the STT-B README (section "Local Mac"), `.env.example` (`MAC_MEMORY_GB`), research 19 (the port note).

## Gates

The 9 gates of research 19, section "Gates before the build", with 2 changes:

- Gate 6 uses the tunnel hostname, and the local call goes to `127.0.0.1:8687` (Caddy), not 8680.
- Gates 1 to 5 and 8 are for PR 2. In PR 1, gate 3 and gate 4 run with `mac.py deploy <sha>` by hand, and gate 8 checks the gateway, the tunnel and STT-B (no runner).

## Calls made in this design (not decided by the developer)

- Caddy on port 8687, STT-B on port 8688 (section "Ports").
- Caddy reads the deploy clone `.env` directly (`--envfile`), not a copy (developer request). `{env.LOCAL_API_KEY}`, `admin off`, `persist_config off`, and gateway reload as an agent restart (section "Gateway").
- CORS methods widened to `PUT` and `DELETE`. A bad key on a WebSocket gets `401` before the upgrade.
- Agents only from the deploy clone. Foreground `run --port` for a pre-merge test from any clone.
- The deploy runs the new commit's `mac.py`. The roll back reconciles every model that the failed attempt touched.
- `health_timeout_s` in `model.json`.

## Left to the builder

- The exact Caddyfile (matchers, CORS header block), within the rules above.
- How `mac.py` splits into functions, and the test doubles for `launchctl`, `git` and HTTP.
- The `ctx` type (a small dataclass or a dict).
- The time limits other than `health_timeout_s` and `ExitTimeOut`.
