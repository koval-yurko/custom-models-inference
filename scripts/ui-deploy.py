#!/usr/bin/env python3
"""Build models.json from the `ui` output of each deployment, build the test UI and upload it.

Run from anywhere:  ./scripts/ui-deploy.py [--local | --config-only]   (loads the repo .env itself; no direnv needed)
  (no flag)      models.json + npm build + upload all to gs://<GCP_PROJECT_ID>-ui (infra/core/ui.tf)
  --config-only  models.json + upload only models.json (after a gateway URL change: no rebuild)
  --local        models.json in ui/public only (for `cd ui && npm run dev`)
A deployment is in the UI when its outputs.tf has `output "ui"` and its state has the output (it was applied).
A Vertex AI deployment (it has `output "vertex"`) is in the UI only when its endpoint has a deployed model.
A deployment on infra/modules/model (its `ui` output has `platforms`) keeps only the deployed platforms
(scripts/deploy.py status: the post-apply step says so, or the platform has no post-apply step). No platform left: no tab.
models.json also has `status`: 1 row per deployment with a `ui` output, for the Home page (model, version, the state of
each platform: serving, parked, not deployed, off). A platform with serve: false in deploy.yaml is "off".
A deployment with `output "api_docs"` (OpenAPI 3.0.3, infra/modules/api-docs) also gets api/<id>.json, listed in
api/index.json, for the Swagger UI page ui/api.html. Only the servers of its deployed platforms stay in the document.
scripts/deploy.py (and scripts/vertex.py) deploy and undeploy run `--config-only` at the end, so the tabs and the API
documents follow each change.
Run again after every apply or scripts/gateway-streaming.py:
both can change the gateway URL. Schema of the output: .claude/skills/model-ui/SKILL.md.
"""
import datetime, json, os, pathlib, shutil, subprocess, sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import deploy  # noqa: E402
from platforms import vertex  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
UI = ROOT / "ui"


def load_env():
    """Minimal .env reader (same as hcp-sync.py). Values already in the environment win."""
    f = ROOT / ".env"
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


def env_like_envrc():
    """The parts of .envrc that gcloud needs here."""
    E = os.environ
    if E.get("GOOGLE_APPLICATION_CREDENTIALS"):
        E.setdefault("CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE", E["GOOGLE_APPLICATION_CREDENTIALS"])
        E.setdefault("CLOUDSDK_CONFIG", str(ROOT / ".gcloud"))
    if E.get("GCP_PROJECT_ID"):
        E.setdefault("CLOUDSDK_CORE_PROJECT", E["GCP_PROJECT_ID"])


def run(*cmd, cwd=ROOT):
    print("$", " ".join(cmd))
    if subprocess.run(cmd, cwd=cwd).returncode:
        sys.exit(f"{' '.join(cmd)} failed")


def has_deployed_model(d, out_tf):
    """False only when Vertex AI says the endpoint has no deployed model. Cloud Run (no vertex output): always True."""
    if 'output "vertex"' not in out_tf:
        return True
    try:
        return vertex.deployed(d)
    except (Exception, SystemExit) as e:  # keep the tab: a failed check must not hide a deployed model
        print(f"warn {d.name}: cannot read the Vertex AI deploy state ({e}). Keep the tab.")
        return True


def keep_deployed(entry, deployed):
    """The entry with only its deployed platforms, base_url on the first one kept. None: no platform left.
    An entry without platforms (old ui output) comes back unchanged."""
    if "platforms" not in entry:
        return entry
    kept = [p for p in entry["platforms"] if deployed.get(p["id"], True)]
    return {**entry, "base_url": kept[0]["base_url"], "platforms": kept} if kept else None


def platform_deployed(d, targets):
    """Platform id -> deployed. A failed check keeps the platform: it must not hide a deployed model."""
    out = {}
    for p, t in targets.items():
        mod = deploy.step(t)
        try:
            out[p] = mod is None or bool(mod.deployed(d))
        except (Exception, SystemExit) as e:
            print(f"warn {d.name}: cannot read the deploy state of {p} ({e}). Keep the platform.")
            out[p] = True
    return out


def status_row(entry, status, deployed, tab):
    """1 row of the Home page table. status: the `status` field of the ui output ({version, platforms: [{id, serve}]}),
    None before the deployment is applied with it. deployed: platform id -> deployed (missing = deployed).
    tab: the UI has a tab for this model. State per platform: off (serve false), parked (Runpod workers_max 0), not deployed, serving."""
    status = status or {}
    plats = status.get("platforms") or [{"id": p["id"], "serve": True} for p in entry.get("platforms", [])]
    state = lambda p: ("off" if not p["serve"] else "parked" if p.get("parked") else
                       "serving" if deployed.get(p["id"], True) else "not deployed")
    return {"id": entry["id"], "title": entry["title"], "type": entry["type"], "version": status.get("version", ""),
            "tab": tab, "platforms": [{"id": p["id"], "state": state(p)} for p in plats]}


