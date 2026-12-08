"""Echo server for the Modal WebSocket check (modal_ws_check.py). Throwaway spike code."""
from fastapi import FastAPI, WebSocket
from starlette.websockets import WebSocketDisconnect

app = FastAPI()


@app.get("/health")
def health():
    return {"status": "ok"}


@app.websocket("/ws")
async def ws(sock: WebSocket):
    await sock.accept()
    try:
        while True:
            await sock.send_text(await sock.receive_text())
    except WebSocketDisconnect:
        pass
