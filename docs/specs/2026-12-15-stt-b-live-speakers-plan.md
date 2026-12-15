# STT-B live speakers, part 2: library names (implementation plan)

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A live speaker on `/v1/listen/speakers` who is in the speaker library gets its library id in a `SpeakerMatch` message.

**Architecture:** The STT API service gets `POST /v1beta/speakers/known`, which returns the existing `known_speakers()` list. The client sends it in a `Configure` text frame. The engine makes 1 centroid per known speaker with `_sample_vectors()`. It embeds each final turn of 1.5 s or more with Pyannote `embed()`, and matches the session speakers with 5 s or more of speech with `speakers.assign()`. The match state is a new numpy-only class `LiveNames`. It is kept with the resume snapshot.

**Tech Stack:** Python 3.12, FastAPI WebSocket, numpy, unittest. Reused: `speech_engine.logic._known`, `speech_engine.pipeline._sample_vectors`, `speech_engine.speakers` (`assign`, `centroid`, `THRESHOLD`, `MARGIN`, `TURN_MIN`, `TURN_MAX`), `stt_api.speakers.known_speakers`.

**Spec:** [`2026-12-15-stt-b-live-speakers-design.md`](2026-12-15-stt-b-live-speakers-design.md), part 2.

## Global Constraints

- `/v1/listen` does not change. `Configure` on `/v1/listen` is ignored, as other text frames are.
- Match rules: threshold 0.5, margin 0.05, the same `assign()` as the file flow. Only session speakers with 5 s or more of embedded speech take part.
- A turn is embedded only when it is 1.5 s or longer (`speakers.TURN_MIN`). A clip is at most 20 s (`speakers.TURN_MAX`).
- `Configure` limits come from `_known()`: at most 100 speakers, 10 samples each, `embedding_model` equal to the engine model.
- A bad `Configure` sends `{"type": "Error", "message": "..."}` and does not close the connection.
- The engine gets no GCP access and no gateway key. The live route writes nothing to the speaker library.
- No change to the test UI.
- No Modal L4 test with the speaker library (user decision, 2026-12-15).
- Spikes are throwaway: scripts and data stay in `/tmp/<card>/`, not in the repo (`CLAUDE.md`).
- Commit only when the user asks. Docs prose in Simplified Technical English.
- New image tags: STT-B `0.3.1`, STT API `0.6.2`.

## Review Focus

1. A `Configure` that arrives during a long download of sample URLs: the audio and the finals must not wait (Task 4, test `test_configure_does_not_block_finals`).
2. A drop after a `Configure` but before the next final: the resumed session must keep the known centroids (Task 3, test `test_resume_keeps_names`).
3. A second `Configure` with the same library: no `SpeakerMatch` is sent again for unchanged matches (Task 2, test `test_configure_again_sends_only_changes`).
4. A sample URL that fails or expired: the other samples still give a centroid, and the session continues (Task 4, test `test_configure_skips_failed_sample`).
5. A `Configure` of about 1.4 MB (100 speakers, 10 vectors each): uvicorn accepts the frame (Task 4, test `test_configure_max_size`).

---

### Task 1: STT API route `POST /v1beta/speakers/known`

**Files:**
- Modify: `deployments/stt-a-qwen3-asr-diar/services/stt_api/stt_api/speakers.py` (`route()`, before the speaker id check)
- Modify: `deployments/stt-a-qwen3-asr-diar/files_paths.yaml` (add `/v1beta/speakers/known: [post]` under the speaker library)
- Modify: `infra/api/stt-files.yaml` (path `/v1beta/speakers/known`, operationId `knownSpeakers`, tag `Speakers`, body `{"speakers": [uuid]}` optional, answers `200` and `400`)
- Modify: `deployments/stt-a-qwen3-asr-diar/variables.tf` (`stt_api_image_tag` = `0.6.2`) and the STT-A README build step and tests that name the tag
- Test: `deployments/stt-a-qwen3-asr-diar/services/stt_api/tests/test_library.py`

**Interfaces:**
- Produces: `POST /v1beta/speakers/known` -> `200 {"known_speakers": [{"id", "samples": [{"id", "embedding"} | {"id", "uri"}]}], "embedding_model": cfg["diarization"]}`.