def keep_deployed_servers(doc, deployed):
    """The API document with only the servers of deployed platforms (missing = deployed). None: no server left.
    A path with its own servers (a direct path, for example the WebSocket /v1/listen on Modal) goes when none is left."""
    def keep(servers):
        return [s for s in servers if deployed.get(s.get("x-platform"), True)]

    servers = keep(doc.get("servers", []))
    paths = {p: item for p, item in doc.get("paths", {}).items() if "servers" not in item or keep(item["servers"])}
    return {**doc, "servers": servers, "paths": paths} if servers else None


def tf_output(d, name):
    return subprocess.run(["terraform", "output", "-no-color", "-json", name], cwd=d, text=True, capture_output=True)


def collect():
    models, rows, docs = [], [], {}
    for d in sorted((ROOT / "deployments").iterdir()):
        out = d / "outputs.tf"
        out_tf = out.read_text() if out.exists() else ""
        if 'output "ui"' not in out_tf:
            continue
        # init is read-only here: it connects the dir to its HCP workspace (state), so `output` can read it.
        subprocess.run(["terraform", "init", "-input=false", "-no-color"], cwd=d, capture_output=True)
        r = tf_output(d, "ui")
        if r.returncode:
            reason = next((l for l in r.stderr.splitlines() if l.startswith("Error")), r.stderr.strip()[:200])
            print(f"skip {d.name}: {reason} (apply the deployment first: a new output is in the state only after apply)")
            continue
        full = json.loads(r.stdout)
        status = full.pop("status", None)
        deployed, entry = {}, full
        if "platforms" in full:
            t = tf_output(d, "targets")
            deployed = platform_deployed(d, json.loads(t.stdout)) if not t.returncode else {}
            entry = keep_deployed(full, deployed)
            if entry is None:
                print(f"skip {d.name}: no deployed platform (run scripts/deploy.py deploy {d.relative_to(ROOT)})")
        elif not has_deployed_model(d, out_tf):
            print(f"skip {d.name}: no deployed model on the Vertex AI endpoint (run scripts/deploy.py deploy {d.relative_to(ROOT)})")
            entry = None
        rows.append(status_row(full, status, deployed, entry is not None))
        if entry is None:
            continue
        models.append(entry)
        if 'output "api_docs"' in out_tf:
            r = tf_output(d, "api_docs")
            doc = json.loads(r.stdout) if not r.returncode else None
            doc = doc and keep_deployed_servers(doc, deployed)
            if doc:
                docs[entry["id"]] = doc
            else:
                print(f"skip api docs {d.name}: no api_docs output in the state, or no deployed platform")
        ids = f" ({', '.join(p['id'] for p in entry['platforms'])})" if "platforms" in entry else ""
        print(f"add  {d.name}: {entry['base_url']}{ids}")
    return models, rows, docs


def write_docs(docs, folder):
    """api/<id>.json per model and api/index.json (the list of the Swagger UI page). Old files go first."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    for mid, doc in docs.items():
        (folder / f"{mid}.json").write_text(json.dumps(doc, indent=2) + "\n")
    index = [{"name": doc["info"]["title"], "url": f"api/{mid}.json"} for mid, doc in sorted(docs.items())]
    (folder / "index.json").write_text(json.dumps({"urls": index}, indent=2) + "\n")


def main():
    load_env()
    env_like_envrc()
    mode = (sys.argv[1:] or [""])[0]
    if mode not in ("", "--local", "--config-only"):
        sys.exit(__doc__)

    config = UI / "public" / "models.json"
    models, rows, docs = collect()
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    config.write_text(json.dumps({"generated_at": now, "models": models, "status": rows}, indent=2) + "\n")
    print(f"wrote {config.relative_to(ROOT)}")
    write_docs(docs, UI / "public" / "api")
    print(f"wrote ui/public/api/ ({len(docs)} API documents)")
    if mode == "--local":
        return

    bucket = f"gs://{os.environ['GCP_PROJECT_ID']}-ui"
    if mode == "--config-only":
        run("gcloud", "storage", "cp", str(config), f"{bucket}/models.json", "--cache-control=no-cache")
        run("gcloud", "storage", "rsync", str(UI / "public" / "api"), f"{bucket}/api", "--recursive",
            "--delete-unmatched-destination-objects", "--cache-control=no-cache")
    else:
        run("npm", "ci", cwd=UI)
        run("npm", "run", "build", cwd=UI)  # copies public/models.json into dist/
        run("gcloud", "storage", "rsync", str(UI / "dist"), bucket, "--recursive", "--delete-unmatched-destination-objects")
        # Asset names have a content hash, so they can stay in the cache. These files must not.
        run("gcloud", "storage", "objects", "update", f"{bucket}/index.html", f"{bucket}/api.html", f"{bucket}/models.json",
            f"{bucket}/api/**", "--cache-control=no-cache")
    print(f"UI: https://storage.googleapis.com/{bucket[5:]}/index.html")
    print(f"API docs: https://storage.googleapis.com/{bucket[5:]}/api.html")


if __name__ == "__main__":
    main()
