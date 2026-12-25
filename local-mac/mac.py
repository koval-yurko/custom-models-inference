#!/usr/bin/env python3
"""Local Mac run: 1 CLI for every model on this Mac, the Caddy gateway, the Cloudflare Tunnel and the deploy.
Design: docs/specs/2026-12-22-local-mac-deploy-design.md. Setup and commands: local-mac/README.md.

A model is a folder deployments/<name>/local-mac/ with model.json (settings) and model.py (hooks install, command,
test). Each process runs as 1 LaunchAgent (com.custom-models.<name>) that calls `mac.py run <name>`.
It loads the repo .env itself and never prints a .env value.
"""
from __future__ import annotations

import argparse, importlib.util, json, os, plistlib, re, shutil, subprocess, sys, time, urllib.error, urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / ".local"
GATEWAY_PORT = 8687
AGENTS = Path.home() / "Library" / "LaunchAgents"
PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
PREFIX = "com.custom-models."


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
        os.environ.setdefault(k.removeprefix("export ").strip(), v)


@dataclass
class Ctx:
    repo: Path  # the clone root
    dir: Path  # <repo>/.local/<model>/
    port: int
    env: Mapping[str, str]  # the loaded .env plus the process environment


def load_models(root: Path) -> list[dict]:
    models = []
    for f in sorted(root.glob("deployments/*/local-mac/model.json")):
        models.append({**json.loads(f.read_text()), "folder": f.parent})
    return sorted(models, key=lambda m: m["name"])


def validate(models: list[dict], root: Path, memory_limit_gb: float) -> list[str]:
    errors = []
    names = [m["name"] for m in models]
    ports = [m["port"] for m in models]
    errors += [f"duplicate model name {n}" for n in sorted({n for n in names if names.count(n) > 1})]
    errors += [f"duplicate port {p}" for p in sorted({p for p in ports if ports.count(p) > 1})]
    errors += [f"{m['name']}: port {GATEWAY_PORT} is the gateway port" for m in models if m["port"] == GATEWAY_PORT]
    served = [m for m in models if m.get("serve")]
    for m in models:
        errors += [f"{m['name']}: watch path {w} does not exist" for w in m.get("watch", []) if not (root / w).exists()]
    total = sum(m.get("memory_gb", 0) for m in served)
    if total > memory_limit_gb:
        errors.append(f"memory: served models need {total} GB, MAC_MEMORY_GB is {memory_limit_gb}")
    return errors


def hooks(model: dict) -> ModuleType:
    f = model["folder"] / "model.py"
    spec = importlib.util.spec_from_file_location(f"local_mac_{model['name'].replace('-', '_')}", f)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    missing = [n for n in ("install", "command", "test") if not callable(getattr(mod, n, None))]
    if missing:
        sys.exit(f"{f}: missing hooks {', '.join(missing)}")
    return mod


def ctx_for(model: dict, root: Path, port: int | None = None) -> Ctx:
    return Ctx(repo=root, dir=root / ".local" / model["name"], port=port or model["port"], env=os.environ)


def label(name: str) -> str:
    return PREFIX + name


def plist(label: str, args: list[str], log: Path, workdir: Path, env: Mapping[str, str] | None = None) -> bytes:
    # No secret here: the agent runs a subcommand that loads .env itself.
    return plistlib.dumps({
        "Label": label, "ProgramArguments": list(args), "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
        "ExitTimeOut": 30, "StandardOutPath": str(log), "StandardErrorPath": str(log),
        "WorkingDirectory": str(workdir), "EnvironmentVariables": {"PATH": PATH, **(env or {})}})


def launchctl(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def domain(label: str | None = None) -> str:
    d = f"gui/{os.getuid()}"
    return f"{d}/{label}" if label else d


def agent_loaded(label: str) -> bool:
    return launchctl("print", domain(label)).returncode == 0


def agent_start(label: str, args: list[str], log: Path, workdir: Path | None = None,
                env: Mapping[str, str] | None = None) -> None:
    """Write the plist and bootstrap it. Nothing to do when the agent is loaded already."""
    log.parent.mkdir(parents=True, exist_ok=True)
    f = AGENTS / f"{label}.plist"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(plist(label, args, log, workdir or ROOT, env))
    if agent_loaded(label):
        return
    r = launchctl("bootstrap", domain(), str(f))
    if r.returncode:
        raise RuntimeError(f"launchctl bootstrap {label} failed: {r.stderr.strip()}")


def agent_stop(label: str) -> None:
    """bootout, wait until the label is gone, delete the plist. Nothing to do when it is not loaded."""
    if agent_loaded(label):
        launchctl("bootout", domain(label))
        for _ in range(70):  # bootout is asynchronous; ExitTimeOut is 30 s
            if not agent_loaded(label):
                break
            time.sleep(0.5)
    (AGENTS / f"{label}.plist").unlink(missing_ok=True)


def agent_restart(label: str) -> None:
    r = launchctl("kickstart", "-k", domain(label))
    if r.returncode:
        raise RuntimeError(f"launchctl kickstart {label} failed: {r.stderr.strip()}")


def agent_state(label: str) -> dict:
    """state, pid and last exit code from `launchctl print`; never the environment block (it can hold values)."""
    r = launchctl("print", domain(label))
    if r.returncode:
        return {}
    return {k: v for k, v in re.findall(r"^\t(state|pid|last exit code) = (.*)$", r.stdout, re.M)}


def http_status(url: str) -> int | None:
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, TimeoutError, ConnectionError):
        return None


