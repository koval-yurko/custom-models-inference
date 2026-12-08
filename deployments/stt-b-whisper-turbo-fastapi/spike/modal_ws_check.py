"""Throwaway CPU check: does @modal.web_server carry a WebSocket, with proxy auth, past 150 s?
The decorators match scripts/platforms/modal_app.py (Engine). Plan: docs/specs/2026-12-07-stt-b-live-mode-plan.md, Task 1.

  direnv exec . uv run --with modal modal deploy deployments/stt-b-whisper-turbo-fastapi/spike/modal_ws_check.py
  direnv exec . uv run --with modal modal app stop stt-b-ws-check
"""
import subprocess
import time
import urllib.request
from pathlib import Path

import modal

app = modal.App("stt-b-ws-check")
image = (modal.Image.debian_slim().pip_install("fastapi==0.165.0", "uvicorn==0.55.0", "websockets")
         .add_local_file(Path(__file__).with_name("ws_echo.py"), "/srv/ws_echo.py"))


@app.cls(image=image, timeout=1800, max_containers=1, scaledown_window=60)
@modal.concurrent(max_inputs=3)
class Echo:
    @modal.enter()
    def start(self):
        self.proc = subprocess.Popen(["python", "-m", "uvicorn", "ws_echo:app", "--host", "0.0.0.0", "--port", "8000",
                                      "--ws-per-message-deflate", "false"],
                                     cwd="/srv")
        while True:
            try:
                if urllib.request.urlopen("http://127.0.0.1:8000/health", timeout=2).status == 200:
                    break
            except OSError:
                pass
            time.sleep(0.5)

    @modal.web_server(8000, startup_timeout=1800, requires_proxy_auth=True)
    def serve(self):
        pass
