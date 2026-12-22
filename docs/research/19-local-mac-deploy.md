# Research 19: Several models on the local Mac, with 1 local gateway, launchd start and stop from 1 CLI, and automatic deploy by a self-hosted GitHub Actions runner

- Status: decided and built (PR 10 and PR 11, 2026-12-22). All 9 gates ran: 7 pass, gates 8 and 9 pass in part (see "Evidence"). All local models are loaded at the same time. Decided: B (self-hosted runner), E1 (`push` to `master` with `paths`), K1 (no `pull_request` trigger, approval for outside contributors, same macOS user), D2 (fixed deploy clone), F1 (roll back on a failed check), L1 (runner LaunchAgent from the Mac CLI), S4 (shared `local-mac/` plus 1 per model), W1 (`model.json` with `serve`), P1 (1 LaunchAgent per model, 1 CLI), G2 (Caddy, key from an env file). A build card uses the decided options.
- Date: 2026-12-22.
- Cost of this research: $0 (web research and a code read, no run).

This page has the system design (today and target) and the decision for each question, with the options, a recommendation and the evidence.

## Need

The developer runs models on the own Mac at no cloud cost. Today only STT-B runs there (research 18, [`18-stt-b-local-mac.md`](18-stt-b-local-mac.md)), and each update needs a manual `git pull` and restart. The Mac must run several models, behind 1 domain, update itself after a merge to `master`, and the code must show clearly what runs only on the Mac. Requirement source: the Kanban card "New deployment method - Local Mac".

| Need | Value |
|---|---|
| Models | 1 or more models on the Mac, all loaded at the same time |
| Address | 1 tunnel hostname. The first path segment picks the model (`/stt-b/...`). The default model also answers without a prefix |
| Key | 1 key from `.env` (`LOCAL_API_KEY`) for all local models, in the same forms as the cloud gateway |
| Start and stop | 1 CLI for all models. The LaunchAgents run the same code as the CLI. A model stops when a merge to `master` marks it off |
| Trigger | A merge to `master` that changes code a local model runs |
| Manual steps per deploy | 0 |
| Failed deploy | The Mac goes back to the last good commit, and the developer gets a message |
| Memory | All models together stay inside a budget, so the Mac stays usable (24 GB unified memory) |
| Cost | $0 |
| Code split | A reader sees from the path that a file runs only on the Mac. Each model keeps 1 engine code base for the cloud and the Mac |

Project rules that every option must keep:

- The cloud deployments do not change. Modal, Vertex AI and Runpod keep the API Gateway and the CORS proxy.
- The local Mac run stays an exception to "clients use the API Gateway only": a Cloudflare Tunnel goes to the Mac, and a key from `.env` protects it (research 18, question 6).
- The Mac opens no port. The runner and `cloudflared` connect out. Every server on the Mac listens on `127.0.0.1` only.
- No secret goes into the repo, a plist or a GitHub secret. The Mac reads its `.env`.
- Helper code is Python 3, standard library only. No shell scripts.
- Reuse what exists: the commands of `scripts/stt-b-local.py` (`install`, `service`, `tunnel`, `test`), its LaunchAgent code (`agent_install`, `agent_state`), its health check, its env allow-list (`server_env`) and its log rotation.

## System today

STT-B runs on the Mac from the developer's own clone, as the LaunchAgent `com.custom-models.stt-b-local` on `127.0.0.1:8687`. `cloudflared` runs as a second LaunchAgent and sends the tunnel hostname straight to the engine. The engine itself checks `LOCAL_API_KEY` and adds CORS (`whisper_engine/access.py`). A change on `master` reaches the Mac only by hand. The repo has 1 workflow, `.github/workflows/pr-agents.yml`, on GitHub-hosted runners.

### The local path (from research 18)

```mermaid
flowchart LR
    C["Client outside the Mac"]
    CF["Cloudflare Tunnel<br/>public hostname"]
    subgraph mac["MacBook (developer clone)"]
        T["cloudflared<br/>LaunchAgent"]
        E["whisper_engine<br/>127.0.0.1:8687<br/>LaunchAgent"]
    end
    C -->|"HTTPS / WSS + LOCAL_API_KEY"| CF
    CF --> T
    T --> E

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    class C,CF public
    class T,E private
    style mac fill:#f5f9ff,stroke:#2563eb
```

### Where the Mac-only code is today

| Group | Files | Runs on |
|---|---|---|
| Only for the Mac | `scripts/stt-b-local.py`, `scripts/tests/test_stt_b_local.py`, `services/whisper_engine/requirements-mac.txt`, the README section "Local Mac" of STT-B, `LOCAL_API_KEY` and `CLOUDFLARE_TUNNEL_TOKEN` in `.env.example`, research 18 and its spec and plan | Mac |
| Shared engine with Mac switches | `whisper_engine/logic.py` (`STT_DEVICE`, `WHISPER_COMPUTE`), `live.py` (`LIVE_PARTIAL_SECONDS`), `models.py` (the `mps` cache branch), `main.py` (`LOCAL_API_KEY`, `SPEAKERS_DIR`), `access.py` (on only when `LOCAL_API_KEY` is set), `local_library.py` (the own speaker library of the Mac run) | Cloud and Mac |
| Shared code from another model | `deployments/stt-a-qwen3-asr-diar/services/speech_engine/` (STT-B imports it) | Cloud and Mac |

- The Mac-only files are in 3 folders, and 1 CLI knows only STT-B.
- The LaunchAgent code (`plist`, `agent_install`, `agent_state`) has no model in it, so other models can use it.
- A change in the STT-A folder `speech_engine/` changes the Mac server too.

## Summary of the questions

