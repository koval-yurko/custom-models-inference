#!/usr/bin/env python3
"""STT-B on this Mac (Apple Silicon, MPS): the same engine as the cloud, as a local server on 127.0.0.1.
Design: docs/research/18-stt-b-local-mac.md, "Install on a Mac".

Run from anywhere (loads the repo .env itself; no direnv needed):
  ./scripts/stt-b-local.py doctor                # read-only checks, with the fix for each failure
  ./scripts/stt-b-local.py install               # venv (uv, Python 3.12), requirements-mac.txt, weights; skips what exists
  ./scripts/stt-b-local.py start [--port 8687]   # the server in the foreground (needs LOCAL_API_KEY, 32+ characters)
  ./scripts/stt-b-local.py test [--live]         # 2-voice WAV -> /v1/audio/transcriptions; --live: /v1/listen
  ./scripts/stt-b-local.py service install|status|restart|logs|uninstall   # LaunchAgent of the server
  ./scripts/stt-b-local.py tunnel install|run|status|uninstall             # LaunchAgent of cloudflared (needs CLOUDFLARE_TUNNEL_TOKEN)
  ./scripts/stt-b-local.py uninstall             # both agents, then deletes .local/stt-b/
Everything goes to .local/stt-b/ (venv/, weights/whisper/, weights/nemotron-diar/, weights/pyannote/, data/). It never prints a .env value.
"""
import argparse, json, os, platform, plistlib, re, shutil, socket, subprocess, sys, time, urllib.error, urllib.request, uuid
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCAL = ROOT / ".local" / "stt-b"
STT_B = ROOT / "deployments" / "stt-b-whisper-turbo-fastapi"
ENGINE = STT_B / "services" / "whisper_engine"
SPEECH = ROOT / "deployments" / "stt-a-qwen3-asr-diar" / "services" / "speech_engine"
WHISPER_REPO = "dropbox-dash/faster-whisper-large-v3-turbo"
NEMOTRON_REPO = "nvidia/Nemotron-3-Diarization"  # /v1/listen/speakers; the Dockerfile pins the revision and files
NEMOTRON_FILES = ["config.json", "processor_config.json", "model.safetensors"]
PYANNOTE_REPO = "pyannote/speaker-diarization-community-1"
GCS_PYANNOTE = "stt-a-qwen3-asr-diar/pyannote"
MIN_KEY = 32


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


def check_key(value):
    """An error text, or None when the key is good. An empty key would turn the key check of the engine off."""
    if not value:
        return "LOCAL_API_KEY is not set. Add it to .env (make one: python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
    if len(value) < MIN_KEY:
        return f"LOCAL_API_KEY is too short: it needs {MIN_KEY} characters or more"
    return None


def whisper_revision(dockerfile_text, repo=WHISPER_REPO):
    """The revision of the snapshot_download of repo in the STT-B Dockerfile (1 place for the pin)."""
    m = re.search(rf"repo_id='{re.escape(repo)}', revision='([0-9a-f]+)'", dockerfile_text)
    if not m:
        sys.exit(f"no revision for {repo} in the STT-B Dockerfile")
    return m.group(1)


def pyannote_revision(main_tf_text):
    """The pinned revision of the Pyannote weights in the STT-B main.tf."""
    m = re.search(rf'hf_repo = "{re.escape(PYANNOTE_REPO)}".*?revision = "([0-9a-f]+)"', main_tf_text)
    if not m:
        sys.exit(f"no revision for {PYANNOTE_REPO} in the STT-B main.tf")
    return m.group(1)


def server_env(environ: Mapping[str, str], root: Path, port: int) -> dict:
    # Allow-list: the public server must not inherit the .env secrets (cloud keys, tokens).
    keep = {k: environ[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "LOCAL_API_KEY") if k in environ}
    return {**keep, "STT_DEVICE": "mps", "WHISPER_COMPUTE": "float16", "LIVE_PARTIAL_SECONDS": "2",
            "HOST": "127.0.0.1", "PORT": str(port), "WHISPER_DIR": str(root / "weights" / "whisper"),
            "DIAR_DIR": str(root / "weights" / "nemotron-diar"), "SPEAKERS_DIR": str(root / "speakers"),
            "MODEL": str(root / "weights" / "pyannote"), "HF_HUB_OFFLINE": "1",
            "PYTHONPATH": f"{ENGINE}:{SPEECH}"}


