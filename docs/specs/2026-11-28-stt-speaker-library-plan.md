# STT-A speaker library: plan

Design: [`2026-11-28-stt-speaker-library-design.md`](2026-11-28-stt-speaker-library-design.md).

## Code (done on the card branch)

1. Speech engine: `speakers.py` (matching rules), `logic.py` (`known_speakers`, `embedding_model`, `num_speakers`), `pipeline.py` (`_identify`), `models.py` (`diarize` returns the cluster embeddings, `embed`). Tests: `tests/test_speakers.py`, `tests/test_main.py`, `tests/test_logic.py`.
2. STT API service: `speakers.py` (routes, library list, embedding cache), `routes.py` and `files.py` (the library in `transcribe`), `server.py` (`DIARIZATION`). Tests: `tests/test_library.py`.
3. Terraform: `local.diarization_model`, env `DIARIZATION`, the IAM condition for `speakers/`, the bucket CORS `GET` in `infra/core`. Image tags 0.2.7 and 0.5.0.
4. UI: `SampleDialog.tsx`, `SpeakerLibrary.tsx`, the ＋ of a turn in `Transcript.tsx`, the New run options in `History.tsx`, `index.tsx`, `mock-server.mjs`. Tests: `ui/src/speakers.test.ts`.

## Deploy (when the user asks; real GCP)

1. Apply `infra/core` (bucket CORS).
2. Follow "Update an existing deployment" in `deployments/stt-a-qwen3-asr-diar/README.md` (build both images, undeploy, apply, deploy, `ui-deploy.py`).
3. Save 2 samples for each of 2 speakers from different files, then run a file with a reference with and without the library. Compare cpWER and DER on the Evaluation page, and read `speaker_match` for the cosines.
4. Tune `THRESHOLD`, `MARGIN`, `JOIN` and `TURN_MARGIN` in `speech_engine/speakers.py` from these numbers.
