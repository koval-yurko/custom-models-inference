# STT-B Live Mode Implementation Plan (up to the paid spike gate)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the `/v1/listen` engine route in the STT-B image and the spike tools, deploy them to the STT-B Modal app, and stop before the paid spike (gates 3 to 7).

**Architecture:** A pure commit policy (`whisper_engine/live.py`) turns PCM frames into Deepgram-shaped `Results`. A WebSocket route (`whisper_engine/listen.py`) runs 1 session per connection and calls the Whisper model from its own thread, without the file lock of `speech_engine`. A throwaway test adapter (`spike/listen_client.py`) talks to Modal directly with the Modal proxy token and measures the gates.

**Tech Stack:** Python 3.11, FastAPI WebSocket (Starlette), faster-whisper 1.2.1, NumPy, Modal (`@modal.web_server`), `websockets` (spike client only), Terraform (the `model` module).

**Spec:** [`2026-12-07-stt-b-live-mode-design.md`](2026-12-07-stt-b-live-mode-design.md). Options and evidence: [`../research/16-streaming-stt-websocket.md`](../research/16-streaming-stt-websocket.md).

**Out of scope here (after the spike passes):** spec part 3 (CORS proxy pass-through), the gateway WebSocket path and streaming, the proxy timeout, `infra/api/` contract entries, part 5 (Meetily adapter). Start that work from `master`: the proxy key check is there (commit `8591afa`).

## Global Constraints

- Audio in: 16-bit little-endian PCM, 16 kHz, mono. Query `encoding=linear16`, `sample_rate=16000`, `channels=1`.
- `language` is a Whisper code from `WHISPER_LANGS`, or `multi` (auto). Missing means `multi`.
- Partial about every 1 s (`PARTIAL_SECONDS = 1.0`). Final at `Finalize`, at `CloseStream`, or when the open audio is longer than 12 s (`LONG_SECONDS = 12.0`, LocalAgreement-2, keep words that end 1 s or more before the buffer end: `AGREE_MARGIN = 1.0`).
- A chunk shorter than 1 s joins the next chunk (`MIN_CHUNK_SECONDS = 1.0`). `CloseStream` and `Reconnect` flush it anyway.
- Auto language: detect on the first 3 s or more of decoded audio (`DETECT_SECONDS = 3.0`), then keep it for the session.
- Word times are seconds from the start of the connection.
- At 3,540 s of connection time (`RECONNECT_AFTER = 3540.0`): send the finals of the open audio, then `{"type":"Reconnect"}`.
- Close codes: 4400 bad parameters, 1013 models still loading, 1000 after `CloseStream`. (4401 is the proxy's job, not the engine's.)
- The live route never takes the `speech_engine` file lock. `WhisperModel(..., num_workers=2)`.
- Do not change `speech_engine` (the STT-A package) or the request and answer of the file routes.
- Modal: `max_inputs = 3`, `timeout = 7200`, `max_containers = 1`, idle 300 s, GPU `["L4"]`.
- Real cloud steps run only after the user's go for that step. Never print a `.env` value.
- Docs in Simplified Technical English.

## Review Focus

1. The client drops the connection while a decode runs: the session ends, the partial task stops, and no traceback goes to the log for each drop. Test: `test_listen_client_drop_stops_session` (Task 3).
2. A text frame that is not JSON, or JSON with an unknown `type`: the engine ignores it and the session stays open. Test: `test_listen_ignores_bad_text_frames` (Task 3).
3. A binary frame with an odd byte count (half a sample): the engine keeps the odd byte for the next frame. Test: `test_feed_odd_byte_count_keeps_half_sample` (Task 2).
4. `CloseStream` with no audio, or `Finalize` with no open audio: no `Results` with text, and `Metadata` then close 1000. Tests: `test_finalize_with_no_audio_sends_nothing` (Task 2), `test_listen_close_with_no_audio` (Task 3).
5. A silent chunk: the final has an empty transcript and no words, and the commit point moves on. Test: `test_silent_chunk_final_is_empty` (Task 2).

---

## File Structure

