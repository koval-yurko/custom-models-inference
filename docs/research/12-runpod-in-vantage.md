# Runpod costs in Vantage (FinOps)

Date: 2026-11-27, updated 2026-11-28. Status: the job code `infra/core/vantage_sync.py` and its unit tests exist. A dry run against the real Runpod API on 2026-11-28 gave 48 rows for November, and their sum matched the Runpod total (10.9087 USD). A same-name test on the real Vantage API passed on 2026-11-28 (see "Measured on 2026-11-28"). There is no Terraform yet.

## Summary

Vantage has no native Runpod integration. No source on the Vantage or Runpod sites mentions one. The supported path is a Vantage **Custom Provider**. A Custom Provider takes a CSV in the FOCUS format (FinOps Open Cost and Usage Specification). A small job reads the Runpod billing API, writes a FOCUS CSV and uploads it to Vantage.

GCP costs (Cloud Run, Vertex AI) already come through the normal Vantage GCP integration. Runpod is the gap. This research covers Runpod only.

## Source: Runpod billing API (REST v2)

- Base URL: `https://api.runpod.io`. Auth: `Authorization: Bearer <key>`. The key needs the scope `billing:read`.
- `GET /v2/billing`: all spend per time bucket, split by component (`serverlessGpuAmount`, `serverlessCpuAmount`, `serverlessDiskAmount`, `storageStandardAmount`, `storageHighPerformanceAmount`, pod and cluster fields, `totalAmount`).
- `GET /v2/billing/serverless`: 1 record per endpoint (`serverlessId`) per bucket, with `gpuAmount`, `cpuAmount`, `diskAmount`, `totalAmount`.
- `GET /v2/billing/network-volumes`: 1 record per volume (`networkVolumeId`) per bucket, with `standardAmount`, `highPerformanceAmount`, `totalAmount`.
- Query parameters: `startTime` (RFC 3339, inclusive), `endTime` (exclusive), `bucketSize` (`hour`, `day`, `week`, `month`, `year`; default `day`), or `lastN`. The default range is the last 30 days. The docs give no maximum range.
- All amounts are USD. Rate limits are per user; read the `RateLimit` header and obey `Retry-After` on HTTP 429.
- Runpod also has cost centers (`/v2/cost-centers`) to group resources. This repo does not need them: the endpoint ID already identifies the model.

## Target: Vantage Custom Provider

1. Create the integration once. Use the console (Settings, Integrations, Custom Provider) or `POST https://api.vantage.sh/v2/integrations/custom_provider` with `{"name": "Runpod"}`. The answer has the integration `token`. A Terraform resource `vantage_custom_provider` also exists (provider `vantage-sh/vantage`).
2. Upload costs: `POST https://api.vantage.sh/v2/integrations/{integration_token}/costs.csv`, multipart field `csv`. The Vantage API token needs the `write` scope. Only users with the Owner role (or Integration Owner) can upload.
3. Terraform alternative: `vantage_custom_provider_costs_upload` with `integration_token`, `csv_content` and `filename`. This does not fit a daily feed well: each new file is a new Terraform resource.

CSV rules:

- Required columns: `ChargeCategory`, `ChargePeriodStart`, `BilledCost`, `ServiceName`.
- Useful optional columns: `ChargePeriodEnd`, `BillingCurrency`, `ResourceId`, `ResourceType`, `ServiceCategory`, `ServiceSubcategory`, `ConsumedQuantity`, `ConsumedUnit`, `Tags` (a JSON object).
- `ChargeCategory` is case-sensitive: `Usage`, `Fee`, `Tax`, `Credit`, `Discount`, `Refund`.
- Dates: `YYYY-MM-DD` or ISO 8601. Vantage keeps costs at day level.
- Limits: 10,000 rows and 2 MB per file.
- Uploads add to the data. A file with the same name as an earlier import overwrites that import. The API can also list uploads (`GET /v2/integrations/{token}/costs`) and delete one (`DELETE /v2/integrations/{token}/costs/{upload_token}`).