def venv_python():
    return LOCAL / "venv" / "bin" / "python"


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def port_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


DONE = ".install-complete"


def pyannote_ready():
    # A marker, not config.yaml: config.yaml is copied first, so it also exists after a broken download.
    return (LOCAL / "weights" / "pyannote" / DONE).exists()


def gcs_files(listing, src):
    """`gcloud storage ls -r` lines -> file paths relative to src (folder and "<folder>:" header lines dropped)."""
    return [u[len(src) + 1:] for u in listing.split() if u.startswith(src + "/") and not u.endswith(("/", ":"))]


def gcloud(args, env, project):
    """Run gcloud; on failure exit with its stderr, the bucket name hidden (GCP_PROJECT_ID is a .env value)."""
    r = subprocess.run(["gcloud", *args], env=env, text=True, capture_output=True)
    if r.returncode:
        sys.exit(f"gcloud storage {args[1]} failed:\n" + r.stderr.replace(project, "<project>"))
    return r.stdout


def hf_access(token):
    """True when the token may read the gated Pyannote repo (terms accepted)."""
    req = urllib.request.Request(f"https://huggingface.co/{PYANNOTE_REPO}/resolve/main/config.yaml", method="HEAD",
                                 headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=20):
            return True
    except (urllib.error.URLError, TimeoutError):
        return False


def gcloud_env():
    """The parts of .envrc that gcloud needs (as deploy.py env_like_envrc)."""
    env = dict(os.environ)
    if env.get("GOOGLE_APPLICATION_CREDENTIALS"):
        env.setdefault("CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE", env["GOOGLE_APPLICATION_CREDENTIALS"])
        env.setdefault("CLOUDSDK_CONFIG", str(ROOT / ".gcloud"))
    return env


def doctor(args):
    checks = [
        ("Apple Silicon (arm64)", platform.machine() == "arm64", "run on a Mac with an M chip"),
        (f"macOS {platform.mac_ver()[0] or '?'}", bool(platform.mac_ver()[0]), "run on macOS"),
        ("uv on the PATH", bool(shutil.which("uv")), "brew install uv"),
        ("ffmpeg on the PATH", bool(shutil.which("ffmpeg")), "brew install ffmpeg"),
        ("10 GB free disk", shutil.disk_usage(ROOT).free >= 10e9, "free disk space"),
        (f"port {args.port} free", port_free(args.port), f"stop the process on port {args.port} (lsof -i :{args.port})"),
        ("LOCAL_API_KEY set, 32+ characters", check_key(os.environ.get("LOCAL_API_KEY")) is None,
         check_key(os.environ.get("LOCAL_API_KEY")) or ""),
    ]
    # The Hugging Face token matters only when install must get Pyannote from Hugging Face.
    if not pyannote_ready() and os.environ.get("GCP_PROJECT_ID"):
        checks.append(("gcloud on the PATH", bool(shutil.which("gcloud")),
                       "brew install --cask google-cloud-sdk, or clear GCP_PROJECT_ID to use HF_TOKEN"))
    if not pyannote_ready() and not os.environ.get("GCP_PROJECT_ID"):
        token = os.environ.get("HF_TOKEN")
        checks.append((f"HF_TOKEN accepted for {PYANNOTE_REPO}", bool(token) and hf_access(token),
                       f"set HF_TOKEN in .env and accept the terms on https://huggingface.co/{PYANNOTE_REPO}"))
    for name, ok, fix in checks:
        print(f"{'ok  ' if ok else 'FAIL'} {name}" + ("" if ok else f"\n     fix: {fix}"))
    return 0 if all(ok for _, ok, _ in checks) else 1


