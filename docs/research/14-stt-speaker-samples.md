# Research: Speaker samples for STT-A (known speakers)

Date: 2026-11-28. Card: "Improve STT + Speakers recognition".

## Goal

STT-A sometimes gives a word to the wrong speaker. The user wants to fix this with speaker samples:

1. In a transcript, the user selects a turn and clicks "Save as speaker sample".
2. A global STT page "Speakers" lists each known speaker and the samples. The user can play and remove a sample.
3. Each new transcription uses the samples. The known speakers get their names, and fewer turns get the wrong speaker.

## Current state

- `speech_engine/models.py` calls the Pyannote pipeline `speaker-diarization-community-1` (pyannote.audio 4.1.1) with `max_speakers=8` and no other hint.
- `speech_engine/pipeline.py` uses `exclusive_speaker_diarization` (1 speaker at a time). `logic.make_turns` drops segments shorter than 0.2 s and joins segments of the same speaker with a gap of 1 s or less.
- Qwen3-ASR transcribes each turn. Each word gets the speaker of its turn.
- `logic.label_speakers` names the clusters `spk_1`, `spk_2` in the order of their first turn. The labels are new for each file and each version. The user can type names per version (`versions/<id>.names.json`), but these names do not go to other files.
- The pipeline output also has `speaker_embeddings`: 1 vector for each speaker, in the order of `speaker_diarization.labels()`. The engine does not use it today.

## Why speakers go wrong

Pyannote works in 3 steps: segmentation (who speaks in each 10 s window), 1 embedding for each (window, local speaker), and clustering of the embeddings. Community-1 uses VBx clustering with a PLDA model.

| Error | What happens | Can samples help? |
|---|---|---|
| Split | 1 person gets 2 labels (`spk_1` and `spk_3`), for example after a change of microphone or tone | Yes. Both clusters are near the same known speaker, so they can be joined |
| Merge | 2 similar voices get 1 label | Partly. Samples of both persons let the engine give each turn to the nearer person |
| Wrong turn | 1 turn gets the label of the other speaker, often a short reply or an overlap | Yes, for turns of 1.5 s or more. Short turns have a weak embedding |
| No persistent names | `spk_1` is a different person in each file | Yes. This is the main gain for the user |
| Turn too coarse | A short reply inside a long turn of the other speaker. The exclusive output and `MERGE_GAP` hide it | No. This is a segmentation limit |

Note: the code has no evidence yet on which error is the most frequent. The Evaluation tab (DER, cpWER against a reference) can measure it. See "What to check before implementation".

## The options

| Option | How it works | Fixes | Cost and risk |
|---|---|---|---|
| A. Name clusters (identification) | After Pyannote, compare each cluster embedding (`speaker_embeddings`) with the mean embedding of each known speaker (cosine). Give the known name to the best match above a threshold. 1 known speaker gets at most 1 cluster (Hungarian assignment, `scipy.optimize.linear_sum_assignment`) | Persistent names | Small: about 40 lines in the engine, no new model. Clustering errors stay |
| B. A, plus join and reassign | Like A, but 2 clusters that both match the same known speaker are joined. Then each turn of 1.5 s or more gets its own embedding. If the turn is clearly nearer another known speaker (margin), it moves to that speaker | Split, wrong turn, part of merge | Medium: 1 embedding call for each turn (about 10 ms on the GPU). A threshold and a margin to tune |
| C. Seed the clustering | Put the known speaker centroids into the VBx step, so Pyannote assigns each window to a known speaker or a new one | All clustering errors, in the best place | Large: a subclass of `VBxClustering` and changes to private pyannote code. Breaks on a pyannote upgrade |
| D. Speaker count hint | Send `num_speakers` or `min_speakers` from the UI (for example "3 speakers") | Split and merge, when the count is known | Very small. Pyannote already supports it (`num_speakers`, `min_speakers`, `max_speakers`) |
| E. pyannoteAI Precision-2 + voiceprints | Paid cloud API: `/voiceprint` makes a voiceprint from a clip of 30 s or less; `/identify` diarizes and matches with `matching.threshold` (0 to 100) and `matching.exclusive` | All, with a better diarization model | Audio leaves GCP. Paid per hour of audio. A second platform to keep. pyannoteAI does not store voiceprints: we keep them |
| F. Fine-tune Pyannote on own references | Train the segmentation model on files with a reference | Domain errors | Needs hours of labelled audio. Out of scope now |

### Facts checked in the pyannote.audio 4.1.1 source

