# STT-B: live transcription with speakers (design)

Status: part 1 is built and deployed (image `0.3.0`, 2026-12-15). Part 2 is built and deployed (images STT-B `0.3.1`, STT API `0.6.2`, 2026-12-16). It is not tested end to end with the speaker library. Images STT-B `0.3.2` and STT API `0.6.3` (deployed 2026-12-16) have the 6 small fixes of the final review: the failed samples in an `Error`, a stopped load stops its downloads, live embeds run live first and outside the session lock, the turns of a final survive a failed send, `Metadata` is the last message, and a body that is not a JSON object gives `400`.

Research, options and evidence: [`docs/research/17-stt-b-live-speakers.md`](../research/17-stt-b-live-speakers.md). The live mode that this design extends: [`2026-12-07-stt-b-live-mode-design.md`](2026-12-07-stt-b-live-mode-design.md).

## Goal

Meetily shows who speaks while the meeting runs, not only after the meeting.

1. Part 1: each live word gets a speaker number. A number stays with the same person for the full session, also after a reconnect.
2. Part 2: a speaker who is in the speaker library gets the library id. The other speakers stay numbers.

## Non-goals and anti-goals

- No change to `/v1/listen`. A client of that route sees no change.
- No change to the test UI. It has no live tab today (agent call).
- No Pyannote backend for the live route, and no switch between diarizers (user decision, research 17, question 1).
- No new service, Terraform root or secret. The engine gets no GCP access and no gateway key.
- The live route does not write to the speaker library. It does not cache new voice vectors.
- Anti-goal: a name on the wrong person. A wrong name is worse than a number, so the match rules stay as strict as in the file flow.

## Approaches

| Approach | Result |
|---|---|
| A flag `diarize=true` on `/v1/listen` | Not picked. It changes the route that works today |
| **A separate route `/v1/listen/speakers`** | **Picked by the user.** The same messages as `/v1/listen`, plus `speaker` |
| Pyannote as default, Nemotron as a switch | Not picked. Pyannote on a moving window had 15 to 36 % wrong speech in the local spike (research 17, "Evidence: local spike") |
| **Nemotron 3 Diarization only** | **Picked by the user** |
| Library names: the engine reads the library itself (gateway key on Modal) | Not picked. A secret on Modal and a call back to GCP per session |
| **Library names: the client sends the library in a `Configure` message** | **Picked by the user** (research 17, question 6, option B1) |
| Reconnect: the client maps the numbers again | Not picked. 64 to 96 % of frames kept the label |
| **Reconnect: the engine keeps the session state for 10 min** | **Picked by the user** |

## Part 1: speaker numbers (built)

### Contract

WebSocket `GET /v1/listen/speakers` through the API Gateway (`websocket_routes` in `deployments/stt-b-whisper-turbo-fastapi/main.tf`), with the gateway key. Contract: `infra/api/live-listen.yaml`.

- Query: the same as `/v1/listen` (`language`, `interim_results`, `encoding`, `sample_rate`, `channels`), plus `session=<uuid>` (optional).
- `Status`: `{"type": "Status", "state": "ready", "session": "<uuid>", "resumed": true|false}`.
- `Results`: each word has `speaker`, an integer from 0, in the order of first speech. 1 `Results` can hold words of more than 1 speaker. The speaker of a partial can change. The speaker of a final does not change.
- All other messages and close codes are the same as `/v1/listen`.

### Engine

| File | Part |
|---|---|
| `whisper_engine/nemotron.py` | `NemotronStream`: Nemotron 3 Diarization in Transformers streaming mode `low_latency` (1.04 s). `push()`, `step()` (complete chunks of 0.72 s, inside `LiveFirst.live()`), `peek()` (scores the open tail on a copy of the speaker cache), `copy()` |
| `whisper_engine/speakers_live.py` | `SpeakerSession` wraps a `LiveSession`. It feeds the same samples to the diarizer. At each partial and final it gives each word the speaker with the highest mean score over the frames of the word. At each final it stores a snapshot. `ResumeStore` keeps the snapshots of closed sessions for 600 s |
| `whisper_engine/listen.py` | `add_listen_route(..., speakers=True)` for the second route. A drop or a `Reconnect` stores the snapshot. `CloseStream` does not |
| `whisper_engine/models.py`, `Dockerfile` | The model loads on the GPU at start, from `/opt/nemotron-diar` in the image (pinned revision `52a43267`, about 0.4 GB) |

