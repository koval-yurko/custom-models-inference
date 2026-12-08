#!/usr/bin/env python3
"""Test client for the TTS-B WebSocket /v1/audio/speech/stream (contract: infra/api/speech-stream.yaml).

It sends the text word by word (as an LLM does), then input.done, and writes the streamed PCM (16-bit mono 24 kHz)
to --out as a WAV file. It prints each event and the time to the first audio. It calls the TTS-B API Gateway only
(never Modal) with the gateway API key from the env GATEWAY_API_KEY; it never prints it. Run it with:
  uv run --with websockets python deployments/tts-b-qwen3-tts-vllm-omni/ws_client.py \
    --url wss://<gateway host>/modal/v1/audio/speech/stream --ref /tmp/ref.wav --ref-text "..."
"""
import argparse, asyncio, base64, json, os, time, wave
from pathlib import Path

import websockets


async def run(a):
    headers = {"x-api-key": os.environ["GATEWAY_API_KEY"]}
    config = {"type": "session.config", "model": "Qwen/Qwen3-TTS-12Hz-1.7B-Base", "language": a.language,
              "ref_audio": "data:audio/wav;base64," + base64.b64encode(Path(a.ref).read_bytes()).decode(),
              "ref_text": a.ref_text, "response_format": "pcm", "stream_audio": True,
              "split_granularity": a.split}
    start = time.time()
    # The client offers permessage-deflate (the websockets default, as a browser does): the server must refuse it.
    async with websockets.connect(a.url, additional_headers=headers, max_size=None, open_timeout=300) as ws:
        print(f"open after {time.time() - start:.2f}s")
        await ws.send(json.dumps(config))
        # An LLM pause: the server closes after 30 s without a message, unless a keep-alive comes (infra/api/speech-stream.yaml).
        ping = {"empty": {"type": "input.text", "text": ""}, "config": config}.get(a.keepalive)
        for left in range(a.idle, 0, -20):
            await asyncio.sleep(min(20, left))
            if ping:
                await ws.send(json.dumps(ping))
        sent = time.time()
        for word in a.text.split():
            await ws.send(json.dumps({"type": "input.text", "text": word + " "}))
            await asyncio.sleep(a.delay)
        await ws.send(json.dumps({"type": "input.done"}))
        first, total = None, 0
        with wave.open(a.out, "wb") as out:
            out.setnchannels(1), out.setsampwidth(2), out.setframerate(24000)
            async for msg in ws:
                if isinstance(msg, bytes):
                    first = first or time.time() - sent
                    total += len(msg)
                    out.writeframes(msg)
                    continue
                print(msg[:200])
                event = json.loads(msg)
                if event.get("type") in ("session.done", "error"):
                    break
        try:
            await ws.send(json.dumps({"type": "session.close"}))
        except websockets.ConnectionClosed:  # the other side closed first: show who and why
            print(f"closed early: code {ws.close_code}, reason {ws.close_reason!r}")
            return 1
    secs = total / 48000  # 24 kHz x 2 bytes
    print(f"first audio {first and round(first, 2)}s after the first text, {secs:.1f}s of audio in {time.time() - sent:.1f}s -> {a.out}")
    return 0 if total else 1


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--url", required=True, help="wss://<gateway host>/modal/v1/audio/speech/stream (terraform output gateway_url"
                                                 " of TTS-B), or ws://127.0.0.1:<port> for a local check")
    p.add_argument("--ref", required=True, help="WAV clip of the voice, 5 to 10 s")
    p.add_argument("--ref-text", required=True, help="the exact words of the clip")
    p.add_argument("--text", default="This is the second text-to-speech model of our project. It speaks while the text still arrives.")
    p.add_argument("--language", default="English")
    p.add_argument("--split", default="sentence", choices=["none", "sentence", "clause"])
    p.add_argument("--delay", type=float, default=0.05, help="seconds between 2 words")
    p.add_argument("--out", default="/tmp/tts-b-ws.wav")
    p.add_argument("--idle", type=int, default=0, help="seconds to wait after session.config, before the text")
    p.add_argument("--keepalive", default="none", choices=["none", "empty", "config"],
                   help="during --idle, every 20 s: nothing, an empty input.text, or session.config again")
    a = p.parse_args()
    raise SystemExit(asyncio.run(run(a)))


if __name__ == "__main__":
    main()