def health_code(port: int, path: str) -> int | None:
    return http_status(f"http://127.0.0.1:{port}{path}")


def wait_healthy(port: int, path: str, timeout_s: float) -> bool:
    end = time.monotonic() + timeout_s
    while True:
        if health_code(port, path) == 200:
            return True
        if time.monotonic() >= end:
            return False
        time.sleep(1)


def rotate(log: Path, max_bytes=50_000_000) -> None:
    """Keep 1 old copy (<log>.1) and empty a log over max_bytes. launchd appends to the same file, so truncate it."""
    # shortcut: rotates only when the process starts (login, crash, restart); add a timer if logs grow fast.
    if log.exists() and log.stat().st_size > max_bytes:
        shutil.copyfile(log, log.with_name(log.name + ".1"))
        os.truncate(log, 0)


def deploy_dir() -> Path:
    return Path(os.environ.get("MAC_DEPLOY_DIR") or "~/custom-models-mac").expanduser().resolve()


def require_deploy_clone() -> None:
    """The agents, the ports and .local/ belong to the deploy clone. Stop a silent switch to another clone."""
    if ROOT.resolve() != deploy_dir():
        print(f"this command runs only from the deploy clone {deploy_dir()} (MAC_DEPLOY_DIR), not from {ROOT}."
              " Use `mac.py run <model> --port <port>` for a test from this clone.", file=sys.stderr)
        sys.exit(2)


def model_named(name: str) -> dict:
    for m in load_models(ROOT):
        if m["name"] == name:
            return m
    sys.exit(f"no model {name}: models are {', '.join(m['name'] for m in load_models(ROOT)) or 'none'}")


def cmd_run(model_name: str, port: int | None):
    model = model_named(model_name)
    ctx = ctx_for(model, ROOT, port)
    argv, env = hooks(model).command(ctx)
    rotate(ctx.dir / "logs" / "server.log")
    # execve: the server takes over this process, so launchd supervises the server itself.
    os.execve(argv[0], argv, env)


MAC_PY = Path(__file__).resolve()
MIN_KEY = 32
OLD_AGENTS = ("com.custom-models.stt-b-local", "com.custom-models.stt-b-tunnel")  # the old run, before local-mac/


def check_key(value) -> str | None:
    """An error text, or None when the key is good. The gateway lets nothing pass with an empty key."""
    if not value:
        return "LOCAL_API_KEY is not set. Add it to .env (make one: python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
    if len(value) < MIN_KEY:
        return f"LOCAL_API_KEY is too short: it needs {MIN_KEY} characters or more"
    return None


def caddy_env_problems(text: str) -> list[str]:
    """The .env lines that stop `caddy run --envfile` (rules of parseEnvFile in Caddy cmd/main.go). Never a value."""
    problems = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            problems.append(f"line {n}: no '=' (Caddy needs KEY=VALUE)")
            continue
        key, value = line.split("=", 1)
        key = key.removeprefix("export ")
        if not key:
            problems.append(f"line {n}: empty key")
        elif " " in key or "\t" in key:
            problems.append(f"line {n}: {key.split()[0]}...: the key has a space")
        elif value[:1] in (" ", "\t"):
            problems.append(f"line {n}: {key}: the value starts with a space (remove it, or put the value in quotes)")
    return problems


def model_log(name: str) -> Path:
    return LOCAL / name / "logs" / "server.log"


def start_model(model: dict) -> bool:
    agent_start(label(model["name"]), [str(MAC_PY), "run", model["name"]], model_log(model["name"]))
    return wait_healthy(model["port"], model["health"], model.get("health_timeout_s", 60))


def restart_model(model: dict) -> bool:
    if not agent_loaded(label(model["name"])):
        return start_model(model)
    agent_restart(label(model["name"]))
    return wait_healthy(model["port"], model["health"], model.get("health_timeout_s", 60))


def cmd_install(name: str) -> int:
    model = model_named(name)
    return hooks(model).install(ctx_for(model, ROOT))


