"""The live route of STT-B: WebSocket /v1/listen, a subset of the Deepgram live protocol (spec:
docs/specs/2026-12-07-stt-b-live-mode-design.md, parts 1 and 2).

Client -> server: binary frames of 16-bit little-endian PCM, 16 kHz, mono; text frames {"type": "Finalize"},
{"type": "CloseStream"}, {"type": "KeepAlive"}. Other text frames are ignored.
Server -> client: {"type": "Status", "state": "ready"}, Results (whisper_engine.live), Metadata, {"type": "Reconnect"}.
Close codes: 4400 bad parameters, 1013 models still loading, 1000 after CloseStream, 1011 a decode failed.

The decodes run in a thread and never take the file lock of speech_engine: the Whisper model has 2 workers, so a
live decode runs while a file job runs. Live first (whisper_engine/priority.py): the file job waits at its next step
while a live decode runs.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid
from typing import Callable, Mapping

from fastapi import FastAPI, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from whisper_engine.live import PARTIAL_SECONDS, LiveSession, metadata
from whisper_engine.logic import WHISPER_LANGS

RECONNECT_AFTER = 3540.0  # API Gateway cuts at 3,600 s; send the finals and Reconnect before it
log = logging.getLogger(__name__)


class BadParams(ValueError):
    pass


def parse_params(query: Mapping[str, str]) -> tuple[str | None, bool]:
    """-> (language, or None for auto-detect; interim results on)."""
    for key, want in (("encoding", "linear16"), ("sample_rate", "16000"), ("channels", "1")):
        if query.get(key, want) != want:
            raise BadParams(f"{key} must be {want}")
    language = query.get("language", "multi")
    if language != "multi" and language not in WHISPER_LANGS:
        raise BadParams(f"unknown language {language}")
    return (None if language == "multi" else language), query.get("interim_results", "true").lower() != "false"


def add_listen_route(app: FastAPI, models: Callable[[], object | None]) -> None:
    @app.websocket("/v1/listen")
    async def listen(ws: WebSocket):
        await ws.accept()
        try:
            language, interim = parse_params(ws.query_params)
        except BadParams as e:
            await ws.close(4400, str(e))
            return
        m = models()
        if m is None:
            await ws.close(1013, "models are loading")
            return
        session, lock, request_id = LiveSession(m.live_asr, language), asyncio.Lock(), str(uuid.uuid4())
        await ws.send_json({"type": "Status", "state": "ready"})

        async def run(step):
            # 1 decode at a time per session; feed() waits for it too, so the buffer is not torn. The sends are in
            # the lock too, so a partial never arrives after the final that replaces it.
            async with lock:
                for r in await asyncio.to_thread(step):
                    if interim or r["is_final"]:
                        await ws.send_json(r)

        async def receive():
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("bytes") is not None:
                    async with lock:
                        session.feed(msg["bytes"])
                    continue
                try:
                    kind = json.loads(msg.get("text") or "").get("type")
                except (ValueError, AttributeError):
                    continue
                if kind == "Finalize":
                    await run(session.finalize)
                elif kind == "CloseStream":
                    await run(session.flush)
                    await ws.send_json(metadata(request_id, session.stream_seconds))
                    await ws.close(1000)
                    return

        async def partials():
            while True:
                await asyncio.sleep(PARTIAL_SECONDS)
                await run(session.partial)

        async def reconnect():
            await asyncio.sleep(RECONNECT_AFTER)
            await run(session.flush)
            await ws.send_json({"type": "Reconnect"})
            await asyncio.Event().wait()  # the client closes and opens a new connection

        # The partial timer runs without interim results too: it applies the 12 s rule (only finals are sent).
        tasks = [asyncio.create_task(t()) for t in (receive, reconnect, partials)]
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        e = next((t.exception() for t in done if t.exception() is not None), None)
        dropped = isinstance(e, WebSocketDisconnect) or WebSocketState.DISCONNECTED in (ws.client_state,
                                                                                         ws.application_state)
        if e is not None and not dropped:  # a real failure (a CUDA error is a RuntimeError), not a client drop
            log.error("live session %s failed", request_id, exc_info=e)
            await ws.close(1011, "decode failed")
        log.info("live session %s ended: %.1f s of audio", request_id, session.stream_seconds)
