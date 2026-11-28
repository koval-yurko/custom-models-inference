"""vantage-sync: upload the costs of each GPU provider to its Vantage Custom Provider, as a FOCUS CSV per month.

Cloud Scheduler runs this Cloud Run job once a day. For each source in SOURCES with a set VANTAGE_INTEGRATION_<SOURCE>,
it reads the provider costs of the current month (and of the previous month while the provider can still change it),
writes <source>-YYYY-MM.csv, uploads it and then deletes the older uploads with the same file name. Design:
docs/research/12-runpod-in-vantage.md. Python 3 standard library only.
Env: VANTAGE_API_TOKEN, STATE_BUCKET, and per source its integration token and API key (RUNPOD_API_KEY).
Local check without Vantage and GCS: python3 vantage_sync.py --dry-run (prints the CSV of each source).
"""
import csv
import datetime as dt
import io
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import uuid
from urllib.error import HTTPError

VANTAGE = "https://api.vantage.sh/v2"
RUNPOD = "https://api.runpod.io/v2"
COLUMNS = ("ChargeCategory", "ChargePeriodStart", "ChargePeriodEnd", "BilledCost", "BillingCurrency", "ServiceName",
           "ServiceCategory", "ServiceSubcategory", "ResourceId", "ResourceType", "Tags")


def http(method, url, auth, body=None, ctype=None):
    """JSON answer of the request, or None for an empty answer (204)."""
    headers = {"Authorization": auth, "Accept": "application/json"}
    if ctype:
        headers["Content-Type"] = ctype
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    return json.loads(data) if data else None


def get(url, auth):
    return http("GET", url, auth)


def months(today, late_days):
    """[(start, end)] first days (end exclusive): the current month, and before it the previous month while
    today is in the first late_days days (the provider can still add costs to it)."""
    start = today.replace(day=1)
    end = (start + dt.timedelta(days=32)).replace(day=1)
    out = [(start, end)]
    if today.day <= late_days:
        out.insert(0, ((start - dt.timedelta(days=1)).replace(day=1), start))
    return out


def row(day_start, day_end, cost, service, category, sub, rid, rtype, tags):
    return {"ChargeCategory": "Usage", "ChargePeriodStart": day_start[:10], "ChargePeriodEnd": day_end[:10],
            "BilledCost": f"{cost:.10f}", "BillingCurrency": "USD", "ServiceName": service, "ServiceCategory": category,
            "ServiceSubcategory": sub, "ResourceId": rid, "ResourceType": rtype,
            "Tags": json.dumps(tags, sort_keys=True)}


# --- source runpod -------------------------------------------------------------------------------------------------

SUFFIX = re.compile(r"-[0-9a-f]{8}$")  # unique suffix of the Runpod endpoint names (platform-runpod)


def runpod_list(path, field, auth, get):
    out, cursor = [], None
    while True:
        page = get(f"{RUNPOD}/{path}" + (f"?cursor={urllib.parse.quote(cursor, safe="")}" if cursor else ""), auth)
        out += page.get(field, [])
        p = page.get("pagination") or {}
        if not p.get("hasNextPage") or not p.get("nextCursor"):
            return out
        cursor = p["nextCursor"]


def runpod(env, start, end, state, get=get):
    """(FOCUS rows, Runpod total) for the serverless endpoints and network volumes in [start, end).
    The billing routes give only IDs, and the list routes only the resources that exist now, so state["names"]
    keeps every ID to model name that a run has seen (a deleted endpoint keeps its name)."""
    auth = f"Bearer {env['RUNPOD_API_KEY']}"
    names = state.setdefault("names", {})
    for e in runpod_list("serverless", "endpoints", auth, get):
        names[e["id"]] = SUFFIX.sub("", e.get("name", ""))
    for v in runpod_list("network-volumes", "networkVolumes", auth, get):
        names[v["id"]] = v.get("name", "")  # a volume has the deployment name with no suffix

    q = f"bucketSize=day&startTime={start.isoformat()}T00:00:00Z&endTime={end.isoformat()}T00:00:00Z"
    sls = get(f"{RUNPOD}/billing/serverless?{q}", auth)
    vols = get(f"{RUNPOD}/billing/network-volumes?{q}", auth)
    rows = []
    for r in sls.get("records", []):
        tags = {"model": names.get(r["serverlessId"]) or "unknown", "platform": "runpod"}
        for field, sub in (("gpuAmount", "GPU"), ("cpuAmount", "CPU"), ("diskAmount", "Disk")):
            if r.get(field):
                rows.append(row(r["startTime"], r["endTime"], r[field], "Runpod Serverless", "AI and Machine Learning",
                                sub, r["serverlessId"], "Serverless Endpoint", tags))
    for r in vols.get("records", []):
        tags = {"model": names.get(r["networkVolumeId"]) or "unknown", "platform": "runpod"}
        for field, sub in (("standardAmount", "Standard"), ("highPerformanceAmount", "High Performance")):
            if r.get(field):
                rows.append(row(r["startTime"], r["endTime"], r[field], "Runpod Network Volume", "Storage",
                                sub, r["networkVolumeId"], "Network Volume", tags))
    total = sls["metadata"]["totals"]["totalAmount"] + vols["metadata"]["totals"]["totalAmount"]
    return rows, total