def cmd_start(name: str, restart: bool = False) -> int:
    require_deploy_clone()
    model = model_named(name)
    if (restart_model if restart else start_model)(model):
        print(f"{name}: healthy on 127.0.0.1:{model['port']}")
        return 0
    print(f"{name}: not healthy after {model.get('health_timeout_s', 60)} s. Log: {model_log(name)}", file=sys.stderr)
    return 1


def cmd_stop(name: str) -> int:
    require_deploy_clone()
    model_named(name)
    agent_stop(label(name))
    print(f"{name}: stopped")
    return 0


def cmd_test(name: str, port: int | None) -> int:
    model = model_named(name)
    return hooks(model).test(ctx_for(model, ROOT, port))


def tail(log: Path, lines: int = 40) -> str:
    return "\n".join(log.read_text(errors="replace").splitlines()[-lines:]) if log.exists() else f"no log yet: {log}"


def cmd_logs(name: str) -> int:
    model_named(name)
    print(tail(model_log(name)))
    return 0


def state_text(name: str) -> str:
    s = agent_state(label(name))
    return f"{s.get('state', '?')}, pid {s.get('pid', '-')}, last exit {s.get('last exit code', '-')}" if s else "not loaded"


def cmd_status() -> int:
    for m in load_models(ROOT):
        print(f"{m['name']}: serve {str(m.get('serve', False)).lower()}, {state_text(m['name'])}, "
              f"port {m['port']}, health {health_code(m['port'], m['health'])}")
    print(f"gateway: {state_text('gateway')}, port {GATEWAY_PORT}, health {health_code(GATEWAY_PORT, '/gateway/health')}")
    other = "" if agent_loaded(label("tunnel")) else subprocess.run(["pgrep", "-x", "cloudflared"], capture_output=True,
                                                                     text=True).stdout.split()
    print(f"tunnel: {state_text('tunnel')}" + (f" (a cloudflared outside mac.py runs: pid {', '.join(other)})" if other else ""))
    print(f"runner: {state_text('runner')}")
    sha = LOCAL / "deployed-sha"
    print(f"deployed-sha: {sha.read_text().strip() if sha.exists() else 'none'}")
    return 0


def memory_limit() -> float:
    return float(os.environ.get("MAC_MEMORY_GB") or 16)


def cmd_doctor() -> int:
    import platform
    env_file = ROOT / ".env"
    env_problems = caddy_env_problems(env_file.read_text()) if env_file.exists() else [".env is missing"]
    key_error = check_key(os.environ.get("LOCAL_API_KEY"))
    try:
        model_errors = validate(load_models(ROOT), ROOT, memory_limit())
    except ValueError as e:  # a bad MAC_MEMORY_GB or a broken model.json
        model_errors = [str(e)]
    checks = [
        ("Apple Silicon (arm64)", platform.machine() == "arm64", "run on a Mac with an M chip"),
        ("uv on the PATH", bool(shutil.which("uv")), "brew install uv"),
        ("ffmpeg on the PATH", bool(shutil.which("ffmpeg")), "brew install ffmpeg"),
        ("caddy on the PATH", bool(shutil.which("caddy")), "brew install caddy"),
        ("cloudflared on the PATH", bool(shutil.which("cloudflared")), "brew install cloudflared"),
        ("10 GB free disk", shutil.disk_usage(ROOT).free >= 10e9, "free disk space"),
        ("LOCAL_API_KEY set, 32+ characters", key_error is None, key_error or ""),
        (".env readable by Caddy", not env_problems, "; ".join(env_problems)),
        ("model.json files valid", not model_errors, "; ".join(model_errors)),
        (f"deploy clone is {deploy_dir()}", ROOT.resolve() == deploy_dir(),
         "only a note for a developer clone: start, stop and deploy run from the deploy clone (MAC_DEPLOY_DIR)"),
    ]
    for old in OLD_AGENTS:
        checks.append((f"old agent {old} removed", not agent_loaded(old),
                       f"launchctl bootout {domain(old)} && rm ~/Library/LaunchAgents/{old}.plist"))
    for name, ok, fix in checks:
        mark = "ok  " if ok else "note" if name.startswith("deploy clone") else "FAIL"
        print(f"{mark} {name}" + ("" if ok else f"\n     {'' if mark == 'note' else 'fix: '}{fix}"))
    return 0 if all(ok for name, ok, _ in checks if not name.startswith("deploy clone")) else 1


def cmd_uninstall(name: str | None) -> int:
    require_deploy_clone()
    if name:
        model_named(name)
        agent_stop(label(name))
        shutil.rmtree(LOCAL / name, ignore_errors=True)
        print(f"{name}: stopped, deleted {LOCAL / name}")
        return 0
    for m in load_models(ROOT):
        agent_stop(label(m["name"]))
    for other in ("gateway", "tunnel", "runner"):
        agent_stop(label(other))
    shutil.rmtree(LOCAL, ignore_errors=True)
    print(f"every agent stopped, deleted {LOCAL}")
    return 0