| File | Responsibility |
|---|---|
| `deployments/stt-b-whisper-turbo-fastapi/spike/modal_ws_check.py` (create) | Throwaway Modal CPU app: does `@modal.web_server` carry a WebSocket? |
| `deployments/stt-b-whisper-turbo-fastapi/spike/ws_echo.py` (create) | The FastAPI echo server for that check |
| `.../services/whisper_engine/whisper_engine/live.py` (create) | Commit policy and Deepgram message shapes. NumPy only, no FastAPI |
| `.../services/whisper_engine/tests/test_live.py` (create) | Tests of `live.py` with a fake ASR |
| `.../services/whisper_engine/whisper_engine/listen.py` (create) | The `/v1/listen` WebSocket route: parameters, session loop, partial timer, reconnect timer |
| `.../services/whisper_engine/whisper_engine/main.py` (modify) | Keep the loaded models, add the route |
| `.../services/whisper_engine/whisper_engine/models.py` (modify) | `num_workers=2`, `live_asr()` |
| `.../services/whisper_engine/tests/test_main.py` (modify) | Route tests with the FastAPI test client |
| `deployments/stt-b-whisper-turbo-fastapi/main.tf`, `variables.tf`, `README.md` (modify) | Modal settings, image tag, docs |
| `deployments/stt-b-whisper-turbo-fastapi/spike/listen_client.py` (create) | Test adapter: wake, keep audio, VAD `Finalize`, reconnect, gate reports |
| `deployments/stt-b-whisper-turbo-fastapi/spike/tests/test_listen_client.py` (create) | Tests of the adapter rules (offset, dedupe, VAD) |

`...` is `deployments/stt-b-whisper-turbo-fastapi`. Run the engine tests from `services/whisper_engine`: `uv run --with fastapi --with httpx --with numpy python -m unittest discover -s tests -t .`

---

### Task 1: CPU check that `@modal.web_server` carries a WebSocket

The research spike tested `@modal.asgi_app`. `scripts/platforms/modal_app.py` uses `@modal.web_server`. This task checks that one fact on a CPU container, before any engine work depends on it.

**Files:**
- Create: `deployments/stt-b-whisper-turbo-fastapi/spike/ws_echo.py`
- Create: `deployments/stt-b-whisper-turbo-fastapi/spike/modal_ws_check.py`

**Interfaces:**
- Produces: a pass or fail line for the research file, "Evidence" section. No code that later tasks import.

- [ ] **Step 1: Write `ws_echo.py`**: a FastAPI app with `@app.websocket("/ws")` that accepts and echoes each text frame, and `GET /health` that returns 200. Run with uvicorn on `0.0.0.0:8000`.

- [ ] **Step 2: Write `modal_ws_check.py`**: `modal.App("stt-b-ws-check")`, image `modal.Image.debian_slim().pip_install("fastapi==0.165.0", "uvicorn==0.55.0", "websockets").add_local_file(<ws_echo.py>, "/srv/ws_echo.py")`. A class with `@modal.enter()` that starts `python -m uvicorn ws_echo:app --host 0.0.0.0 --port 8000` in `/srv` (as `Engine.start` in `modal_app.py`), `@modal.concurrent(max_inputs=3)`, `timeout=1800`, no GPU, and `@modal.web_server(8000, requires_proxy_auth=True)`. These are the same decorator arguments as `modal_app.py`.

- [ ] **Step 3: Ask the user for the go (CPU only, about $0.01).** Then deploy: `direnv exec . uv run --with modal modal deploy deployments/stt-b-whisper-turbo-fastapi/spike/modal_ws_check.py`. The modal CLI is a raw CLI, as terraform: `direnv exec .` gives it the Modal token from `.env`. Do not print the values.

- [ ] **Step 4: Probe with `websockets`** (`direnv exec . uv run --with websockets python -c ...`), on `wss://<url>/ws`:
  - No token: the handshake fails with HTTP 401.
  - Headers `Modal-Key: $MODAL_PROXY_TOKEN_ID` and `Modal-Secret: $MODAL_PROXY_TOKEN_SECRET`: the echo works.
  - The same connection with 1 message every 60 s stays open for 200 s or more.

  Pass: all 3 lines. Fail: stop and report. Then the spec fallback is a change in `modal_app.py` (an ASGI wrapper), which needs a new plan step.

