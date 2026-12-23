"""TTS-B hooks for the local Mac run (local-mac/mac.py): Qwen3-TTS 1.7B Base on mlx-audio (Metal), on 127.0.0.1.
Design: docs/research/20-tts-local-mac.md. Everything goes to .local/tts-b/ (venv/, weights/qwen3-tts/, data/, logs/).
The server is server.py of this folder (it runs in the venv). Python 3 standard library only.
"""
from __future__ import annotations

import base64, json, subprocess, sys, urllib.error, urllib.request, wave
from pathlib import Path

HERE = Path(__file__).resolve().parent
# The MLX bf16 conversion of Qwen/Qwen3-TTS-12Hz-1.7B-Base (the TTS-B cloud model). The revision ran the research 20 spike.
WEIGHTS_REPO = "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16"
WEIGHTS_REVISION = "a6eb4f68e4b056f1215157bb696209bc82a6db48"
SERVED_MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"  # the model name of the cloud TTS-B (main.tf served_model)
REF_TEXT = "Hello, my name is Sam. I am testing a new voice model today."
DONE = ".install-complete"
DOWNLOAD = ("import sys; from huggingface_hub import snapshot_download; "
            "snapshot_download(repo_id=sys.argv[1], revision=sys.argv[2], local_dir=sys.argv[3])")


def run(cmd, **kw):
    print("+", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run(cmd, check=True, **kw)


def install(ctx) -> int:
    """The venv (uv, Python 3.12), requirements.txt of this folder and the weights. Skips what exists."""
    py = ctx.dir / "venv" / "bin" / "python"
    if not py.exists():
        run(["uv", "venv", "--python", "3.12", str(ctx.dir / "venv")])
    run(["uv", "pip", "install", "--python", str(py), "-r", str(HERE / "requirements.txt")])
    weights = ctx.dir / "weights" / "qwen3-tts"
    if (weights / DONE).exists():
        print(f"skip {weights}: {DONE} exists")
    else:
        # A public repo: no token needed. huggingface_hub resumes a broken download.
        run([str(py), "-c", DOWNLOAD, WEIGHTS_REPO, WEIGHTS_REVISION, str(weights)])
        (weights / DONE).touch()
    return 0


def command(ctx) -> tuple[list[str], dict]:
    # Allow-list: the server must not get the .env secrets. The key check is in the gateway (Caddy), not here.
    keep = {k: ctx.env[k] for k in ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL") if k in ctx.env}
    env = {**keep, "HOST": "127.0.0.1", "PORT": str(ctx.port), "MODEL_DIR": str(ctx.dir / "weights" / "qwen3-tts"),
           "SERVED_MODEL": SERVED_MODEL, "HF_HUB_OFFLINE": "1"}
    return [str(ctx.dir / "venv" / "bin" / "python"), str(HERE / "server.py")], env


def ref_wav(dir: Path) -> Path:
    wav = dir / "data" / "ref.wav"
    if not wav.exists():
        wav.parent.mkdir(parents=True, exist_ok=True)
        run(["say", "-v", "Samantha", "-o", str(wav), "--data-format=LEI16@24000", REF_TEXT])
    return wav


def post(port, body):
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/audio/speech", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        return r.status, r.read()


def check_wav(data: bytes, path: Path) -> str | None:
    """None when data is a 24 kHz mono WAV with more than 1 s of audio, else the reason."""
    path.write_bytes(data)
    try:
        with wave.open(str(path)) as w:
            rate, channels, seconds = w.getframerate(), w.getnchannels(), w.getnframes() / w.getframerate()
    except (wave.Error, EOFError) as e:
        return f"not a WAV file ({e})"
    print(f"{seconds:.1f} s of audio, {rate} Hz, {channels} channel(s)")
    if (rate, channels) != (24000, 1) or seconds <= 1:
        return "expected a 24 kHz mono WAV longer than 1 s"
    return None


def test(ctx) -> int:
    """A voice clone to /v1/audio/speech on the server itself (no key: the gateway checks keys), then 1 bad request."""
    ref = "data:audio/wav;base64," + base64.b64encode(ref_wav(ctx.dir).read_bytes()).decode()
    body = {"model": SERVED_MODEL, "input": "This is the second text to speech model of our project, on the Mac.",
            "ref_audio": ref, "ref_text": REF_TEXT, "language": "English", "response_format": "wav"}
    try:
        status, data = post(ctx.port, body)
        reason = check_wav(data, ctx.dir / "data" / "test-out.wav")
        if reason:
            print(f"FAIL: {reason}", file=sys.stderr)
            return 1
        try:  # a local path in ref_audio must never reach the model (research 20, question 3)
            post(ctx.port, {**body, "ref_audio": "/etc/hosts"})
            print("FAIL: a file path in ref_audio was accepted", file=sys.stderr)
            return 1
        except urllib.error.HTTPError as e:
            if e.code != 400:
                raise
            print("a file path in ref_audio gets 400")
    except urllib.error.HTTPError as e:
        print(f"HTTP {e.code}: {e.read().decode(errors='replace')[:500]}", file=sys.stderr)
        return 1
    except urllib.error.URLError as e:
        print(f"no server on port {ctx.port} ({e.reason})", file=sys.stderr)
        return 1
    return 0