GATEWAY_LOG = LOCAL / "logs" / "gateway.log"
CADDYFILE = LOCAL / "Caddyfile"
CORS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
    "Access-Control-Allow-Headers": "content-type, x-api-key, authorization",
    "Access-Control-Max-Age": "600",
}
# {env.X} is read at each request, so the key never enters the loaded config ({$X} would put it there).
# An empty configured key lets nothing pass. Forms: x-api-key, "Bearer <key>", "Token <key>" (scheme in any case).
KEY_OK = ('{env.LOCAL_API_KEY} != "" && ('
          '{http.request.header.X-Api-Key} == {env.LOCAL_API_KEY}'
          ' || {http.request.header.Authorization}.matches("^(?i)bearer ")'
          ' && {http.request.header.Authorization}.endsWith(" " + {env.LOCAL_API_KEY})'
          ' && size({http.request.header.Authorization}) == size({env.LOCAL_API_KEY}) + 7'
          ' || {http.request.header.Authorization}.matches("^(?i)token ")'
          ' && {http.request.header.Authorization}.endsWith(" " + {env.LOCAL_API_KEY})'
          ' && size({http.request.header.Authorization}) == size({env.LOCAL_API_KEY}) + 6)')


def caddyfile(models: list[dict], listen: int = GATEWAY_PORT) -> str:
    """The gateway config of the served models: key check, CORS, /<model>/* without its prefix, 404 for any other path.
    The log filter hides the key headers: a reverse_proxy warning (for example a client that hangs up) logs every
    request header, so gateway.log had the plain LOCAL_API_KEY (seen 2026-12-24)."""
    served = [m for m in models if m.get("serve")]
    open_paths = " ".join(["/gateway/health", *(f"/{m['name']}/health" for m in served)])
    cors = "\n".join(f'\t\t\t{k} "{v}"' for k, v in CORS.items())
    routes = "".join(f"\t\thandle_path /{m['name']}/* {{\n\t\t\treverse_proxy 127.0.0.1:{m['port']}\n\t\t}}\n"
                     for m in served)
    last = '\t\thandle {\n\t\t\theader Content-Type application/json\n\t\t\trespond `{"error":"unknown model: use /<model>/..."}` 404\n\t\t}\n'
    return f"""# Generated by local-mac/mac.py from the served model.json files. Do not edit.
{{
\tadmin off
\tpersist_config off
\tauto_https off
\tlog {{
\t\tformat filter {{
\t\t\trequest>headers>X-Api-Key replace REDACTED
\t\t\trequest>headers>Authorization replace REDACTED
\t\t}}
\t}}
}}

:{listen} {{
\tbind 127.0.0.1
\troute {{
\t\theader {{
{cors}
\t\t}}
\t\t@options method OPTIONS
\t\trespond @options 204
\t\trespond /gateway/health 200
\t\t@nokey {{
\t\t\tnot path {open_paths}
\t\t\tnot expression `{KEY_OK}`
\t\t}}
\t\theader @nokey Content-Type application/json
\t\trespond @nokey `{{"error":"unauthorized"}}` 401
{routes}{last}\t}}
}}
"""


def gateway_run():
    """caddy reads the key from the .env of this clone itself. The process env has no .env value."""
    exe = shutil.which("caddy") or sys.exit("caddy is missing: brew install caddy")
    rotate(GATEWAY_LOG)
    os.execve(exe, [exe, "run", "--config", str(CADDYFILE), "--adapter", "caddyfile", "--envfile", str(ROOT / ".env")],
              {"PATH": os.environ.get("PATH", PATH), "HOME": os.environ.get("HOME", str(Path.home()))})


def gateway_reload(models: list[dict]) -> bool:
    """Write the Caddyfile, start or restart the gateway agent (admin is off, so no `caddy reload`), wait for health."""
    text = caddyfile(models)
    CADDYFILE.parent.mkdir(parents=True, exist_ok=True)
    if not CADDYFILE.exists() or CADDYFILE.read_text() != text:
        CADDYFILE.write_text(text)
    if agent_loaded(label("gateway")):
        agent_restart(label("gateway"))
    else:
        agent_start(label("gateway"), [str(MAC_PY), "gateway", "run"], GATEWAY_LOG)
    return wait_healthy(GATEWAY_PORT, "/gateway/health", 30)


def cmd_gateway(action: str) -> int:
    if action == "run":
        return gateway_run()
    require_deploy_clone()
    ok = gateway_reload(load_models(ROOT))
    print(f"gateway: {'healthy' if ok else 'not healthy'} on 127.0.0.1:{GATEWAY_PORT}" + ("" if ok else f". Log: {GATEWAY_LOG}"))
    return 0 if ok else 1