## Field map

| Runpod field | FOCUS column | Example |
|---|---|---|
| `startTime` | `ChargePeriodStart` | `2026-11-26` |
| `endTime` | `ChargePeriodEnd` | `2026-11-27` |
| one row per amount field (`gpuAmount`, `cpuAmount`, `diskAmount`) | `BilledCost` | `1.84` |
| constant | `ChargeCategory` | `Usage` |
| constant | `BillingCurrency` | `USD` |
| route | `ServiceName` | `Runpod Serverless`, `Runpod Network Volume` |
| amount field | `ServiceSubcategory` | `GPU`, `CPU`, `Disk`, `Storage` |
| `serverlessId` or `networkVolumeId` | `ResourceId` | the Runpod ID |
| deployment name (from `terraform output` or the Runpod endpoint name) | `Tags` | `{"model": "llm-b-qwen35-9b-fastapi", "platform": "runpod"}` |

Skip rows where the amount is 0. Then a scale-to-zero endpoint gives few rows.

## Recommended design: Cloud Run job `vantage-sync` in `infra/core/`

The CORS proxy is not a good place for this task (it scales to zero, there is 1 copy per model, and it has no timer). Use a Cloud Run job and a Cloud Scheduler trigger. `infra/core/scale_watch.tf` already uses this pattern, so the new file `infra/core/vantage_sync.tf` can copy it.

Runpod is the first source. Other providers can come later. The design keeps all provider-specific code in 1 function per source, and all Vantage code in 1 shared part.

### Several providers: the source contract

The Vantage REST API is the same for every Custom Provider. Only the integration token changes: `POST .../{integration_token}/costs.csv`, `GET .../{integration_token}/costs` and `DELETE .../{integration_token}/costs/{upload_token}`. So the shared part needs no change for a new provider.

Rules:

1. **1 Vantage Custom Provider per source.** In Vantage, the integration is the "provider" filter of a cost report. FOCUS has a `ProviderName` column, but the Vantage list of accepted columns does not have it. So `Runpod`, and later for example `Lambda` or `Modal`, are separate Custom Providers.
2. **1 source = 1 Python function** with this contract:

   ```python
   def runpod(env, start, end, state):
       # env: the secrets and values of this source, start/end: first day of the month and of the next month (UTC)
       # state: dict of this source from the bucket (for example the ID to name map); the function may change it
       # returns (rows, total): rows are FOCUS dicts, total is the provider's own sum for the check
       ...

   SOURCES = {"runpod": {"run": runpod, "late_days": 3}}
   ```

   `late_days` is how long the provider can still change a closed month. The job uploads the previous month again in that window.
3. **The shared part does the rest for each source:** month choice, CSV text, sum check, file name `<source>-YYYY-MM.csv`, upload, then delete of the older uploads with the same name, and state `state/<source>.json` in the bucket.
4. **Same column values for all sources**, so 1 Vantage report can group across providers:

   | Column | Rule | Runpod example |
   |---|---|---|
   | `ServiceName` | `<Provider> <service>` | `Runpod Serverless` |
   | `ServiceCategory` | a FOCUS value | `AI and Machine Learning`, `Storage` |
   | `ServiceSubcategory` | the cost component | `GPU`, `CPU`, `Disk` |
   | `ResourceId` | the provider ID | `7k3hvqfzebg9wl` |
   | `Tags` | always the keys `model` and `platform`; `platform` uses the names of `deploy.yaml` (`runpod`, `modal`) | `{"model": "llm-b-qwen35-9b-fastapi", "platform": "runpod"}` |
5. **A source turns on when its integration token is set.** The job reads `VANTAGE_INTEGRATION_<SOURCE>` (for example `VANTAGE_INTEGRATION_RUNPOD`). A source without this value is skipped. This keeps each value a plain string, so `hcp-sync.py` needs no map type.
6. **1 failed source does not stop the others.** The job runs every source, prints 1 line per source, and exits with an error at the end if 1 source failed. The Cloud Run job history then shows the failure.