- [ ] **Step 5: Clean up**: `direnv exec . uv run --with modal modal app stop stt-b-ws-check`. Add 1 row to research 16, "Evidence: platform spike" (fact 4: `@modal.web_server` carries a WebSocket, with the result and the date). Run `python3 .claude/skills/research-doc/check.py docs/research/16-streaming-stt-websocket.md`, expect `OK`.

- [ ] **Step 6: Commit**

```bash
git add deployments/stt-b-whisper-turbo-fastapi/spike docs/research/16-streaming-stt-websocket.md
git commit -m "spike(stt-b): Modal web_server carries a WebSocket (CPU check)"
```

---

### Task 2: Commit policy (`whisper_engine/live.py`)

**Files:**
- Create: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/live.py`
- Test: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/tests/test_live.py`

**Interfaces:**
- Consumes: `AsrWord = tuple[str, float, float, int]` from `whisper_engine.logic` (text with its leading space, start, end, segment index; times relative to the decoded audio).
- Produces:
  - `Asr = Callable[[np.ndarray, str | None], tuple[list[AsrWord], str]]`: the decoder. Input: 16 kHz float32 mono and a language code or `None`. Output: words and the language.
  - Constants `SR = 16000`, `PARTIAL_SECONDS`, `LONG_SECONDS`, `AGREE_MARGIN`, `MIN_CHUNK_SECONDS`, `DETECT_SECONDS` (values in Global Constraints).
  - `class LiveSession(asr: Asr, language: str | None)`:
    - `feed(pcm: bytes) -> None`
    - `partial() -> list[dict]`: `[]` when no audio came since the last decode. Else 1 partial `Results`. When the open audio is longer than `LONG_SECONDS`, it is a final of the agreed words, then a partial of the rest.
    - `finalize() -> list[dict]`: `[]` when the open audio is shorter than `MIN_CHUNK_SECONDS`. Else 1 final with `from_finalize: true`.
    - `flush() -> list[dict]`: 1 final of all open audio, any length. `[]` when there is no open audio.
    - `stream_seconds -> float`: all audio fed so far.
  - `metadata(request_id: str, duration: float) -> dict`

- [ ] **Step 1: Write the failing tests.** `FakeAsr` returns 1 word per full second of the decoded audio: `(" w<k>", k, k + 0.8, 0)` with `k` from 0. It returns `"uk"` as the language when `language is None`, else the given code. It records each call `(len(audio) / SR, language)`. `pcm(seconds)` makes zero int16 bytes.

```python
def test_feed_converts_int16_to_float32(self):          # b"\x00\x40" -> 0.5
def test_feed_odd_byte_count_keeps_half_sample(self):    # feed 3 bytes, then 1: 2 samples, no sample lost
def test_partial_then_final_replaces(self):
    s = LiveSession(FakeAsr(), "en"); s.feed(pcm(2.0))
    p = s.partial()[0]
    assert p["type"] == "Results" and p["is_final"] is False and p["channel"]["alternatives"][0]["transcript"] == "w0 w1"
    f = s.finalize()[0]
    assert f["is_final"] is True and f["from_finalize"] is True and f["speech_final"] is True
    assert (f["start"], f["duration"]) == (0.0, 2.0)
def test_no_new_audio_no_partial(self):                  # second partial() without feed -> []
def test_final_times_continue_after_first_final(self):  # 2 s final, then 2 s more: words start at 2.0 and 3.0
def test_short_chunk_joins_next(self):                   # 0.5 s finalize -> []; +1.5 s finalize -> 1 final, start 0.0, duration 2.0
def test_flush_sends_short_chunk(self):                  # 0.5 s, flush() -> 1 final, from_finalize False
def test_finalize_with_no_audio_sends_nothing(self):     # finalize() and flush() on a new session -> []
def test_silent_chunk_final_is_empty(self):              # asr returns []: final transcript "", words [], next final starts after it
def test_auto_language_locks_after_3s(self):
    # 2 s decode: asr called with None; 3 s decode: None, result "uk"; next decode: asr called with "uk"
def test_fixed_language_is_passed(self):                 # LiveSession(asr, "pl"): every call gets "pl"
def test_long_buffer_commits_agreed_words(self):
    # feed 13 s, partial(), feed 0.1 s, partial() (the 2 decodes agree on the words): out = [final, partial]
    # final: words whose end <= 13.1 - 1.0, is_final True, from_finalize False; the partial covers the rest
def test_word_fields(self):
    # word " Hello," -> {"word": "hello", "punctuated_word": "Hello,", "start", "end", "confidence": 1.0}
    # alternative has "language" with the code
def test_metadata_shape(self):                            # type, request_id, created (ISO), duration, channels 1
```

