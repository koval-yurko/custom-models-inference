# Research 17: Speaker labels in the STT-B live transcript with a streaming diarizer

- Status: proposed, not built. All questions have a recommended option. The user approves before a build card starts.
- Date: 2026-12-15.
- Cost of this research: $0 (a local spike on a laptop GPU, see [Evidence: local spike](#evidence-local-spike)).

This page has the system design (today and target) and the decision for each question, with the options, a recommendation and the evidence.

## Need

Meetily shows who speaks in the live transcript, while the meeting runs. The live route `/v1/listen` of STT-B ([research 16](16-streaming-stt-websocket.md)) gives words with times, but no speaker. Diarization (the "who spoke when" step) runs only in the file routes.

| Need | Value |
|---|---|
| Speaker on each word | An anonymous label (0, 1, 2 …), the same label for the same person in the whole meeting |
| Speakers per meeting | Up to 8 |
| Latency | The final keeps its latency (about 0.5 to 1 s after a phrase). The speaker comes in the same `Results` message |
| Short turns | A turn of 1 s or more gets the right speaker in 95 % or more of the cases | Polish: **pass** on L4 too (99.6 % of 1,156 words). Ukrainian and Russian: open |
| Reconnect | A speaker keeps its label after a drop or the 1-hour reconnect |
| Languages | The 4 live languages: Ukrainian, Russian, Polish, English |
| Opt-in | No change and no extra GPU time for a client that does not ask for speakers |

Project rules that every option must keep:

- No public service.
- Min instances 0 (no keep-warm, unless it is an approved exception).
- 1 model per Terraform root.
- Reuse what exists: the live route, the protocol, the gateway and the CORS proxy, the STT-B image and Modal function, live first (`whisper_engine/priority.py`), and the word-to-turn join of STT-B (`whisper_engine/logic.py`).

## System today

The live route decodes the open audio with Whisper and sends partials and finals with word times. Pyannote community-1 is loaded in the same container, but only the file routes use it: it groups the speakers over the whole recording, so it cannot label the audio while it arrives.

### The live path (from research 16)

```mermaid
flowchart LR
    subgraph pub["Public"]
        MT["Meetily<br/>live adapter"]
        GW["API Gateway<br/>streaming, WS path"]
    end
    subgraph priv["Private, scale to zero"]
        RL["CORS proxy<br/>key check, Modal token"]
        EN["STT-B on Modal<br/>/v1/listen"]
    end
    MT -->|"wss + key"| GW
    GW -->|"ID token"| RL
    RL -->|"wss + Modal token"| EN

    classDef public fill:#fff4e5,stroke:#d97706,color:#111
    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class MT,GW public
    class RL private
    class EN cost
    style pub fill:#fffaf2,stroke:#d97706
    style priv fill:#f5f9ff,stroke:#2563eb
```

- The file route `POST /v1/audio/transcriptions` with `diarize=true` gives speakers: Whisper words, then Pyannote turns, then `join()` gives each word the speaker of the turn with the most overlap.
- The live `Results` have `words` with `word`, `punctuated_word`, `start`, `end` and `confidence`. They have no `speaker`.
- Meetily can get the speakers today only after the meeting, from a file job on the full recording.

## Summary of the questions

| # | Question | Recommended option | Status |
|---|---|---|---|
| 1 | [Which model gives the live speaker labels?](#question-1-which-model-gives-the-live-speaker-labels) | A. Nemotron 3 Diarization, streaming mode, no Pyannote backend for live | **Decided** |
| 2 | [Where does the diarizer run?](#question-2-where-does-the-diarizer-run) | A. In the STT-B process, on the GPU, as a live step | Recommended |
| 3 | [When does a word get its speaker?](#question-3-when-does-a-word-get-its-speaker) | A. Steps of 1.04 s, and a look at the open tail at each partial and final | Recommended |
| 4 | [What does the client send and get?](#question-4-what-does-the-client-send-and-get) | D. A separate route `/v1/listen/speakers` with `speaker` on each word | **Decided** |
| 5 | [How does a speaker keep its label after a reconnect?](#question-5-how-does-a-speaker-keep-its-label-after-a-reconnect) | A. The engine keeps the speaker state of a session for 10 min | **Decided** |
| 6 | [Do live speakers get names from the speaker library?](#question-6-do-live-speakers-get-names-from-the-speaker-library) | B. Yes: a speaker that matches the library gets its library id; the others stay numbers | **Decided** |
| 7 | [What do live speakers cost?](#question-7-what-do-live-speakers-cost) | About $0 more per recording hour | Recommended |

## Target system

### Today and target in 1 table

| | Live mode today | Live mode with speakers |
|---|---|---|
| Models in the live route | Whisper large-v3-turbo | Whisper large-v3-turbo and Nemotron 3 Diarization (100M parameters) |
| Route | `/v1/listen` | `/v1/listen/speakers` (`/v1/listen` does not change) |
| Query | `language`, `interim_results`, `encoding`, `sample_rate`, `channels` | The same, plus `session=<id>` |
| Word fields | `word`, `punctuated_word`, `start`, `end`, `confidence` | The same, plus `speaker` (an integer from 0) |
| `Status ready` | `{"type": "Status", "state": "ready"}` | The same, plus `session` (an id) and `resumed` (true or false) |
| Speakers per meeting | None | Up to 8 |
| Image | 6.35 GB compressed | About 0.4 GB more (the diarizer weights, float32) |

### The engine with speakers

```mermaid
flowchart LR
    IN["PCM frames"] --> WH["Whisper<br/>words with times"]
    IN --> DZ["Nemotron diarizer<br/>speaker frames, 10 ms"]
    WH --> JN["word_speaker()<br/>speaker per word"]
    DZ --> JN
    JN --> OUT["Results<br/>speaker on each word"]

    classDef private fill:#e8f1ff,stroke:#2563eb,color:#111
    classDef cost fill:#fde8e8,stroke:#dc2626,color:#111
    class IN,JN,OUT private
    class WH,DZ cost
```

- The diarizer gets the same PCM as Whisper. It keeps its own state per session (the speaker cache).
- `word_speaker()` (`whisper_engine/speakers_live.py`) gives each word the speaker with the highest mean score over the 10 ms frames of the word.

### One final with speakers

```mermaid
sequenceDiagram
    participant MT as Meetily
    participant EN as STT-B live route
    participant DZ as Diarizer session
    MT->>EN: connect /v1/listen/speakers
    EN-->>MT: Status ready, session id
    MT->>EN: PCM frames
    EN->>DZ: feed (1 step per 0.72 s of audio)
    MT->>EN: Finalize
    EN->>DZ: look at the open tail (copy of the cache)
    DZ-->>EN: speaker frames up to now
    EN-->>MT: Results is_final true, speaker on each word
```

### What the build changes

| Part | Change |
|---|---|
| `whisper_engine/models.py` | Load Nemotron 3 Diarization (Transformers) on the GPU at start, next to Whisper |
| `whisper_engine/live.py`, `speakers_live.py`, `nemotron.py` | `LiveSession.feed()` returns the new samples. `SpeakerSession` wraps a `LiveSession` and a `NemotronStream`: steps, a look at the open tail, the speaker of each word (the mean of its frames) and a snapshot at each final |
| `whisper_engine/listen.py`, `main.py` | A second route `/v1/listen/speakers` from the same code (`speakers=True`). Query `session`. `Status` gets `session` and `resumed`. A store of the snapshots of closed sessions for 10 min. Diarizer steps run inside `LiveFirst.live()` |
| `services/whisper_engine/requirements.txt`, `Dockerfile` | `transformers==5.27.1`. The diarizer weights in the image at a pinned commit (as Whisper). New image version |
| `infra/api/live-listen.yaml` | The path `/v1/listen/speakers` with the `session` parameter, `speaker` in `ListenWord` |
| STT-B `README.md` | The live speaker test steps |
| STT-B `main.tf` | `/v1/listen/speakers` in `websocket_routes`. The gateway gets a new API config. The CORS proxy does not change |
| Meetily (other repo) | Connect to `/v1/listen/speakers`. Keep the `session` id and send it on each reconnect |

---

## Question 1: Which model gives the live speaker labels?

The model must label speech while it arrives, and keep the same label for the same person for 1 hour or more. Pyannote community-1, the model in STT-B, groups the speakers over the whole recording only [P1].

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **A. Nemotron 3 Diarization** [N1][N3] | End-to-end streaming diarizer. A speaker cache keeps the speakers in order of first arrival. Native streaming API in Transformers 5.27.1 [N4] | Up to 8 speakers. AMI headset mix DER 9.48 % at 1.04 s latency (v2.1: 16.36 %) [N1]. Commercial use (OpenMDW-1.1). Not gated. 100M parameters. Local spike: streaming as good as offline on 2 AMI meetings | Trained mostly on English and Mandarin, with other languages from multilingual sets. Ukrainian, Russian and Polish are not listed (not verified). L4 speed not measured | **Yes** |
| B. Streaming Sortformer v2.1 [N5][N6] | The model before A | Same API family | 4 speakers maximum. DIHARD III 5 to 9 speakers: DER 41.39 % (A: 28.65 %) at 1.04 s [N1]. NVIDIA Open Model License | No: A replaces it |
| C. Pyannote community-1 on a moving window, with online clustering | Every 2 s, diarize the last 10 s with Pyannote, and match the local speakers to the session speakers by embedding (cosine, as `speech_engine/speakers.py`) | The model is loaded already | Measured (local spike): wrong speaker on 15.5 % of the speech of ES2004a and 36.0 % of a Polish dialog (Nemotron: 0.4 % and 0.2 %). Only 50 % of the turns under 1 s right. A longer window or another threshold did not help | No |
| D. diart [D1][D2] | Pyannote segmentation and embedding models with incremental clustering, latency 0.5 to 5 s | MIT | Last release 0.9.2 (2025-02-12). Pins `numpy<2.0` (the STT-B image resolves `numpy 2.5.5`). Advises `pyannote.audio<3.1` (STT-B has 4.1.1) | No |
| E. LS-EEND [L1][L2] | Frame-in-frame-out streaming end-to-end diarizer | Up to 8 speakers. Low compute | AMI online DER 20.76 %. No license file in the repo. Checkpoints trained on 8 kHz audio | No |
| F. pyannoteAI Live-1 (hosted) [P2] | A WebSocket service of the vendor | No model to host | The audio leaves our project. A second vendor key. Price not shown on the docs page | No |
| G. No live speakers (today) | Meetily gets the speakers from a file job after the meeting | No work | No speakers while the meeting runs | Fallback |

### Decision: option A

**Status: decided. The live route uses Nemotron 3 Diarization only. There is no Pyannote backend for live.**

Option C (Pyannote on a moving window) had 15 to 36 % wrong speech in the local spike, so it is not a backend.

Why:

- It is the only open-weight option with 8 speakers, a stable label per speaker, a streaming API and a commercial license.
- The local spike found the streaming DER within 0.2 to 0.8 points of the offline run on the same model, and a wrong label on only 4 to 8 % of turns under 1 s.
- It needs only `transformers` in the image. The uv resolver kept every pinned package of STT-B and added 6 small packages.
- The languages are the risk. A gate checks them on Ukrainian, Russian and Polish speech before the build.

---

## Question 2: Where does the diarizer run?

STT-B has 1 L4 GPU in 1 Modal container. Live sessions and file jobs share it with live first (research 16, question 7).

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **A. In the STT-B process, on the GPU, as a live step** | The model loads next to Whisper. Each diarizer step runs inside `LiveFirst.live()`, so a file job waits for it as for a Whisper live decode | 1 image, 1 function. A step is small: 44 ms per 0.72 s of audio on a laptop GPU | A little more GPU memory (about 0.4 GB) and work per session | **Yes** |
| B. In the STT-B process, on the CPU | The same, with `device="cpu"` | No GPU work | 98 ms per step on 10 laptop cores. The container has 4 cores, shared with Whisper and uvicorn (not measured) | No |
| C. A second Modal function | A small diarizer container per session | Isolation | A second container start and a second GPU or CPU bill. The audio must go to 2 places | No |

### Recommended: option A

Why: the step is short and the GPU is already paid for while a meeting runs. Live first keeps the file jobs out of the way, as it does for Whisper.

---

## Question 3: When does a word get its speaker?

The diarizer scores a frame only when it has the audio after it (the look-ahead). With the 1.04 s mode, a frame gets its speaker up to about 1 s after the frame. A final comes about 0.5 s after a phrase. So the last words of a final do not have a committed speaker yet.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **A. Steps of 1.04 s, and a look at the open tail** | The session runs a step for each 0.72 s of new audio. At each partial and final, it also scores the open tail on a copy of the speaker cache (a "peek"), as if the audio ended there. The peek result is not kept | The final keeps its latency. The peek took 50 ms. 75 of 75 peek labels were the same as the later committed label (local spike) | A copy of the cache per peek (1.1 MB) | **Yes** |
| B. Committed frames only | Send the speaker of a word only when its frames are committed | Simple | The final waits about 1 s more, or the speaker comes in a later message | No |
| C. The 0.32 s mode without a peek | Shorter look-ahead | Simple | 3 times more compute (real-time factor 0.185 against 0.063), and the last words still wait | No |

### Recommended: option A

Why: it keeps the latency of the finals and the label quality of the committed frames. To give each word its speaker, the engine takes the mean score of each speaker over the frames of the word and picks the highest. A word in a short pause still gets a speaker, and no threshold is needed. The speaker of a partial can change. The speaker of a final does not change.

---

## Question 4: What does the client send and get?

The live protocol is a subset of the Deepgram live protocol (research 16, question 8). Deepgram turns speakers on with `diarize` (now `diarize_model`) and puts an integer `speaker` on each word. In live mode it sends no `speaker_confidence` [G1][G2].

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| A. Deepgram form | Query `diarize=true`. Each word gets `"speaker": 0`, `1` … (numbers in order of first arrival). 1 `Results` can hold words of several speakers | The Meetily adapter reads the same field as for Deepgram | Meetily groups the words into speaker lines itself. A flag on `/v1/listen` changes the route that works today | No: option D has the same messages |
| B. 1 `Results` per speaker turn | Split each final at each speaker change | The client gets lines | Not Deepgram. More messages, and a partial can split again | No |
| C. The file labels (`spk_1`) | The labels of the file answer | Same as the file routes | Not Deepgram | No |
| **D. A separate route `/v1/listen/speakers`** | The messages of option A on their own path. `/v1/listen` stays as it is | `/v1/listen` cannot break. The gateway and the docs show the 2 modes as 2 routes | 1 more gateway route and contract path | **Yes** |

### Decision: option D

**Status: decided. Live STT with speakers is the separate WebSocket route `/v1/listen/speakers`.**

Why: `/v1/listen` stays as it is, and the 2 modes are 2 routes in the gateway and the docs. The messages are the Deepgram form of option A, so the Meetily adapter reads `speaker` as for Deepgram. Only the path is different from `diarize=true`.

---

## Question 5: How does a speaker keep its label after a reconnect?

A new connection starts a new diarizer session. The labels follow the order of first arrival, so a new session can give the same person a new number. In the local spike, a new session gave 3 of 4 speakers a new number. The adapter reconnects at least once per hour, and after each drop (research 16, question 9).

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| **A. The engine keeps the speaker state of a session for 10 min** | `Status ready` gives a `session` id. When a connection closes, the engine keeps its diarizer state (the speaker cache and the speaker frames of the last 90 s) and the library matches in memory for 10 min. The client sends `session=<id>` on the next connection, and the engine continues with that state (`resumed: true`) | Same labels: in the spike, the same cache gave the same labels and the same DER | The state is lost when the container stops. Then `resumed` is `false` and the labels can change. Memory: about 1.1 MB per session | **Yes** |
| B. A new session, and the client maps the labels | The client sends some old audio again. It maps old to new labels by the overlap | No engine state | Not reliable: 64 to 73 % of frames kept the label with 15 to 30 s of old audio, 89 to 96 % with 60 s. 1 cut of 6 had about 34 % wrong frames even with 60 s | No |
| C. New labels after each reconnect | Nothing | No work | The labels can change every hour | No |

### Decision: option A

**Status: decided. The reconnect keeps the speaker state of the session in the engine for 10 min.**

Why: `max_containers` is 1, so the next connection reaches the same container while it runs. A container stops only after 5 min with no session, so a short drop finds the state. The `resumed` flag tells the client when the labels can change.

---

## Question 6: Do live speakers get names from the speaker library?

**Status: decided. A live speaker that matches a known speaker of the library gets its library id; the other speakers stay numbers.**

The file routes give known names with the speaker library: the STT API service sends `known_speakers` (a cached embedding or a signed URL per sample) to the engine, and `speech_engine/speakers.py` matches the speaker clusters to them (`assign()`, threshold 0.5, margin 0.05). Live clients do not go through the STT API service, so the live route needs another way to get the library.

### Options

| Option | How it works | Good | Bad | Fit |
|---|---|---|---|---|
| A. No names in live mode | Live labels stay anonymous. The file job after the meeting gives the names | No new protocol | No names while the meeting runs | No (user decision) |
| **B1. The client sends the library in a `Configure` message** | The client gets the `known_speakers` list from a new STT API route (`POST /v1beta/speakers/known`, the existing `known_speakers()` function) and sends it as the first text message `{"type": "Configure", "known_speakers": [...], "embedding_model": "..."}`. The engine checks it with the existing `_known()` rules | Reuses the code of the file flow. No secret on Modal. The engine stays without GCP access | The client makes 1 more call before the connection. Up to about 1.4 MB for 100 speakers with 10 samples | **Yes** |
| B2. The engine reads the library itself | Query `known_speakers=all`. The engine calls the STT API service through the gateway | The simplest client | The gateway key as a Modal secret. A call from Modal back to GCP at each connection | No |

How the match works with option B1:

- Each session speaker gets a centroid in the space of the Pyannote embedding model. The engine embeds each turn of 1.5 s or more with the loaded Pyannote model (`embed()`, as `speakers.py` does for turns) and keeps a running mean per speaker.
- After each update of a centroid with 10 s or more of speech (the value of the wrong-name gate, see "Evidence: wrong-name gate"), the engine runs `speakers.assign()` with the known speakers.
- A new or changed match goes to the client as `{"type": "SpeakerMatch", "speaker": 2, "known": "<speaker id>", "similarity": 0.71}`. The words keep the integer `speaker`. The client shows the name of the library speaker for all words of that number, also for the words before the match.
- A speaker with no match stays a number. The reconnect state (question 5) keeps the matches.

### Decision: option B1

Why:

- It reuses `known_speakers()` of the STT API service, `_known()` and `assign()` of the engine. Only the transport is new.
- The engine needs no new secret and no call back to GCP.
- The integer `speaker` stays as in Deepgram, so a client that ignores `SpeakerMatch` still works.

---

## Question 7: What do live speakers cost?

Assumptions: the live session already pays for the L4 GPU for its full length (about $1.31 per recording hour, research 16, question 10). A diarizer step takes 44 ms per 0.72 s of audio on a laptop GPU (Apple M4 Pro, real-time factor 0.063). The L4 time is not measured.

| Part | Per recording hour |
|---|---|
| GPU, CPU and memory | $0 more: the container runs for the meeting in any case |
| Peeks at partials and finals | $0 more (about 50 ms each) |
| Image pull at a cold start (about 0.4 GB more) | A few seconds more per cold start (not measured) |
| **Total** | **about $0 more** |

### Options

| Option | Cost |
|---|---|
| **Diarizer on the session GPU (option A of question 2)** | About $0 more per recording hour |
| Option B of question 2 (CPU) | $0 more, but it takes CPU from Whisper and uvicorn |
| Option F of question 1 (hosted) | A vendor price per hour (not verified) |
| The paid spike on Modal L4 (gates below) | About $1 |

### Recommended: about $0 more per recording hour

Why: the diarizer uses GPU time that the session already pays for. Only the image gets bigger.

## Consequences

Good:

- Meetily gets speakers while the meeting runs, in the Deepgram form that its adapter reads.
- No new service or root. 1 new gateway route.
- A client of `/v1/listen` sees no change.

Bad:

- A second model in the STT-B image and memory (about 0.4 GB).
- The labels can change when the container stopped between 2 connections (`resumed: false`).
- A name comes only after 10 s or more of speech of that speaker. Before it, the client shows a number.
- The diarizer accuracy on Ukrainian and Russian is not known yet (Polish passed locally).
- 1 more pinned library (`transformers`) to keep current.

## Gates before the build

A paid spike on Modal L4 ran on 2026-12-15 (see "Evidence: L4 spike"). Gates 2, 3, 5 and 6 ran there.

| Gate | Pass rule | Result |
|---|---|---|
| 1. Step time on L4 | Diarizer step p95 150 ms or less, with 2 live sessions and a file job on the same GPU | Not measured directly: the engine has no step timer. The final latency of gate 6 includes the steps |
| 2. Final latency | On `/v1/listen/speakers`, the gate 3 phrase of research 16 still gets its final in about 0.6 s or less (median) | Not run as a phrase. Median 0.67 s on the meeting, with 3 file jobs in the first 4 min |
| 3. Word speakers on a real meeting | AMI ES2004a through `/v1/listen/speakers`: 95 % or more of the words outside overlapped speech get the right speaker (forced-alignment reference [F1]) | **Pass**: 99.7 % of 750 words, 4 of 4 speakers |
| 4. Languages | Polish: passed locally (2 VoxPopuli dialogs, 96 to 100 % of turns of 1 s or more right). Ukrainian and Russian: a 4-speaker recording from the user, turns of 1 s or more right in 95 % or more of the cases | Polish: **pass** on L4 too (99.6 % of 1,156 words). Ukrainian and Russian: open |
| 5. Reconnect | 5 forced drops in 1 session with `session=<id>`: the labels stay the same in 99 % or more of the frames | **Pass**: Polish dialog, 5 drops, `resumed` true 5 of 5, 99.6 % of words right over all connections |
| 6. File job and live session | The gate 7 test of research 16 with a session on `/v1/listen/speakers`: the file jobs finish, and the slowest live final is 1.5 s or less | **Fail, small**: the file jobs finished. 3 of 151 finals took 1.6 to 1.9 s, all while the file jobs ran |

## Evidence: local spike

Date: 2026-12-15. Laptop only (Apple M4 Pro, PyTorch 2.9.1 on the MPS GPU, float32), no cloud. The spike scripts are not in the repo.

Setup:

- Model: `nvidia/Nemotron-3-Diarization` (main, last change 2026-11-10) with `transformers 5.27.1` [N4]. Streaming mode `low_latency` (1.04 s) unless noted. The session took 100 ms PCM frames, as from the live route.
- Audio: 2 AMI test meetings, headset mix, 4 speakers each [F2]: ES2004a (1,049 s, 10 % overlap) and EN2002b (1,786 s, 17 % overlap).
- Reference: the forced-alignment RTTM files [F1], the reference of the model card. DER with a 10 ms frame scorer of our own, no collar, overlap included (not `pyannote.metrics`).
- "Speech only": the silence was cut out with the reference (a perfect VAD), as the Meetily sidecar sends only speech.
- Turn accuracy: the share of single-speaker turns whose strongest speaker channel is the right speaker.

| # | Fact | Test | Result |
|---|---|---|---|
| 1 | Streaming Nemotron is as good as offline | DER offline, streaming, streaming speech only | ES2004a: 9.4 %, 9.6 %, 8.8 %. EN2002b: 12.5 %, 13.3 %, 12.1 %. The model card gives 9.48 % at 1.04 s over 16 AMI meetings [N1] |
| 2 | Short turns get the right speaker | Turn accuracy, streaming, by turn length | ES2004a: 0.2 to 1 s 96 % of 185, 1 to 2 s 98 % of 83, 2 s or more 100 % of 99. EN2002b: 92 % of 411, 100 % of 134, 100 % of 173 |
| 3 | The model counts the speakers | Speakers found | 4 of 4 in both meetings |
| 4 | The step is short | Time per step (0.72 s of audio) | GPU: 44 ms median, 55 ms p95, real-time factor 0.063. CPU (10 threads): 98 ms. The 0.32 s mode: 43 ms per step, but 3 times more steps (real-time factor 0.185), and DER 0.3 points higher |
| 5 | A peek at the tail gives the final label | At the end of each speech run (75 runs, ES2004a), peek on a copy of the cache; compare with the label after more audio | 75 of 75 the same. Peek: 50 ms median |
| 6 | A new session changes the labels | Cut ES2004a in the middle; new session for the second half | 3 of 4 speakers got a new number |
| 7 | The same cache keeps the labels | Continue the second half with the cache of the first half | All 4 labels the same. Cache size 1.1 MB |
| 8 | The client cannot map the labels well | New session that starts with 15, 30 or 60 s of old audio; map old to new by overlap; 6 cuts per meeting | Same label on 71 %, 73 %, 96 % (ES2004a) and 64 %, 64 %, 89 % (EN2002b) of single-speaker frames. With 60 s, 1 cut per meeting had 33 to 34 % wrong frames |

Second run (same day). The spike scripts were throwaway and are not in the repo. Nemotron ran as in the first run. Pyannote ran with its `Pipeline` on each window. The test dialogs were made from VoxPopuli clips as described below. The turn accuracy now counts a turn with no detected speech as wrong, so the Nemotron short-turn values are a little lower than in the table above.

- Polish: 2 dialogs of 600 s, each with 4 real speakers from VoxPopuli [V1] (European Parliament speech, CC0), pauses of 0.2 to 0.8 s, about 35 % of turns cut to 0.5 to 1.5 s, no overlap.
- Pyannote online (option C of question 1): the moving window of the build idea, window 10 s, hop 2 s, local speakers matched to session centroids by cosine. Variants: window 20 s and 30 s, threshold 0.3 to 0.65, 1 or 2 s of speech for a new speaker.

| Audio | Backend | Wrong speaker (confusion) | Speakers found | Turns 0.2 to 1 s / 1 to 2 s / 2 s or more right | Step |
|---|---|---|---|---|---|
| ES2004a | Nemotron, streaming 1.04 s | 0.4 % | 4 of 4 | 91 % / 98 % / 100 % | 25 ms per 0.72 s |
| ES2004a | Pyannote, whole file | 5.5 % | 5 | 61 % / 93 % / 100 % | n/a |
| ES2004a | Pyannote online, best variant | 15.5 % | 4 | 50 % / 81 % / 87 % | 64 ms per 2 s |
| ES2004a | Pyannote online, window 20 s | 21.5 % | 5 | 45 % / 75 % / 81 % | 785 ms per 2 s |
| EN2002b | Nemotron, streaming 1.04 s | 1.3 % | 4 of 4 | 90 % / 98 % / 100 % | 45 ms per 0.72 s |
| EN2002b | Pyannote, whole file | 8.7 % | 4 | 55 % / 88 % / 98 % | n/a |
| Polish dialog 1 | Nemotron, streaming 1.04 s | 0.2 % | 4 of 4 | 95 % / 100 % / 100 % | 60 ms per 0.72 s (GPU shared with another run) |
| Polish dialog 2 | Nemotron, streaming 1.04 s | 0.3 % | 4 of 4 | 95 % / 96 % / 98 % | 88 ms per 0.72 s (GPU shared) |
| Polish dialog 1 | Pyannote, whole file | 2.9 % | 4 | 45 % / 65 % / 100 % | n/a |
| Polish dialog 1 | Pyannote online, best variant | 36.0 % | 4 | 15 % / 18 % / 65 % | 64 ms per 2 s |

- Pyannote marks the short pauses inside a turn as speech, but the forced-alignment reference does not. So Pyannote has a false alarm of 20 to 30 % on AMI, also offline. For live labels Whisper decides where the words are, so the confusion and the turn accuracy are the numbers that count.
- The Pyannote online result is for this simple method. A method with frame-level segmentation and constrained incremental clustering (as diart) can be better, but it is more own code (not measured).

Not measured: the L4 GPU, a second session and Whisper on the same GPU, Ukrainian and Russian (no free test set with speaker ids found), more than 4 speakers, and the word labels through `join()` (the spike scored frames and turns, not Whisper words).

Clean-up: none needed. The test audio is in `/tmp` on the laptop, not in the repo.

## Evidence: wrong-name gate

Date: 2026-12-15. Laptop only (Apple M4 Pro), no cloud, no cost. The script was throwaway and is not in the repo.

Setup:

- Audio: 2 Polish dialogs of about 600 s from the VoxPopuli test split [V1], 4 speakers each, pauses of 0.2 to 0.8 s, 35 % of turns cut to 0.5 to 1.5 s.
- Library: 24 speakers, 3 samples each: the 4 real speakers of the dialog (samples from utterances that are not in the dialog) and 20 other VoxPopuli speakers.
- Engine: the repo `SpeakerSession` and `LiveNames` with the real Nemotron 3 Diarization (MPS) and the real Pyannote community-1 embedding (CPU). The ASR was faked: 1 word per 0.5 s of each turn. A final came 0.3 s after each turn.
- Score: each diarizer number maps to the true speaker of most of its words. A wrong name is any `SpeakerMatch` to another library speaker, also for a short time.

| Minimum speech | Dialog 1 | Dialog 2 | Result |
|---|---|---|---|
| 5 s | 0 wrong names, 4 of 4 named (first name after 11 s) | 1 wrong name: speaker 1 got the name of another real speaker from 11 s to 81 s. 4 of 4 named in the end | Fail |
| 10 s | 0 wrong names, 4 of 4 named (first name after 28 s) | 0 wrong names, 4 of 4 named (first name after 48 s) | **Pass** |

- Similarity of the right matches: 0.76 to 0.95. No speaker of the 20 others was matched.
- The engine uses 10 s (`MIN_SPEECH` in `whisper_engine/live_names.py`). Names come later: 28 to 150 s after the start in these dialogs.

Not measured: Ukrainian and Russian, a library of 100 speakers, real Whisper words, samples recorded in another room or with another microphone.

## Evidence: L4 spike

Date: 2026-12-15. Image `0.3.0` on Modal (1 L4), through the API Gateway and the CORS proxy with the gateway key. Driver: a throwaway version of `spike/listen_client.py` that also scored the word speakers against the reference RTTM (best one-to-one map of the numbers, words in overlapped speech skipped). The 3 runs below started at the same time on 1 warm container.

| Run | Audio | Result |
|---|---|---|
| Live with speakers, gate 3 | AMI ES2004a, first 600 s, 4 speakers, forced-alignment reference | 750 words scored (outside overlap): 99.7 % right speaker. 4 speakers found. Commit to final: p50 0.67 s, p90 1.03 s, max 1.90 s (151 finals) |
| Live with speakers, gate 6 | Polish dialog 1 (600 s, 4 speakers), 5 forced drops, `session` sent again | Reconnect to ready 0.52 to 0.80 s. `resumed` true on 5 of 5 reconnects. 1,156 words scored: 99.6 % right speaker over all 6 connections. 4 speakers found |
| 3 file jobs, back to back | AMI EN2002b, 720 s WAV (23 MB), `POST /v1/audio/transcriptions` with `diarize=true` | All 3 `200` in 73 s, 93 s and 82 s. 4 speakers each |

- The live finals were slower while the file jobs ran (first about 4 min): 15 of the first 70 finals took more than 1 s, and 3 of the next 81. All 3 finals above 1.5 s came in that time.
- The local e2e test (the same `SpeakerSession` with the real model on MPS, reference words as ASR, ES2004a) gave 95.2 % right on words without overlap and 78 % on all words. A resume at 500 s gave the same result. The L4 result is higher, because Whisper gives fewer words in overlapped speech and the scorer skips words in overlap.
- Cost: about 15 min of L4 container time, about $0.35.

Not measured: the diarizer step time on L4 (no timer in the engine), 2 live sessions with speakers at the same time, Ukrainian and Russian, more than 4 speakers, a 1 hour session.

## Sources

- [N1] Nemotron 3 Diarization model card: https://huggingface.co/nvidia/Nemotron-3-Diarization
- [N2] Nemotron 3 Diarization, ASR integration guide: https://huggingface.co/nvidia/Nemotron-3-Diarization/blob/main/ASR_INTEGRATION_GUIDE.md
- [N3] Nemotron 3 Diarization paper (arXiv 2611.12246): https://arxiv.org/abs/2611.12246
- [N4] Transformers docs, Nemotron 3 Diarization: https://huggingface.co/docs/transformers/main/en/model_doc/nemotron3_diarization
- [N5] Streaming Sortformer 4spk v2.1 model card: https://huggingface.co/nvidia/diar_streaming_sortformer_4spk-v2.1
- [N6] Streaming Sortformer paper (arXiv 2507.18446): https://arxiv.org/abs/2507.18446
- [P1] Pyannote speaker-diarization-community-1: https://huggingface.co/pyannote/speaker-diarization-community-1
- [P2] pyannoteAI streaming (hosted): https://docs.pyannote.ai/tutorials/streaming-real-time
- [D1] diart: https://github.com/juanmc2005/diart
- [D2] diart dependencies (setup.cfg): https://raw.githubusercontent.com/juanmc2005/diart/main/setup.cfg
- [L1] LS-EEND paper (arXiv 2410.06670): https://arxiv.org/abs/2410.06670
- [L2] LS-EEND code (FS-EEND repo): https://github.com/Audio-WestlakeU/FS-EEND
- [G1] Deepgram diarization: https://developers.deepgram.com/docs/diarization
- [G2] Deepgram live streaming reference: https://developers.deepgram.com/reference/speech-to-text/listen-streaming
- [F1] AMI forced-alignment RTTM files: https://github.com/nttcslab-sp/diar-forced-alignment
- [F2] AMI Meeting Corpus: https://groups.inf.ed.ac.uk/ami/corpus/
- [V1] VoxPopuli on Hugging Face (Polish test split, speaker ids): https://huggingface.co/datasets/facebook/voxpopuli