To add a provider later:

1. Write its function and add it to `SOURCES`, with tests.
2. Create its Custom Provider in Vantage. Put its token and its API key in `.env`, then run `hcp-sync.py`.
3. In `vantage_sync.tf`, add its secret, 1 `secretAccessor` member and 2 static `env` blocks. Keep the static blocks: `scale_watch.tf` notes that a `dynamic` env block over IAM members failed at apply ("inconsistent final plan").

Shortcut: all sources stay in 1 file, `vantage_sync.py`, because the job runs the code inline (`python3 -c file(...)`), as `scale-watch` does. When the file gets too long, put each source in its own file and join the files in Terraform with `join("\n", [file(...), ...])`.

### Resources (copy of `scale_watch.tf`)

| Resource | Value |
|---|---|
| `google_service_account.vantage_sync` | `vantage-sync`, runs the job and the scheduler |
| `google_secret_manager_secret.vantage_api_token` | `vantage-api-token`, write-only version from `var.vantage_api_token` (ephemeral), as `runpod-api-key` in `provider_keys.tf` |
| `google_secret_manager_secret_iam_member` | `secretAccessor` on `runpod-api-key` and `vantage-api-token` |
| `google_storage_bucket.vantage_sync` | `<project_id>-vantage-sync`, holds `state/<source>.json` (for Runpod: the ID to name map, see "Names of deleted resources") |
| `google_cloud_run_v2_job.vantage_sync` | stock `python:3.13.9-slim` from the `dockerhub` proxy repo, `args = ["-u", "-c", file("vantage_sync.py")]`, `timeout = "300s"`, `max_retries = 1` |
| `google_cloud_run_v2_job_iam_member` | `run.invoker` for the job SA |
| `google_cloud_scheduler_job.vantage_sync` | `schedule = "0 6 * * *"`, `time_zone = "Etc/UTC"`, POST to `.../jobs/vantage-sync:run` with an OAuth token |

Env of the job: `VANTAGE_API_TOKEN` and `RUNPOD_API_KEY` (secret refs), `VANTAGE_INTEGRATION_RUNPOD` and `STATE_BUCKET` (plain values). The integration token only names the Custom Provider. It gives no access without the API token, so a plain variable is enough.

Cost: 1 run per day of a few seconds on 1 vCPU, plus 1 scheduler job. This is close to $0 per month (the scheduler has 3 free jobs per billing account).

### Job steps for the source `runpod` (`infra/core/vantage_sync.py`, standard library)

Steps 1, 4, 5 and 6 are the shared part. Steps 2 and 3 are the `runpod` function.

1. Pick the months. Always take the current month. In the first 3 days of a month, also take the previous month, because Runpod data arrives several hours late.
2. For each month, read `/v2/billing/serverless` and `/v2/billing/network-volumes` with `bucketSize=day`, `startTime` = first day, `endTime` = first day of the next month.
3. Read `GET /v2/serverless` (field `endpoints[]`) and `GET /v2/network-volumes` (field `networkVolumes[]`) for the current names. Both routes page with `cursor` and `limit` and answer `pagination.hasNextPage` and `pagination.nextCursor`. Follow `nextCursor` until `hasNextPage` is false. Merge them into the ID to name map in `state/runpod.json`.
4. Write the FOCUS CSV (see "Field map"). Skip rows with an amount of 0. Make the sum check: the CSV sum must equal `metadata.totals.totalAmount` of the 2 routes. Stop with an error if it does not.
5. Replace the month in Vantage:
   1. `GET /v2/integrations/{token}/costs` lists the uploads.
   2. `POST /v2/integrations/{token}/costs.csv` uploads `runpod-YYYY-MM.csv` (multipart, field `csv`).
   3. `DELETE /v2/integrations/{token}/costs/{upload_token}` removes each older upload with the same filename.

   Upload first, then delete. If the job fails between the 2 steps, the month shows twice until the next run. The opposite order can lose the month for 1 day. This step does not depend on the same-filename overwrite, which the docs show only for the console.