Resume: a snapshot holds the diarizer state, the stream time of the last final and the frames of the last 90 s. The client sends the audio again from the last final (live mode design, part 2). The engine skips the samples that the diarizer has already. A `session` that is unknown or older than 10 min gives a new session with `resumed: false`.

### Measured on Modal L4 (2026-12-15)

| Test | Result |
|---|---|
| AMI ES2004a, 600 s, 4 speakers | 99.7 % of 750 words outside overlapped speech had the right speaker. 4 of 4 speakers found |
| Polish dialog, 600 s, 4 speakers, 5 forced drops | `resumed` true on 5 of 5 reconnects. 99.6 % of 1,156 words right over all connections |
| 3 file jobs with speakers during the live sessions | All finished (73 to 93 s for 720 s of audio) |
| Commit to final | p50 0.67 s, p90 1.03 s, max 1.90 s |

## Part 2: names from the speaker library (to build)

### Flow

```mermaid
sequenceDiagram
    participant MT as Meetily
    participant API as STT API (gateway)
    participant EN as STT-B /v1/listen/speakers
    MT->>API: POST /v1beta/speakers/known
    API-->>MT: known_speakers, embedding_model
    MT->>EN: connect, then Configure
    EN-->>MT: Status ready
    MT->>EN: PCM frames
    EN-->>MT: Results, speaker on each word
    EN-->>MT: SpeakerMatch (speaker 2 is a library id)
```

### New STT API route: `POST /v1beta/speakers/known`

- Service: the STT API service of STT-A (`stt_api/speakers.py`, `route()`). The STT-B gateway already sends the `/v1beta/speakers` paths there (`files_paths.yaml`). Add the path to `files_paths.yaml` and to the contract `infra/api/stt-files.yaml`.
- Body: `{"speakers": ["<id>", ...]}` (optional). No body or no `speakers` means the full library.
- Answer `200`: `{"known_speakers": [...], "embedding_model": "<cfg diarization>"}`. `known_speakers` is the output of the existing `known_speakers(store, cfg, now, ids)`: per sample a cached vector, or a signed URL that lasts 900 s.
- Errors: `400` when the library has more than 100 speakers with samples (the existing `ValueError`), or when an id is not a speaker.
- Warning: the answer holds voice vectors, which are biometric data. The route needs the gateway key, as all `/v1beta/speakers` routes. The client must not store the answer.

### New client message: `Configure`

```json
{"type": "Configure", "known_speakers": [{"id": "<uuid>", "samples": [{"id": "<uuid>", "embedding": "<base64>"}]}], "embedding_model": "<model>"}
```

- The client sends it as a text frame at any time. The normal place is the first message after `Status ready`. A second `Configure` replaces the first.
- The engine checks it with `_known()` of `speech_engine/logic.py` (at most 100 speakers, 10 samples each, the same `embedding_model` as the engine). A bad `Configure` gives an `Error` message, `{"type": "Error", "message": "..."}`, and the session continues without names. It does not close the connection.
- The engine makes the centroid of each known speaker with `_sample_vectors()` of `speech_engine/pipeline.py`. It downloads the samples that have only a URL. This runs in a thread, so the audio and the finals do not wait. A sample that fails is skipped.

### Matching in the engine

