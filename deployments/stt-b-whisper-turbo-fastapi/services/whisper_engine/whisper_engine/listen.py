"""The live route of STT-B: WebSocket /v1/listen, a subset of the Deepgram live protocol (spec:
docs/specs/2026-12-07-stt-b-live-mode-design.md, parts 1 and 2).

Client -> server: binary frames of 16-bit little-endian PCM, 16 kHz, mono; text frames {"type": "Finalize"},
{"type": "CloseStream"}, {"type": "KeepAlive"}. Other text frames are ignored.
Server -> client: {"type": "Status", "state": "ready"}, Results (whisper_engine.live), Metadata, {"type": "Reconnect"}.
Close codes: 4400 bad parameters, 1013 models still loading, 1000 after CloseStream, 1011 a decode failed.

WebSocket /v1/listen/speakers (research 17): the same protocol, plus "speaker" (an integer from 0) on each word, from the
streaming diarizer (whisper_engine/speakers_live.py, whisper_engine/nemotron.py). Status also has "session" (an id) and
"resumed". A new connection with ?session=<id> within 10 min continues the speaker numbers of that session.
Library names (spec docs/specs/2026-12-15-stt-b-live-speakers-design.md, part 2): the client sends
{"type": "Configure", "known_speakers": [...], "embedding_model": "..."} (from POST /v1beta/speakers/known of the STT
API). The server sends {"type": "SpeakerMatch", "speaker": n, "known": "<id>" | null, "similarity": x} for each change,
and the current matches again after Status of a resumed session. A bad Configure gives {"type": "Error", "message"}
and the session goes on. /v1/listen ignores Configure.

The decodes run in a thread and never take the file lock of speech_engine: the Whisper model has 2 workers, so a
live decode runs while a file job runs. Live first (whisper_engine/priority.py): the file job waits at its next step
while a live decode runs.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import types
import uuid
from typing import Callable, Mapping

from fastapi import FastAPI, WebSocket
from starlette.websockets import WebSocketDisconnect, WebSocketState

from speech_engine.logic import BadRequest, _known
from speech_engine.pipeline import _sample_vectors
from whisper_engine.live import PARTIAL_SECONDS, SR, LiveSession, metadata
from whisper_engine.logic import WHISPER_LANGS
from whisper_engine.speakers_live import ResumeStore, SpeakerSession, resume

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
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


def add_listen_route(app: FastAPI, models: Callable[[], object | None], path: str = "/v1/listen",
                     speakers: bool = False, audio_bucket: str = "", own_model: str = "") -> None:
    store = ResumeStore()

    @app.websocket(path)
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

        def embed(clips):  # Pyannote, the space of the library vectors; live first: a file job waits for it
            with m.gate.live():
                return m.embed(clips, SR)
        status = {"type": "Status", "state": "ready"}
        if speakers:
            sid = ws.query_params.get("session", "")
            entry = store.take(sid) if sid else None
            session = resume(session, *entry, embed) if entry else SpeakerSession(session, m.diar_session(), embed)
            status |= {"session": sid if UUID_RE.match(sid) else request_id, "resumed": entry is not None}
        await ws.send_json(status)
        if speakers:
            for msg in session.names.current():
                await ws.send_json(msg)
        closed = False
        loading: list[tuple[asyncio.Task, threading.Event]] = []  # the 1 running Configure load

        def stop_loading():
            for t, stop in loading:
                stop.set()  # the thread stops at its next sample; a task cancel alone leaves it running
                t.cancel()

        async def add(turns):
            # The embed runs outside the session lock, so the audio and the partials do not wait for it.
            try:
                vectors = await asyncio.to_thread(embed, [c for _, c, _ in turns])
            except BaseException:
                session.put_back(turns)  # a drop or an error: the end of the session embeds them again
                raise
            async with lock:
                for msg in session.add_vectors(turns, vectors):
                    await ws.send_json(msg)

        async def run(step):
            # 1 decode at a time per session; feed() waits for it too, so the buffer is not torn. The sends are in
            # the lock too, so a partial never arrives after the final that replaces it.
            async with lock:
                results = await asyncio.to_thread(step)
                for r in results:
                    if interim or r["is_final"]:
                        await ws.send_json(r)
                turns = session.take_turns() if speakers else []
            if turns:
                await add(turns)

        async def configure(known, stop):
            # The sample downloads run beside the session: the audio and the finals do not wait for them.
            def read_audio(uri):
                if stop.is_set():
                    raise RuntimeError("the Configure load stopped")
                return m.read_audio(uri)

            source = types.SimpleNamespace(read_audio=read_audio, embed=lambda clips, sr: embed(clips))
            try:
                centroids, _, failed = await asyncio.to_thread(_sample_vectors, source,
                                                               types.SimpleNamespace(known=known), SR)
                async with lock:
                    for msg in session.names.configure(centroids):
                        await ws.send_json(msg)
                    if failed:  # deleted or expired: a new POST /v1beta/speakers/known gives new URLs
                        await ws.send_json({"type": "Error", "samples": failed, "message":
                                            f"{len(failed)} library samples could not be loaded; the others are used"})
            except ValueError as e:  # vectors of another size: the old library stays
                async with lock:
                    session.names.pending = None  # do not load it again on a resume
                    await ws.send_json({"type": "Error", "message": str(e)})
            except Exception:  # noqa: BLE001 - a failed load must not end the transcription
                log.exception("live session %s: the Configure samples could not be loaded", request_id)
                async with lock:
                    await ws.send_json({"type": "Error", "message": "the library samples could not be loaded"})

        def start_configure(known):
            stop_loading()  # the last Configure sent wins, not the last one to finish
            session.names.wanted, session.names.pending = True, known
            stop = threading.Event()
            loading[:] = [(asyncio.create_task(configure(known, stop)), stop)]

        if speakers and session.names.pending is not None:  # a drop came before the samples were loaded
            start_configure(session.names.pending)

        async def receive():
            nonlocal closed
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return
                if msg.get("bytes") is not None:
                    async with lock:
                        session.feed(msg["bytes"])
                    continue
                try:
                    body = json.loads(msg.get("text") or "")
                    kind = body.get("type")
                except (ValueError, AttributeError):
                    continue
                if kind == "Configure" and speakers:
                    try:
                        known = _known(body.get("known_speakers"), audio_bucket, body.get("embedding_model"), own_model)
                    except BadRequest as e:
                        async with lock:
                            await ws.send_json({"type": "Error", "message": str(e)})
                        continue
                    start_configure(known)  # the turns of the next finals are embedded from now on
                    continue
                if kind == "Finalize":
                    await run(session.finalize)
                elif kind == "CloseStream":
                    closed = True
                    stop_loading()
                    await run(session.flush)
                    async with lock:  # Metadata is the last message: nothing is sent between it and the close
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
        stop_loading()
        for t in pending:
            t.cancel()
        await asyncio.gather(*pending, *(t for t, _ in loading), return_exceptions=True)
        e = next((t.exception() for t in done if t.exception() is not None), None)
        dropped = isinstance(e, WebSocketDisconnect) or WebSocketState.DISCONNECTED in (ws.client_state,
                                                                                         ws.application_state)
        if e is not None and not dropped:  # a real failure (a CUDA error is a RuntimeError), not a client drop
            log.error("live session %s failed", request_id, exc_info=e)
            await ws.close(1011, "decode failed")
        if speakers and not closed:  # a drop or a Reconnect: the next connection can continue the speakers
            turns = session.take_turns()  # the turns of a final whose send or embed did not finish
            if turns:
                try:
                    session.add_vectors(turns, await asyncio.to_thread(embed, [c for _, c, _ in turns]))
                except Exception:  # noqa: BLE001 - the speakers stay; only these voices are lost
                    log.exception("live session %s: the last turns could not be embedded", request_id)
            store.put(status["session"], (session.snapshot, session.names))
        log.info("live session %s ended: %.1f s of audio", request_id, session.stream_seconds)