- `DiarizeOutput.speaker_embeddings` is a `(num_speakers, dimension)` array "sorted in speaker_diarization.labels() order".
- The VBx centroids are a weighted mean of the raw embeddings (`W.T @ train_embeddings`), not of the PLDA features. So a centroid and the embedding of a sample clip are in the same space. A cosine compare is valid.
- The pipeline has its embedding model as `pipeline._embedding` (`PretrainedSpeakerEmbedding`, metric `cosine`). A call with a `(batch, 1, samples)` waveform at 16 kHz gives 1 vector for each clip. This is a private attribute: pin the version and add a test.
- `apply()` accepts `num_speakers`, `min_speakers` and `max_speakers`.

## Recommended shape

Option B, built in 2 steps, plus option D. Option E stays a later benchmark on the Evaluation page, not a part of this card.

1. Step 1 (option A + D): the library, the UI and the names. The engine names clusters with the samples. The UI can send a speaker count.
2. Step 2 (option B): join and reassign in the engine, after the Evaluation scores show that step 1 alone is not enough.

### Where the embeddings come from

The engine computes the sample embeddings in the same call as the transcription. The STT API service stores only the audio clips.

- Why: a "Save as speaker sample" click then needs no GPU (a cold start takes 2 to 7 minutes and costs money).
- Why: each embedding always comes from the same model as the clusters. A change of the diarization model needs no new library.
- Cost: the engine downloads and embeds every sample at each call. 20 speakers with 3 clips of 10 s each is 60 short clips: about 1 s of extra work. Shortcut: if this gets slow, cache the vectors in the STT API service per `setup.diarization`.

### Matching rules (engine)

1. For each known speaker: embed each clip, normalize each vector, take the mean. This is the speaker centroid.
2. Normalize each cluster vector from `speaker_embeddings`.
3. Compute the cosine similarity matrix (clusters x known speakers).
4. Hungarian assignment. Keep a pair only above the threshold (start value 0.5, tune it on the Evaluation files).
5. A matched cluster gets the label `known:<speaker_id>`. An unmatched cluster keeps `spk_<n>`.
6. Step 2 only: join clusters that match the same known speaker above the threshold. Then reassign turns of 1.5 s or more by margin (start value 0.1).

### Sample rules

- 1 speaker only, no overlap, no music. The UI cannot check this, so it shows the clip for a listen before the save.
- Length 3 s to 30 s. Shorter clips give weak embeddings. pyannoteAI also limits a voiceprint clip to 30 s.
- At most 5 samples for each speaker. More clips of different files (other microphones, other days) help more than more clips of 1 file.

## Storage (STT API service, the existing audio bucket)

A new prefix next to `files/`, in `gs://<project_id>-stt-audio/`:

```text
speakers/<speaker_id>/meta.json                   name, created
speakers/<speaker_id>/samples/<sample_id>.wav     16 kHz mono clip, cut from the file audio
speakers/<speaker_id>/samples/<sample_id>.json    source file id, version id, start, end, created
```

- The clip is a copy, so a sample stays when the user deletes the source file.
- The STT API service has no ffmpeg today, and it must not decode large files. Two ways to cut the clip:
  - The browser cuts it: the UI already plays the file audio. It decodes the range with the Web Audio API and uploads a WAV with a signed PUT, as `POST /v1beta/uploads` does. No new server code for audio.
  - The engine cuts it: needs a GPU call. Rejected for the cost and cold start.

## API (STT API service, `stt_api/routes.py`)

| Route | Body | Answer |
|---|---|---|
| `GET /v1beta/speakers` | | All speakers with their samples (no audio) |
| `POST /v1beta/speakers` | `{"name": "Alice"}` | `201` with the new speaker |
| `PUT /v1beta/speakers/<id>` | `{"name": "Alice B."}` | Rename |
| `DELETE /v1beta/speakers/<id>` | | The speaker and all samples |
| `POST /v1beta/speakers/<id>/samples` | `{"file_id", "version_id", "start", "end"}` | `201` with a signed PUT URL for the WAV clip |
| `GET /v1beta/speakers/<id>/samples/<sample_id>/audio` | | Signed GET URL (playback) |
| `DELETE /v1beta/speakers/<id>/samples/<sample_id>` | | Remove 1 sample |

`POST /v1beta/files/<id>/transcribe` gets a new body field `"speakers": true` (default true when the library has speakers). The service then adds signed GET URLs of all samples to the GPU request:

```json
"transcription_config": {
  "mode": {"type": "verbatim", "diarization_mode": "speaker"},
  "known_speakers": [{"id": "<speaker_id>", "samples": ["https://storage.googleapis.com/..."]}],
  "num_speakers": 3
}
```