1. The engine keeps a voice centroid per session speaker. It embeds each committed turn of 1 speaker that is 1.5 s or longer, with the loaded Pyannote embedding model (`embed()`). The centroid is the mean of the unit vectors.
2. Only session speakers with 10 s or more of embedded speech take part in the match (agent call, first 5 s; the wrong-name gate raised it to 10 s: a short centroid is noisy and could take the library speaker of another person). After each new embedded turn of such a speaker, the engine runs `speakers.assign()` with the centroids of all these speakers and the known centroids. The threshold is 0.5, the margin is 0.05, and the rules are the same as the file flow.
3. When the match of a speaker number is new or changed, the engine sends `{"type": "SpeakerMatch", "speaker": 2, "known": "<speaker id>", "similarity": 0.71}`. When a match is lost, it sends the same message with `"known": null`.
4. The words keep the integer `speaker`. The client shows the library name for all words of that number, also for the words before the match.
5. The known centroids and the session centroids belong to the session, not to the snapshot of a final. The `ResumeStore` entry keeps them, with the matches, next to the snapshot of part 1. So a `Configure` after the last final is not lost on a drop (agent call).
6. On a reconnect with `session=<id>`, the client does not send `Configure` again. A resumed session sends a `SpeakerMatch` for each current match right after `Status`, so the client can rebuild its names.
7. If a drop comes before the samples of a `Configure` are loaded, the resumed session loads them again. An `Error` comes when the samples cannot be loaded or the vectors have another size; the transcription goes on (final review fix).
8. A second `Configure` replaces the known speakers. The last `Configure` sent wins: it stops the load of an older one and runs `assign()` again. The engine sends a `SpeakerMatch` only for a number whose match changed. It does not reset all matches first (agent call).

### Changes

| Part | Change |
|---|---|
| `stt_api/speakers.py`, `files_paths.yaml`, `infra/api/stt-files.yaml` | The route `POST /v1beta/speakers/known` |
| `whisper_engine/listen.py` | Read `Configure`. Send `SpeakerMatch` and `Error` |
| `whisper_engine/speakers_live.py` | Turn embeddings, centroids, `assign()`, matches in the snapshot |
| `infra/api/live-listen.yaml` | `Configure`, `SpeakerMatch` and `Error` in the description of `/v1/listen/speakers` |
| STT-B `README.md` | The `Configure` and `SpeakerMatch` messages, and the call to `/v1beta/speakers/known` |
| Image | A new image tag. No new model or library |

## Known limits

- A `Configure` of 1.44 MB (100 speakers with 10 vectors each) passed through the API Gateway, the CORS proxy and Modal on 2026-12-16 (image `0.3.2`): no `Error`, and the final came. A larger frame is not checked. uvicorn accepts 16 MiB.

- **Slow finals during file jobs (accepted by the user, 2026-12-15).** With file jobs on the same GPU, 3 of 151 finals took 1.6 to 1.9 s. The gate limit was 1.5 s. Without file jobs, the finals stay near 1 s or less. No fix is planned.
- The state of a session is lost when the container stops. Then `resumed` is `false`, and the numbers can change.
- A name comes only after 10 s or more of speech of that speaker.
- The engine embeds turns only after a `Configure`. Speech before the `Configure` does not count for the 10 s.
- Up to 8 speakers per session (the model limit).
- Ukrainian and Russian are not measured. Polish and English are measured.
- The live route does not cache new voice vectors in the library. A sample without a cached vector is downloaded and embedded again in each session.
- 2 numbers can match the same library speaker (`assign()` joins a person split in 2). Then the client shows the same name for both numbers.

## Tests and gates for part 2

- Unit tests with fake models: `Configure` accepted and rejected, a match after 10 s, a `SpeakerMatch` with `known: null` when a match is lost, the matches after a resume.
- A unit test of the STT API route (full library, a list of ids, too many speakers).
- A unit test with a `Configure` of about 1.4 MB (100 speakers, 10 vectors each), so the WebSocket message size limit of uvicorn is checked.
- Wrong-name gate (agent call), local, no cost: stream the 2 Polish dialogs with a library of 20 VoxPopuli speakers who are not in the dialogs, plus the 4 real speakers with samples from other recordings. Pass: 0 wrong names, and 3 or more of the 4 real speakers get their name. If it fails, raise the minimum from 5 s to 10 s of speech first, then the threshold. Report the result before the deploy. Result (2026-12-15): 5 s failed (1 wrong name for 70 s in dialog 2), 10 s passed (0 wrong names, 8 of 8 real speakers named). The engine uses 10 s.
- `./scripts/check.py`.
- No Modal L4 test with the speaker library (user decision, 2026-12-15): nothing goes in the real library for a test. The local wrong-name test and the unit tests are the gates. The full path through the gateway with names is not tested before the first real use.

## Left to the builder

- The exact place in the session code where the turns are cut and embedded.
- Whether `embed()` runs inside `LiveFirst.live()` or as a file-job step.
- The text of the `Error` messages.