6. Print 1 summary line (month, rows, USD). Cloud Run keeps the job logs. A failed run shows in the Cloud Run job history. Optional: a log-based alert to `models-slack` on a failed run.

Multipart upload with `urllib`: build the body by hand (1 boundary, 1 part `csv` with `filename="runpod-2026-11.csv"` and `Content-Type: text/csv`). This is about 10 lines and needs no dependency.

### Names of deleted resources

The Runpod billing API gives only IDs. The names come from `/v2/serverless`, and this list has only the endpoints that exist now. A check on 2026-11-28 found 10 `serverlessId` values in the November billing, but only 2 endpoints still exist (`llm-a-gemma4-12b-vllm-…`, `llm-b-qwen35-9b-fastapi-…`). The other 8 were deleted after earlier applies. Network volumes had 6 billed IDs, and only 2 still exist (`llm-b-qwen35-9b-fastapi`, `stt-a-qwen3-asr-diar`).

Rule: the job keeps the ID to name map in `state/runpod.json`. It adds each new ID that it sees and never removes one. It gets the model tag from the name. An endpoint name ends in a unique suffix `-<8 hex>` (for example `llm-b-qwen35-9b-fastapi-c37583a2`): remove it. A network volume name is the deployment name with no suffix: use it as it is. An ID without a name gets the tag `{"model": "unknown"}`. Costs before the first job run are "unknown" for deleted endpoints. This is acceptable: it is only the November history.

Runpod tags and cost centers (checked on 2026-11-28):

- The `runpod/runpod` Terraform provider cannot set them. Version 2.0.0 is the newest version in the registry and the version in the lock files. Its schema has no tag or cost center argument on `runpod_serverless_endpoint`, `runpod_network_volume` or `runpod_template`. `POST /v2/serverless` also has no tag field.
- The REST API can set them, but only with separate calls. `POST /v2/tags` makes a tag (`key` and `value`, both required). `PUT /v2/tags/{id}/resources/{resourceType}/{resourceId}` attaches it. `resourceType` is `SERVERLESS_ENDPOINT`, `NETWORK_VOLUME`, `POD` or `CLUSTER`. Cost centers use `PUT /v2/cost-centers/{id}/{resourceType}/{resourceId}` in the same way.
- The billing routes cannot filter by tag or cost center. Their only filters are `serverlessId` and `networkVolumeId`. The list routes return the `tags` of each resource.
- A tag goes away when its resource is deleted. So tags do not remove the need for the ID to name map: the job must still save the tag on its first run.

Decision: keep the name rule. Tags would only replace the name parsing, and they need a new post-apply step (for example in `scripts/deploy.py`) after each apply. Add tags if a name format changes, or if a provider version adds tag arguments.

### Values and setup

| Value | Where it comes from | Where it goes |
|---|---|---|
| `VANTAGE_API_TOKEN` | Vantage console, Settings, API Access Tokens, **Service Tokens** tab, scope Read + Write. A service token belongs to the account, not to a person. | `.env`, then `hcp-sync.py` to the `custom-models-bootstrap` workspace as the ephemeral `vantage_api_token`, then Secret Manager `vantage-api-token` |
| `VANTAGE_INTEGRATION_RUNPOD` | Create the Custom Provider `Runpod` once in the Vantage console (or `POST /v2/integrations/custom_provider`). Copy its token. | `.env`, then `hcp-sync.py` as the variable `vantage_integration_runpod` |
| `RUNPOD_API_KEY` | exists | Secret Manager `runpod-api-key` (exists). Checked on 2026-11-28: the key reads all 3 billing routes (HTTP 200). |

Do not use the Terraform provider `vantage-sh/vantage` for the Custom Provider. It needs one more provider and token in `infra/core/`. The `name` and `description` of `vantage_custom_provider` cannot change after creation, so Terraform gives little value for 1 resource per provider that you make once. `vantage_custom_provider_costs_upload` also does not fit: a daily file is data, not infrastructure.

