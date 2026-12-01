#!/usr/bin/env python3
"""Sync .env values to the HCP Terraform workspaces of this repo.

Run from anywhere:  ./scripts/hcp-sync.py [--dry-run]   (it loads the repo .env itself; no direnv needed)
Needs: TF_CLOUD_ORGANIZATION, TF_CLOUD_PROJECT, TF_TOKEN_app_terraform_io, GOOGLE_APPLICATION_CREDENTIALS.
Creates the workspaces if missing, sets remote execution, and upserts the variables. Never prints values.
Every workspace also gets RUNPOD_API_KEY as a sensitive env var (the runpod provider fails without a key).
It also creates or updates the Runpod account secrets in RUNPOD_SECRETS (Runpod REST v2; the provider has no secret resource).
"""
import json, os, pathlib, sys, urllib.request, urllib.error


def load_env():
    """Minimal .env reader. Values already in the environment win. Handles quotes and ' # comment'."""
    f = pathlib.Path(__file__).resolve().parent.parent / ".env"
    if not f.exists():
        return
    for line in f.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.strip()
        if v[:1] in "\"'":
            v = v[1:].split(v[0])[0]
        else:
            v = v.split(" #")[0].strip()
        os.environ.setdefault(k.strip(), v)


load_env()

DRY = "--dry-run" in sys.argv
ORG = os.environ["TF_CLOUD_ORGANIZATION"]
PROJECT = os.environ["TF_CLOUD_PROJECT"]
TOKEN = os.environ["TF_TOKEN_app_terraform_io"]
BASE = "https://app.terraform.io/api/v2"
E = os.environ.get

# The Modal proxy token in its Bearer form <id>.<secret> (the secret modal-api-key that the CORS proxies send).
MODAL_API_KEY = f"{E('MODAL_PROXY_TOKEN_ID')}.{E('MODAL_PROXY_TOKEN_SECRET')}" if E("MODAL_PROXY_TOKEN_ID") and E("MODAL_PROXY_TOKEN_SECRET") else None
# workspace -> (working directory, terraform variables). A variable is skipped when its .env value is empty.
COMMON = {"project_id": E("GCP_PROJECT_ID"), "region": E("GCP_REGION")}
WORKSPACES = {
    # infra/core. The workspace keeps its old name, so the state stays.
    "custom-models-bootstrap": ("infra/core", {**COMMON, "billing_account": E("BILLING_ACCOUNT"), "budget_amount": E("BUDGET_AMOUNT"),
                                      "hf_token": E("HF_TOKEN"), "runpod_api_key": E("RUNPOD_API_KEY"), "modal_api_key": MODAL_API_KEY,
                                      "slack_bot_token": E("SLACK_BOT_TOKEN"), "slack_channel": E("SLACK_CHANNEL"),
                                      "runpod_s3_access_key": E("RUNPOD_S3_ACCESS_KEY"), "runpod_s3_secret_key": E("RUNPOD_S3_SECRET_KEY"),
                                      "vantage_api_token": E("VANTAGE_API_TOKEN"), "vantage_integration_runpod": E("VANTAGE_INTEGRATION_RUNPOD")}),
    # Deployments use the shared module outside their folder, so the CLI uploads the repo root.
    "custom-models-tts-a-kokoro-cpu": ("deployments/tts-a-kokoro-cpu", {**COMMON, "invoker_email": E("INVOKER_EMAIL")}),
    "custom-models-llm-a-gemma4-12b-vllm": ("deployments/llm-a-gemma4-12b-vllm", COMMON),
    "custom-models-llm-b-qwen35-9b-fastapi": ("deployments/llm-b-qwen35-9b-fastapi", COMMON),
    # STT-A. The folder lost its "-vertex" suffix (it runs on several platforms). The workspace keeps the old name, so the state stays.
    "custom-models-stt-a-qwen3-asr-diar-vertex": ("deployments/stt-a-qwen3-asr-diar", COMMON),
    "custom-models-tts-b-qwen3-tts-vllm-omni": ("deployments/tts-b-qwen3-tts-vllm-omni", COMMON),
    "custom-models-stt-b-whisper-turbo-fastapi": ("deployments/stt-b-whisper-turbo-fastapi", COMMON),
}
ROOT = pathlib.Path(__file__).resolve().parent.parent
# modal_workspace (the Modal workspace name in the Modal web URL; MODAL_PROFILE is that name) goes to every folder that
# declares the variable, so a new Modal deployment needs no change here.
for _ws, (_dir, _vars) in WORKSPACES.items():
    if any('variable "modal_workspace"' in f.read_text() for f in (ROOT / _dir).glob("*.tf")):
        WORKSPACES[_ws] = (_dir, {**_vars, "modal_workspace": E("MODAL_PROFILE")})