- [ ] **Step 2: Run them and see them fail**

Run: `cd deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine && uv run --with numpy python -m unittest tests.test_live -v`
Expected: FAIL, `No module named 'whisper_engine.live'`.

- [ ] **Step 3: Implement `live.py`.** Keep the open audio as 1 float32 array and its start in stream seconds. `Results` shape (Deepgram):

```python
{"type": "Results", "channel_index": [0, 1], "start": s, "duration": d, "is_final": b, "speech_final": b_and_finalize,
 "from_finalize": f, "channel": {"alternatives": [{"transcript": t, "confidence": c, "language": lang, "words": [...]}]}}
```

  `confidence` is 1.0 on each word and on the alternative (`shortcut: faster-whisper word probability is not passed through, add it to AsrWord when Meetily uses confidence`). LocalAgreement-2: compare the word texts of the last 2 decodes of the same open audio. Take their longest common prefix. Keep the prefix words that end at or before `open_end - AGREE_MARGIN`. Make them final, then cut the open audio at the end of the last kept word.

- [ ] **Step 4: Run the tests and see them pass**

Run: the same command. Expected: all tests PASS.

- [ ] **Step 5: Commit**

```bash
git add deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/live.py deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/tests/test_live.py
git commit -m "feat(stt-b): live commit policy with Deepgram-shaped results"
```

---

### Task 3: The `/v1/listen` route and the live decoder

**Files:**
- Create: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/listen.py`
- Modify: `.../whisper_engine/main.py` (the `__main__` block)
- Modify: `.../whisper_engine/models.py` (`RealModels.__init__`, new `live_asr`)
- Test: `.../tests/test_main.py` (new class `ListenTest`)

**Interfaces:**
- Consumes: `LiveSession`, `metadata` from Task 2; `WHISPER_LANGS` from `whisper_engine.logic`; `create_app` from `speech_engine.main` (unchanged).
- Produces:
  - `class BadParams(ValueError)`
  - `parse_params(query: Mapping[str, str]) -> tuple[str | None, bool]`: (language or `None` for `multi`, interim results on or off). Raises `BadParams` for another `encoding`, `sample_rate` or `channels`, or an unknown language.
  - `add_listen_route(app: FastAPI, models: Callable[[], object | None]) -> None`: adds `@app.websocket("/v1/listen")`. `models()` returns the loaded models or `None`. The models object has `live_asr(audio: np.ndarray, language: str | None) -> tuple[list[AsrWord], str]`.
  - Module constants `PARTIAL_SECONDS` (from `live`) and `RECONNECT_AFTER = 3540.0`, patchable in tests.
  - `RealModels.live_asr(audio, language)`: `self.whisper.transcribe(audio, language=language, word_timestamps=True, vad_filter=False, beam_size=5, condition_on_previous_text=False)`, the same word list as `asr()`.

- [ ] **Step 1: Write the failing tests** in `test_main.py`. `FakeModels` gets `live_asr(audio, language)` with the `FakeAsr` rule of Task 2. Build the app as `main.py` does, with a holder so the test can set the models to `None`.

```python
def test_parse_params(self):            # {} -> (None, True); language=pl -> ("pl", True); interim_results=false -> (None, False)
def test_parse_params_rejects(self):    # encoding=opus, sample_rate=8000, channels=2, language=xx -> BadParams
def test_listen_ready_partial_final_close(self):
    # connect /v1/listen?language=en: first message {"type":"Status","state":"ready"}
    # send 2 s PCM, wait PARTIAL_SECONDS (patched to 0.05): a Results is_final False
    # send {"type":"Finalize"}: a Results is_final True; send {"type":"CloseStream"}: Metadata, then close code 1000