TUNNEL_LOG = LOCAL / "logs" / "tunnel.log"


def cmd_tunnel(action: str) -> int:
    """cloudflared as the agent com.custom-models.tunnel. The origin (http://127.0.0.1:8687) is set in Cloudflare."""
    token = os.environ.get("CLOUDFLARE_TUNNEL_TOKEN")
    exe = shutil.which("cloudflared")
    if action == "run":
        if not exe or not token:
            print("cloudflared or CLOUDFLARE_TUNNEL_TOKEN is missing", file=sys.stderr)
            return 2
        rotate(TUNNEL_LOG)
        # The token goes in the environment, not in argv, so `ps` does not show it.
        return os.execvpe(exe, [exe, "tunnel", "--no-autoupdate", "run"],
                   {"PATH": os.environ.get("PATH", PATH), "HOME": os.environ.get("HOME", str(Path.home())),
                    "TUNNEL_TOKEN": token})
    if action == "status":
        print(f"tunnel: {state_text('tunnel')}")
        return 0 if agent_loaded(label("tunnel")) else 1
    require_deploy_clone()
    if action == "uninstall":
        agent_stop(label("tunnel"))
        print("tunnel: removed")
        return 0
    if not exe:
        print("cloudflared is missing: brew install cloudflared", file=sys.stderr)
        return 2
    if not token:
        print("CLOUDFLARE_TUNNEL_TOKEN is not set in .env", file=sys.stderr)
        return 2
    agent_start(label("tunnel"), [str(MAC_PY), "tunnel", "run"], TUNNEL_LOG)
    print(f"tunnel: loaded. Log: {TUNNEL_LOG}")
    return 0


DEPLOYED = LOCAL / "deployed-sha"
DEPLOY_LOG = LOCAL / "logs" / "deploy.log"


class Failure(Exception):
    pass


def git(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True)


def step(text: str) -> None:
    """1 line to the terminal (the runner job log) and to .local/logs/deploy.log."""
    print(text, flush=True)
    DEPLOY_LOG.parent.mkdir(parents=True, exist_ok=True)
    with DEPLOY_LOG.open("a") as f:
        f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")


def changed_models(models: list[dict], files: list[str], first: bool) -> set[str]:
    """Names of the models whose watch paths, model.json or model.py changed. The first deploy: every served model."""
    if first:
        return {m["name"] for m in models if m.get("serve")}
    out = set()
    for m in models:
        folder = m["folder"]
        own = [f"{folder.relative_to(ROOT).as_posix()}/{n}" for n in ("model.json", "model.py")] \
            if folder.is_relative_to(ROOT) else []
        paths = [p.rstrip("/") for p in [*m.get("watch", []), *own]]
        if any(f == p or f.startswith(p + "/") for f in files for p in paths):
            out.add(m["name"])
    return out


def plan(models: list[dict], loaded: set[str], changed: set[str]) -> tuple[list[str], list[str], list[str]]:
    """(stop, start, restart). git is the desired state: a served model that is not loaded starts again."""
    stop = [m["name"] for m in models if not m.get("serve") and m["name"] in loaded]
    start = [m["name"] for m in models if m.get("serve") and m["name"] not in loaded]
    restart = [m["name"] for m in models if m.get("serve") and m["name"] in loaded and m["name"] in changed]
    return stop, start, restart


def exec_mac(*args):
    """Replace this process with the mac.py of the checked-out commit, so a change to mac.py acts in this deploy."""
    py = ROOT / "local-mac" / "mac.py"
    os.execv(sys.executable, [sys.executable, str(py), *args])


def cmd_deploy(sha: str | None) -> int:
    require_deploy_clone()
    if git("status", "--porcelain", "--untracked-files=no").stdout.strip():
        step("deploy stopped: the deploy clone has local changes (git status). Nothing changed.")
        return 1
    if sha:
        for args in (("fetch", "origin", "master"), ("checkout", "--detach", sha)):
            r = git(*args)
            if r.returncode:
                step(f"deploy stopped: git {args[0]} failed: {r.stderr.strip()}")
                return 1
    target = git("rev-parse", "HEAD").stdout.strip()
    from_sha = DEPLOYED.read_text().strip() if DEPLOYED.exists() else ""
    step(f"deploy {target} (deployed: {from_sha or 'none'})")
    exec_mac("apply", target, "--from", from_sha)
    return 1  # not reached: exec_mac replaces this process