# Another provider needs one more entry: its function, its env vars and how many days it can still change a month.
SOURCES = {"runpod": {"run": runpod, "env": ("RUNPOD_API_KEY",), "late_days": 3}}


# --- shared part ---------------------------------------------------------------------------------------------------

def to_csv(rows):
    f = io.StringIO()
    w = csv.DictWriter(f, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    return f.getvalue()


def check_total(rows, total):
    s = sum(float(r["BilledCost"]) for r in rows)
    if abs(s - total) > 0.0001:
        raise ValueError(f"CSV sum {s:.6f} is not the provider total {total:.6f}")


def multipart(filename, text):
    """(body, content type) of a form with 1 file field csv."""
    b = uuid.uuid4().hex
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"csv\"; filename=\"{filename}\"\r\n"
            f"Content-Type: text/csv\r\n\r\n").encode() + text.encode() + f"\r\n--{b}--\r\n".encode()
    return body, f"multipart/form-data; boundary={b}"


def uploads(integration, auth, http=http):
    """All uploads of the integration (follows links.next)."""
    out, url = [], f"{VANTAGE}/integrations/{integration}/costs"
    while url:
        page = http("GET", url, auth)
        out += page.get("user_costs_uploads", [])
        url = (page.get("links") or {}).get("next")
    return out


def replace(integration, auth, filename, text, http=http):
    """Upload the file, then delete the older uploads with the same name. Measured 2026-11-28: the API already
    replaces an upload with the same name (new token, old one gone), so the DELETE answers 404. It stays as a guard:
    a second upload of a month doubles its costs in Vantage. Returns the new upload."""
    old = [u["token"] for u in uploads(integration, auth, http) if u.get("filename") == filename]
    body, ctype = multipart(filename, text)
    new = http("POST", f"{VANTAGE}/integrations/{integration}/costs.csv", auth, body, ctype)
    for t in old:
        if t != new["token"]:  # never delete the new upload
            try:
                http("DELETE", f"{VANTAGE}/integrations/{integration}/costs/{t}", auth)
            except HTTPError as e:
                if e.code != 404:  # already gone (for example overwritten by name)
                    raise
    return new


def sync(today, environ, load, save, http=http, sources=SOURCES, dry_run=False):
    """Run every source that has its integration token. Returns the names of the failed sources."""
    failed = []
    for name, src in sources.items():
        integration = environ.get(f"VANTAGE_INTEGRATION_{name.upper()}", "").strip()
        if not integration and not dry_run:
            continue
        try:
            env = {k: environ[k] for k in src["env"]}
            state = load(name)
            for start, end in months(today, src["late_days"]):
                rows, total = src["run"](env, start, end, state)
                check_total(rows, total)
                filename = f"{name}-{start:%Y-%m}.csv"
                if dry_run:
                    print(f"--- {filename}: {len(rows)} rows, {total:.4f} USD\n{to_csv(rows)}", end="")
                elif rows:
                    new = replace(integration, f"Bearer {environ['VANTAGE_API_TOKEN']}", filename, to_csv(rows), http)
                    print(f"vantage-sync: {name} {filename} {len(rows)} rows {total:.2f} USD upload {new['token']}"
                          f" {new.get('import_status', '')}", flush=True)
                else:
                    print(f"vantage-sync: {name} {filename} no costs", flush=True)
            if not dry_run:
                save(name, state)
        except Exception as e:  # one source down must not stop the others; keys are never printed
            failed.append(name)
            print(f"vantage-sync error: {name}: {type(e).__name__} {getattr(e, 'code', '')} {e}"[:300], file=sys.stderr)
    return failed


# --- GCS state (STATE_BUCKET/state/<source>.json) --------------------------------------------------------------------

def token():
    req = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
        headers={"Metadata-Flavor": "Google"},
    )
    with urllib.request.urlopen(req, timeout=5) as r:
        return json.load(r)["access_token"]


def gcs_load(bucket, tok):
    def load(name):
        obj = urllib.parse.quote(f"state/{name}.json", safe="")
        try:
            return get(f"https://storage.googleapis.com/storage/v1/b/{bucket}/o/{obj}?alt=media", f"Bearer {tok}")
        except HTTPError as e:
            if e.code == 404:
                return {}
            raise
    return load


def gcs_save(bucket, tok):
    def save(name, state):
        obj = urllib.parse.quote(f"state/{name}.json", safe="")
        http("POST", f"https://storage.googleapis.com/upload/storage/v1/b/{bucket}/o?uploadType=media&name={obj}",
             f"Bearer {tok}", json.dumps(state, sort_keys=True).encode(), "application/json")
    return save


def main():
    today = dt.datetime.now(dt.timezone.utc).date()
    if "--dry-run" in sys.argv:
        failed = sync(today, os.environ, lambda name: {}, None, dry_run=True)
    else:
        tok = token()
        bucket = os.environ["STATE_BUCKET"]
        failed = sync(today, os.environ, gcs_load(bucket, tok), gcs_save(bucket, tok))
    if failed:
        sys.exit(f"vantage-sync: failed sources: {', '.join(failed)}")


if __name__ == "__main__":
    main()
