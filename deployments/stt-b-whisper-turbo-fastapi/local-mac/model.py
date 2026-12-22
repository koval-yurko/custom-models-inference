"""STT-B hooks for the local Mac run (local-mac/mac.py): the same engine as the cloud, on MPS, on 127.0.0.1.
Mac switches of the engine: README.md in this folder. Everything goes to .local/stt-b/ (venv/, weights/whisper/,
weights/nemotron-diar/, weights/pyannote/, speakers/, data/, logs/). Python 3 standard library only.
"""
from __future__ import annotations

import json, re, shutil, subprocess, sys, urllib.error, urllib.request, uuid
from pathlib import Path

WHISPER_REPO = "dropbox-dash/faster-whisper-large-v3-turbo"
NEMOTRON_REPO = "nvidia/Nemotron-3-Diarization"  # /v1/listen/speakers; the Dockerfile pins the revision and files
NEMOTRON_FILES = ["config.json", "processor_config.json", "model.safetensors"]
PYANNOTE_REPO = "pyannote/speaker-diarization-community-1"
GCS_PYANNOTE = "stt-a-qwen3-asr-diar/pyannote"
DONE = ".install-complete"
DOWNLOAD = ("import sys; from huggingface_hub import snapshot_download; "
            "snapshot_download(repo_id=sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3], "
            "allow_patterns=sys.argv[4:] or None)")


def stt_b(repo: Path) -> Path:
    return repo / "deployments" / "stt-b-whisper-turbo-fastapi"


def engine(repo: Path) -> Path:
    return stt_b(repo) / "services" / "whisper_engine"


def speech(repo: Path) -> Path:
    return repo / "deployments" / "stt-a-qwen3-asr-diar" / "services" / "speech_engine"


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


def gcs_files(listing, src):
    """`gcloud storage ls -r` lines -> file paths relative to src (folder and "<folder>:" header lines dropped)."""
    return [u[len(src) + 1:] for u in listing.split() if u.startswith(src + "/") and not u.endswith(("/", ":"))]


def gcloud(args, env, project):
    """Run gcloud; on failure exit with its stderr, the bucket name hidden (GCP_PROJECT_ID is a .env value)."""
    r = subprocess.run(["gcloud", *args], env=env, text=True, capture_output=True)
    if r.returncode:
        sys.exit(f"gcloud storage {args[1]} failed:\n" + r.stderr.replace(project, "<project>"))
    return r.stdout


def gcloud_env(repo: Path, environ) -> dict:
    """The parts of .envrc that gcloud needs (as deploy.py env_like_envrc)."""
    env = dict(environ)
    if env.get("GOOGLE_APPLICATION_CREDENTIALS"):
        env.setdefault("CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE", env["GOOGLE_APPLICATION_CREDENTIALS"])
        env.setdefault("CLOUDSDK_CONFIG", str(repo / ".gcloud"))
    return env