def cmd_apply(sha: str, from_sha: str, force: set[str], rollback: bool) -> int:
    """Reconcile the Mac to the model.json files of the checked-out commit. Called by deploy (hidden command)."""
    require_deploy_clone()
    models = load_models(ROOT)
    by_name = {m["name"]: m for m in models}
    first = not from_sha
    files = []
    if not first:
        r = git("diff", "--name-only", from_sha, sha)
        files, first = (r.stdout.split(), False) if r.returncode == 0 else ([], True)  # unknown SHA: as a first deploy
    changed = set(force) if rollback else changed_models(models, files, first) | set(force)
    touched, gateway_touched = [], False
    try:
        errors = validate(models, ROOT, memory_limit())
        if errors:
            raise Failure("; ".join(errors))
        for gone in sorted(set(force) - set(by_name)):  # a model of the failed commit that this commit does not know
            agent_stop(label(gone))
            step(f"{gone}: stopped (not in this commit)")
        loaded = {m["name"] for m in models if agent_loaded(label(m["name"]))}
        stop, start, restart = plan(models, loaded, changed)
        step(f"plan: stop {', '.join(stop) or '-'}; start {', '.join(start) or '-'}; restart {', '.join(restart) or '-'}")
        for name in stop:
            touched.append(name)
            agent_stop(label(name))
            step(f"{name}: stopped")
        for name in start + restart:
            model = by_name[name]
            h, ctx = hooks(model), ctx_for(model, ROOT)
            step(f"{name}: install")
            if h.install(ctx):
                raise Failure(f"{name}: install failed")
            touched.append(name)
            step(f"{name}: {'start' if name in start else 'restart'}")
            if not (start_model(model) if name in start else restart_model(model)):
                raise Failure(f"{name}: not healthy after {model.get('health_timeout_s', 60)} s. Log: {model_log(name)}")
            step(f"{name}: test")
            if h.test(ctx):
                raise Failure(f"{name}: test failed")
            step(f"{name}: healthy")
        text_changed = not CADDYFILE.exists() or CADDYFILE.read_text() != caddyfile(models)
        if (text_changed or first or rollback or stop or start or not agent_loaded(label("gateway"))
                or any(f.startswith("local-mac/") for f in files)):
            step("gateway: reload")
            gateway_touched = True
            if not gateway_reload(models):
                raise Failure(f"gateway: not healthy. Log: {GATEWAY_LOG}")
    except (Exception, SystemExit) as e:  # a hook can sys.exit with a message
        step(f"FAIL: {e}")
        if rollback:
            bad = [m["name"] for m in models if m.get("serve") and health_code(m["port"], m["health"]) != 200]
            step(f"roll back failed. Not healthy: {', '.join(bad) or 'none'}. deployed-sha is not changed.")
            return 1
        if first and not from_sha:
            step("no deployed SHA to roll back to")
            return 1
        if not touched and not gateway_touched:  # failed before any change: only go back to the old commit
            r = git("checkout", "--detach", from_sha)
            step(f"nothing changed on the Mac. Back to {from_sha}" + ("" if r.returncode == 0 else
                 f", but git checkout failed: {r.stderr.strip()}") + ". The deploy failed.")
            return 1
        step(f"roll back to {from_sha}")
        r = git("checkout", "--detach", from_sha)
        if r.returncode:
            step(f"roll back failed: git checkout: {r.stderr.strip()}")
            return 1
        exec_mac("apply", from_sha, "--from", "", "--force", ",".join(touched), "--rollback")
        return 1  # not reached
    if rollback:
        step(f"roll back to {sha} done. The deploy failed.")
        return 1
    DEPLOYED.write_text(sha + "\n")
    step(f"deployed {sha}")
    return 0


WORKFLOW = ".github/workflows/local-mac.yml"


def workflow_paths(text: str) -> list[str]:
    """The quoted items of the `paths:` block list of the workflow (no YAML reader in the standard library)."""
    lines = text.splitlines()
    start = next((i for i, x in enumerate(lines) if x.strip() == "paths:"), None)
    if start is None:
        return []
    out = []
    for x in lines[start + 1:]:
        m = re.match(r'^\s*-\s*"([^"]+)"\s*$', x)
        if not m:
            break
        out.append(m.group(1))
    return out


def expected_paths(models: list[dict]) -> list[str]:
    """Each watch folder as <folder>**, plus local-mac/** and the workflow file. Sorted."""
    return sorted({w.rstrip("/") + "/**" for m in models for w in m.get("watch", [])} | {"local-mac/**", WORKFLOW})


REPO = "koval-yurko/custom-models-inference"
OWNER = "koval-yurko"
RUNNER_HOME = ROOT / "local-mac" / "actions-runner"  # the hook, in git
RUNNER_DIR = RUNNER_HOME / "runner"  # the runner program, its credentials and its work folder (git-ignored)
RUNNER_NAME = "custom-models-mac"
RUNNER_LOG = LOCAL / "logs" / "runner.log"


