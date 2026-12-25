# Local Mac run

This folder holds the shared code of the local Mac run. The models run on an Apple Silicon Mac at no cloud cost, behind 1 local gateway and 1 Cloudflare Tunnel. Design: [`docs/specs/2026-12-22-local-mac-deploy-design.md`](../docs/specs/2026-12-22-local-mac-deploy-design.md). Decisions: [research 19](../docs/research/19-local-mac-deploy.md).

All Mac-only code is in folders named `local-mac/`:

| Path | Does |
|---|---|
| `local-mac/mac.py` | The CLI. Python 3 standard library only. It loads the repo `.env` itself and never prints a `.env` value |
| `local-mac/tests/` | Unit tests, and gateway tests with the real Caddy (skipped when `caddy` is not installed). `scripts/check.py` runs them |
| `deployments/<name>/local-mac/` | 1 model: `model.json` (settings), `model.py` (hooks), its own README. Example: [STT-B](../deployments/stt-b-whisper-turbo-fastapi/local-mac/README.md) |

## How it works

```mermaid
flowchart LR
    C["Client<br/>(Meetily, UI, curl)"] -->|"HTTPS / WSS<br/>+ LOCAL_API_KEY"| CF["Cloudflare Tunnel<br/>(cloudflared agent)"]
    CF --> GW["Gateway (Caddy)<br/>127.0.0.1:8687<br/>key check, CORS"]
    GW -->|"/stt-b/* (prefix removed)"| S["STT-B engine<br/>127.0.0.1:8688"]
    GW -->|"/tts-b/* (prefix removed)"| T["TTS-B server<br/>127.0.0.1:8689"]
```

- Each process is 1 LaunchAgent: `com.custom-models.<model>`, `com.custom-models.gateway`, `com.custom-models.tunnel`. A plist runs `mac.py run <model>` (or `gateway run`, `tunnel run`). That command loads `.env` and replaces itself with the server. launchd starts it at login and after a crash. No secret is in a plist.
- The gateway checks the key in 3 forms: `x-api-key: <key>`, `Authorization: Bearer <key>`, `Authorization: Token <key>`. A missing or wrong key gets `401`, also on a WebSocket upgrade. `/<model>/health` and `/gateway/health` need no key. `OPTIONS` gets `204`. Every answer has the CORS headers.
- The public hostname is `https://models.kovalchuk.win`. Every call needs the model prefix: `/<model>/*` goes to that model with the prefix removed. There is no default model: any other path gets `404` (`{"error":"unknown model: use /<model>/..."}`). Example: `https://models.kovalchuk.win/stt-b/v1/audio/transcriptions`.
- Caddy reads `LOCAL_API_KEY` from the deploy clone `.env` itself (`--envfile`), at each request. The Caddyfile (`.local/Caddyfile`) has no key.
- A log filter in the Caddyfile writes `REDACTED` in place of the `X-Api-Key` and `Authorization` headers. Caddy writes all request headers to `gateway.log` when a proxied answer fails (for example, a client hangs up). Without the filter, the log had the plain key.
- Everything binds to `127.0.0.1`. No port is open to the network.

## The deploy clone

The agents, the ports and `.local/` belong to 1 clone, the deploy clone. Its path is `MAC_DEPLOY_DIR` (default `~/custom-models-mac`). The commands that write a plist, start, stop or deploy exit with code 2 in another clone. `run --port`, `install`, `test`, `status`, `doctor` and `logs` work in any clone.

Do not edit files in the deploy clone. `deploy` stops when the clone has local changes.

State in `.local/` (git-ignored): `deployed-sha`, `Caddyfile`, `logs/` (`gateway.log`, `tunnel.log`, `deploy.log`) and 1 folder per model (`.local/<model>/`, with `logs/server.log`). A log over 50 MB moves to `<name>.log.1` when its process starts.

### The deploy clone `.env`

Caddy reads this file. Put only the Mac lines in it. Do not put a comment after a value: a value that starts with a space stops Caddy, and Caddy cuts an unquoted value at the first `#`. Put a value with `#` in quotes. `mac.py doctor` checks the file and names a bad line (never the value).

```sh
LOCAL_API_KEY=<32+ characters: python3 -c "import secrets; print(secrets.token_urlsafe(32))">
CLOUDFLARE_TUNNEL_TOKEN=<token of the tunnel>
HF_TOKEN=<Hugging Face token, for the weights>
MAC_MEMORY_GB=16
MAC_DEPLOY_DIR=/Users/<you>/custom-models-mac
```

- Weights: a model can also get its weights from the GCS bucket. Then set `GCP_PROJECT_ID` and `GOOGLE_APPLICATION_CREDENTIALS` (path to the key file) in place of `HF_TOKEN`. See the README of the model.
- `MAC_MEMORY_GB`: `deploy` fails before any restart when the sum of `memory_gb` of the served models is above this value. Default 16.
- Set `MAC_DEPLOY_DIR` in the `.env` of your developer clone too, when the deploy clone is not at the default path.