def install(args):
    py = venv_python()
    if not py.exists():
        run(["uv", "venv", "--python", "3.12", str(LOCAL / "venv")])
    run(["uv", "pip", "install", "--python", str(py), "-r", str(ENGINE / "requirements-mac.txt")])
    whisper = LOCAL / "weights" / "whisper"
    if (whisper / "model.bin").exists():
        print(f"skip {whisper}: model.bin exists")
    else:
        rev = whisper_revision((ENGINE / "Dockerfile").read_text())
        run([str(py), "-c", "import sys; from huggingface_hub import snapshot_download; "
             "snapshot_download(repo_id=sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3])",
             WHISPER_REPO, rev, str(whisper)])
    nemotron = LOCAL / "weights" / "nemotron-diar"
    if (nemotron / "model.safetensors").exists():
        print(f"skip {nemotron}: model.safetensors exists")
    else:
        rev = whisper_revision((ENGINE / "Dockerfile").read_text(), NEMOTRON_REPO)
        run([str(py), "-c", "import sys; from huggingface_hub import snapshot_download; "
             "snapshot_download(repo_id=sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3], "
             "allow_patterns=sys.argv[4:])", NEMOTRON_REPO, rev, str(nemotron), *NEMOTRON_FILES])
    pyannote = LOCAL / "weights" / "pyannote"
    if pyannote_ready():
        print(f"skip {pyannote}: {DONE} exists")
    elif os.environ.get("GCP_PROJECT_ID"):
        if not shutil.which("gcloud"):
            sys.exit("gcloud not found: brew install --cask google-cloud-sdk, or clear GCP_PROJECT_ID and set HF_TOKEN")
        project = os.environ["GCP_PROJECT_ID"]
        src = f"gs://{project}-models/{GCS_PYANNOTE}"
        env = gcloud_env()
        for rel in gcs_files(gcloud(["storage", "ls", "-r", f"{src}/**"], env, project), src):
            dest = pyannote / rel
            if dest.exists():
                continue
            print(f"copy <project>-models/{GCS_PYANNOTE}/{rel}", flush=True)
            dest.parent.mkdir(parents=True, exist_ok=True)
            part = dest.with_name(dest.name + ".part")
            gcloud(["storage", "cp", f"{src}/{rel}", str(part)], env, project)
            part.rename(dest)  # only a complete file gets its real name, so the skip above is safe
        (pyannote / DONE).touch()
    else:
        if not os.environ.get("HF_TOKEN"):
            sys.exit("set GCP_PROJECT_ID (weights bucket) or HF_TOKEN (Hugging Face) in .env for the Pyannote weights")
        rev = pyannote_revision((STT_B / "main.tf").read_text())
        run([str(py), "-c", "import sys; from huggingface_hub import snapshot_download; "
             "snapshot_download(repo_id=sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3])",
             PYANNOTE_REPO, rev, str(pyannote)])  # huggingface_hub reads HF_TOKEN and resumes a broken download
        (pyannote / DONE).touch()
    print("install done. Next: ./scripts/stt-b-local.py start")
    return 0


def rotate(log, max_bytes=50_000_000):
    """Keep 1 old copy (<log>.1) and empty a log over max_bytes. launchd appends to the same file, so truncate it."""
    # shortcut: rotates only when the process starts (login, crash, service restart); add a timer if logs grow fast.
    if log.exists() and log.stat().st_size > max_bytes:
        shutil.copyfile(log, log.with_name(log.name + ".1"))
        os.truncate(log, 0)


def start(args):
    err = check_key(os.environ.get("LOCAL_API_KEY"))
    if err:
        print(err, file=sys.stderr)
        return 2
    py = venv_python()
    if not py.exists():
        sys.exit("no venv: run ./scripts/stt-b-local.py install first")
    rotate(LOCAL / "logs" / "server.log")
    # execve: the server takes over this process, so launchd supervises the server itself.
    os.execve(py, [str(py), "-m", "whisper_engine.main"], server_env(os.environ, LOCAL, args.port))