def guard_problems(env: Mapping[str, str]) -> list[str]:
    """Why the runner must refuse a job; empty = accept. Only the owner's deploy workflow on master may run here.
    The workflow file can change with a push, this check only with a pull into the deploy clone."""
    problems = []
    if env.get("GITHUB_REPOSITORY") != REPO:
        problems.append(f"not {REPO}")
    if env.get("GITHUB_REF") != "refs/heads/master":
        problems.append("not the master branch")
    if env.get("GITHUB_WORKFLOW_REF") != f"{REPO}/{WORKFLOW}@refs/heads/master":
        problems.append(f"not {WORKFLOW} on master")
    if env.get("GITHUB_EVENT_NAME") not in ("push", "workflow_dispatch"):
        problems.append(f"event {env.get('GITHUB_EVENT_NAME', '?')} is not push or workflow_dispatch")
    for k in ("GITHUB_ACTOR", "GITHUB_TRIGGERING_ACTOR"):
        if env.get(k) != OWNER:
            problems.append(f"{k} is not {OWNER}")
    return problems


def runner_download() -> None:
    """The latest runner for macOS ARM64 to RUNNER_DIR, checked against the SHA-256 in its release notes."""
    with urllib.request.urlopen("https://api.github.com/repos/actions/runner/releases/latest", timeout=30) as r:
        release = json.load(r)
    version = release["tag_name"].lstrip("v")
    m = re.search(r"<!-- BEGIN SHA osx-arm64 -->([0-9a-f]{64})<!-- END SHA osx-arm64 -->", release.get("body", ""))
    if not m:
        sys.exit("could not read the SHA-256 of the osx-arm64 runner from the release notes")
    archive = RUNNER_DIR / f"actions-runner-osx-arm64-{version}.tar.gz"
    RUNNER_DIR.mkdir(parents=True, exist_ok=True)
    print(f"runner: download {archive.name}", flush=True)
    urllib.request.urlretrieve(f"https://github.com/actions/runner/releases/download/v{version}/{archive.name}", archive)
    import hashlib
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != m.group(1):
        archive.unlink()
        sys.exit(f"SHA-256 mismatch for {archive.name}: got {actual}, the release notes say {m.group(1)}")
    subprocess.run(["tar", "-xzf", str(archive), "-C", str(RUNNER_DIR)], check=True)
    archive.unlink()
    print(f"runner: unpacked {version} (SHA-256 checked)")


def registration_token() -> str:
    """A one-time registration token from `gh` (never printed), else typed in by hand."""
    if shutil.which("gh"):
        r = subprocess.run(["gh", "api", "-X", "POST", f"repos/{REPO}/actions/runners/registration-token", "--jq", ".token"],
                           capture_output=True, text=True)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
        print("gh could not make a registration token; type it in by hand", file=sys.stderr)
    import getpass
    return getpass.getpass("Registration token (repo Settings > Actions > Runners > New self-hosted runner): ").strip()


def runner_register(replace: bool) -> int:
    if not (RUNNER_DIR / "config.sh").exists():
        runner_download()
    if not (RUNNER_DIR / ".runner").exists() or replace:
        token = registration_token() or sys.exit("no registration token")
        if replace:  # config.sh refuses to run while the old registration files exist
            for f in (".runner", ".credentials", ".credentials_rsaparams"):
                (RUNNER_DIR / f).unlink(missing_ok=True)
        r = subprocess.run(["./config.sh", "--url", f"https://github.com/{REPO}", "--token", token, "--name", RUNNER_NAME,
                            "--labels", "local-mac", "--work", "_work", "--unattended", "--replace"], cwd=RUNNER_DIR)
        if r.returncode:
            return 1
    else:
        print(f"runner: already registered (use --replace to register again)")
    for f in (".credentials", ".credentials_rsaparams"):  # config.sh makes them readable by every user
        if (RUNNER_DIR / f).exists():
            os.chmod(RUNNER_DIR / f, 0o600)
    # The plist starts runsvc.sh, the file that `svc.sh install` would copy. Copied each time, for a self-updated runner.
    shutil.copyfile(RUNNER_DIR / "bin" / "runsvc.sh", RUNNER_DIR / "runsvc.sh")
    os.chmod(RUNNER_DIR / "runsvc.sh", 0o755)
    # The runner reads .env and .path of its folder at start. Keep the lines that config.sh wrote.
    own = {"ACTIONS_RUNNER_HOOK_JOB_STARTED": str(RUNNER_HOME / "job-started.sh")}
    env_file = RUNNER_DIR / ".env"
    lines = [x for x in (env_file.read_text().splitlines() if env_file.exists() else []) if x.split("=", 1)[0] not in own]
    env_file.write_text("\n".join([*lines, *(f"{k}={v}" for k, v in own.items())]) + "\n")
    (RUNNER_DIR / ".path").write_text(PATH + "\n")
    print(f"runner: registered as {RUNNER_NAME} with the label local-mac. Next: local-mac/mac.py runner install")
    return 0