### Cloudflare API access (developer clone)

The tunnel config (public hostnames and their services) is kept in Cloudflare, not on the Mac. To read or change it without the dashboard, put 2 lines in the `.env` of the developer clone. Do not put them in the deploy clone `.env`: Caddy reads that file, and no Mac process needs them.

```sh
CLOUDFLARE_API_TOKEN=<API token: Account > Cloudflare Tunnel: Edit, Zone > DNS: Edit>
CLOUDFLARE_ACCOUNT_ID=<account that owns the tunnel>
```

- Read the tunnels: `GET https://api.cloudflare.com/client/v4/accounts/<account id>/cfd_tunnel?is_deleted=false`, with the header `Authorization: Bearer <token>`.
- Read the ingress rules of 1 tunnel: `GET .../cfd_tunnel/<tunnel id>/configurations`. The hostname of the local Mac run must have the service `http://127.0.0.1:8687`.
- The `connections[].client_id` of a tunnel is the connector ID that the local `cloudflared` shows on `http://127.0.0.1:20241/ready`. Use it to find the tunnel of this Mac.
- A change of a public hostname also needs its DNS record (`Zone > DNS: Edit`).

## Setup on a new Mac

1. Install the tools: `brew install uv ffmpeg caddy cloudflared`.
2. Make the deploy clone: `git clone git@github.com:koval-yurko/custom-models-inference.git ~/custom-models-mac`. When SSH does not work, clone over HTTPS and let `gh` give the credential: `git -c credential.helper='!gh auth git-credential' clone https://github.com/koval-yurko/custom-models-inference.git ~/custom-models-mac`, then `git -C ~/custom-models-mac config credential.helper '!gh auth git-credential'` (so `deploy` can run `git fetch`).
3. Write `~/custom-models-mac/.env` (section above).
4. In the Cloudflare dashboard, make a tunnel. Give it a public hostname with the service `http://127.0.0.1:8687`. Put its token in `.env` as `CLOUDFLARE_TUNNEL_TOKEN`. When the Mac already runs `cloudflared` as a system daemon (`cloudflared service install`, the developer Mac does), keep it: point its public hostname to `http://127.0.0.1:8687`, skip `mac.py tunnel install`, and leave `CLOUDFLARE_TUNNEL_TOKEN` out. `status` then shows the process ID of that `cloudflared`.
5. In the deploy clone, run `local-mac/mac.py doctor`. Fix each `FAIL`.
6. Run `local-mac/mac.py tunnel install` (not with a system daemon, see step 4), then `local-mac/mac.py deploy`. The first deploy installs every served model, starts it, runs its test and starts the gateway. The first STT-B install downloads about 5 GB.
7. Check: `local-mac/mac.py status`, then a call through the tunnel (see the README of the model).

## How a merge deploys

```mermaid
flowchart LR
    M["merge to master"] -->|"a watch path,<br/>local-mac/ or the workflow changed"| W["workflow local-mac.yml<br/>(GitHub)"]
    W -->|"job"| R["runner on the Mac<br/>com.custom-models.runner"]
    R --> D["mac.py deploy &lt;sha&gt;<br/>in the deploy clone"]
```

1. A merge to `master` changes a path in the `paths` list of `.github/workflows/local-mac.yml`. The list holds every `watch` path of the `model.json` files (as `<folder>**`), `local-mac/**` and the workflow file. A docs-only merge starts no job.
2. GitHub gives the job to the runner with the labels `self-hosted`, `macOS`, `ARM64`, `local-mac`.
3. The job runs `"${MAC_DEPLOY_DIR:-$HOME/custom-models-mac}/local-mac/mac.py" deploy "$GITHUB_SHA"`. It has no checkout step and no secret. `deploy` fetches `master`, checks out the merge commit and reconciles the Mac (section "`deploy`"). Only the changed models restart.
4. A failed deploy rolls back and makes the job red. GitHub sends its normal failure message.

Jobs run 1 at a time (`concurrency: local-mac`, no cancel). To deploy again by hand, run the workflow from the **Actions** tab (`workflow_dispatch`) on `master`, or run `local-mac/mac.py deploy` in the deploy clone.

When you add a model or change a `watch` list, change the `paths` list in the same commit. The `local-mac` tests (`./scripts/check.py`) fail when they differ.

The Mac must be awake and logged in for the job to run. A queued job waits for the runner for up to 24 hours, then GitHub cancels it. Then run the workflow again by hand.

## Runner

A self-hosted GitHub Actions runner on the Mac runs the deploy workflow (section "How a merge deploys"). It connects out to GitHub, so no port opens. It runs as the agent `com.custom-models.runner` from a folder inside the deploy clone, like the runners of the other repos on this Mac:

| Path | Holds |
|---|---|
| `local-mac/actions-runner/job-started.sh` | The job-started hook (in git). 1 line: it runs `mac.py runner guard` |
| `local-mac/actions-runner/runner/` | The runner program, its credentials, `.env`, `.path` and its work folder `_work/` (git-ignored). Do not run `git clean -x` in the deploy clone |

### Register the runner

1. Turn on the fork approval setting first. The repo is public. On GitHub, open the repo **Settings**, **Actions**, **General**. Under "Approval for running fork pull request workflows from contributors", select **Require approval for all external contributors**. Save.
2. In the deploy clone, run `local-mac/mac.py runner register`. It:
   - downloads the latest runner for macOS ARM64 to `local-mac/actions-runner/runner/` and checks its SHA-256 against the release notes,
   - gets a one-time registration token with `gh` (never printed; without `gh`, it asks you to type the token from **Settings**, **Actions**, **Runners**, **New self-hosted runner**),
   - runs `config.sh` with the name `custom-models-mac` and the label `local-mac`,
   - makes the credential files readable only by you, copies `runsvc.sh`, and writes the hook path to the runner `.env` and the `PATH` to `.path`.
3. Run `local-mac/mac.py runner install`. The agent starts `runsvc.sh` with `ACTIONS_RUNNER_SVC=1`, so a runner self-update restarts it in place. `local-mac/mac.py runner status` and `status` show the agent. The log is `.local/logs/runner.log`.

After GitHub removed the runner (14 days offline), run `local-mac/mac.py runner register --replace`, then `runner install`.

The runner has the labels `self-hosted`, `macOS`, `ARM64` and `local-mac`. To remove it: `local-mac/mac.py runner uninstall`, then remove the runner on GitHub (or run `./config.sh remove --token <token>` in `local-mac/actions-runner/runner/`).

### Who can use the runner

1. The fork approval setting (above): a pull request from a fork runs no workflow until you approve it.
2. The workflow: it runs only on a push to `master` and on `workflow_dispatch`. It has no `pull_request` trigger, no checkout and no secret.
3. The hook: before each job, the runner runs `job-started.sh`, which runs `mac.py runner guard`. The job fails before its first step unless the repo is `koval-yurko/custom-models-inference`, the ref is `master`, the workflow is `.github/workflows/local-mac.yml` on `master`, the event is `push` or `workflow_dispatch`, and the actor and the triggering actor are `koval-yurko`. A push can change a workflow file, but it cannot change this check: the check changes only when the deploy clone checks out a new commit.

The Mac must be awake for a job to run. The runner does not keep the Mac awake.

## Move from the old run (`scripts/stt-b-local.py`)

The old run used the developer clone, the agent `com.custom-models.stt-b-local` (the engine on 8687, with its own key check) and `com.custom-models.stt-b-tunnel`. The new run keeps the tunnel origin (`http://127.0.0.1:8687`), the hostname and the key.

1. Make the deploy clone and its `.env` (steps 1 to 3 above). Copy `LOCAL_API_KEY` and `CLOUDFLARE_TUNNEL_TOKEN` from the old `.env` without printing them. Do not copy the inline comments.
2. Move the weights, the speaker library and the test data. Do not move the venv: `install` makes a new one fast from the `uv` cache.

   ```sh
   mkdir -p ~/custom-models-mac/.local/stt-b
   mv <developer clone>/.local/stt-b/{weights,speakers,data} ~/custom-models-mac/.local/stt-b/
   ```

3. Remove the old agents (the old script is deleted). `doctor` warns while they exist:

   ```sh
   launchctl bootout gui/$(id -u)/com.custom-models.stt-b-local
   launchctl bootout gui/$(id -u)/com.custom-models.stt-b-tunnel
   rm ~/Library/LaunchAgents/com.custom-models.stt-b-local.plist ~/Library/LaunchAgents/com.custom-models.stt-b-tunnel.plist
   ```

4. In the deploy clone: `local-mac/mac.py doctor`, then `local-mac/mac.py tunnel install` (not with a system daemon, see "Setup on a new Mac", step 4), then `local-mac/mac.py deploy`.
5. Check with `local-mac/mac.py status` and a call through the tunnel.

## Commands

Run `local-mac/mac.py <command>` from the root of a clone. "Deploy clone" means that the command exits with code 2 in another clone.