- [ ] **Step 1: Write the failing tests** in `SpeakersTest` (use `add_speaker` and `call` of the file):
  - `test_known_full_library`: 2 speakers (1 with `emb="AAAA"`). `call("POST", "/v1beta/speakers/known", None, store)` gives `200`, 2 items, the cached one `{"id": c1, "embedding": "AAAA"}`, the other a `uri` with `/speakers/<id>/samples/<smp>.wav?`, and `embedding_model == "pyannote/x"` (the fake cfg value; check `tests/fakes.py` and set it there if it is missing).
  - `test_known_subset`: body `{"speakers": [sid1]}` gives only `sid1`.
  - `test_known_unknown_id`: body `{"speakers": ["<a valid uuid that is not a speaker>"]}` gives `400`.
  - `test_known_bad_body`: body `{"speakers": "x"}` gives `400`.
  - `test_known_too_many`: patch `speakers.MAX_KNOWN` to 1, 2 speakers with samples, gives `400`.
- [ ] **Step 2: Run them and see them fail.** Run: `cd deployments/stt-a-qwen3-asr-diar/services/stt_api && python3 -m unittest tests.test_library -v`. Expected: the 5 new tests FAIL (`400 bad speaker id`).
- [ ] **Step 3: Implement** in `route()`: `rest == ["known"]` and `method == "POST"` -> check `speakers` (absent, or a list of ids that match `ID_RE` and exist in `library(...)`), call `known_speakers(store, cfg, now(), ids)`, map its `ValueError` to `400`. Any other method on `known` gives `404`.
- [ ] **Step 4: Run the tests.** Same command. Expected: all PASS.
- [ ] **Step 5: Contract and gateway.** Add the path to `files_paths.yaml` and `infra/api/stt-files.yaml`. Run `./scripts/check.py deployments/stt-a-qwen3-asr-diar deployments/stt-b-whisper-turbo-fastapi`. Expected: `All checks passed.` (the api-docs precondition finds the contract operation).

### Task 2: `LiveNames`, the match state of 1 session