- `known_speakers` and `num_speakers` are extensions of the Gemini contract. `logic.parse_request` checks them with the same bucket allow-list as the audio URI.
- The answer uses the speaker id as the label (`"speaker": "known:<speaker_id>"`). The UI shows the current name from the library. So a rename in the library changes old versions too.
- The version stores which samples it used (`settings.known_speakers`: speaker ids and sample ids), so the Evaluation page can compare runs with and without samples.

## UI (`ui/src/panels/stt/`)

- `Transcript.tsx`: a "Save as speaker sample" action on each turn (next to ▶). It opens a small dialog: pick a known speaker or type a new name, trim the start and end (default: the turn, cut to 30 s), listen, save.
- The existing per-file "Speakers" tab (reference speakers and version names) stays. Its name collides with the new page. Proposal: name the new page "Speaker library", or rename the tab.
- New global page "Speaker library" (a top level view, as "All files"): 1 row for each speaker with the name (editable), the number of samples, and for each sample ▶, the source file, the length and 🗑. Delete a speaker with a confirm (the `Confirm.tsx` pattern).
- `History.tsx` (the new-run form, `NewRun`): a check box "Use speaker library" and an optional "Number of speakers".
- `mock-server.mjs`: the new routes, so the `verify-ui` skill can test the UI without GCP.

## Privacy

A voice sample is biometric data (GDPR article 9). The samples stay in the private audio bucket, behind the API key, as the audio files do. Delete removes the clip and its JSON. No vector leaves GCP, unless option E is chosen later.

## Decisions (user, 2026-11-28)

Options A and B together; the browser cuts the clip; the page is "Speaker library"; the library is on by default and must work with 20+ speakers; no pyannoteAI (own build). The design is [`../specs/2026-11-28-stt-speaker-library-design.md`](../specs/2026-11-28-stt-speaker-library-design.md).

## Open decisions for the user (answered above)

1. Scope of step 1: A + D only, or A + B at once? Recommended: A + D first, then B when the Evaluation scores show the remaining errors.
2. Where the clip is cut: in the browser (recommended, no GPU) or in the engine.
3. Name of the new page: "Speaker library" (recommended), or rename the per-file "Speakers" tab.
4. Use the library by default in each transcription? Recommended: yes, with a check box to turn it off.
5. Try pyannoteAI Precision-2 as a benchmark platform later? Recommended: a separate card, only if B is not enough.

## What to check before implementation

1. Measure the current errors: run 3 to 5 files with a reference on the Evaluation page. Count split, merge and wrong-turn errors from the DER parts and the speaker mapping.
2. On the GPU, check that `pipeline._embedding` gives vectors of the same size as `speaker_embeddings` (256 for WeSpeaker ResNet34) and that a clip of the same person gives a cosine above 0.5.
3. Tune the threshold on the files of step 1. Log the similarity matrix (no audio) for each call during the tuning.
4. Check the extra time of the sample download on Runpod (signed URLs from Europe to `us-central1`).

## Sources

- pyannote.audio 4.1.1 source: [`pipelines/speaker_diarization.py`](https://github.com/pyannote/pyannote-audio/blob/4.1.1/src/pyannote/audio/pipelines/speaker_diarization.py) (`DiarizeOutput`, `apply`) and [`pipelines/clustering.py`](https://github.com/pyannote/pyannote-audio/blob/4.1.1/src/pyannote/audio/pipelines/clustering.py) (`VBxClustering`).
- [pyannote speaker verification tutorial](https://github.com/pyannote/pyannote-audio/blob/4.0.7/tutorials/speaker_verification.ipynb) (`PretrainedSpeakerEmbedding`, cosine distance).
- [pyannote/speaker-diarization-community-1](https://huggingface.co/pyannote/speaker-diarization-community-1) model card.
- pyannoteAI: [identification with voiceprints](https://docs.pyannote.ai/tutorials/identification-with-voiceprints), [identify API](https://docs.pyannote.ai/api-reference/identify), [blog: speaker identification for recurring meetings](https://www.pyannote.ai/blog/speaker-identification-system-recurring-meetings).
- Nearest-centroid enrollment: [Compositional embedding models for speaker identification and diarization](https://arxiv.org/pdf/2010.11803), [Speaker diarization with LSTM](https://arxiv.org/pdf/1710.10468).
- Earlier research in this repo: [`06-stt-diarization.md`](06-stt-diarization.md).