| Command | Does | Deploy clone |
|---|---|---|
| `doctor` | Read-only checks: arm64, `uv`, `ffmpeg`, `caddy`, `cloudflared`, 10 GB free disk, `LOCAL_API_KEY`, `.env` lines that Caddy rejects, the `model.json` files, the old agents. Prints the fix for each failure | No |
| `status` | Each model: `serve` in git, agent state, pid, port, health code. Then the gateway, the tunnel, the runner and `deployed-sha` | No |
| `install <model>` | The `install` hook: venv and weights in `.local/<model>/`. Skips what exists | No |
| `run <model> [--port N]` | The server in the foreground (the agent runs this). `--port`: a test from a developer clone | No |
| `test <model> [--port N]` | The `test` hook against the server port (not through the gateway) | No |
| `logs <model>` | The last 40 lines of `.local/<model>/logs/server.log` | No |
| `start <model>` | Writes the plist, starts the agent, waits for health (`health_timeout_s`) | Yes |
| `restart <model>` | `launchctl kickstart -k`, waits for health. Starts the agent when it is not loaded | Yes |
| `stop <model>` | Stops the agent and deletes its plist. The next `deploy` starts a served model again | Yes |
| `deploy [<sha>]` | Reconciles the Mac to a commit (default: `HEAD`). See below | Yes |
| `gateway reload` | Writes `.local/Caddyfile`, starts or restarts the gateway agent, waits for `/gateway/health` | Yes |
| `gateway run` | Caddy in the foreground (the agent runs this) | No |
| `runner register [--replace]\|install\|status\|uninstall` | The GitHub runner in `local-mac/actions-runner/runner/` (section "Runner"). `install` exits 2 when the runner is not registered | Yes (not `status`) |
| `runner guard` | The job check that the runner hook runs. Exit 1 refuses the job | No |
| `tunnel install\|status\|uninstall` | The agent of `cloudflared`. The token goes in its environment, not in the plist or in `ps` | Yes (not `status`) |
| `uninstall [<model>]` | Stops 1 model and deletes `.local/<model>/`. With no model: every agent, then `.local/` | Yes |

### `deploy`

1. Stop when the clone has local changes (`git status`, untracked files are ignored).
2. With a SHA: `git fetch origin master` and `git checkout --detach <sha>`.
3. Replace itself with the `mac.py` of that commit (hidden command `apply`), so a change to `mac.py` acts in the same deploy.
4. Check every `model.json`: unique names and ports, `watch` paths exist, the memory sum.
5. Stop each model with `"serve": false` that has an agent.
6. Each served model that is not loaded starts. Each served model whose `watch` paths, `model.json` or `model.py` changed since `.local/deployed-sha` restarts. Each start or restart runs `install`, waits for health and runs `test`. The first deploy (no `deployed-sha`) counts every served model as changed.
7. Restart the gateway when the Caddyfile text changed, `local-mac/` changed, a model stopped or started, or the gateway is not loaded.
8. Pass: write the SHA to `.local/deployed-sha`, exit 0.

A failure before any change on the Mac (for example the step 4 check, or an `install` hook) only checks out `<deployed-sha>` again and exits 1. A later failure rolls back: `git checkout --detach <deployed-sha>`, then the old `mac.py` reconciles every model that the failed attempt stopped, started or restarted, and restarts the gateway. The deploy then exits 1. A roll back that fails prints the models that are not healthy, keeps `deployed-sha` and exits 1. Every step goes to the terminal and to `.local/logs/deploy.log`.

## Add a model

1. Make `deployments/<name>/local-mac/` with `model.json`, `model.py`, `README.md` and `tests/test_model.py`. Copy the STT-B folder as a start.
2. `model.json`:

   | Key | Meaning |
   |---|---|
   | `name` | The model name: the agent label, the gateway prefix `/<name>/`, the folder `.local/<name>/` |
   | `serve` | `true` to run it. `false`, merged, stops it at the next deploy |
   | `port` | A free port on `127.0.0.1`, not 8687 (the gateway) |
   | `memory_gb` | An estimate of the peak memory |
   | `health`, `health_timeout_s` | The health path, and the wait for `200` after a start |
   | `watch` | Repo paths. A change under one of them restarts the model at a deploy |

3. `model.py` has 3 hooks. Each gets `ctx` (`ctx.repo`, `ctx.dir` = `.local/<name>/`, `ctx.port`, `ctx.env`):
   - `install(ctx) -> int`: makes the venv and gets the weights. Skips what exists. 0 = pass.
   - `command(ctx) -> (argv, env)`: the server argv and its full environment. Pass only an allow-list (`PATH`, `HOME`), never a `.env` secret. The server must bind to `127.0.0.1:<ctx.port>` and must not check a key.
   - `test(ctx) -> int`: a real call to `127.0.0.1:<ctx.port>`. 0 = pass.
4. Add each `watch` path, as `<folder>**`, to the `paths` list of `.github/workflows/local-mac.yml`.
5. Run `./scripts/check.py`. It runs the tests of the new folder, checks the `model.json` files, and checks that the workflow `paths` match the `watch` lists.
6. Merge. The workflow deploys the new model.
