# STT-B: Whisper large-v3-turbo with speakers, on Modal

Speech to text with a speaker for each word: faster-whisper (Whisper large-v3-turbo, `float16`) and Pyannote `speaker-diarization-community-1` in 1 own FastAPI image on 1 L4. Design: [`docs/specs/2026-11-28-stt-b-design.md`](../../docs/specs/2026-11-28-stt-b-design.md). Plan: [`docs/specs/2026-11-28-stt-b-plan.md`](../../docs/specs/2026-11-28-stt-b-plan.md). Research: [`docs/research/13-stt-b-whisper-turbo.md`](../../docs/research/13-stt-b-whisper-turbo.md).

- Pipeline: Whisper transcribes the whole file with word times (optional VAD). Pyannote finds the speaker turns. Each word gets the speaker of the turn with the most overlap. Speakers per word work in all 99 Whisper languages. The speaker library of STT-A (`known_speakers`, `num_speakers`) works too: the STT-A code names the Pyannote clusters before the join.
- The image holds the STT-A package `speech_engine` too. STT-B uses its request checks, the audio URI allow-list, the answer shape and the HTTP app (`create_app`). So both models answer the same contract.
- Platforms (`deploy.yaml`): only `modal` serves. `vertex` has `serve: false` since 2026-12-06 (the endpoint stays, no model is deployed). `runpod` has `serve: false` (a template only, no volume). All scale to 0: max 1 replica, idle time 300 s.
- Weights: Whisper is in the image (`/opt/whisper`, `dropbox-dash/faster-whisper-large-v3-turbo` at a pinned commit, MIT). Pyannote is the STT-A copy: `gs://<project_id>-models/stt-a-qwen3-asr-diar/pyannote/` on Vertex AI (`AIP_STORAGE_URI`), the Modal Volume `stt-a-weights` on Modal.
- Clients: the STT tab of the test UI and the STT-A STT API service (`transcribe` with `"model": "stt-b"`), so the files, versions, scores and the compare page are shared with STT-A. STT-B has no own UI tab. Its own gateway `stt-b-whisper-turbo-fastapi` is for direct calls and the `/predict` example.

## Code layout

```
deployments/stt-b-whisper-turbo-fastapi/
  *.tf, deploy.yaml, tests/          Terraform: model facade (Modal, Vertex AI, Runpod, gateway, CORS proxy), alerts
  services/whisper_engine/
    whisper_engine/main.py           starts the STT-A app with the STT-B pipeline, the Whisper language codes and /v1/listen
    whisper_engine/live.py           live commit policy: partials, finals, LocalAgreement-2, Deepgram-shaped Results
    whisper_engine/listen.py         the live WebSocket route /v1/listen (live decodes outside the file lock)
    whisper_engine/speakers_live.py  live speakers: a speaker per word, the session resume store (/v1/listen/speakers)
    whisper_engine/nemotron.py       the streaming diarizer Nemotron 3 Diarization (Transformers, in the image)
    whisper_engine/priority.py       live first: a file job waits at its next Whisper window or Pyannote batch while a live decode runs
    whisper_engine/pipeline.py       decode, Whisper, Pyannote, join; timings per step
    whisper_engine/logic.py          pure rules: the join of words and turns, the language codes
    whisper_engine/models.py         the real models (faster-whisper, Pyannote); needs the GPU
    tests/, Dockerfile, cloudbuild.yaml, requirements.txt
  tools/                             live test client (/v1/listen, gateway or local Mac); not in the image
```

Tests: `cd services/whisper_engine && uv run --with fastapi --with httpx --with numpy --with python-multipart python -m unittest discover -s tests -t .` (`tests/__init__.py` puts the STT-A package on the path). `./scripts/check.py` runs `test_logic` and skips `test_main` without FastAPI and `test_live` without NumPy.

| Route | Body | Answer |
|---|---|---|
| `GET /health` (private) | - | `200` when the models are loaded, `503` while they load |
| `POST /v1beta/interactions` | The STT-A body (Gemini Interactions). Extra: `transcription_config.vad` (bool) | `output_text`, `word_info` annotations with `speaker`, `language`, `audio_seconds`, `timings` (`decode`, `asr`, `diarize`, `join` in seconds), `setup` |
| `POST /v1/audio/transcriptions` | OpenAI multipart form: `file` (at most 25 MB), `model`, `language`?, `response_format` (`json` or `verbose_json`), `timestamp_granularities[]`?, `diarize`? (extension) | `text`, `language` (Whisper code), `duration`, `segments[]` (`start`, `end`, `text`; `speaker` with `diarize=true`) |
| `WebSocket /v1/listen` | Query `language` (a Whisper code or `multi`, the default), `interim_results`, `encoding=linear16`, `sample_rate=16000`, `channels=1`. Binary frames: 16-bit PCM. Text frames: `Finalize`, `CloseStream`, `KeepAlive` | `Status ready`, Deepgram-shaped `Results` (partials and finals with word times), `Metadata`, `Reconnect` at 3,540 s. Close codes: 4400 bad parameters, 1013 models loading, 1000 after `CloseStream`. URL: `wss://<gateway host>/v1/listen` or `/modal/v1/listen`, with the API key as `x-api-key`, `Authorization: Bearer` or `Authorization: Token`. The CORS proxy checks the key and adds the Modal token. The gateway closes a connection at 3,600 s. Swagger UI shows it (contract `infra/api/live-listen.yaml`). Live first: a file job waits while a live decode runs. Design: [`docs/specs/2026-12-07-stt-b-live-mode-design.md`](../../docs/specs/2026-12-07-stt-b-live-mode-design.md) |
| `WebSocket /v1/listen/speakers` | The query of `/v1/listen`, plus `session=<id>` to continue a session | The messages of `/v1/listen`, plus `speaker` (an integer from 0) on each word. `Status` has `session` and `resumed`. A new connection with the same `session` within 10 min keeps the speaker numbers. Speakers: Nemotron 3 Diarization (up to 8), on the same GPU. Contract: `infra/api/live-listen.yaml`. Research: [`docs/research/17-stt-b-live-speakers.md`](../../docs/research/17-stt-b-live-speakers.md) |
| `POST /predict` | `{"instances": [{"audio_uri": "gs://<project_id>-stt-audio/...", "language"?: "en"}], "parameters": {"diarization"?: true, "vad"?: false, "word_timestamps"?: true}}` | `{"predictions": [<the /v1beta/interactions answer>]}` |