def test_listen_bad_params_close_4400(self):        # language=xx -> close code 4400
def test_listen_models_loading_close_1013(self):    # holder empty -> close code 1013
def test_listen_reconnect_message(self):             # RECONNECT_AFTER patched to 0.1: finals of the open audio, then {"type":"Reconnect"}
def test_listen_ignores_bad_text_frames(self):       # "not json" and {"type":"Nope"}: no close; Finalize after them still works
def test_listen_close_with_no_audio(self):           # CloseStream at once: Metadata with duration 0.0, close 1000, no Results
def test_listen_client_drop_stops_session(self):     # close from the client during a partial: the route returns, the partial task is cancelled
```

- [ ] **Step 2: Run them and see them fail**

Run: `cd deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine && uv run --with fastapi --with httpx --with numpy python -m unittest tests.test_main -v`
Expected: FAIL, `No module named 'whisper_engine.listen'`.

- [ ] **Step 3: Implement `listen.py`.** The order in the route:
  1. Accept.
  2. `parse_params`. On `BadParams`, close 4400.
  3. If `models()` is `None`, close 1013.
  4. Send `Status ready`.
  5. Run 3 tasks until the first one ends: the receive loop, the partial timer and the reconnect timer.
     - Receive loop: binary frame → `feed`. Text frame → JSON `type`: `Finalize` → `finalize()`; `CloseStream` → `flush()`, then `metadata`, then close 1000; `KeepAlive` and anything else → ignore.
     - Partial timer: when interim results are on, call `partial()` every `PARTIAL_SECONDS`.
     - Reconnect timer: at `RECONNECT_AFTER`, call `flush()`, then send `{"type":"Reconnect"}`. The connection stays open until the client closes it.
  6. Cancel the other tasks. `WebSocketDisconnect` ends the session with no traceback.

  Each decode call (`partial`, `finalize`, `flush`) runs with `asyncio.to_thread`, under 1 `asyncio.Lock` per session. It never takes the file lock.

- [ ] **Step 4: Wire it in `main.py`.** Wrap `RealModels` in a loader that keeps the instance in a dict (`holder["m"] = RealModels()`, return it). Pass the loader to `create_app`, then call `add_listen_route(app, lambda: holder.get("m"))`. `speech_engine` does not change.

- [ ] **Step 5: Change `models.py`.** Add `num_workers=2` to the `WhisperModel(...)` call, and add `live_asr` with the arguments in Interfaces. Update the module docstring: 2 workers, so a live decode and a file decode run at the same time.

- [ ] **Step 6: Run all engine tests**

Run: `cd deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine && uv run --with fastapi --with httpx --with numpy python -m unittest discover -s tests -t . -v`
Expected: all PASS (old and new tests).

- [ ] **Step 7: Commit**

```bash
git add deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine
git commit -m "feat(stt-b): /v1/listen WebSocket route; live decodes outside the file lock (num_workers=2)"
```

---

### Task 4: Image, Modal settings and docs

**Files:**
- Modify: `deployments/stt-b-whisper-turbo-fastapi/variables.tf` (`image_tag` default `0.1.0` → `0.2.0`)
- Modify: `deployments/stt-b-whisper-turbo-fastapi/main.tf` (`platform_options.modal`: `max_inputs = 3`, `timeout = 7200`)
- Modify: `deployments/stt-b-whisper-turbo-fastapi/README.md` (Code layout: `live.py`, `listen.py`, `spike/`; route table: `/v1/listen`, Modal only; Deploy step 2: tag `0.2.0`)
- Modify: `deployments/stt-b-whisper-turbo-fastapi/tests/deployment.tftest.hcl` only if it pins the old Modal values

**Interfaces:**
- Consumes: Task 3 (the image content).
- Produces: image `stt-b-whisper-turbo-fastapi:0.2.0` in the models repo, and the STT-B Modal app with the new settings.

- [ ] **Step 1: Make the Terraform and README changes.** Add a comment on `max_inputs`: "up to 2 live sessions and 1 file job; live decodes do not wait for the file lock (whisper_engine/listen.py)".

- [ ] **Step 2: Run the offline checks**

Run: `./scripts/check.py deployments/stt-b-whisper-turbo-fastapi`
Expected: fmt, validate, `terraform test`, tflint and the unit tests pass.

- [ ] **Step 3: Commit**

```bash
git add deployments/stt-b-whisper-turbo-fastapi
git commit -m "feat(stt-b): live mode settings on Modal (max_inputs 3, timeout 2 h), image 0.2.0"
```

- [ ] **Step 4: Ask the user for the go for the cloud steps.** Steps 5 to 7 change the deployed STT-B Modal app, which serves file jobs. They start no GPU. The build costs a few cents.

- [ ] **Step 5: Build the image** with the README Deploy step 2 command and `_TAG=0.2.0`. Expected: the build succeeds (about 12 min), and the `ldd` check passes.

- [ ] **Step 6: Plan and apply.** Run the README Deploy step 3. Read the plan: expect a change of the Modal spec output and the image tag. Stop and ask if the plan replaces or destroys the gateway, the proxy or the Vertex AI endpoint.

- [ ] **Step 7: Deploy to Modal only**: `./scripts/deploy.py deploy deployments/stt-b-whisper-turbo-fastapi --platform modal`. Do not deploy to Vertex AI: it cannot carry the route, and its deploy takes up to 45 min. Do not call `/health`: it starts a GPU. Write down the Modal web URL that the command prints.

  Rollback: set `image_tag` back to `0.1.0`, apply, deploy to Modal.

---

### Task 5: Test adapter for the spike (`spike/listen_client.py`)

**Files:**
- Create: `deployments/stt-b-whisper-turbo-fastapi/spike/listen_client.py`
- Test: `deployments/stt-b-whisper-turbo-fastapi/spike/tests/__init__.py` (empty), `deployments/stt-b-whisper-turbo-fastapi/spike/tests/test_listen_client.py`

**Interfaces:**
- Consumes: the `/v1/listen` protocol of Task 3, and the Modal web URL of Task 4.
- Produces, as pure functions (tested):
  - `speech_chunks(audio: np.ndarray, sr: int = 16000, silence_ms: int = 500, frame_ms: int = 30, threshold: float = 0.01) -> list[tuple[float, float]]`: (start, end) of each speech run. Energy VAD: a run ends after `silence_ms` of frames with RMS below `threshold`.
  - `class Transcript`: `add(final: dict, offset: float) -> bool`. It adds `offset` to the word times. It drops a final that ends at or before the end of the last final it has (returns `False`). `text() -> str`, `end -> float`.
  - `pending_from(audio_end_final: float) -> float`: the stream time from which the adapter sends the audio again after a drop.
- Produces, as a CLI: `uv run --with websockets --with numpy python spike/listen_client.py --url wss://<modal url>/v1/listen --wav <16 kHz mono wav> --gate <3|4|5|6> [--language multi] [--drops 5] [--report out.json]`. It loads the repo `.env` itself (copy `load_env()` from `scripts/vertex.py`). It sends `Modal-Key` and `Modal-Secret` from `MODAL_PROXY_TOKEN_ID` and `MODAL_PROXY_TOKEN_SECRET`, and never prints them.
  - Gate 3: play the WAV in real time, in 100 ms frames. Send `Finalize` at each chunk end. Report the time from each `Finalize` to its final (p50, max).
  - Gate 4: call `GET <https url>/health` until 200, and keep the audio meanwhile. Then connect, send the kept audio at full speed, then real time. Report the time to `Status ready` and the backlog catch-up time.
  - Gate 5: send the whole WAV with `language=multi`. Report the `language` of the first final.
  - Gate 6: drop the connection `--drops` times at random moments (at least 1 inside a speech chunk). Reconnect within 2 s, send the audio from `pending_from(...)` again, and merge with `Transcript`. Report the reconnect times and the final text. The runbook compares it with a run with no drops.

