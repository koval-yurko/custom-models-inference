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
    defaults = [m["name"] for m in served if m.get("default")]
    if served and len(defaults) != 1:
        errors.append(f"exactly 1 served model needs \"default\": true (found {len(defaults)})")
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


def plist(label: str, args: list[str], log: Path, workdir: Path) -> bytes:
    # No secret here: the agent runs a subcommand that loads .env itself.
    return plistlib.dumps({
        "Label": label, "ProgramArguments": list(args), "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
        "ExitTimeOut": 30, "StandardOutPath": str(log), "StandardErrorPath": str(log),
        "WorkingDirectory": str(workdir), "EnvironmentVariables": {"PATH": PATH}})


def launchctl(*args) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def domain(label: str | None = None) -> str:
    d = f"gui/{os.getuid()}"
    return f"{d}/{label}" if label else d


def agent_loaded(label: str) -> bool:
    return launchctl("print", domain(label)).returncode == 0


def agent_start(label: str, args: list[str], log: Path) -> None:
    """Write the plist and bootstrap it. Nothing to do when the agent is loaded already."""
    log.parent.mkdir(parents=True, exist_ok=True)
    f = AGENTS / f"{label}.plist"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(plist(label, args, log, ROOT))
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


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("run", help="run a model server in the foreground (the LaunchAgent runs this)")
    c.add_argument("model")
    c.add_argument("--port", type=int)
    c.set_defaults(fn=lambda a: cmd_run(a.model, a.port))
    return p


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    load_env()
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