| # | Question | Recommended option | Status |
|---|---|---|---|
| 1 | [How does a merge reach the Mac?](#question-1-how-does-a-merge-reach-the-mac) | B. Self-hosted GitHub Actions runner on the Mac | **Decided** |
| 2 | [Which events start a deploy?](#question-2-which-events-start-a-deploy) | E1. `push` to `master` with a `paths` filter, and `workflow_dispatch` | **Decided** |
| 3 | [How is the runner protected on a public repo?](#question-3-how-is-the-runner-protected-on-a-public-repo) | K1. No `pull_request` trigger, approval for all outside contributors, the job runs only the deploy clone | **Decided** |
| 4 | [Which clone do the Mac servers run from?](#question-4-which-clone-do-the-mac-servers-run-from) | D2. 1 fixed deploy clone, separate from the developer clone | **Decided** |
| 5 | [What does a deploy do, and what happens when it fails?](#question-5-what-does-a-deploy-do-and-what-happens-when-it-fails) | F1. Reconcile, check, and roll back to the last good commit on a failure | **Decided** |
| 6 | [How does the runner itself keep running?](#question-6-how-does-the-runner-itself-keep-running) | L1. A LaunchAgent made by the Mac CLI | **Decided** |
| 7 | [How is the Mac-only code kept apart from the cloud code?](#question-7-how-is-the-mac-only-code-kept-apart-from-the-cloud-code) | S4. A shared `local-mac/` at the repo root, plus a `local-mac/` folder in each model | **Decided** |
| 8 | [Where is the list of local models, and how does a model stop?](#question-8-where-is-the-list-of-local-models-and-how-does-a-model-stop) | W1. `local-mac/model.json` in each model, with `serve` | **Decided** |
| 9 | [How do models start and stop on the Mac?](#question-9-how-do-models-start-and-stop-on-the-mac) | P1. 1 LaunchAgent per model, managed by 1 CLI with the current `launchctl` commands | **Decided** |
| 10 | [Which local gateway routes 1 domain to the models?](#question-10-which-local-gateway-routes-1-domain-to-the-models) | G2. Caddy, with a config file that the CLI makes from the model files, and the key from an env file | **Decided** |

## Target system

### Today and target in 1 table

| | Today | Target |
|---|---|---|
| Models on the Mac | STT-B only | Each model with `local-mac/model.json` and `"serve": true` |
| Address | Tunnel hostname straight to the STT-B engine | Tunnel hostname to the local gateway `127.0.0.1:8680`. `/<model>/...` goes to the model. The default model also answers without a prefix |
| Key check and CORS | In the STT-B engine (`access.py`) | In the local gateway, 1 place for all models. The engines get no key |
| CLI | `scripts/stt-b-local.py`, STT-B only | `local-mac/mac.py <command> [<model>]` for all models |
| Processes | 2 LaunchAgents (server, tunnel) | 1 LaunchAgent per model, plus gateway, tunnel and runner |
| Update after a merge | `git pull`, `install`, `service restart` by hand | The workflow `local-mac.yml` runs `mac.py deploy <sha>` on the Mac runner |
| Clone | The developer clone | The deploy clone `~/custom-models-mac/` |
| Stop a model | `service uninstall` by hand | A merge sets `"serve": false`. The next deploy stops it and keeps it off after a reboot |
| Memory check | None | `deploy` fails before a start when the `memory_gb` sum of the served models is over `MAC_MEMORY_GB` (default 16) |

### The local path with several models

```mermaid
flowchart LR
    C["Client outside the Mac"]
    CF["Cloudflare Tunnel<br/>1 hostname"]
    subgraph mac["MacBook (deploy clone)"]
        T["cloudflared"]
        GW["local gateway (Caddy)<br/>127.0.0.1:8680<br/>key check, CORS"]
        S["stt-b engine<br/>127.0.0.1:8687"]
        L["other model<br/>127.0.0.1:86xx"]
    end
    C -->|"HTTPS / WSS + LOCAL_API_KEY"| CF
    CF --> T
    T --> GW
    GW -->|"/stt-b/... and default"| S
    GW -->|"/model/..."| L

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    class C,CF public
    class T,GW,S,L private
    style mac fill:#f5f9ff,stroke:#2563eb
```

### The deploy path

```mermaid
flowchart LR
    DEV["Developer<br/>merge to master"]
    GH["GitHub Actions<br/>local-mac.yml"]
    subgraph mac["MacBook"]
        R["actions runner<br/>LaunchAgent"]
        DC["deploy clone<br/>~/custom-models-mac"]
        A["model, gateway<br/>LaunchAgents"]
    end
    DEV --> GH
    GH -->|"job (runner polls out)"| R
    R -->|"deploy SHA"| DC
    DC -->|"reconcile"| A

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    class DEV,GH public
    class R,DC,A private
    style mac fill:#f5f9ff,stroke:#2563eb
```

### One deploy in time

```mermaid
sequenceDiagram
    participant G as GitHub
    participant R as Runner (Mac)
    participant D as mac.py deploy
    participant M as Model LaunchAgents
    participant W as Gateway LaunchAgent
    G->>R: job for commit SHA
    R->>D: mac.py deploy SHA
    D->>D: git checkout --detach SHA, read every model.json
    D->>D: memory check (sum of memory_gb of served models)
    D->>M: serve false: stop (bootout, delete the plist)
    D->>M: serve true and changed: install, restart, wait for health, test
    D->>W: write the Caddyfile, reload the gateway
    alt every step passes
        D->>D: write SHA to .local/deployed-sha
        R->>G: job success
    else a step fails
        D->>D: deploy the SHA in .local/deployed-sha again
        R->>G: job failure (GitHub sends the failure message)
    end
```

### What the build changes

| Part | Change |
|---|---|
| `local-mac/` (repo root, new) | `mac.py` (the shared CLI, from the model-free parts of `scripts/stt-b-local.py`), `tests/`, `README.md` (Mac setup: tools, `.env` lines, tunnel, runner, fork setting) |
| `deployments/stt-b-whisper-turbo-fastapi/local-mac/` (new) | `model.json`, `model.py` (the STT-B hooks: install weights, server command and env, test), `requirements.txt` (moved from `services/whisper_engine/requirements-mac.txt`), `README.md` (the STT-B part of the section "Local Mac") |
| `scripts/stt-b-local.py`, `scripts/tests/test_stt_b_local.py` | Removed. Their code moves to `local-mac/mac.py` and the STT-B `model.py`, with their tests |
| `whisper_engine/access.py` and its use in `main.py` | Removed. The gateway checks the key and adds CORS. The other Mac switches stay (`STT_DEVICE`, `WHISPER_COMPUTE`, `LIVE_PARTIAL_SECONDS`, `SPEAKERS_DIR`, `local_library.py`) |
| `.github/workflows/local-mac.yml` (new) | Questions 2 and 3. `paths` is the union of the `watch` lists of all `model.json` files, plus `local-mac/**` |
| `scripts/check.py` | Runs `local-mac/tests/` and each `deployments/*/local-mac/tests/`. New checks: unique ports, the workflow `paths` match the `watch` lists, each `watch` path exists |
| `.terraformignore` | Add `local-mac/`, so a remote run does not upload the Mac code |
| `CLAUDE.md` | The script rule gets 1 exception (`local-mac/`). The local Mac bullet names the gateway, `local-mac/README.md` and the workflow |
| `docs/scripts.md`, the STT-B README, `.env.example` | New paths and commands. `.env.example` gets `MAC_MEMORY_GB` (optional) |
| Cloud Terraform, API Gateway, CORS proxy, Modal app, cloud images | No change |

---

## Question 1: How does a merge reach the Mac?

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| A. Pull-based updater | A LaunchAgent runs `git fetch` every 5 min and deploys when a watched path changed | Nothing comes in, no GitHub credential on the Mac | Up to 5 min wait. The run log is only on the Mac | No |
| **B. Self-hosted GitHub Actions runner** | A workflow on `push` to `master` runs on the Mac runner and calls the Mac CLI | Starts in seconds. The run log and the failure message are in GitHub | A public repo and a self-hosted runner: see question 3. 1 more process on the Mac | **Yes** |
| C. Platform `local` in `deploy.yaml`, pushed by `deploy.py` over SSH | `deploy.py` connects to the Mac and runs the steps | Same command as the cloud platforms | Needs a way into the Mac, which research 18 avoids | No |

### Decision: option B

**Status: decided. A merge reaches the Mac through a self-hosted GitHub Actions runner on the same Mac.**

Why:

- The deploy starts a few seconds after the merge, and its log and result are in the GitHub UI.
- The runner connects out to GitHub, so the Mac still opens no port.
- A lost because of its delay and its log on the Mac only. C lost because it needs a way into the Mac.

---

## Question 2: Which events start a deploy?

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **E1. `push` to `master` with `paths`, plus `workflow_dispatch`** | `on: push: branches: [master], paths: [...]`. `workflow_dispatch` deploys by hand | Only merged code. No run for a docs change | The `paths` list must match the models (`check.py` tests it) | **Yes** |
| E2. `push` to `master`, no `paths` | Every merge deploys | No list to keep | A deploy for each docs or Terraform merge | No |
| E3. `release` or a tag | Deploy only a tagged commit | Full control | A manual step per deploy | No |

How the paths work with several models:

- Each `model.json` has a `watch` list: the folders its server runs. STT-B: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/`, `deployments/stt-a-qwen3-asr-diar/services/speech_engine/` and `deployments/stt-b-whisper-turbo-fastapi/local-mac/`.
- The workflow `paths` is the union of all `watch` lists, plus `local-mac/**` and the workflow file. `check.py` fails when they differ.
- `deploy` restarts only a model whose `watch` paths changed between `.local/deployed-sha` and the new SHA (`git diff --name-only`). A change in `local-mac/` restarts the gateway only. A new model or a `model.json` change always applies.

Other workflow settings:

- `concurrency: { group: local-mac, cancel-in-progress: false }`, so deploys run one after the other.
- `runs-on: [self-hosted, macOS, ARM64, local-mac]`. The label `local-mac` keeps other jobs off this runner.
- `permissions: { contents: read }`.
- When the Mac sleeps, the job waits in the queue. GitHub cancels a job that waits 24 hours for a self-hosted runner (not verified). Then `workflow_dispatch` deploys the last commit.

### Decision: option E1

**Status: decided. A deploy starts on a `push` to `master` that changes a watched path, or by hand with `workflow_dispatch`.**

Why:

- Only merged code deploys, and a docs or Terraform merge restarts nothing.
- A change to 1 model restarts only that model, so live sessions on the other models stay open.

---

## Question 3: How is the runner protected on a public repo?

The repo is public. GitHub recommends that you do not use self-hosted runners with public repositories, because a fork pull request can run code on the runner machine [GH1] [OW1]. On this Mac, that code could read the developer's files. A repo under a personal account has no runner groups, so every workflow of the repo can ask for the runner label (not verified).

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **K1. Trigger and settings, same macOS user** | (1) No `pull_request` or `pull_request_target` trigger. (2) Repo setting "Approval for running fork pull request workflows from contributors" = "Require approval for all external contributors" [GH2]. (3) The job checks out nothing: it runs `mac.py` of the deploy clone with the commit SHA. (4) No GitHub secret in the job. (5) Each model server gets an env allow-list | No new macOS user. The LaunchAgents and the Metal GPU work as today | A fork pull request that adds its own workflow file with the `local-mac` label can still run on the Mac after the developer approves it. So the developer must read every `.github/workflows/` change in a fork pull request before approval [GH2] | **Yes** |
| K2. K1, plus a separate macOS user | The runner, the deploy clone and the servers run as a user that has only the Mac `.env` | An approved fork run cannot read the developer's cloud keys | A LaunchAgent needs that user to be logged in. Otherwise the servers must be LaunchDaemons, and Metal (MPS) from a LaunchDaemon is not verified | No, unless a spike proves MPS in a LaunchDaemon |
| K3. Make the repo private | Fork pull requests from outside are not possible | Removes the risk | Changes how the project is shared | No |
| K4. Ephemeral runner (`--ephemeral`) | The runner takes 1 job, then must register again | No state between jobs | The servers and weights must stay between jobs, so this protects nothing here | No |

### Decision: option K1

**Status: decided. The runner runs as the developer's macOS user, protected by the trigger, the fork approval setting and a job that runs only the deploy clone.**

Why:

- Code from a fork can run on the Mac only after the developer approves it.
- The job runs only `mac.py` of the deploy clone at a commit on `master`, never a file from a pull request.
- K2 stays the upgrade path if outside contributors start to send pull requests.

---

## Question 4: Which clone do the Mac servers run from?

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| D1. The runner workspace (`actions/checkout`) | The LaunchAgents point into `~/actions-runner/_work/...` | Standard Actions flow | `actions/checkout` cleans the folder, so `.local/` (the weights) and `.env` go away | No |
| **D2. 1 fixed deploy clone** | `~/custom-models-mac/`, with its own `.env` and `.local/`. The deploy runs `git fetch` and `git checkout --detach <sha>` there | The developer clone is never touched. The weights and the venvs stay. The LaunchAgent paths never change | 1 more clone with all weights on disk | **Yes** |
| D3. The developer clone | The deploy runs `git pull` in the clone the developer works in | No extra clone | An automatic checkout can overwrite or block on local edits | No |

Facts for D2:

- The deploy clone `.env` has only the Mac lines: `LOCAL_API_KEY`, `CLOUDFLARE_TUNNEL_TOKEN`, `MAC_MEMORY_GB`, and `HF_TOKEN` or `GCP_PROJECT_ID` for weight downloads. No HCP, Modal or Runpod key.
- The deploy stops with an error when the tree has local changes, so nobody loses work.
- Each model keeps its files in `.local/<model>/` (`venv/`, `weights/`, `data/`, `logs/`). Shared state is in `.local/` (`deployed-sha`, `Caddyfile`, gateway and runner logs).

### Decision: option D2

**Status: decided. The Mac servers run from 1 fixed deploy clone, `~/custom-models-mac/`.**

Why:

- It keeps the developer clone and the servers apart.
- The weights and the venvs stay between deploys.
- The clone has only the Mac keys, which makes the K1 risk smaller.

---

## Question 5: What does a deploy do, and what happens when it fails?

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **F1. Reconcile, check, roll back** | `deploy <sha>`: checkout, memory check, stop the models with `serve: false`, then for each served model that changed: `install`, `restart`, wait for health, `test`. Then write the Caddyfile and reload the gateway. On a pass, write the SHA to `.local/deployed-sha`. On a failure, deploy the SHA in `deployed-sha` again and exit with an error | The Mac keeps working after a bad merge. GitHub shows a red job | More code than a plain restart, with tests | **Yes** |
| F2. Deploy and check, no roll back | The same steps. A failure only fails the job | Less code | A bad merge leaves a model down until the next fix | No |
| F3. Deploy only | Checkout, install, restart | Least code | A broken server shows only when a client fails | No |

Facts for F1:

- The roll back is for the whole commit, so all models go back together. A model that did not change is not restarted.
- `install` skips the weights that exist. Each model's `test` is a hook in its `model.py` (STT-B: the 2-voice WAV, 2 speakers expected).
- A restart closes open WebSocket sessions of that model. Clients already treat every close as a drop and reconnect (research 16).
- The Mac `.env` has no Slack token, so F1 uses the GitHub failure message only.

### Decision: option F1

**Status: decided. A deploy reconciles and checks the models, and goes back to the last good commit on a failure.**

Why:

- The need asks for "back to the last good commit" after a failed deploy.
- The steps are the CLI commands, so a person can do the same by hand.

---

## Question 6: How does the runner itself keep running?

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **L1. A LaunchAgent from the Mac CLI** | `mac.py runner install` writes the LaunchAgent `com.custom-models.runner` that runs `~/actions-runner/run.sh` | The same code and the same `status` and `logs` as the models (question 9) | The runner download and `config.sh` stay 1 manual step | **Yes** |
| L2. The runner script `svc.sh install` | The runner package makes its own LaunchAgent [GH3] | No new code | Reports of "Load failed: 5: Input/output error" on macOS, because the script uses the old `launchctl load` (not verified) [GH4] | No |
| L3. `run.sh` in a terminal | Start by hand | No setup | Stops at logout or reboot | No |

Manual steps for the runner (in `local-mac/README.md`):

1. On GitHub, open the repo settings, Actions, Runners, and add a new self-hosted runner for macOS ARM64. GitHub shows a registration token.
2. Download the runner to `~/actions-runner/`. Run `./config.sh --url <repo URL> --token <token> --labels local-mac --unattended`. The token is used once and is not stored in the repo.
3. Set the fork approval setting of question 3.
4. Run `mac.py runner install`.

Note (2026-12-22, PR 2, developer request): the runner lives in `local-mac/actions-runner/runner/` of the deploy clone (git-ignored), like the runners of the other repos on the Mac, not in `~/actions-runner/`. `mac.py runner register` downloads and registers it, the agent starts `runsvc.sh` (with `ACTIONS_RUNNER_SVC=1`), and a job-started hook (`local-mac/actions-runner/job-started.sh` -> `mac.py runner guard`) refuses every job that is not the owner's `local-mac.yml` run on `master`. No `caffeinate`. See `local-mac/README.md`, "Runner".

### Decision: option L1

**Status: decided. The runner is a LaunchAgent that the Mac CLI makes.**

Why:

- 1 CLI manages all LaunchAgents of the Mac run in the same way.
- It avoids the known `svc.sh` problem on macOS.

---

## Question 7: How is the Mac-only code kept apart from the cloud code?

With 1 model, a `local-mac/` folder in the STT-B deployment was enough (option S1). With several models, the CLI, the gateway, the tunnel and the runner serve all models, so they cannot live in 1 model's folder.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| S1. A `local-mac/` folder in the STT-B deployment only | All Mac code in `deployments/stt-b-whisper-turbo-fastapi/local-mac/` | 1 folder | A second model must import its CLI from the STT-B folder | No |
| S2. Files stay, with labels | A header line `Runs on: local Mac only` in each file, an index page and a check | No file moves | The split is clear only to a reader of the labels | No |
| S3. A top-level `local/` tree with all model parts | `local/stt-b/`, `local/<model>/` next to `infra/` and `deployments/` | 1 tree for the Mac | The knowledge about a model is in 2 trees | No |
| **S4. Shared `local-mac/` at the root, plus `local-mac/` in each model** | The root folder has the shared parts: `mac.py`, tests, the Mac README. Each model folder has `local-mac/` with `model.json`, `model.py` (hooks), `requirements.txt` and a short README | The path shows "Mac only" at both levels. A model keeps all its parts in its own folder, as in the cloud. A new model adds 1 folder | 2 kinds of `local-mac/` folders. An exception to "all scripts in `scripts/`" | **Yes** |

The split rules for S4:

- Mac-only code is in a folder named `local-mac/`. The workflow file is the only exception, because GitHub reads workflows only from `.github/workflows/`.
- Shared engine code stays in the model's `services/` or `image/` folder. A Mac switch in it is an env value with the cloud value as the default. The model's `local-mac/README.md` lists each switch, its cloud default and its Mac value.
- The cloud images do not copy `local-mac/`. `.terraformignore` excludes it.
- `mac.py` imports the model hooks by path (`deployments/<model>/local-mac/model.py`). A model has no other link to the shared part.

The model hooks (`model.py`), each a plain function:

| Hook | Returns or does | STT-B example |
|---|---|---|
| `install(ctx)` | Makes the venv and gets the weights into `ctx.dir` (`.local/<model>/`). Skips what exists | `uv venv`, `uv pip install -r requirements.txt`, Whisper, Nemotron and Pyannote weights |
| `command(ctx)` | The argv and the env allow-list of the server | `[venv python, -m, whisper_engine.main]`, `STT_DEVICE=mps`, `HOST=127.0.0.1`, `PORT` |
| `test(ctx)` | Exit code 0 when the server answers correctly through `127.0.0.1` | The 2-voice WAV to `/v1/audio/transcriptions`, 2 speakers |

### Decision: option S4

**Status: decided. The shared Mac code is in `local-mac/` at the repo root, and each model has its own `local-mac/` folder.**

Why:

- The path `local-mac/` tells a reader where the file runs, at the shared level and in each model.
- Each model keeps 1 engine code base for the cloud and the Mac, and all its parts in 1 deployment folder.
- S1 does not scale past 1 model. S2 hides the split. S3 splits a model over 2 trees.

---

## Question 8: Where is the list of local models, and how does a model stop?

All local models are loaded at the same time. A model stops when a merge marks it off, the same way that `serve: false` in `deploy.yaml` takes a cloud platform out of service.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **W1. `local-mac/model.json` in each model, with `serve`** | `{"name": "stt-b", "serve": true, "default": true, "port": 8687, "memory_gb": 5, "health": "/health", "watch": [...]}`. `mac.py` reads all `deployments/*/local-mac/model.json` | All Mac settings of a model in its folder. JSON needs only the standard library. The same `serve` word as `deploy.yaml` | The list of served models is spread over files (`mac.py status` prints it) | **Yes** |
| W2. A `local-mac` entry in each `deploy.yaml` | A new entry next to `modal`, `vertex`, `runpod` | 1 file for all platforms of a model | Python has no YAML reader in the standard library. The Terraform `platforms` check rejects an unknown id, so `main.tf` must filter it out | No |
| W3. 1 list at the root (`local-mac/models.json`) | The names and settings of all local models in 1 file | 1 place to read | Model settings far from the model. Every model change touches a shared file | No |

Facts for W1:

- `serve: false` keeps the folder, the venv and the weights. The next deploy stops the model, removes its LaunchAgent and its gateway route. `mac.py uninstall <model>` deletes its `.local/<model>/` files by hand.
- `default: true` on exactly 1 served model gives it the paths without a prefix. STT-B is the default, so the current clients of the tunnel hostname keep working.
- `memory_gb` is an estimate of the peak memory of the server. The memory check sums the served models.
- `check.py` fails on 2 models with the same port or name, or on 0 or 2 default models.

### Decision: option W1

**Status: decided. Each model marks its Mac run in `local-mac/model.json` with `serve`.**

Why:

- A model's Mac settings are next to its code, as the cloud settings are next to its Terraform.
- It needs only `json` from the standard library.
- A merge that sets `serve: false` is the stop that the developer asked for.

---

## Question 9: How do models start and stop on the Mac?

The developer asked for 1 common way to start and stop models from the CLI, and for the LaunchAgents to use the same logic.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **P1. 1 LaunchAgent per model, managed by 1 CLI** | `mac.py` writes `com.custom-models.<model>.plist`. The plist runs `mac.py run <model>`, which replaces itself with the server (`execve`). `start`, `stop`, `restart`, `status`, `logs` call `launchctl` | launchd supervises each server: a crash restarts only that model. The CLI and launchd run the same `run` code. `stt-b-local.py` already works this way | 1 plist per model | **Yes** |
| P2. 1 supervisor LaunchAgent for all models | A Python process starts all servers as child processes and restarts them | 1 plist | A second process manager to write and test. A supervisor restart stops all models | No |
| P3. A third-party manager (`brew services`, supervisord, pm2) | The tool makes and runs the services | Less own code | 1 more tool. `brew services` is for Homebrew packages, not for a venv server. Another place to look | No |

The start and stop rules for P1 (the common practice for launchd user agents):

1. **1 code path.** launchd runs `mac.py run <model>`. It loads `.env`, builds the env allow-list and the argv from the `command` hook, rotates the log and calls `execve`. A developer who runs `mac.py run <model>` in a terminal gets exactly the same server.
2. **Current `launchctl` commands only.** `bootstrap`, `bootout`, `kickstart -k` and `print` in the domain `gui/<uid>`. Not `load` and `unload`: the man page lists them as legacy subcommands [AP2].
3. **Start** = write the plist to `~/Library/LaunchAgents/`, `launchctl bootstrap`, then wait until `GET <health>` answers `200` (a time limit per model). Start returns success only for a healthy model.
4. **Stop** = `launchctl bootout`, then delete the plist. A `bootout` alone comes back at the next login while the plist is in `~/Library/LaunchAgents`. With no plist, nothing loads it again. `launchctl disable` also persists across boots [AP2], but its man page names only the system, user and user-login domains, so its effect on `gui/<uid>` is not verified. Deleting the plist works in every case.
5. **Restart** = `launchctl kickstart -k`, then the same health wait.
6. **Idempotent.** A start of a running model, or a stop of a stopped model, does nothing and exits 0. `deploy` can run any number of times.
7. **Graceful stop.** launchd sends `SIGTERM` and sends `SIGKILL` after `ExitTimeOut` seconds. The default is system-defined [AP1], so the plist sets `ExitTimeOut` to 30 and Uvicorn can close its connections.
8. **Crash restart.** `KeepAlive` true and `ThrottleInterval` 10, as today.
9. **No secret in a plist.** The plist holds only the argv, the work folder and `PATH`. `run` reads `.env` at each start.
10. **1 log per model.** `.local/<model>/logs/server.log`, rotated at each start (the current `rotate()`).
11. **Generated plists.** `mac.py` writes every plist. Nobody edits one by hand.
12. **Git is the desired state.** `deploy` makes the Mac match the `model.json` files of the commit. `mac.py stop <model>` by hand is a temporary stop for a test: the next deploy starts the model again when it has `serve: true`. `status` shows when the Mac differs from the files.

The CLI:

| Command | Does |
|---|---|
| `mac.py doctor` | Read-only checks: Apple Silicon, `uv`, `ffmpeg`, `caddy`, `cloudflared`, disk, ports, `.env` keys, memory sum |
| `mac.py deploy [<sha>]` | Question 5. Without a SHA: the current checkout |
| `mac.py install\|start\|stop\|restart\|test\|logs <model>` | 1 model |
| `mac.py status` | Each model: `serve` in git, LaunchAgent state, pid, health, port. Also gateway, tunnel and runner |
| `mac.py run <model>` | The server in the foreground. The LaunchAgent runs this |
| `mac.py gateway run\|reload` | The local gateway (question 10) |
| `mac.py tunnel install\|run\|status\|uninstall` | As today, with the gateway port as the origin |
| `mac.py runner install\|status\|uninstall` | Question 6 |
| `mac.py uninstall [<model>]` | Stop and delete the files of 1 model, or of the whole Mac run |

### Decision: option P1

**Status: decided. Each model has 1 LaunchAgent, and 1 CLI starts and stops them with the same `run` code that launchd uses.**

Why:

- launchd is the macOS supervisor, and 1 agent per model isolates crashes and restarts.
- The CLI and the LaunchAgent share the `run` code, as the developer asked.
- `stt-b-local.py` already uses this model, so most code moves and does not change.

---

## Question 10: Which local gateway routes 1 domain to the models?

The gateway gets every request from `cloudflared`. It must check the key in the same forms as the cloud gateway (`x-api-key`, `Authorization: Bearer`, `Authorization: Token`), answer `OPTIONS` with CORS headers, remove the `/<model>` prefix, send the default model the paths without a prefix, and pass WebSockets and long uploads.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| G1. Reuse the cloud CORS proxy (`infra/modules/cors-proxy/cors_proxy.py`) | Run it on the Mac with `TARGETS` = the local models | Same key check and the same path rule (the first segment picks the target) as the cloud | It needs changes in a cloud file: plain HTTP and plain WebSocket upstream (it uses only HTTPS today), `PUT` and `DELETE` (the STT-B speaker library uses them), an auth mode with no upstream token, a bind host, and the `Authorization` header from a direct client. Each change redeploys every cloud proxy | No |
| **G2. Caddy, with a Caddyfile that `mac.py` makes** | `brew install caddy`. `mac.py gateway reload` writes `.local/Caddyfile` from the served `model.json` files: 1 `handle_path /<model>/*` with `reverse_proxy 127.0.0.1:<port>` per model, a default `handle`, a key matcher and CORS headers. The Caddyfile has `{env.LOCAL_API_KEY}`, and Caddy reads its value from the deploy clone `.env` (`caddy run --envfile`) | A mature proxy: WebSockets, streams, all methods and prefix removal with no own code [CA1] [CA2]. Reload with no dropped connections (not verified). The same Homebrew setup as `cloudflared` | 1 more tool. The key compare is not constant-time (not verified). The key forms need 3 matchers in the Caddyfile | **Yes** |
| G3. A new small gateway in `local-mac/` (standard library) | `ThreadingHTTPServer` with the key check, CORS, prefix routing and a WebSocket pipe | No new tool. Constant-time compare | About 150 lines of proxy code to write and test, a second copy of the proxy logic | No |
| G4. `cloudflared` ingress rules per path, key check in each engine | The tunnel config sends `/<model>/*` to each port | No gateway process | The dashboard hostname rules do not remove the prefix (not verified), so each engine must know its prefix. The key check and CORS stay in each engine | No |

Facts for G2:

- The key comes from a file, not from the global environment. `mac.py gateway run` replaces itself with `caddy run --config .local/Caddyfile --adapter caddyfile --envfile <deploy clone>/.env`, with a minimal process environment [CA3]. The deploy clone `.env` has only the Mac lines, so Caddy gets no cloud key. The Caddy env file reader accepts full-line comments, `export ` and quotes, and cuts an unquoted value at the first `#` (Caddy source, `cmd/main.go`). The Caddyfile uses `{env.LOCAL_API_KEY}` and has no key. The design spec `docs/specs/2026-12-22-local-mac-deploy-design.md` has the details.
- Caddy listens on `127.0.0.1:8680`. The tunnel origin changes from `http://127.0.0.1:8687` to `http://127.0.0.1:8680`. That is 1 change in the Cloudflare dashboard.
- Note (design, 2026-12-22): the build puts Caddy on `127.0.0.1:8687`, the port that the tunnel and the Mac clients use today, and moves STT-B to `127.0.0.1:8688`. So the tunnel origin does not change. See the design, section "Ports".
- `/health` and `/ping` without a prefix need no key, so monitors still work. `/<model>/health` also needs no key.
- Caddy runs as the LaunchAgent `com.custom-models.gateway`, with `mac.py gateway run` as its `run` command, so it follows the rules of question 9.
- Without the key check in the engines, a call to an engine port on the Mac itself needs no key. Only processes on the Mac can reach `127.0.0.1`.

### Decision: option G2

**Status: decided. The local gateway is Caddy. It reads the key from an env file, not from the global environment.**

Why:

- A mature proxy does the hard parts (WebSockets, streams, prefix removal) with no own proxy code.
- The Caddyfile comes from the model files, so a new model needs no gateway change.
- G1 changes a file that every cloud model uses. G3 writes a second proxy. G4 keeps a key check in every engine.

## Consequences

Good:

- A merge updates the Mac in a few minutes, with no manual step, and restarts only the models that changed.
- A bad merge does not leave the Mac down: the deploy goes back to the last good commit.
- 1 hostname and 1 key reach all local models. The current STT-B clients keep working, because STT-B is the default model.
- 1 CLI starts and stops every model, and the LaunchAgents run the same code.
- The Mac-only code is in folders named `local-mac/`, and the cloud images and Terraform runs do not get it.

Bad:

- A self-hosted runner on a public repo is a risk that GitHub advises against. K1 makes it small, but the developer must read every workflow change in a fork pull request before approval.
- A deploy of a model closes its open live sessions.
- When the Mac sleeps for more than 24 hours, the queued job is cancelled (not verified), and `workflow_dispatch` must deploy the last commit.
- Caddy is 1 more tool on the Mac.
- The key check moves from the STT-B engine to the gateway, so `access.py` goes away. Research 18, question 6 keeps its result (a tunnel with a key from `.env`), with the check in a new place.
- All served models must fit in memory together. A model that does not fit must be set to `serve: false` before another model is added.

## Gates before the build

| Gate | Pass rule |
|---|---|
| 1. Fork approval setting | The repo setting is "Require approval for all external contributors" before the runner registers |
| 2. Paths filter | A docs-only merge starts no job. A change in `speech_engine/` starts a job and restarts STT-B only |
| 3. Deploy | A merge that changes `whisper_engine/` gives a green job, and `mac.py status` shows STT-B healthy on the new SHA |
| 4. Roll back | A commit that breaks the STT-B start gives a red job, and STT-B answers `200` again on the old SHA |
| 5. Stop by merge | A merge with `"serve": false` stops the model, and after a Mac reboot and login it is still stopped |
| 6. Gateway | Through the tunnel: `/stt-b/v1/listen` and `/v1/listen` both stream. A call with no key gets `401`. `OPTIONS` gets the CORS headers. A `DELETE` on the speaker library works |
| 7. Memory check | A `memory_gb` sum over `MAC_MEMORY_GB` fails the deploy before any restart |
| 8. Runner restart | After a Mac reboot and login, `mac.py status` shows the runner, the gateway, the tunnel and STT-B up, with no manual step |
| 9. Split | `./scripts/check.py` passes. `grep -r "stt-b-local.py"` finds nothing outside research 18 and its spec and plan. The cloud image build has no `local-mac/` file |

### Evidence (PR 1, on the Mac, 2026-12-22)

The developer Mac (Apple Silicon, 48 GB). The deploy clone is `~/custom-models-mac` at the PR 1 branch. `mac.py deploy` ran by hand (no runner in PR 1). Gates 3 and 4 used 2 local test commits that were never pushed.

| Gate | Result | Pass/fail |
|---|---|---|
| 3. Deploy | A commit with a comment change in `whisper_engine/`: `mac.py deploy <sha>` restarted only STT-B (the gateway did not restart), the test found 2 speakers, exit 0. `status` showed the new SHA and STT-B healthy on 8688 | Pass |
| 4. Roll back | A commit that stops the engine at import (`health_timeout_s` 30): the health wait failed after 30 s. The roll back checked out the old SHA, restarted STT-B, the test found 2 speakers, and the gateway restarted. Exit 1. `deployed-sha` stayed the old SHA. STT-B answered `200` | Pass |
| 6. Gateway | Through the tunnel: `/v1/listen` and `/stt-b/v1/listen` both streamed the full text of the 2-voice file (`tools/listen_client.py`). No key or a wrong key: `401`. A WebSocket upgrade with no key: `401`. `x-api-key`, `Bearer`, `bearer` and `Token`: `200`. `OPTIONS`: `204` with the 4 CORS headers. `/health` and `/stt-b/health` with no key: `200`. A test speaker was made and deleted with `DELETE` (`200`). On the Mac, `127.0.0.1:8687` with the key: `200`, with no key: `401` | Pass |
| 7. Memory check | `MAC_MEMORY_GB=4 mac.py deploy`: exit 1 at the check (5 GB needed). The STT-B process ID did not change | Pass |
| 9. Split | The Python steps of `./scripts/check.py` pass. The Terraform steps did not run: `terraform` is not installed on this Mac | Partly |

Gates 1, 2, 5 and 8 are for PR 2 (runner and workflow).

### Evidence (PR 2, the workflow on the Mac, 2026-12-22)

The runner `custom-models-mac` (label `local-mac`) runs from `local-mac/actions-runner/runner/` of the deploy clone. Every gate below used a real merge to `master` through a small pull request (PR 12 to PR 17), and the workflow `local-mac.yml` ran `mac.py deploy` on the Mac. The job-started guard accepted each job ("push by koval-yurko on master").

| Gate | Result | Pass/fail |
|---|---|---|
| 1. Fork approval setting | The repo setting was "Require approval for all external contributors" (`all_external_contributors`) before the runner registered | Pass |
| First run | The merge of PR 11: a green job. Only `local-mac/` changed, so only the gateway reloaded. STT-B did not restart | Pass |
| 2. Paths filter | PR 12 (docs only) started no job. PR 13 (a note in `speech_engine/`) started a green job that restarted only STT-B. The gateway did not restart | Pass |
| 3. Deploy | PR 15 (a change in `whisper_engine/`, and the revert of PR 14): a green job, STT-B restarted, the test found 2 speakers, and `status` showed the new SHA | Pass |
| 4. Roll back | PR 14 (the STT-B start broken on the Mac, `health_timeout_s` 30): a red job. The health wait failed after 30 s. The roll back restarted STT-B on the old SHA, its test passed, and STT-B answered `200`. `deployed-sha` did not change | Pass |
| 5. Stop by merge | PR 16 (`"serve": false`): a green job stopped the STT-B agent and deleted its plist. The gateway lost the STT-B route (`404`). After a logout and login, STT-B was still stopped. PR 17 (`"serve": true`) started it again with a green job | Pass |
| 8. Start after login | After a logout and login (not a reboot): the gateway and the runner came back with new process IDs and no manual step, and the runner was online on GitHub. The tunnel daemon did not stop, because it is a system daemon (it has run since a boot on 2026-12-13). STT-B was stopped at that time (gate 5), so its own start at login is not tested. Its agent has the same `RunAtLoad` and `KeepAlive` as the gateway | Partly |

A logout and login unloads and loads every LaunchAgent of the user, the same as a reboot does. A reboot adds only the start of the system tunnel daemon.

Found on the Mac: the tunnel runs as the system daemon `com.cloudflare.cloudflared` (`cloudflared service install`, token in `/Library/Application Support`), not as a LaunchAgent. Its public hostname for STT-B already points to `http://127.0.0.1:8687`. The developer kept the daemon, so `mac.py tunnel install` did not run. The daemon also runs before a login.

## Sources

- [GH1] GitHub Docs, Secure use reference (self-hosted runners and public repositories): https://docs.github.com/en/actions/reference/security/secure-use
- [GH2] GitHub Docs, Approving workflow runs from forks: https://docs.github.com/en/actions/how-tos/manage-workflow-runs/approve-runs-from-forks
- [GH3] GitHub Docs, Configuring the self-hosted runner application as a service: https://docs.github.com/en/actions/how-tos/manage-runners/self-hosted-runners/configure-the-application
- [GH4] actions/runner issue, svc start fails on macOS ("Load failed: 5"): https://lightrun.com/answers/actions-runner-load-failed-5-inputoutput-error-on-svcsh-run--mac-big-sur-issues
- [OW1] OWASP, GitHub Actions Security Cheat Sheet: https://cheatsheetseries.owasp.org/cheatsheets/GitHub_Actions_Security_Cheat_Sheet.html
- [AP1] launchd.plist(5) manual page (`KeepAlive`, `ThrottleInterval`, `ExitTimeOut`): `man launchd.plist` on macOS
- [AP2] launchctl(1) manual page (`bootstrap`, `bootout`, `kickstart`, `disable`; `load` and `unload` are legacy subcommands): `man launchctl` on macOS
- [CA1] Caddy documentation, `reverse_proxy` directive (WebSockets, streaming): https://caddyserver.com/docs/caddyfile/directives/reverse_proxy
- [CA2] Caddy documentation, `handle_path` directive (prefix removal): https://caddyserver.com/docs/caddyfile/directives/handle_path
- [CA3] Caddy documentation, command line (`caddy run --envfile`): https://caddyserver.com/docs/command-line