### Tests (no credentials)

- `infra/core/tests/test_vantage_sync.py`, like `test_scale_watch.py`. Shared part, with a fake source: a skipped source without a token, 1 failed source that does not stop the next one, the file name per source. Source `runpod`: CSV rows from sample Runpod records, 0 amounts skipped, the sum check, the name rule with `unknown`, the month choice on day 1 and day 15, the multipart body, and the upload-then-delete order with fake HTTP functions.
- `infra/core/tests/core.tftest.hcl`: the scheduler schedule, the job timeout, and the secret refs.

### Limits

| Item | Limit | Use per run |
|---|---|---|
| Vantage API | 1,000 calls per hour for the account | about 4 (list, upload, 1 or 2 deletes) |
| Vantage CSV | 10,000 rows, 2 MB | less than 500 rows per month |
| Runpod API | 180 calls per minute, 7,200 per hour (from the `RateLimit-Policy` header) | 4 to 8 |

## Measured on 2026-11-28 (test Custom Provider `Overwrite test`)

- **The API replaces by name.** A second upload with the same filename replaces the first one. It gets a new token, and the old token is gone. The list then shows 1 upload with the amount of the second file. The console docs say the same.
- `vantage_sync.replace()` still deletes the older uploads after the upload. That DELETE answers 404, and the job accepts the 404. It stays as a guard: a second upload of a month doubles its costs in Vantage.
- **Processing time:** a 1-row upload went from `processing` to `complete` in about 19 seconds.
- `POST /v2/integrations/custom_provider` answers `status: pending` and 0 `workspace_tokens`. The integration token starts with `accss_crdntl_`, and an upload token starts with `usr_csts_upld_`.
- **Vantage has a native Modal integration.** The account already has it (status `imported`), so Modal does not need a source in this job. The account also has `aws` (`pending`), `gcp` (`error`) and `cloudflare` (`imported`).

## Open points

- The `import_status` values are `processing`, `complete` and `error` (from the Terraform docs; the list may not be complete). The job does not wait for `complete`.
- A new Custom Provider has 0 workspaces. Check that the `Runpod` provider is in the same workspace as the GCP integration.
- Vantage counts Custom Provider costs in its plan quota tier. Runpod spend is about $11 for November, so the effect is small.
- Who reads it in Vantage: put the Custom Provider in the same workspace as the GCP integration, so that 1 cost report shows GCP and Runpod together.

## Sources

- [Vantage: Connecting Custom Providers](https://docs.vantage.sh/connecting_custom_providers)
- [Vantage API: Upload custom provider costs](https://docs.vantage.sh/api/integrations/upload-custom-provider-costs)
- [Vantage Terraform: custom_provider_costs_upload](https://docs.vantage.sh/terraform_docs/resources/custom_provider_costs_upload)
- [Vantage API: list uploads](https://docs.vantage.sh/api/integrations/get-all-user-costs-uploads)
- [Vantage API: delete an upload](https://docs.vantage.sh/api/integrations/delete-user-costs-upload)
- [Vantage API: authentication](https://docs.vantage.sh/api/authentication)
- [Vantage API: rate limits](https://docs.vantage.sh/api/rate_limiting)
- [Vantage Terraform: custom_provider](https://docs.vantage.sh/terraform_docs/resources/custom_provider)
- [Vantage blog: Custom Providers with FOCUS](https://www.vantage.sh/blog/vantage-launches-support-custom-providers-finops-focus)
- [Runpod API v2: aggregated billing](https://docs.runpod.io/api-reference-v2/billing/get-aggregated-billing-history)
- [Runpod API v2: serverless billing](https://docs.runpod.io/api-reference-v2/billing/get-serverless-billing-history)
- [Runpod API v2: OpenAPI spec](https://api.runpod.io/v2/openapi.json)
- [Runpod API v2: network volume billing](https://docs.runpod.io/api-reference-v2/billing/get-network-volume-billing-history)