**Files:**
- Create: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/whisper_engine/live_names.py` (numpy only, imports `speech_engine.speakers`)
- Test: `deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/tests/test_live_names.py`
- Modify: `scripts/check.py` (add `tests.test_live_names` to the numpy-skip tuple at line 40)

**Interfaces:**
- Produces:
  - `MIN_SPEECH = 5.0`
  - `class LiveNames`: `wanted: bool` (a `Configure` came), `configure(known: dict[str, np.ndarray]) -> list[dict]`, `add_turn(speaker: int, vector: np.ndarray, seconds: float) -> list[dict]`, `current() -> list[dict]`.
  - A message is `{"type": "SpeakerMatch", "speaker": int, "known": str | None, "similarity": float | None}` (similarity: cosine of the speaker centroid and the known centroid, 3 decimals; `None` with `known: None`).

- [ ] **Step 1: Write the failing tests** (unit vectors `e0 = [1,0,0]`, `e1 = [0,1,0]`):
  - `test_no_match_before_min_speech`: `configure({"K": e0})`, `add_turn(0, e0, 4.0)` -> `[]`.
  - `test_match_after_min_speech`: then `add_turn(0, e0, 1.5)` -> `[{"type": "SpeakerMatch", "speaker": 0, "known": "K", "similarity": 1.0}]`.
  - `test_unknown_voice_gets_no_match`: `add_turn(1, e1, 6.0)` with known `{"K": e0}` -> `[]`.
  - `test_match_lost_sends_null`: speaker 0 matched to `K`, then `configure({})` -> `[{"type": "SpeakerMatch", "speaker": 0, "known": None, "similarity": None}]`.
  - `test_configure_again_sends_only_changes`: matched, `configure({"K": e0})` again -> `[]`.
  - `test_turns_before_configure_count`: `add_turn(0, e0, 6.0)` with no known -> `[]`; then `configure({"K": e0})` -> 1 match for speaker 0.
  - `test_current_lists_matches`: after a match, `current()` equals the match message list.
- [ ] **Step 2: Run them and see them fail.** Run: `cd deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine && PYTHONPATH=.:../../../stt-a-qwen3-asr-diar/services/speech_engine python3 -m unittest tests.test_live_names -v`. Expected: `ModuleNotFoundError: whisper_engine.live_names`.
- [ ] **Step 3: Implement `LiveNames`.** Per speaker keep the unit vectors and the total seconds. Clusters for `assign()` = `{str(n): centroid(vectors)}` for speakers with `seconds >= MIN_SPEECH`. Call `assign(clusters, known, MARGIN)`. Compare the new mapping with the last sent mapping and return 1 message per changed speaker, sorted by speaker. `configure()` sets `wanted = True`.
- [ ] **Step 4: Run the tests.** Same command. Expected: all PASS.

### Task 3: Turns, embedding and resume in `SpeakerSession`

**Files:**
- Modify: `.../whisper_engine/speakers_live.py`
- Test: `.../tests/test_speakers_live.py`

**Interfaces:**
- Consumes: `LiveNames` (Task 2).
- Produces:
  - `SpeakerSession(live, diar, embed=None, base=0.0, skip=0, frames=None, names=None)`. `embed: Callable[[list[np.ndarray]], list[np.ndarray]]` (16 kHz float32 clips -> vectors). `names` defaults to a new `LiveNames()`.
  - `SpeakerSession.names: LiveNames`
  - `SpeakerSession.match() -> list[dict]`: embeds the turns queued by finals and returns the `SpeakerMatch` changes. It does nothing and returns `[]` when `names.wanted` is false.
  - `resume(live, snapshot, names, embed=None) -> SpeakerSession`. The `ResumeStore` keeps `(snapshot, names)`; `put(sid, snapshot)` becomes `put(sid, entry)` with `entry = (session.snapshot, session.names)`.

- [ ] **Step 1: Change `FakeDiar`** to `FakeDiar(period=1)`: speaker `(second // period) % 2`. The old tests keep `period=1`.
- [ ] **Step 2: Write the failing tests:**
  - `test_final_queues_long_turn`: `FakeDiar(period=10)`, `names.configure({"K": e0})`, an `embed` fake that records the clip lengths and returns `e0` per clip. Feed 8 s, finalize. `match()` calls `embed` once with 1 clip of about 7.8 s (`w0.start` to `w7.end`) and returns the match of speaker 0.
  - `test_short_turn_not_embedded`: `FakeDiar(period=1)` (1 s turns): `match()` never calls `embed`.
  - `test_no_embed_without_configure`: `names.wanted` false: `match()` returns `[]` and does not call `embed`.
  - `test_resume_keeps_names`: configure and match, then `resume(live2, session.snapshot, session.names)`: the new session has the same `names` and `names.current()` has the match.
- [ ] **Step 3: Run them and see them fail.** Run: `... python3 -m unittest tests.test_speakers_live -v`. Expected: the 4 new tests FAIL.
- [ ] **Step 4: Implement.** Keep the last `KEEP_SECONDS` of fed samples, with the diarizer sample index of the first kept sample. In `_label()`, for each final, split its words into runs of the same `speaker`. A run from the first word start to the last word end of `TURN_MIN` s or more is queued as `(speaker, clip, seconds)`, cut to `TURN_MAX`. A run that is no longer in the kept audio is skipped. `match()` takes the queue, calls `embed` once for all clips, and calls `names.add_turn` for each.
- [ ] **Step 5: Run all session tests.** Same command. Expected: all PASS, the 7 old tests too.

### Task 4: `Configure`, `SpeakerMatch` and `Error` on the route

**Files:**
- Modify: `.../whisper_engine/listen.py`, `.../whisper_engine/main.py`
- Test: `.../tests/test_main.py`

**Interfaces:**
- Consumes: Task 3 (`SpeakerSession`, `resume`, `ResumeStore` entries), `_known(items, audio_bucket, embedding_model, own_model)`, `_sample_vectors(m, job, sr)` (pass `types.SimpleNamespace(known=...)` as `job`).
- Produces: `add_listen_route(app, models, path="/v1/listen", speakers=False, audio_bucket="", own_model="")`. `create_live_app` passes `audio_bucket` and `SETUP["diarization"]` (read when the app is made).

- [ ] **Step 1: Extend `FakeLiveModels`:** `embed(clips, sr)` returns `self.voice` (default `[1, 0, 0]`) per clip; `read_audio(uri)` waits `self.read_delay` (default 0) and then raises `KeyError` (no test needs a real download: `decode()` needs ffmpeg); `diar_session()` returns `FakeDiar(self.period)` (default 1).
- [ ] **Step 2: Write the failing tests** (patch `speech_engine.main.SETUP["diarization"]` to `"pyannote/x"` before the app is made; known speaker `SPK1` with 1 sample `{"id": SMP1, "embedding": to_b64([1, 0, 0])}`):
  - `test_configure_then_match`: `period=10`. Send `Configure`, 8 s of PCM, `Finalize`. Messages after the final hold `{"type": "SpeakerMatch", "speaker": 0, "known": SPK1, "similarity": 1.0}`.
  - `test_bad_configure_sends_error`: `embedding_model: "other"` -> `{"type": "Error", ...}`, and a later `Finalize` still gives a final.
  - `test_configure_skips_failed_sample`: 2 samples, 1 embedding and 1 `uri` with `"gone"` in a signed URL of bucket `B` -> the match still comes.
  - `test_configure_does_not_block_finals`: `read_delay = 2`, 1 sample with a `uri`. Send `Configure`, 3 s of PCM, `Finalize`: the final arrives before the download ends.
  - `test_resume_resends_matches`: after a match, drop, then connect with `session=`: the message after `Status` is the same `SpeakerMatch`.
  - `test_configure_max_size`: 100 speakers with 10 embeddings each (about 1.4 MB): no close, no `Error`.
  - `test_plain_listen_ignores_configure`: `/v1/listen` with a `Configure` gives the same messages as without it.
- [ ] **Step 3: Run them and see them fail.** Run: `cd deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine && PYTHONPATH=.:../../../stt-a-qwen3-asr-diar/services/speech_engine uv run --with fastapi --with httpx --with numpy --with python-multipart python -m unittest tests.test_main -v`. Expected: the 7 new tests FAIL.
- [ ] **Step 4: Implement** in `listen.py`:
  - A `Configure` (speakers mode only) is checked with `_known()`. `BadRequest` sends `Error`. A good one starts an `asyncio` task: `_sample_vectors` in a thread, then `session.names.configure(...)` under the session lock, then the messages are sent.
  - After each `run()` that sent a final, `await asyncio.to_thread(session.match)` and send the messages.
  - After `Status` of a resumed session, send `session.names.current()`.
  - The store keeps `(session.snapshot, session.names)`.
  - Cancel the configure task at the end of the session.
  - Update the module docstring (the new messages).
- [ ] **Step 5: Run all engine tests.** Run: `... python -m unittest discover -s tests`. Expected: all PASS.

### Task 5: Contract, README, image tag and checks

**Files:**
- Modify: `infra/api/live-listen.yaml` (description of `/v1/listen/speakers`: `Configure`, `SpeakerMatch`, `Error`, the reconnect rule; add a link to `POST /v1beta/speakers/known`)
- Modify: `deployments/stt-b-whisper-turbo-fastapi/README.md` (the live speakers test: an optional `Configure` from `POST $GW/v1beta/speakers/known`, and print `SpeakerMatch`; build tag `0.3.1`)
- Modify: `deployments/stt-b-whisper-turbo-fastapi/variables.tf` (`image_tag` = `0.3.1`), `deployments/stt-b-whisper-turbo-fastapi/tests/deployment.tftest.hcl` (tag)
- Modify: spec status line: "Part 2 is built, not deployed."

- [ ] **Step 1: Make the changes above.**
- [ ] **Step 2: Run the checks.** Run: `./scripts/check.py`. Expected: `All checks passed.`

### Task 6: Wrong-name gate (local, throwaway, no cost)

**Files:** none in the repo. Work in `/tmp/stt-b-live-names/`.

- [ ] **Step 1: Make the data.** 2 Polish dialogs of 600 s with 4 VoxPopuli speakers each (as in research 17, "Evidence: local spike"). A library of 20 other VoxPopuli speakers, plus the 4 real speakers with 3 samples each from other recordings of the same people.
- [ ] **Step 2: Run** `SpeakerSession` with the real Nemotron (MPS) and the real Pyannote `embed()` (needs `HF_TOKEN` from `.env`, never printed), with the reference words as ASR, and a `Configure` of the 24 speakers.
- [ ] **Step 3: Score.** Pass: 0 wrong names, and 3 or more of the 4 real speakers get their name. If it fails, set `MIN_SPEECH` to 10 s and run again; if it still fails, raise the threshold. Stop and report each change to the user.
- [ ] **Step 4: Write the result** in research 17 (a short "Evidence: wrong-name gate" section: method, data, result). Delete `/tmp/stt-b-live-names/`.

### Task 7: Build and deploy (costs money: ask first)

Warning: tell the user the steps and get a go first. There is no L4 test with the library.

- [ ] **Step 1: Build** the STT API image `0.6.2` (STT-A README, "Update an existing deployment", step 1, `services/stt_api` only) and the STT-B image `0.3.1` (STT-B README, "Deploy", step 2).
- [ ] **Step 2: Apply STT-A, then STT-B** (both read `files_paths.yaml`, so both gateways get a new API config). Run `./scripts/check.py` and `terraform plan` first, and read each plan. Stop and ask when a plan replaces a gateway or an endpoint.
- [ ] **Step 3: Deploy** `./scripts/deploy.py deploy deployments/stt-b-whisper-turbo-fastapi --platform modal`.
- [ ] **Step 4: Check with no GPU:** `POST $GW/v1beta/speakers/known` on the STT-B gateway gives `200` with the key and `401` without it. A request to `/v1beta/speakers/known` must not reach the `{id}` route (no `400 bad speaker id`).