def two_voice_wav():
    wav = LOCAL / "data" / "two-voices.wav"
    if wav.exists():
        return wav
    wav.parent.mkdir(parents=True, exist_ok=True)
    a, b = wav.with_name("a.aiff"), wav.with_name("b.aiff")
    run(["say", "-v", "Samantha", "-o", str(a), "Good morning. Thank you for joining the weekly status call. "
         "Can you tell me how the migration went?"])
    run(["say", "-v", "Daniel", "-o", str(b), "Sure. The migration finished on Tuesday. "
         "We moved all forty services and found only two small issues."])
    run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(a), "-i", str(b), "-filter_complex",
         "[0]apad=pad_dur=1[a];[a][1]concat=n=2:v=0:a=1", "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le", str(wav)])
    a.unlink()
    b.unlink()
    return wav


def multipart(fields, file_name, data):
    boundary = uuid.uuid4().hex
    parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode() for k, v in fields]
    parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
                 f"Content-Type: audio/wav\r\n\r\n".encode() + data + b"\r\n")
    return b"".join(parts) + f"--{boundary}--\r\n".encode(), f"multipart/form-data; boundary={boundary}"


def test(args):
    key = os.environ.get("LOCAL_API_KEY")
    err = check_key(key)
    if err:
        print(err, file=sys.stderr)
        return 2
    wav = two_voice_wav()
    if args.live:
        env = {**os.environ, "GATEWAY_API_KEY": key}  # the child only; listen_client sends it as x-api-key
        return subprocess.run([str(venv_python()), str(STT_B / "tools" / "listen_client.py"), "--url",
                               f"ws://127.0.0.1:{args.port}/v1/listen", "--wav", str(wav), "--gate", "3"],
                              env=env).returncode
    body, ctype = multipart([("response_format", "verbose_json"), ("timestamp_granularities[]", "word"),
                             ("diarize", "true")], wav.name, wav.read_bytes())
    req = urllib.request.Request(f"http://127.0.0.1:{args.port}/v1/audio/transcriptions", data=body,
                                 headers={"Content-Type": ctype, "x-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            answer = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}")
    except urllib.error.URLError as e:
        sys.exit(f"no server on port {args.port} ({e.reason}): run ./scripts/stt-b-local.py start")
    for s in answer.get("segments", []):
        print(f"[{s['start']:6.2f}-{s['end']:6.2f}] {s.get('speaker', '?')}: {s['text'].strip()}")
    speakers = {s.get("speaker") for s in answer.get("segments", [])} - {None}
    print(f"{len(answer.get('words', []))} words, {len(speakers)} speakers, language {answer.get('language')}")
    if not answer.get("words") or len(speakers) < 2:  # the test file has 2 voices
        print("FAIL: expected words from 2 speakers", file=sys.stderr)
        return 1
    return 0


SERVER_LABEL = "com.custom-models.stt-b-local"
TUNNEL_LABEL = "com.custom-models.stt-b-tunnel"
AGENTS = Path.home() / "Library" / "LaunchAgents"


def plist(label, args, log):
    # No secret here: the agent runs a subcommand that loads .env itself.
    return plistlib.dumps({
        "Label": label, "ProgramArguments": list(args), "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
        "StandardOutPath": str(log), "StandardErrorPath": str(log), "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"}})


def domain(label=None):
    d = f"gui/{os.getuid()}"
    return f"{d}/{label}" if label else d


def agent_install(label, args, log_name):
    log = LOCAL / "logs" / log_name
    log.parent.mkdir(parents=True, exist_ok=True)
    f = AGENTS / f"{label}.plist"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(plist(label, args, log))
    subprocess.run(["launchctl", "bootout", domain(label)], capture_output=True)  # reload when it is loaded already
    for _ in range(20):  # bootout is asynchronous: wait until the label is gone
        if subprocess.run(["launchctl", "print", domain(label)], capture_output=True).returncode != 0:
            break
        time.sleep(0.5)
    run(["launchctl", "bootstrap", domain(), str(f)])
    print(f"{label} loaded. Log: {log}")
    return 0