def pyannote_ready(dir: Path) -> bool:
    # A marker, not config.yaml: config.yaml is copied first, so it also exists after a broken download.
    return (dir / "weights" / "pyannote" / DONE).exists()


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def install(ctx) -> int:
    """The venv (uv, Python 3.12), requirements.txt of this folder and the weights. Skips what exists."""
    py = ctx.dir / "venv" / "bin" / "python"
    if not py.exists():
        run(["uv", "venv", "--python", "3.12", str(ctx.dir / "venv")])
    run(["uv", "pip", "install", "--python", str(py), "-r", str(stt_b(ctx.repo) / "local-mac" / "requirements.txt")])
    dockerfile = (engine(ctx.repo) / "Dockerfile").read_text()
    whisper = ctx.dir / "weights" / "whisper"
    if (whisper / "model.bin").exists():
        print(f"skip {whisper}: model.bin exists")
    else:
        run([str(py), "-c", DOWNLOAD, WHISPER_REPO, whisper_revision(dockerfile), str(whisper)])
    nemotron = ctx.dir / "weights" / "nemotron-diar"
    if (nemotron / "model.safetensors").exists():
        print(f"skip {nemotron}: model.safetensors exists")
    else:
        run([str(py), "-c", DOWNLOAD, NEMOTRON_REPO, whisper_revision(dockerfile, NEMOTRON_REPO), str(nemotron),
             *NEMOTRON_FILES])
    pyannote = ctx.dir / "weights" / "pyannote"
    if pyannote_ready(ctx.dir):
        print(f"skip {pyannote}: {DONE} exists")
    elif ctx.env.get("GCP_PROJECT_ID"):
        if not shutil.which("gcloud"):
            sys.exit("gcloud not found: brew install --cask google-cloud-sdk, or clear GCP_PROJECT_ID and set HF_TOKEN")
        project = ctx.env["GCP_PROJECT_ID"]
        src = f"gs://{project}-models/{GCS_PYANNOTE}"
        env = gcloud_env(ctx.repo, ctx.env)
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
        if not ctx.env.get("HF_TOKEN"):
            sys.exit("set GCP_PROJECT_ID (weights bucket) or HF_TOKEN (Hugging Face) in .env for the Pyannote weights")
        rev = pyannote_revision((stt_b(ctx.repo) / "main.tf").read_text())
        # huggingface_hub reads HF_TOKEN and resumes a broken download
        run([str(py), "-c", DOWNLOAD, PYANNOTE_REPO, rev, str(pyannote)])
        (pyannote / DONE).touch()
    return 0


def command(ctx) -> tuple[list[str], dict]:
    # Allow-list: the server must not get the .env secrets. The key check is in the gateway (Caddy), not here.
    keep = {k: ctx.env[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL") if k in ctx.env}
    w = ctx.dir / "weights"
    env = {**keep, "STT_DEVICE": "mps", "WHISPER_COMPUTE": "float16", "LIVE_PARTIAL_SECONDS": "2",
           "HOST": "127.0.0.1", "PORT": str(ctx.port), "WHISPER_DIR": str(w / "whisper"),
           "DIAR_DIR": str(w / "nemotron-diar"), "SPEAKERS_DIR": str(ctx.dir / "speakers"),
           "MODEL": str(w / "pyannote"), "HF_HUB_OFFLINE": "1",
           "PYTHONPATH": f"{engine(ctx.repo)}:{speech(ctx.repo)}"}
    py = ctx.dir / "venv" / "bin" / "python"
    return [str(py), "-m", "whisper_engine.gate4_missing"], env


def two_voice_wav(dir: Path) -> Path:
    wav = dir / "data" / "two-voices.wav"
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


def test(ctx) -> int:
    """The 2-voice WAV to /v1/audio/transcriptions on the server itself (no key: the gateway checks keys)."""
    wav = two_voice_wav(ctx.dir)
    body, ctype = multipart([("response_format", "verbose_json"), ("timestamp_granularities[]", "word"),
                             ("diarize", "true")], wav.name, wav.read_bytes())
    req = urllib.request.Request(f"http://127.0.0.1:{ctx.port}/v1/audio/transcriptions", data=body,
                                 headers={"Content-Type": ctype})
    try:
        with urllib.request.urlopen(req, timeout=600) as r:
            answer = json.load(r)
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}", file=sys.stderr)
        return 1
    except urllib.error.URLError as e:
        print(f"no server on port {ctx.port} ({e.reason})", file=sys.stderr)
        return 1
    for s in answer.get("segments", []):
        print(f"[{s['start']:6.2f}-{s['end']:6.2f}] {s.get('speaker', '?')}: {s['text'].strip()}")
    speakers = {s.get("speaker") for s in answer.get("segments", [])} - {None}
    print(f"{len(answer.get('words', []))} words, {len(speakers)} speakers, language {answer.get('language')}")
    if not answer.get("words") or len(speakers) < 2:  # the test file has 2 voices
        print("FAIL: expected words from 2 speakers", file=sys.stderr)
        return 1
    return 0