def cmd_runner(action: str, replace: bool = False) -> int:
    """The self-hosted GitHub runner as the agent com.custom-models.runner (local-mac/README.md, "Runner")."""
    if action == "guard":
        problems = guard_problems(os.environ)
        for p in problems:
            print(f"[runner-guard] refused: {p}", file=sys.stderr)
        if not problems:
            print(f"[runner-guard] accepted: {os.environ['GITHUB_EVENT_NAME']} by {OWNER} on master")
        return 1 if problems else 0
    if action == "status":
        print(f"runner: {state_text('runner')}, folder {RUNNER_DIR}"
              + ("" if (RUNNER_DIR / ".runner").exists() else " (not registered: run `mac.py runner register`)"))
        return 0 if agent_loaded(label("runner")) else 1
    require_deploy_clone()
    if action == "register":
        return runner_register(replace)
    if action == "uninstall":
        agent_stop(label("runner"))
        print("runner: removed. The registration on GitHub stays: remove it there, or run"
              f" `./config.sh remove --token <token>` in {RUNNER_DIR}")
        return 0
    if not (RUNNER_DIR / ".runner").exists() or not (RUNNER_DIR / "runsvc.sh").exists():
        print(f"the runner in {RUNNER_DIR} is not registered: run `local-mac/mac.py runner register` first."
              " See local-mac/README.md, \"Runner\".", file=sys.stderr)
        return 2
    # ACTIONS_RUNNER_SVC=1 (as the runner's own plist template): a self-update restarts the runner in place.
    agent_start(label("runner"), [str(RUNNER_DIR / "runsvc.sh")], RUNNER_LOG, RUNNER_DIR, {"ACTIONS_RUNNER_SVC": "1"})
    print(f"runner: loaded. Log: {RUNNER_LOG}")
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="command", required=True)

    def add(name, fn, helptext, model=False, port=False, optional_model=False):
        c = sub.add_parser(name, help=helptext)
        if model:
            c.add_argument("model")
        if optional_model:
            c.add_argument("model", nargs="?")
        if port:
            c.add_argument("--port", type=int, help="another port, for a test from a developer clone")
        c.set_defaults(fn=fn)
        return c

    add("run", lambda a: cmd_run(a.model, a.port), "run a model server in the foreground (the LaunchAgent runs this)",
        model=True, port=True)
    add("install", lambda a: cmd_install(a.model), "venv and weights of a model", model=True)
    add("start", lambda a: cmd_start(a.model), "start the agent of a model and wait for health", model=True)
    add("restart", lambda a: cmd_start(a.model, restart=True), "restart a model and wait for health", model=True)
    add("stop", lambda a: cmd_stop(a.model), "stop the agent of a model", model=True)
    add("test", lambda a: cmd_test(a.model, a.port), "test a running model", model=True, port=True)
    add("logs", lambda a: cmd_logs(a.model), "the last 40 lines of the server log", model=True)
    add("status", lambda a: cmd_status(), "every model, the gateway, the tunnel, the runner, the deployed SHA")
    add("doctor", lambda a: cmd_doctor(), "read-only checks, with the fix for each failure")
    c = add("gateway", lambda a: cmd_gateway(a.action), "Caddy: run (the agent runs this) or reload (rewrite, restart)")
    c.add_argument("action", choices=["run", "reload"])
    c = add("tunnel", lambda a: cmd_tunnel(a.action), "cloudflared agent: install, run (the agent runs this), status, uninstall")
    c.add_argument("action", choices=["install", "run", "status", "uninstall"])
    c = add("deploy", lambda a: cmd_deploy(a.sha), "reconcile the Mac to a commit (default: HEAD); roll back on failure")
    c.add_argument("sha", nargs="?")
    c = add("apply", lambda a: cmd_apply(a.sha, a.from_sha, {x for x in a.force.split(",") if x}, a.rollback),
            "internal: the second half of deploy, run by the mac.py of the new commit")
    c.add_argument("sha")
    c.add_argument("--from", dest="from_sha", default="")
    c.add_argument("--force", default="")
    c.add_argument("--rollback", action="store_true")
    c = add("runner", lambda a: cmd_runner(a.action, a.replace),
            "the self-hosted GitHub runner: register, install (agent), status, uninstall, guard (the job hook runs this)")
    c.add_argument("action", choices=["register", "install", "status", "uninstall", "guard"])
    c.add_argument("--replace", action="store_true", help="register again, for example after GitHub removed the runner")
    add("uninstall", lambda a: cmd_uninstall(a.model), "remove 1 model, or the whole Mac run", optional_model=True)
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    load_env()
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