def agent_uninstall(label):
    subprocess.run(["launchctl", "bootout", domain(label)], capture_output=True)
    (AGENTS / f"{label}.plist").unlink(missing_ok=True)
    print(f"{label} removed")
    return 0


def agent_state(label):
    """state, pid and last exit code from `launchctl print`; never the environment block (it can hold values)."""
    r = subprocess.run(["launchctl", "print", domain(label)], capture_output=True, text=True)
    if r.returncode:
        print(f"{label}: not loaded")
        return False
    for line in r.stdout.splitlines():
        if re.match(r"\t(state|pid|last exit code) = ", line):
            print(f"{label}: {line.strip()}")
    return True


def health_code(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code
    except (urllib.error.URLError, TimeoutError):
        return None


def service(args):
    label = SERVER_LABEL
    if args.action == "install":
        err = check_key(os.environ.get("LOCAL_API_KEY"))
        if err:
            print(err, file=sys.stderr)
            return 2
        return agent_install(label, [str(Path(__file__).resolve()), "start"], "server.log")
    if args.action == "status":
        loaded = agent_state(label)
        print(f"health: {health_code(args.port)}")
        return 0 if loaded else 1
    if args.action == "restart":
        run(["launchctl", "kickstart", "-k", domain(label)])
        return 0
    if args.action == "logs":
        log = LOCAL / "logs" / "server.log"
        print("\n".join(log.read_text(errors="replace").splitlines()[-40:]) if log.exists() else f"no log yet: {log}")
        return 0
    return agent_uninstall(label)


def tunnel(args):
    label = TUNNEL_LABEL
    token = os.environ.get("CLOUDFLARE_TUNNEL_TOKEN")
    if args.action == "install":
        if not shutil.which("cloudflared"):
            print("cloudflared is missing: brew install cloudflared", file=sys.stderr)
            return 2
        if not token:
            print("CLOUDFLARE_TUNNEL_TOKEN is not set in .env", file=sys.stderr)
            return 2
        return agent_install(label, [str(Path(__file__).resolve()), "tunnel", "run"], "tunnel.log")
    if args.action == "run":
        exe = shutil.which("cloudflared")
        if not exe or not token:
            print("cloudflared or CLOUDFLARE_TUNNEL_TOKEN is missing", file=sys.stderr)
            return 2
        rotate(LOCAL / "logs" / "tunnel.log")
        # The token goes in the environment, not in argv, so `ps` does not show it.
        os.execvpe(exe, [exe, "tunnel", "--no-autoupdate", "run"], {**os.environ, "TUNNEL_TOKEN": token})
    if args.action == "status":
        return 0 if agent_state(label) else 1
    return agent_uninstall(label)


def uninstall(args):
    tunnel(argparse.Namespace(action="uninstall"))
    service(argparse.Namespace(action="uninstall"))
    shutil.rmtree(LOCAL, ignore_errors=True)
    print(f"deleted {LOCAL}")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    for name, fn, helptext in [("doctor", doctor, "read-only checks"), ("install", install, "venv and weights"),
                               ("start", start, "run the server in the foreground"),
                               ("test", test, "file test; --live: /v1/listen")]:
        c = sub.add_parser(name, help=helptext)
        c.set_defaults(fn=fn)
        if name != "install":
            c.add_argument("--port", type=int, default=8687)
        if name == "test":
            c.add_argument("--live", action="store_true")
    for name, fn, actions in [("service", service, ["install", "status", "restart", "logs", "uninstall"]),
                              ("tunnel", tunnel, ["install", "run", "status", "uninstall"])]:
        c = sub.add_parser(name, help=f"LaunchAgent: {'/'.join(actions)}")
        c.set_defaults(fn=fn)
        c.add_argument("action", choices=actions)
        c.add_argument("--port", type=int, default=8687)
    sub.add_parser("uninstall", help="remove both agents and .local/stt-b/").set_defaults(fn=uninstall)
    args = p.parse_args()
    load_env()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