- [ ] **Step 1: Write the failing tests**

```python
def test_speech_chunks_split_on_silence(self):   # 1 s tone, 0.6 s zero, 1 s tone -> 2 chunks, ends near 1.0 and 2.6
def test_speech_chunks_keep_short_pause(self):   # 0.3 s pause -> 1 chunk
def test_transcript_adds_offset(self):           # final word start 0.5, offset 10.0 -> 10.5
def test_transcript_drops_double_final(self):    # the same final again after a reconnect -> add() is False, text not doubled
def test_pending_from_last_final_end(self):      # last final ends at 12.3 -> resend from 12.3
```

- [ ] **Step 2: Run them and see them fail**

Run: `cd deployments/stt-b-whisper-turbo-fastapi/spike && uv run --with numpy python -m unittest discover -s tests -t . -v` (`tests/__init__.py` is an empty file)
Expected: FAIL, `No module named 'listen_client'`.

- [ ] **Step 3: Implement `listen_client.py`** with the functions and the CLI in Interfaces. Import `websockets` inside the CLI part only, so the tests need only NumPy.

- [ ] **Step 4: Run the tests and see them pass.** Same command. Expected: PASS.

- [ ] **Step 5: Local check against the engine with fake models.** Run the Task 3 app with `FakeModels` on `127.0.0.1:8765` (a 5-line script in the test folder, not committed). Run gate 3 and gate 6 against `ws://127.0.0.1:8765/v1/listen` with a short WAV. Expected: both reports are written, and gate 6 shows no doubled text.