Limits: 1 instance per request, 2 hours of audio per request (30 minutes before image `0.2.5`; longer: [Long recordings in chunks](#long-recordings-in-chunks)), 8 speakers. `audio_uri` and `file_uri` must be in the bucket `<project_id>-stt-audio` (`gs://` or a signed `https://storage.googleapis.com/` URL). A `gs://` path works only on Vertex AI: Modal and Runpod have no GCP credentials, so they need a signed URL.

Vertex AI routes: the model uses `invokeRoutePrefix = "/*"`, so the gateway path `/vertex/predict` calls `<endpoint>/invoke/predict`. A native `:predict` call is not possible together with the invoke routes. Vertex AI rejected a model upload with both fields on 2026-11-30: "Only one of predict route and invoke route prefix can be used right now. This limitation will be lifted at GA of the invoke method."

## Deploy

Run the commands from the repo root. Do `infra/core` first: it makes the gateway API `stt-b-whisper-turbo-fastapi`. STT-A must be applied (this root reads the STT API service account `stt-a-qwen3-asr-diar-api`), and the STT-A Pyannote weights must be in GCS and on the Modal Volume (STT-A README, steps 0, 2 and 6).

1. Sync the HCP workspace `custom-models-stt-b-whisper-turbo-fastapi` and apply core. Check the L4 quota.
   ```sh
   ./scripts/hcp-sync.py
   cd infra/core && terraform init && terraform apply && cd ../..
   ./scripts/preflight.py --weights stt-a-qwen3-asr-diar/pyannote --l4
   ```
2. Build the image with Cloud Build. The context is `deployments/`, because the image also holds the STT-A package. The tag must be the same as `image_tag` in `variables.tf`.
   ```sh
   gcloud builds submit deployments \
     --config=deployments/stt-b-whisper-turbo-fastapi/services/whisper_engine/cloudbuild.yaml \
     --substitutions=_REGION=$GCP_REGION,_TAG=0.3.2 --region=$GCP_REGION
   ```
   The build fails early when CTranslate2 cannot find a CUDA or cuDNN library (Dockerfile, `ldd` check).
3. Check, then apply.
   ```sh
   ./scripts/check.py deployments/stt-b-whisper-turbo-fastapi
   cd deployments/stt-b-whisper-turbo-fastapi && terraform init && terraform apply && cd ../..
   ```
4. Deploy the Modal app. To serve on Vertex AI again, set `serve: true` for `vertex` in `deploy.yaml`, apply, then run `./scripts/deploy.py deploy deployments/stt-b-whisper-turbo-fastapi --platform vertex` (up to 45 minutes).
   ```sh
   ./scripts/deploy.py deploy deployments/stt-b-whisper-turbo-fastapi --platform modal
   ```
5. Give the gateway streaming. The WebSocket `/v1/listen` needs it (deadline 3600 s). The script does nothing when the gateway already streams. A gateway without streaming rejects a deadline above 600 s, so on such a gateway the apply of step 3 makes the new API config and then fails at the gateway update ("exceeds the maximum of 600 seconds"). Then run the script: it makes the streaming gateway with the new API config. Apply again: it only removes the old API config. The gateway URL changes: run `./scripts/ui-deploy.py` and give the new URL to the clients (Meetily).
   ```sh
   ./scripts/gateway-streaming.py deployments/stt-b-whisper-turbo-fastapi --yes
   cd deployments/stt-b-whisper-turbo-fastapi && terraform apply && cd ../..
   ./scripts/ui-deploy.py
   ```
6. Connect STT-B to the STT-A files flow: set `models: [stt-b]` in `deployments/stt-a-qwen3-asr-diar/deploy.yaml`, then follow the STT-A README, "Update an existing deployment" (engine image `0.2.8`, STT API image `0.6.1`). Apply STT-A before STT-B: the STT-B gateway routes the files paths to the STT-A STT API service. Then `./scripts/ui-deploy.py`.

## UI page

STT-B has its own tab "STT-B Whisper turbo + speakers" (`output "ui"`). It uses the same STT panel as STT-A. The files paths of the STT-B gateway (`deployments/stt-a-qwen3-asr-diar/files_paths.yaml`) go to the STT-A STT API service, so both tabs show the same files and the same speaker library. Each run on this tab uses `"model": "stt-b"`. The `Wake up` button calls `GET <gateway>/<platform>/health` and starts STT-B only. The STT-A tab runs only STT-A.

## Test

A GPU call starts a replica: Modal L4 about $0.80 per hour. A replica stops 300 s after the last call.

Modal, with a signed URL from the STT-A STT API (it lasts 900 s):

```sh
KEY=$(cd infra/core && direnv exec . terraform output -raw api_key)
GW=$(cd deployments/stt-b-whisper-turbo-fastapi && direnv exec . terraform output -raw gateway_url)
GWA=$(cd deployments/stt-a-qwen3-asr-diar && direnv exec . terraform output -raw gateway_url)
URL=$(curl -sS "$GWA/v1beta/files/<file id>/audio" -H "x-api-key: $KEY" | python3 -c "import json,sys; print(json.load(sys.stdin)['url'])")
curl -sS -X POST "$GW/modal/predict" -H "x-api-key: $KEY" -H "Content-Type: application/json" \
  -d '{"instances": [{"audio_uri": "'"$URL"'"}], "parameters": {"vad": true}}'
```

Expected: `predictions[0].output_text`, and `word_info` annotations with `speaker` (`spk_1`, `spk_2`). A `429` means a cold start: retry after 30 s.

OpenAI file transcription (`POST /v1/audio/transcriptions`, the Meetily batch STT contract): a multipart form, Bearer key, segments with times. Wake the model first: a cold start takes longer than the 120 s that Meetily waits. A 10-minute 16 kHz mono WAV is 19.2 MB (the limit is 25 MB). Add `-F diarize=true` for a `speaker` on each segment.

```sh
ffmpeg -y -loglevel error -i /tmp/two.wav -ar 16000 -ac 1 /tmp/two-16k.wav
until [ "$(curl -s -o /dev/null -w '%{http_code}' "$GW/modal/health" -H "x-api-key: $KEY")" = 200 ]; do sleep 30; done
curl -sS "$GW/modal/v1/audio/transcriptions" -H "Authorization: Bearer $KEY" -F file=@/tmp/two-16k.wav \
  -F model=whisper-turbo -F response_format=verbose_json -F 'timestamp_granularities[]=segment' | python3 -m json.tool | head -30
GW=$GW KEY=$KEY uv run --with openai python - <<'PY'
import os, openai
c = openai.OpenAI(api_key=os.environ["KEY"], base_url=os.environ["GW"] + "/modal/v1", timeout=300)
r = c.audio.transcriptions.create(model="whisper-turbo", file=open("/tmp/two-16k.wav", "rb"),
                                  response_format="verbose_json", timestamp_granularities=["segment"])
print(r.language, r.duration, [(s.start, s.end, s.text) for s in r.segments])
PY
```

Expected: `200`, `language`, `duration`, `text` and `segments[]` with `start`, `end` and `text` in seconds from the file start. A bad `language` (for example `xx`) or a file that does not decode gives `400` with an OpenAI error body. Contract: `infra/api/openai-transcriptions.yaml`.

The files flow: `POST $GW/modal/v1beta/files/<file id>/transcribe` (or `$GWA`) with `{"diarization": true, "model": "stt-b"}` (STT-A README, "Test").

Live STT through the gateway (`/v1/listen`). Wake the model first, as above. The test adapter sends the key as `x-api-key` and prints the finals:

```sh
mkdir -p /tmp/live && ffmpeg -y -loglevel error -i /tmp/two.wav -ar 16000 -ac 1 -c:a pcm_s16le /tmp/live/phrase.wav
GATEWAY_API_KEY=$KEY uv run --with websockets --with numpy python deployments/stt-b-whisper-turbo-fastapi/tools/listen_client.py \
  --url "${GW/https/wss}/modal/v1/listen" --gate 3 --wav /tmp/live/phrase.wav --report /tmp/live/gw.json
```

Expected: `Status ready`, then finals with word times in the report. No key or a wrong key gives HTTP `401` and starts no GPU.

Live STT with speakers (`/v1/listen/speakers`). Wake the model first, as above. This script streams a 16 kHz mono WAV in real time and prints each final with the speaker of each word. To test a reconnect, run it again within 10 min with `SESSION=<session>`: `resumed` must be `true`, and the numbers continue.

```sh
GW=$GW KEY=$KEY WAV=/tmp/live/meeting.wav uv run --with websockets python - <<'PY'
import asyncio, json, os, urllib.request, wave, websockets

async def main():
    url = os.environ["GW"].replace("https", "wss") + "/modal/v1/listen/speakers"
    if os.environ.get("SESSION"):
        url += "?session=" + os.environ["SESSION"]
    async with websockets.connect(url, additional_headers={"x-api-key": os.environ["KEY"]}) as ws:
        print(json.loads(await ws.recv()))  # Status: session, resumed
        if os.environ.get("NAMES"):
            req = urllib.request.Request(os.environ["GW"] + "/v1beta/speakers/known", b"{}",
                                         {"x-api-key": os.environ["KEY"], "Content-Type": "application/json"})
            lib = json.load(urllib.request.urlopen(req, timeout=60))
            await ws.send(json.dumps({"type": "Configure", **lib}))

        async def send():
            with wave.open(os.environ["WAV"]) as w:
                while frames := w.readframes(1600):  # 100 ms
                    await ws.send(frames)
                    await asyncio.sleep(0.1)
            await ws.send(json.dumps({"type": "CloseStream"}))

        task = asyncio.create_task(send())
        async for m in ws:
            r = json.loads(m)
            if r.get("type") in ("SpeakerMatch", "Error"):
                print(r)
            if r.get("type") == "Results" and r["is_final"]:
                print(" ".join(f"[{w['speaker']}] {w['punctuated_word']}" for w in r["channel"]["alternatives"][0]["words"]))
        await task

asyncio.run(main())
PY
```

Expected: `Status` with `session` and `resumed`, then finals with `[0]`, `[1]` … before the words. Results of the L4 test with a speaker reference: research 17, "Evidence: L4 spike".

Names from the speaker library (image `0.3.1` or later, STT API `0.6.2` or later): set `NAMES=1`. The script gets the library from `POST $GW/v1beta/speakers/known` and sends it as `Configure` after `Status`. A `SpeakerMatch` line shows a number that matches a library speaker (10 s or more of speech of that speaker). An `Error` line shows a bad `Configure`. The answer of `/v1beta/speakers/known` holds voice vectors: do not save it to a file.

## Time limits for long audio

The answer comes only at the end of the work. 2 hours of audio need about 7 minutes of GPU time (estimate from the RTF of 17, measured on 16.5 minutes; 2 hours are not measured yet). A cold start adds about 3.5 minutes. Set the client timeout to 1800 s.

| Limit | Value | Where |
|---|---|---|
| Audio | 7200 s | `MAX_SECONDS` in `whisper_engine/logic.py` |
| Gateway, GPU routes (Modal) | 1800 s | `deadline` in `main.tf` |
| CORS proxy, wait for the answer of a `POST` | 1780 s | `post_wait` in `main.tf` |
| Files flow (`/v1beta/files/{id}/transcribe`) | 900 s | `main.tf`, and the STT API service of STT-A |

- 1 file job runs at a time. A second job waits for the first one, and this wait counts in the limits. A signed URL lasts 900 s, so it can expire during that wait.
- Vertex AI and Runpod still stop a request at 300 s on the gateway. Before you serve there again, use shorter audio.
- The files page of the STT-A gateway still stops at 300 s. Use the STT-B tab for long files.

## Long recordings in chunks

1 request takes 2 hours of audio at most (`MAX_SECONDS`). With 1 request, Pyannote hears all voices together, so the labels are best. For a longer recording, or when a chunk must be small, send chunks in order. `speaker_vectors: true` adds `speakers` to the answer: a label, an ID and voice vectors for each speaker. Send this list back unchanged as `known_speakers` with the next chunk. Then `spk_1` is the same person in all chunks. Design: [`docs/specs/2026-12-14-stt-speaker-chunks-design.md`](../../docs/specs/2026-12-14-stt-speaker-chunks-design.md). It needs image `0.2.5` or later.

Warning: a voice vector is biometric data. Store it and delete it with the same care as the audio.

This example makes chunks of 30 minutes (Opus, 48 kbit/s, 10 to 15 MB; the limit for inline audio is 20 MB, so a longer chunk needs a signed URL, see "Test"), sends them, and prints 1 line per speaker turn with the time in the full recording. `GW` and `KEY` are the values from "Test". A recording of 3 hours needs about 11 minutes of GPU time (estimate from "Measurements").

```sh
rm -rf /tmp/chunks && mkdir -p /tmp/chunks
ffmpeg -loglevel error -i /tmp/meeting.m4a -vn -ac 1 -ar 16000 -c:a libopus -b:a 48k -f segment -segment_time 1795 /tmp/chunks/%03d.ogg
GW=$GW KEY=$KEY python3 - <<'PY'
import base64, glob, json, os, time, urllib.error, urllib.request

def post(body):
    while True:
        req = urllib.request.Request(os.environ["GW"] + "/modal/v1beta/interactions", json.dumps(body).encode(),
                                     {"x-api-key": os.environ["KEY"], "Content-Type": "application/json"})
        try:
            return json.load(urllib.request.urlopen(req, timeout=1800))
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503):  # 429 and 503: the model starts
                raise SystemExit(f"HTTP {e.code}: {e.read().decode()}")
            time.sleep(30)

start, last, carry = 0.0, None, {}
for path in sorted(glob.glob("/tmp/chunks/*.ogg")):
    config = {"mode": {"type": "verbatim", "diarization_mode": "speaker", "timestamp_granularities": ["word"]},
              "speaker_vectors": True, **carry}
    answer = post({"input": [{"type": "audio", "data": base64.b64encode(open(path, "rb").read()).decode()}],
                   "generation_config": {"transcription_config": config}})
    for w in answer["steps"][0]["content"][0].get("annotations", []):
        if w["speaker"] != last:
            last = w["speaker"]
            print(f"\n[{start + float(w['start_offset'][:-1]):.1f}s] {last}:", end="")
        print(" " + w["text"], end="")
    carry = {"known_speakers": answer["speakers"], "embedding_model": answer["setup"]["diarization"]}
    start += answer["audio_seconds"]
print()
PY
```

- Do not send the chunks at the same time: each chunk needs the `speakers` of the chunk before it.
- `speaker_match.clusters` has the similarity of each match. A match needs 0.5 or more. Look there when a person gets a new label.
- A person who talks for only a few seconds can get a wrong label or a new label in the next chunk.
- A cut can split a word. For the best text, cut at a silence.

## Live mode spike (gates 3 to 7)

The spike measures the live route `/v1/listen` on Modal L4 before the rest of the live mode is built (spec: [`docs/specs/2026-12-07-stt-b-live-mode-design.md`](../../docs/specs/2026-12-07-stt-b-live-mode-design.md), "Build order and gates"). It needs image `0.2.4` on Modal (Deploy, steps 2 to 4, `--platform modal` only).

Warning: the spike starts the Modal L4 container. The cost is about $2 in total (about $1.31 per hour with the container, less than 1 hour of GPU time). Get the user's go first.

The test adapter `tools/listen_client.py` calls the gateway only, with the API key from the env `GATEWAY_API_KEY` (it never prints it). It wakes the model (`GET /modal/health`), keeps the audio during the cold start, sends `Finalize` at each pause, reconnects after a drop and writes 1 JSON report per gate. `--url` is required.

Test audio (not committed): 16 kHz mono 16-bit WAV files in `/tmp/live/`.

- `phrase.wav`: 1 phrase of about 3 s, with silence after it (gate 3).
- `uk.wav`, `ru.wav`, `pl.wav`, `en.wav`: 1 phrase of 3 s or more in each language (gate 5).
- `meeting.wav`: a 10 min recording with pauses (gates 4 and 6).
- A 30 min recording in the STT-A files bucket (gate 7, the files flow in "Test").

Convert a recording: `ffmpeg -i <in> -ar 16000 -ac 1 -c:a pcm_s16le /tmp/live/<out>.wav`.

Run from `deployments/stt-b-whisper-turbo-fastapi`. Let the container scale to 0 (5 min with no call) before gate 4, because gate 4 measures a cold start. Run gate 4 first, then the others while the container is warm.

```sh
export GATEWAY_API_KEY=$(cd ../../infra/core && direnv exec . terraform output -raw api_key)
U="$(direnv exec . terraform output -raw gateway_url | sed 's/^https/wss/')/modal/v1/listen"
C="uv run --with websockets --with numpy python tools/listen_client.py --url $U"
$C --gate 4 --wav /tmp/live/meeting.wav --report /tmp/live/gate4.json
$C --gate 3 --wav /tmp/live/phrase.wav --language en --report /tmp/live/gate3.json
for l in uk ru pl en; do $C --gate 5 --wav /tmp/live/$l.wav --report /tmp/live/gate5-$l.json; done
$C --gate 6 --wav /tmp/live/meeting.wav --drops 5 --report /tmp/live/gate6.json
$C --gate 3 --wav /tmp/live/meeting.wav --report /tmp/live/gate6-nodrop.json   # the text to compare with gate 6
```

Gate 7: start a file job on a 30 min recording (`POST $GW/modal/v1beta/files/<file id>/transcribe` with `{"diarization": true, "model": "stt-b"}`, see "Test"). While it runs, run gate 3 on `meeting.wav` with `--report /tmp/live/gate7.json`. Then check that the file job finished.

Pass rules (research 16, "Gates before the build"):

| Gate | Report fields | Pass rule |
|---|---|---|
| 3. Latency on Modal L4 | `latency_p50`, `latency_max` | Commit to final 0.5 s or less for a 3 s phrase (warm) |
| 4. Cold start | `wake_seconds`, `ready_seconds`, `catch_up_seconds` | Request to "ready" 240 s or less, and the kept audio catches up with no lost words |
| 5. Auto-detect | `first_final_language` | The right language on the 4 phrases |
| 6. Reconnect | `reconnect_ready_seconds`, `events`, `text` | 5 or more drops: connected again within 2 s, the text is the same as `gate6-nodrop.json` (no lost word, no double final) |
| 7. File job and live session on 1 GPU | `latency_p50`, `latency_max` of `gate7.json` | Live finals stay at about 1 s or less, and the file job finishes |

Limits of the spike: the engine `Reconnect` at 3,540 s is checked only locally (fake models and a short `RECONNECT_AFTER`), not in a 1 hour run on Modal. A gate 6 drop cuts the TCP connection with no close frame, so the engine sees code 1006, as at a gateway cut. Finals in flight are lost, and the resend from the last final covers them.

Write the results in [`docs/research/16-streaming-stt-websocket.md`](../../docs/research/16-streaming-stt-websocket.md), section "Evidence", 1 row per gate. If a gate fails, stop and report: the fallbacks need the user's decision (spec, "Build order and gates").

Clean-up: none, because min instances is 0. Check that the container scales to 0 about 5 min after the last call (Modal dashboard, or the "scaled to 0" Slack message).

## Measurements

Measured on 2026-11-30 with image `0.1.0` (1 L4, `float16`, `beam_size=5`, speakers on). The real-time factor (RTF) is `audio_seconds / sum(timings)` of an answer: 17 means 1 minute of audio takes about 3.5 s. The bucket had 2 files with a reference: `two.wav` (12.6 s, 2 speakers) and a Zoom meeting (16.5 min, 5 speakers in the reference). There was no 30-minute file.

| Platform | Cold start (first call at 0 replicas to 200) | RTF 12.6 s | RTF 16.5 min | RTF 16.5 min with VAD | Scale to 0 |
|---|---|---|---|---|---|
| Modal (L4) | 202.5 s | 6.1 (warm) | 17.0 (asr 27.6 s, diarize 26.1 s) | 14.5 (asr 37.4 s) | Yes: 0 containers about 5 min 20 s after the last call |
| Vertex AI (L4) | 1313 s (21 min 53 s, 43 tries with `429`, see below) | 14.2 (warm) | 17.0 (asr 28.2 s, diarize 27.4 s) | 14.4 (asr 38.8 s) | Yes: server shutdown 5 min 16 s after the last call, then 0 replicas |

- Short files: `decode` (about 1.4 s on Modal for the signed URL download, 0.25 s on Vertex AI for `gs://`) is most of the time, so the RTF of a 12.6 s file says little.
- VAD (`vad_filter`, Silero on the CPU) makes Whisper slower on this meeting (37 s against 28 s) and gives the same speakers. Use it for files with long silence.
- Vertex AI deploy: 31 minutes. Container start to `models ready`: 25.6 s (Whisper from the image, Pyannote from `AIP_STORAGE_URI`). The Modal cold start includes the pull of the 6.35 GB image (compressed).
- Vertex AI scale up from 0 on 2026-11-30: call at 22:52:53 UTC, container start 23:13:31 (20 min 38 s for the node and the image), `models ready` 23:14:15 (44 s), first `200` at 23:14:46 (the next retry). At 23:13 the deployed model status said "System error. Please try this operation again.", but the replica then started. Most of the cold start is the wait for an L4 node, not the model load. Read the deployed model status when a `429` lasts more than 10 minutes.
- Image build (Cloud Build, `E2_HIGHCPU_8`): 11 min 32 s in total, of which the Docker build was about 3.5 min.

Scores through the files flow (STT API `transcribe`, Modal, the speaker library on, the 16.5-minute meeting):

| Model | WER | cpWER | DER | Speakers (reference 5) | Run time |
|---|---|---|---|---|---|
| STT-B (Whisper turbo + Pyannote) | 10.6 % | 13.4 % | 9.9 % | 4 | 70 s |
| STT-A (Qwen3-ASR + aligner + Pyannote) | 11.9 % | 13.2 % | 15.0 % | 4 | 200 s (with a cold start) |

OpenAI `POST /v1/audio/transcriptions` through the gateway (`/modal/v1`, openai SDK 2026-12-06, image `0.1.1`, L4, no speakers). The test file: 600 s of 16 kHz mono WAV (19.2 MB, 2 macOS `say` voices, English).

| Call | Time | Result |
|---|---|---|
| `GET /modal/health` (wake) | 22 s | `200` |
| 1 s of silence | 1.9 s | `segments: []`, `text: ""` |
| 10 min WAV, warm (2 runs, upload included) | 39.3 s, 41.0 s | 150 segments of 2.0 to 5.8 s, `language: en`, `duration: 600.0` |
| `language=xx` | at once | `400`, `invalid_request_error` |

The warm time stays far below the 120 s that Meetily waits for 1 part.

## Local Mac

The same engine runs on an Apple Silicon Mac (MPS), with live streaming and a speaker for each word, at no GPU cloud cost. Design: [`docs/specs/2026-12-15-stt-b-local-mac-design.md`](../../docs/specs/2026-12-15-stt-b-local-mac-design.md). Decisions and evidence: [`docs/research/18-stt-b-local-mac.md`](../../docs/research/18-stt-b-local-mac.md).

This is an exception to the rule "clients reach a model only through its API Gateway". A Cloudflare Tunnel goes straight to the engine. The engine checks `LOCAL_API_KEY` itself and adds the CORS headers (`whisper_engine/access.py`). No API Gateway and no CORS proxy are in the path. The cloud image does not set `LOCAL_API_KEY`, so the cloud does not change.

Everything is in `.local/stt-b/` (git-ignored): `venv/`, `weights/whisper/`, `weights/nemotron-diar/`, `weights/pyannote/`, `speakers/`, `data/`, `logs/`. When the server or the tunnel starts, a log over 50 MB moves to `<name>.log.1` (1 old copy). The script is `scripts/stt-b-local.py`. It loads `.env` itself and never prints a `.env` value.

### Steps on a new Mac

1. Install the tools: `brew install uv ffmpeg`.
2. Clone the repo and go to its root folder.
3. Copy `.env.example` to `.env`. Set `LOCAL_API_KEY` to 32 characters or more (make one: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`). The local run needs no HCP or Modal value.
4. Pyannote weights: when `GCP_PROJECT_ID` is set, `install` copies them from `gs://<project_id>-models/stt-a-qwen3-asr-diar/pyannote` with `gcloud`. Else it downloads them from Hugging Face with `HF_TOKEN`. In that case, accept the terms of `pyannote/speaker-diarization-community-1` with the same account first. No GCP access: clear `GCP_PROJECT_ID` in `.env` and set `HF_TOKEN`.
5. `./scripts/stt-b-local.py doctor` runs read-only checks (Apple Silicon, `uv`, `ffmpeg`, 10 GB free disk, port 8687 free, `LOCAL_API_KEY`, and `HF_TOKEN` when Hugging Face is the source). It prints the fix for each failure.
6. `./scripts/stt-b-local.py install` makes the Python 3.12 environment (`uv`), installs `requirements-mac.txt` and gets the weights. The Whisper revision comes from the `Dockerfile`. A second run skips what exists. A broken Pyannote download is repeated.
7. `./scripts/stt-b-local.py start [--port 8687]` runs the server in the foreground (`STT_DEVICE=mps`, `WHISPER_COMPUTE=float16`, `LIVE_PARTIAL_SECONDS=2`, `HOST=127.0.0.1`). Ctrl+C stops it. It needs `LOCAL_API_KEY`.
8. In a second terminal, run `./scripts/stt-b-local.py test` (a 2-voice WAV made with `say` to `POST /v1/audio/transcriptions`, prints words and speakers) and `./scripts/stt-b-local.py test --live` (the same WAV to `ws://127.0.0.1:8687/v1/listen`).
9. Stop `start`. Run `./scripts/stt-b-local.py service install`. This makes the LaunchAgent `com.custom-models.stt-b-local`: the server starts now, at each login and after a crash. No secret is in the plist.

### Gate results on the M4 Pro

MacBook Pro M4 Pro, 24 GB. The server ran as the LaunchAgent on `127.0.0.1:8080`. Data: the Zoom meeting (16.5 min, 5 speakers in the reference) and `two.wav` (12.6 s, 2 speakers). Rules: [research 18, "Gates before the build"](../../docs/research/18-stt-b-local-mac.md#gates-before-the-build).

| Gate | Date | Result | Pass/fail |
|---|---|---|---|
| 1. File speed | 2026-12-16 | Zoom file in 125.0 s (asr 89.8 s, diarize 34.4 s), real-time factor 7.9 | Pass |
| 2. Live latency | 2026-12-16 | 3 min of the Zoom audio: 36 finals, `latency_p50` 1.03 s, p90 1.46 s, max 1.81 s. `two.wav`: 1 final, 1.17 s | Pass |
| 3. Pyannote on MPS | 2026-12-16 | `two.wav`: 2 speakers and 3 turns on MPS and on the CPU, the same times. The server log has no MPS error | Pass |
| 4. Quality against Modal | 2026-12-16 | Zoom: WER 10.44 % (Modal 10.59 %), cpWER 12.68 % (13.37 %), DER 10.3 % (9.9 %). `two.wav`: WER 2.70 %, the same as Modal | Pass |
| 5. Memory | 2026-12-16 | `phys_footprint_peak` 7,368 MB (`footprint -p <pid>`) after 3 file jobs (2 of them the Zoom file) and 3 live sessions in 1 process. The peak was there after the first Zoom job. 2.8 to 3.2 GB between jobs | Pass |
| 6. Restart, `kill -9` | 2026-12-16 | New process after 0.7 s, `/health` `200` after 6.1 s (model load included) | Pass |
| 6. Restart, logout and login | - | - | Open: needs the user (log in) |
| 7. Key lock on `127.0.0.1` | 2026-12-16 | No key or a wrong key: `401` with the CORS headers. `x-api-key`, `Bearer` and `Token`: not `401`. `OPTIONS`: `204` with the CORS headers. `/health` and `/ping`: `200`. WebSocket with no key or a wrong key: `403` on the handshake | Pass (the tunnel part is open) |
| 7. Key lock through the tunnel | 2026-12-16 | `https://<tunnel hostname>`, from another network: no key or a wrong key gets `401`. The 3 key forms get past the lock (`400` for an empty body). `OPTIONS` gets `204` with the CORS headers. `/health` gets `200` with no key. A WebSocket upgrade with no key is rejected | Pass |
| 8. Live through the tunnel | 2026-12-16 | 16 s of 2 voices (macOS `say`) with `tools/listen_client.py`: final 1.05 s after `Finalize` on `/v1/listen`, 1.28 s on `/v1/listen/speakers`. On `/v1/listen/speakers` with `Authorization: Token`: the 2 phrases got speakers 0 and 1. Then 5 min of silence with `KeepAlive` every 30 s: the connection stayed open, and the same audio again got the same finals and speakers | Pass |
| 9. Cloudflare limit | 2026-12-16 | `POST /v1/audio/transcriptions` with `diarize=true` through the tunnel: 16 s file in 4 to 11 s, 2 speakers. 10 min file (19 MB) in 50 s: `200`, 1,741 words, 2 speakers. At this speed, the longest file under the limit of about 100 s is about 20 min (estimate, not measured) | Pass |
| 10. File job during live | 2026-12-16 | 10 min live session at real time, Zoom file job from second 10. The file job took 189.7 s and ended 401 s before the live session ended. Live `latency_p50` during the file job 1.41 s (p90 2.12 s, max 2.39 s); after it 1.00 s | Accepted: the latency during the file job is 0.11 s over the gate 2 limit (1.3 s). The user accepted 1.41 s on 2026-12-16. The file job part passes |
| 11. Live speakers on MPS | 2026-12-16 | `/v1/listen/speakers` through the tunnel: speakers 0 and 1 on 2 voices, final 1.28 s after `Finalize`, no error. The memory peak with Nemotron loaded (gate 5) is not measured | Partly: memory open |

### Service commands

| Command | What it does |
|---|---|
| `service status` | State and process ID from `launchctl`, and the code of `GET /health` |
| `service restart` | `launchctl kickstart -k`, for example after a `git pull` or a `.env` change |
| `service logs` | The last 40 lines of `.local/stt-b/logs/server.log` |
| `service uninstall` | Unloads the agent and deletes the plist |
| `tunnel install` | Needs `brew install cloudflared` and `CLOUDFLARE_TUNNEL_TOKEN` in `.env`. Makes the agent `com.custom-models.stt-b-tunnel`, which runs `cloudflared tunnel run` with the token in its environment (not in the plist or in `ps`) |
| `tunnel status` | State and process ID of the tunnel agent |
| `tunnel uninstall` | Unloads the tunnel agent and deletes its plist |
| `uninstall` | Removes both agents, then deletes `.local/stt-b/` |

All commands above are `./scripts/stt-b-local.py <command>`.

### Tunnel (access from outside)

1. In the Cloudflare dashboard, make a tunnel. Give it a public hostname with the service `http://127.0.0.1:8687`.
2. Put the tunnel token in `.env` as `CLOUDFLARE_TUNNEL_TOKEN`. Do not print it.
3. Run `brew install cloudflared`, then `./scripts/stt-b-local.py tunnel install`.
4. Check: `curl -i https://<tunnel hostname>/v1/audio/transcriptions` without a key gives `401` (with CORS headers). `GET /health` and `GET /ping` need no key. With `-H "x-api-key: <key>"` and a file, the call gives the words.

Key forms: `x-api-key`, `Authorization: Bearer <key>` and `Authorization: Token <key>`. A WebSocket with a wrong or missing key gets HTTP `403` on the handshake from a real server (uvicorn), not a `1008` close.

Limits: Cloudflare closes an idle WebSocket after about 100 s, and accepts a request body up to 100 MB. A sleeping Mac does not answer. The engine accepts files of up to 2 hours, but through the tunnel a file job must answer in about 100 s (gate 9). Send long files to `http://127.0.0.1:8687` on the Mac, or to Modal.

### Speaker library (local)

The Mac run has its own speaker library in `.local/stt-b/speakers/` (`SPEAKERS_DIR`, code `whisper_engine/local_library.py`). It is separate from the cloud library of STT-A and starts empty. The cloud image does not set `SPEAKERS_DIR`, so the cloud has no such routes. The routes need the key and use the paths and JSON of the STT API, with 2 differences:

- A sample upload sends the audio clip (1 to 30 s, any ffmpeg format) as the body of `POST /v1beta/speakers/<id>/samples`. The engine embeds it at once, so the models must be loaded (else `503`).
- `GET /v1beta/speakers/<id>/samples/<sample_id>/audio` answers with the 16 kHz mono WAV, not with a URL.

Add a speaker and 1 sample (on the Mac; through the tunnel, use `https://<tunnel hostname>`):

```sh
KEY=$(grep '^LOCAL_API_KEY=' .env | cut -d= -f2- | cut -d' ' -f1)
ID=$(curl -sS -X POST http://127.0.0.1:8687/v1beta/speakers -H "x-api-key: $KEY" -H 'content-type: application/json' \
  -d '{"name": "Anna"}' | python3 -c "import json,sys; print(json.load(sys.stdin)['id'])")
curl -sS -X POST "http://127.0.0.1:8687/v1beta/speakers/$ID/samples" -H "x-api-key: $KEY" -H 'content-type: audio/wav' \
  --data-binary @anna-10s.wav
curl -sS http://127.0.0.1:8687/v1beta/speakers -H "x-api-key: $KEY"
```

A live client gets the library with `POST /v1beta/speakers/known` (vectors only) and sends it as `Configure` on `/v1/listen/speakers`. The answer holds voice vectors: do not save it to a file. `./scripts/stt-b-local.py uninstall` deletes `.local/stt-b/` and the library with it.

### Meetily values

| Setting | Value |
|---|---|
| Base URL | `https://<tunnel hostname>` (no `/modal` prefix) |
| Live URL | `wss://<tunnel hostname>/v1/listen`, or `wss://<tunnel hostname>/v1/listen/speakers` for a speaker on each word |
| Key | `Authorization: Token <key>` (or `x-api-key`) |
| Keep alive | Send `{"type":"KeepAlive"}` during silence, at least every 30 s |
| Speaker library | `https://<tunnel hostname>/v1beta/speakers` (the local library, see "Speaker library (local)") |

## Destroy

Set `models: []` in the STT-A `deploy.yaml` and apply STT-A first. Then undeploy and destroy STT-B.

```sh
./scripts/deploy.py undeploy deployments/stt-b-whisper-turbo-fastapi
cd deployments/stt-b-whisper-turbo-fastapi && terraform destroy && cd ../..
```
