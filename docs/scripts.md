# Scripts

All scripts are Python 3 (standard library only) in `scripts/`. They load the repo `.env` themselves, so you do not need direnv. Run them from the repo root.

| Script | Does | Changes the cloud? |
|---|---|---|
| `check.py` | `fmt`, `validate`, `terraform test` and `tflint` in every root, plus the Python unit tests of the roots and of `scripts/`. Each deployment must call `scale-alerts`. No credentials. | No |
| `preflight.py` | Reads the real project: stale shell, HCP region variable, APIs, bucket and repo region. Runpod balance (prepaid: FAIL below $0.01, because no worker starts then; WARN below $1). Flag `--weights <folder>`: weights exist. Flag `--l4`: L4 quota. | No (read-only) |
| `hcp-sync.py` | Copies `.env` values to the HCP workspaces. Makes a missing workspace. Gives every workspace `RUNPOD_API_KEY` as a sensitive env var. Flag `--dry-run`. | HCP only |
| `vertex.py deploy\|undeploy <dir>` | For a deployment without the `model` module (LLM-B). First fills the image cache of the `dockerhub` proxy repo (one manifest request, must give 200). Then it uploads and deploys the model on Vertex AI, or removes it. Refreshes the token on a 401. At the end it runs `ui-deploy.py --config-only`. | Yes (GPU cost) |
| `deploy.py deploy\|undeploy\|status <dir> [--platform <id>]` | The post-apply step of each platform of a deployment on the `model` module (LLM-A, STT-A). For `vertex` it runs the same code as `vertex.py`. `status` shows deployed or not deployed per platform. | Yes (GPU cost) |
| `runpod-weights.py <dir> [--dry-run] [--cloud]` | Copies the GCS weights folder of a deployment to its Runpod network volumes through the Runpod S3 API (STT-A). `--cloud` runs it in a Cloud Build job (fast network; the keys come from the `infra/core` secrets). Skips a file with the same size on the volume. Never deletes. Needs `RUNPOD_S3_ACCESS_KEY` and `RUNPOD_S3_SECRET_KEY` in `.env`. | Yes (Runpod volume) |
| `gateway-streaming.py <dir>` | Replaces the gateway with a streaming one. Skips a gateway that already streams. | Yes (URL changes) |
| `ui-deploy.py` | Writes `models.json` and the REST API documents `api/<id>.json` (Swagger UI page `api.html`), builds the UI, uploads to the UI bucket. A Vertex AI model gets a tab only when its endpoint has a deployed model. Flags: `--config-only`, `--local`. | Yes (UI bucket) |
| `verify-ui.py up\|doctor\|down` | Starts the UI and the mock gateways on free ports for a verification run, checks them, stops them. Logs and evidence stay in `.verify/ui/<run-id>/`. Guide: the `verify-ui` skill. | No (local only) |
| `verify-gcp.py state [--plan]\|smoke\|call --tts\|--llm` | Checks the real project: state (read-only), drift (`--plan`, remote plan), smoke (no key, curl-level), real calls (`call`, costs money). Reports in `.verify/gcp/`. Guide: the `verify-gcp` skill. | No (`call`: yes, model calls) |
| `../local-mac/mac.py doctor\|install\|start\|stop\|restart\|test\|logs\|status\|deploy\|gateway\|tunnel\|runner\|uninstall` | Not in `scripts/`: the CLI of the local Mac run. 1 LaunchAgent per model (`deployments/*/local-mac/model.json`), the Caddy gateway on `127.0.0.1:8687` with the `LOCAL_API_KEY` check, the Cloudflare tunnel, and `deploy` (reconcile to a commit, roll back on failure). Guide: [`local-mac/README.md`](../local-mac/README.md). | No (local only; `install` can read the weights bucket) |
| `.github/workflows/local-mac.yml` (workflow) | Not a script: on a merge to `master` that changes a `watch` path of a `model.json` (or `local-mac/`), it runs `mac.py deploy <sha>` on the self-hosted runner of the Mac. Also `workflow_dispatch`. No checkout, no secret. Guide: [`local-mac/README.md`](../local-mac/README.md), "How a merge deploys". | No (local only) |

Why the post-apply scripts exist: the Terraform provider has no resource for a Vertex AI model deploy, and no field for gateway streaming.

## Order

```mermaid
flowchart LR
    S1["hcp-sync.py"] --> S2["check.py<br/>preflight.py"] --> S3["apply<br/>infra/core"] --> W["weights-copy<br/>job"] --> A["apply<br/>deployment"]
    A -->|"Vertex AI"| V["deploy.py or<br/>vertex.py deploy"] --> G["gateway-<br/>streaming.py"]
    A -->|"Runpod volume"| R["runpod-<br/>weights.py"] --> G
    A -->|"Cloud Run"| G
    G --> U["ui-deploy.py"]

    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class V cost
```

Run `hcp-sync.py` after each `.env` change. The red step starts GPU cost.

Destroy order for Vertex AI: `deploy.py undeploy` (or `vertex.py undeploy`), then `terraform destroy`.

Run `ui-deploy.py` after every apply or `gateway-streaming.py` run, because the gateway URL can change. The exact commands are in the README of each deployment.