- [ ] **Step 6: Commit**

```bash
git add deployments/stt-b-whisper-turbo-fastapi/spike
git commit -m "spike(stt-b): live test adapter (VAD Finalize, keep audio, reconnect, gate reports)"
```

---

### Task 6: Spike runbook, then stop at the paid gate

**Files:**
- Modify: `deployments/stt-b-whisper-turbo-fastapi/README.md` (new section "Live mode spike (gates 3 to 7)")

**Interfaces:**
- Consumes: Tasks 4 and 5.
- Produces: the runbook that the user approves before any GPU call.

- [ ] **Step 1: Write the runbook section.** It has:
  - The cost: about $2 (Modal L4 about $1.31 per hour with the container, under 1 hour of GPU time in total).
  - The test audio: 16 kHz mono WAV. A 3 s phrase (gate 3). 4 phrases of 3 s or more in Ukrainian, Russian, Polish and English (gate 5). A 10 min recording (gates 6 and 7). Convert with `ffmpeg -i <in> -ar 16000 -ac 1 -c:a pcm_s16le <out>.wav`. The audio files are not committed.
  - 1 command per gate (Task 5 CLI). Gate 7: run gate 3 while a 30 min file job runs (README "Test", the files flow).
  - The pass rules, copied from research 16, "Gates before the build".
  - Where results go: research 16, "Evidence", 1 row per gate.
  - The clean-up: none (min instances 0). Check that the container scales to 0 after the idle time of 5 min.

- [ ] **Step 2: Check the docs**

Run: `python3 .claude/skills/research-doc/check.py docs/research/16-streaming-stt-websocket.md`
Expected: `OK`.

- [ ] **Step 3: Commit**

```bash
git add deployments/stt-b-whisper-turbo-fastapi/README.md
git commit -m "docs(stt-b): live mode spike runbook (gates 3 to 7)"
```

- [ ] **Step 4: Stop.** Report to the user: what is deployed, the Modal URL, the runbook link and the cost. Ask for the go for the paid spike. Do not call the GPU before the answer.