# Env vars for every workspace: the GPU platform providers read their key from it (they fail without one).
PROVIDER_KEYS = {"RUNPOD_API_KEY": E("RUNPOD_API_KEY")}
# Runpod account secret -> .env value. Runpod templates read them as {{ RUNPOD_SECRET_<name> }} (own images: Slack messages).
RUNPOD_SECRETS = {"slack_bot_token": E("SLACK_BOT_TOKEN"), "slack_channel": E("SLACK_CHANNEL")}
RUNPOD_API = "https://api.runpod.io/v2/account/secrets"
SENSITIVE = {"hf_token", "slack_bot_token", "runpod_api_key", "modal_api_key", "runpod_s3_access_key", "runpod_s3_secret_key", "vantage_api_token", "GOOGLE_CREDENTIALS", *PROVIDER_KEYS}


def api(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/vnd.api+json"})
    try:
        with urllib.request.urlopen(req) as r:
            return json.load(r) if r.length != 0 else {}
    except urllib.error.HTTPError as e:
        sys.exit(f"HCP API {method} {path} failed: {e.code} {e.read().decode()[:300]}")


def runpod(method, path="", body=None):
    req = urllib.request.Request(RUNPOD_API + path, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={"Authorization": f"Bearer {E('RUNPOD_API_KEY')}", "Content-Type": "application/json",
                                          "User-Agent": "custom-models-hcp-sync"})  # Cloudflare blocks the Python-urllib agent
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r) if r.length != 0 else {}
    except urllib.error.HTTPError as e:
        sys.exit(f"Runpod API {method} /v2/account/secrets{path} failed: {e.code} {e.read().decode()[:300]}")


def sync_runpod_secrets(call=runpod):
    """Create each missing secret of RUNPOD_SECRETS, and set the .env value on each existing one. A worker reads it at start."""
    if not E("RUNPOD_API_KEY"):
        print("runpod secrets: skipped (no RUNPOD_API_KEY)")
        return
    ids = {s["name"]: s["id"] for s in call("GET").get("secrets", [])}
    for name, value in RUNPOD_SECRETS.items():
        if not value:
            continue
        print(f"runpod secret:{name} (sensitive) [{'update' if name in ids else 'create'}]")
        if DRY:
            continue
        if name in ids:
            call("PATCH", f"/{ids[name]}", {"value": value})
        else:
            call("POST", "", {"name": name, "value": value})


def find_project():
    d = api("GET", f"/organizations/{ORG}/projects?filter%5Bnames%5D={PROJECT}")
    for p in d["data"]:
        if p["attributes"]["name"] == PROJECT:
            return p["id"]
    sys.exit(f"HCP project '{PROJECT}' not found in organization '{ORG}'. Create it first.")


def ensure_workspace(name, workdir, project_id):
    attrs = {"name": name, "execution-mode": "remote", "working-directory": workdir, "terraform-version": ">= 1.11"}
    d = None
    try:
        d = api("GET", f"/organizations/{ORG}/workspaces/{name}")
    except SystemExit:
        pass
    if d and "data" in d:
        ws = d["data"]["id"]
        print(f"{name}: exists, updating settings")
        if not DRY:
            api("PATCH", f"/workspaces/{ws}", {"data": {"type": "workspaces", "attributes": attrs}})
        return ws
    print(f"{name}: creating in project {PROJECT}")
    if DRY:
        return None
    body = {"data": {"type": "workspaces", "attributes": attrs,
                     "relationships": {"project": {"data": {"type": "projects", "id": project_id}}}}}
    return api("POST", f"/organizations/{ORG}/workspaces", body)["data"]["id"]


def upsert(ws, existing, key, value, category):
    attrs = {"key": key, "value": value, "category": category, "sensitive": key in SENSITIVE, "hcl": False}
    print(f"  {category}:{key}{' (sensitive)' if key in SENSITIVE else ''}{' [update]' if (category, key) in existing else ' [create]'}")
    if DRY or ws is None:
        return
    body = {"data": {"type": "vars", "attributes": attrs}}
    if (category, key) in existing:
        body["data"]["id"] = existing[(category, key)]
        api("PATCH", f"/workspaces/{ws}/vars/{existing[(category, key)]}", body)
    else:
        api("POST", f"/workspaces/{ws}/vars", body)


def main():
    key_path = os.environ["GOOGLE_APPLICATION_CREDENTIALS"]
    creds = json.dumps(json.load(open(key_path)), separators=(",", ":"))
    project_id = find_project()
    for name, (workdir, tfvars) in WORKSPACES.items():
        ws = ensure_workspace(name, workdir, project_id)
        existing = {}
        if ws:
            for v in api("GET", f"/workspaces/{ws}/vars")["data"]:
                existing[(v["attributes"]["category"], v["attributes"]["key"])] = v["id"]
        upsert(ws, existing, "GOOGLE_CREDENTIALS", creds, "env")
        for k, v in PROVIDER_KEYS.items():
            if v:
                upsert(ws, existing, k, v, "env")
        for k, v in tfvars.items():
            if v:
                upsert(ws, existing, k, v, "terraform")
    sync_runpod_secrets()
    print("Done." + (" (dry run, nothing changed)" if DRY else ""))


if __name__ == "__main__":
    main()
