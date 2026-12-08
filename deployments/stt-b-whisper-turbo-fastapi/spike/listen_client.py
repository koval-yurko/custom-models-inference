#!/usr/bin/env python3
"""Throwaway test adapter for the STT-B live mode spike (gates 3 to 6; runbook: README, "Live mode spike").

It does what the Meetily adapter will do (spec part 5): wake the model and keep the audio, send Finalize at each
speech chunk end, reconnect after a drop and merge the finals. It talks to Modal directly with the Modal proxy token
(MODAL_PROXY_TOKEN_ID, MODAL_PROXY_TOKEN_SECRET from the repo .env); it never prints them.

  uv run --with websockets --with numpy python spike/listen_client.py [--url wss://<modal url>/v1/listen] \
      --wav <16 kHz mono wav> --gate 3 [--language multi] [--drops 5] [--speed 1] [--report out.json]

Tests of the pure rules: cd spike && uv run --with numpy python -m unittest discover -s tests -t .
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import sys
import time
import urllib.parse
import urllib.request
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
SR = 16000
FRAME_SECONDS = 0.1


def speech_chunks(audio: np.ndarray, sr: int = SR, silence_ms: int = 500, frame_ms: int = 30,
                  threshold: float = 0.01) -> list[tuple[float, float]]:
    """(start, end) of each speech run. Energy VAD: a run ends after silence_ms of frames with RMS below threshold."""
    n = int(sr * frame_ms / 1000)
    frames = len(audio) // n
    if not frames:
        return []
    rms = np.sqrt(np.mean(audio[:frames * n].reshape(frames, n).astype(np.float64) ** 2, axis=1))
    need = max(1, round(silence_ms / frame_ms))
    out, start, quiet = [], None, 0
    for i, loud in enumerate(rms >= threshold):
        if loud:
            if start is None:
                start = i
            quiet = 0
        elif start is not None:
            quiet += 1
            if quiet >= need:
                out.append((start * n / sr, (i - quiet + 1) * n / sr))
                start, quiet = None, 0
    if start is not None:
        out.append((start * n / sr, (frames - quiet) * n / sr))
    return out


class Transcript:
    """The finals of all connections, in stream time. A final that ends at or before the last one is a double."""

    def __init__(self):
        self.words: list[dict] = []
        self.texts: list[str] = []
        self.end = 0.0

    def add(self, final: dict, offset: float) -> bool:
        end = offset + final["start"] + final["duration"]
        if end <= self.end + 1e-6:
            return False
        alt = final["channel"]["alternatives"][0]
        self.words += [{**w, "start": w["start"] + offset, "end": w["end"] + offset} for w in alt["words"]]
        if alt["transcript"]:
            self.texts.append(alt["transcript"])
        self.end = end
        return True

    def text(self) -> str:
        return " ".join(self.texts)


def pending_from(audio_end_final: float) -> float:
    """After a drop, send the audio again from the end of the last final: that audio has no final yet."""
    return max(0.0, audio_end_final)


def finalize_latency(final_end: float, sent: list[tuple[float, float]], received: float) -> float | None:
    """Seconds from the Finalize that the final answers to the final. A final of Finalize ends at the audio position
    of that Finalize (connection seconds); a Finalize under 1 s of audio gets no final, so FIFO pairs are wrong."""
    at = next((t for pos, t in sent if pos >= final_end - 0.05), None)
    return None if at is None else received - at


# --- CLI (needs websockets) -----------------------------------------------------------------------------------------

def load_env():
    """Minimal .env reader (same as scripts/vertex.py). Values already in the environment win."""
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


def headers() -> dict:
    tid, sec = os.environ.get("MODAL_PROXY_TOKEN_ID"), os.environ.get("MODAL_PROXY_TOKEN_SECRET")
    return {"Modal-Key": tid, "Modal-Secret": sec} if tid and sec else {}


def read_wav(path: str) -> np.ndarray:
    with wave.open(path) as w:
        if (w.getframerate(), w.getnchannels(), w.getsampwidth()) != (SR, 1, 2):
            sys.exit(f"{path}: need 16 kHz mono 16-bit (ffmpeg -i in -ar 16000 -ac 1 -c:a pcm_s16le out.wav)")
        return np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(np.float32) / 32768.0


def pcm(audio: np.ndarray) -> bytes:
    return (np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes()


def with_query(url: str, **q) -> str:
    u = urllib.parse.urlsplit(url)
    query = dict(urllib.parse.parse_qsl(u.query), **{k: v for k, v in q.items() if v is not None})
    return urllib.parse.urlunsplit(u._replace(query=urllib.parse.urlencode(query)))


def health_url(url: str) -> str:
    u = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit((u.scheme.replace("ws", "http", 1), u.netloc, "/health", "", ""))


async def drop(ws) -> None:
    """Cut the TCP connection with no close frame: the server sees code 1006, as at a gateway cut or a network loss.
    Finals still in flight are lost, so the resend from the last final must cover them."""
    ws.transport.abort()
    await ws.wait_closed()


class Conn:
    """1 connection: send audio from `start` seconds, collect the messages. Times in the messages are connection
    times; add `start` for stream time."""

    def __init__(self, url, audio, start, chunks, speed, transcript, log):
        self.url, self.audio, self.start, self.chunks = url, audio, start, chunks
        self.speed, self.t, self.log = speed, transcript, log
        self.finalize_sent: list[tuple[float, float]] = []  # (connection seconds of audio, send time)
        self.latencies: list[float] = []
        self.first_language = None
        self.reconnect = False  # the server sent Reconnect (at 3,540 s)
        self.dropped = False  # the client dropped the connection at stop_at
        self.caught_up_at = None

    async def run(self, stop_at: float | None = None, backlog: float = 0.0) -> float:
        """Stream until the audio ends (CloseStream) or until stop_at (stream seconds; a drop). -> ready time."""
        from websockets.asyncio.client import connect
        from websockets.exceptions import ConnectionClosed

        t0 = time.monotonic()
        async with connect(self.url, additional_headers=headers(), open_timeout=30, close_timeout=2,
                           compression=None) as ws:  # Modal has no permessage-deflate
            first = json.loads(await ws.recv())
            if first.get("type") != "Status":
                raise RuntimeError(f"first message is not Status ready: {first}")
            ready = time.monotonic() - t0
            self.t0 = time.monotonic()
            recv = asyncio.create_task(self.receive(ws, backlog))
            try:
                await self.send(ws, stop_at, backlog)
            except ConnectionClosed:
                if not self.reconnect:
                    raise
            if self.dropped:
                recv.cancel()
            else:
                await asyncio.wait_for(recv, 60)
        return ready

    async def send(self, ws, stop_at, backlog):
        step = int(FRAME_SECONDS * SR)
        ends = [e for _, e in self.chunks if e > self.start]
        i = int(self.start * SR)
        sent_from = time.monotonic()
        while i < len(self.audio):
            pos = i / SR
            if stop_at is not None and pos >= stop_at:
                self.dropped = True
                await drop(ws)
                return
            if self.reconnect:
                return
            await ws.send(pcm(self.audio[i:i + step]))
            i += step
            if ends and i / SR >= ends[0]:
                ends.pop(0)
                await ws.send(json.dumps({"type": "Finalize"}))
                self.finalize_sent.append((i / SR - self.start, time.monotonic()))
            if i / SR - self.start > backlog:  # real time (divided by --speed) after the kept audio
                ahead = (i / SR - self.start - backlog) / self.speed - (time.monotonic() - sent_from)
                if ahead > 0:
                    await asyncio.sleep(ahead)
            else:
                sent_from = time.monotonic()
        await ws.send(json.dumps({"type": "CloseStream"}))

    async def receive(self, ws, backlog):
        async for raw in ws:
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "Reconnect":
                self.reconnect = True
                self.log.append({"event": "server Reconnect", "at": round(self.start + time.monotonic() - self.t0, 2)})
                await ws.close()  # the server keeps the connection open until the client closes it
                return
            if kind != "Results":
                continue
            if self.caught_up_at is None and msg["start"] + msg["duration"] >= backlog:
                self.caught_up_at = time.monotonic() - self.t0
            if not msg["is_final"]:
                continue
            if msg.get("from_finalize"):
                lat = finalize_latency(msg["start"] + msg["duration"], self.finalize_sent, time.monotonic())
                if lat is not None:
                    self.latencies.append(lat)
            if self.first_language is None and msg["channel"]["alternatives"][0]["transcript"]:
                self.first_language = msg["channel"]["alternatives"][0].get("language")
            self.t.add(msg, self.start)


def wake(url: str) -> float:
    """GET /health until 200 (starts the GPU container). -> seconds waited."""
    t0 = time.monotonic()
    while True:
        try:
            req = urllib.request.Request(health_url(url), headers=headers())
            if urllib.request.urlopen(req, timeout=30).status == 200:
                return time.monotonic() - t0
        except OSError:
            pass
        time.sleep(5)


async def gate(args) -> dict:
    audio = read_wav(args.wav)
    chunks = speech_chunks(audio)
    url = with_query(args.url, language=args.language, encoding="linear16", sample_rate="16000", channels="1")
    t, log = Transcript(), []
    report = {"gate": args.gate, "wav": Path(args.wav).name, "audio_seconds": round(len(audio) / SR, 1),
              "chunks": len(chunks), "language": args.language}
    if args.gate == 3:
        c = Conn(url, audio, 0.0, chunks, args.speed, t, log)
        await c.run()
        lat = c.latencies
        report |= {"finals": len(lat), "latency_p50": round(statistics.median(lat), 3) if lat else None,
                   "latency_max": round(max(lat), 3) if lat else None,
                   "latency_p90": round(sorted(lat)[int(0.9 * (len(lat) - 1))], 3) if lat else None,
                   "latencies": [round(x, 3) for x in lat], "text": t.text()}
    elif args.gate == 4:
        waited = wake(args.url)  # the audio of these seconds is kept and sent at full speed after connect
        backlog = min(waited, len(audio) / SR)
        c = Conn(url, audio, 0.0, chunks, args.speed, t, log)
        ready = await c.run(backlog=backlog)
        report |= {"wake_seconds": round(waited, 1), "ready_seconds": round(ready, 2),
                   "backlog_seconds": round(backlog, 1),
                   "catch_up_seconds": round(c.caught_up_at, 2) if c.caught_up_at is not None else None}
    elif args.gate == 5:
        c = Conn(url, audio, 0.0, chunks, max(args.speed, 100.0), t, log)
        await c.run()
        report |= {"first_final_language": c.first_language, "text": t.text()}
    elif args.gate == 6:
        rnd = random.Random(args.seed)
        total = len(audio) / SR
        drops = sorted(rnd.uniform(1.0, total - 1.0) for _ in range(args.drops))
        if chunks and not any(s < d < e for d in drops for s, e in chunks):
            s, e = rnd.choice(chunks)
            drops[0] = (s + e) / 2
            drops.sort()
        reconnects = []
        while True:
            start = pending_from(t.end)
            stop = next((d for d in drops if d > start), None)
            c = Conn(url, audio, start, chunks, args.speed, t, log)
            ready = await c.run(stop_at=stop)
            reconnects.append(round(ready, 2))
            if not c.dropped and not c.reconnect:
                break
            if c.dropped:
                drops.remove(stop)
                log.append({"event": "drop", "at": round(stop, 2), "resend_from": round(pending_from(t.end), 2)})
        report |= {"drops": args.drops, "reconnect_ready_seconds": reconnects, "events": log, "text": t.text()}
    return report


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", help="default: wss://<MODAL_PROFILE>--stt-b-whisper-turbo-fastapi.modal.run/v1/listen"
                                  " (or ws://127.0.0.1:<port>/v1/listen for a local check)")
    p.add_argument("--wav", required=True)
    p.add_argument("--gate", type=int, choices=[3, 4, 5, 6], required=True)
    p.add_argument("--language", default="multi")
    p.add_argument("--drops", type=int, default=5)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--speed", type=float, default=1.0, help="audio speed; 1 is real time (use more only locally)")
    p.add_argument("--report")
    args = p.parse_args()
    load_env()
    args.url = args.url or f"wss://{os.environ['MODAL_PROFILE']}--stt-b-whisper-turbo-fastapi.modal.run/v1/listen"
    report = asyncio.run(gate(args))
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).write_text(text + "\n")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
