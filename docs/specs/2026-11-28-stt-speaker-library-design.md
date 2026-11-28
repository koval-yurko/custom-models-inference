# STT-A speaker library: design

Date: 2026-11-28. Card: "Improve STT + Speakers recognition". Research: [`../research/14-stt-speaker-samples.md`](../research/14-stt-speaker-samples.md). Plan: [`2026-11-28-stt-speaker-library-plan.md`](2026-11-28-stt-speaker-library-plan.md).

## Goal

Fewer speaker errors and stable speaker names across files, from voice samples that the user saves.

## Decisions (user, 2026-11-28)

| Topic | Decision | Rejected |
|---|---|---|
| Scope | Options A and B of the research together: name the clusters, join split clusters, move single turns | A only first |
| Where the clip is cut | In the browser (Web Audio, 16 kHz mono WAV), so a save needs no GPU | In the GPU service (cold start, cost) |
| Page name | "Speaker library", a top level view like "All files". The per-file "Speakers" tab stays | Rename the per-file tab |
| Default | Every run with speakers uses the library. A big library (20+ speakers) must work | Off by default |
| Cloud API | No pyannoteAI. We build our own | pyannoteAI Precision-2 with voiceprints |

## Data flow

```mermaid
sequenceDiagram
    participant UI as Test UI
    participant API as STT API (Cloud Run)
    participant GCS as Audio bucket
    participant GPU as Speech engine (GPU)
    UI->>API: POST /v1beta/speakers/<id>/samples
    API-->>UI: signed PUT URL
    UI->>GCS: PUT WAV clip (cut in the browser)
    UI->>API: POST /v1beta/files/<id>/transcribe
    API->>GCS: 1 list of speakers/ (metadata only)
    API->>GPU: known_speakers: cached embedding or signed URL per sample
    GPU-->>API: transcript + speaker_match (+ new sample embeddings)
    API->>GCS: cache the new embeddings in the sample metadata
```

## Storage

`gs://<project_id>-stt-audio/speakers/<id>/`: `meta.json` (name in the object metadata), `samples/<sample_id>.wav` (the clip) and `samples/<sample_id>.json` (file, version, range; the same fields and the cached embedding `emb` with its `emb_model` in the object metadata). The list of the library reads only metadata: 1 call, also for a big library. The IAM condition of the STT API service allows replace and delete under `files/` and `speakers/`. The bucket CORS allows `GET`, so the browser can read the file audio.

## Matching (GPU service, `speech_engine/speakers.py`)

1. Embeddings: the WeSpeaker model inside the Pyannote pipeline (`pipeline._embedding`, private API of pyannote.audio 4.1.1). The cluster centroids (`DiarizeOutput.speaker_embeddings`) are a mean of the same raw embeddings, so the cosine is valid.
2. Known speaker centroid: the normalized mean of its normalized sample embeddings.
3. One to one, greedy best first: cosine at least `THRESHOLD` 0.5 and at least `MARGIN` 0.05 above the next known speaker.
4. Join: a cluster left over joins its nearest known speaker if that speaker has a cluster and the cosine is at least `JOIN` 0.6.
5. Turns of `TURN_MIN` 1.5 s or more (first 20 s) get an embedding. A turn moves to the nearest speaker of this file if it is `TURN_MARGIN` 0.1 nearer than its current speaker. The candidates are only the speakers of this file, not the whole library. A matched known speaker uses the vectors of its clusters in this file, not its library centroid, because voices of 1 recording match better.
6. A known speaker gets the label `known:<speaker id>`. The other clusters keep `spk_<n>`. The UI shows the library name, or "deleted speaker".

A sample that fails to download or decode is skipped and listed in `failed_samples`. The STT API service tags a new cached embedding with the diarization model in the `setup` of the GPU answer, because the Vertex AI deploy can run after the apply. A failed cache write is logged and does not stop the save of the version. A cached embedding of another `embedding_model` is rejected with HTTP 400.

## A big library (20+ speakers)

- Cost: cached embeddings go in the request, so only new samples are signed, downloaded and embedded. The list is 1 GCS call.
- Accuracy: more candidates give more near ties. The margin rule gives no name in a near tie. The New run box can pick the speakers of the file (a subset).
- Limits: 100 speakers per run, 10 samples per speaker (both services check them).

## Out of scope

- Threshold tuning on real files (the values are start values; `speaker_match` logs the cosines).
- A per-file speaker count from the reference.
- pyannoteAI and fine-tuning of Pyannote.
