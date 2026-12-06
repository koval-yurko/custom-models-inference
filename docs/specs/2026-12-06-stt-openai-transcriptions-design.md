# Batch STT: OpenAI `POST /v1/audio/transcriptions` on STT-A and STT-B (design and plan)

Card: "Batch STT: OpenAI-compatible POST /v1/audio/transcriptions on STT-A and STT-B". Requirement source: Meetily
`docs/architecture/model-interfaces.md`, sections 3 (Batch STT), 5 (Errors) and 6 (Timeouts), commit `8379fc3`.

## Goal

Meetily file import, re-transcription and retry call only the OpenAI transcription contract. Both STT models must
serve it as a thin wrapper over the existing engine (`parse_request` rules, `transcribe`). There is no second engine
(user decision 2026-11-28: every STT model serves the Gemini contract; thin wrappers are allowed).

## What Meetily sends and needs

```
POST {base_url}/v1/audio/transcriptions
Authorization: Bearer <api_key>
Content-Type: multipart/form-data
file=<16 kHz mono FLAC or WAV, 10 min or less>   model=<model>   language=<code, omitted = auto>
response_format=verbose_json   timestamp_granularities[]=segment
```

- The answer must hold `segments[]` with `start`, `end` and `text` (seconds from the file start). `confidence` is
  optional in Meetily (`SttSegment.confidence: float | None`). Meetily has no speaker field.
- Errors: 401/403 stop, 429 and 5xx retry (1 s, 2 s, 4 s, at most 3), 400 stops and shows the reason.
- Timeout: 120 s per part. "Test connection" sends a 1 s silent WAV and expects `ok`.

## Findings

| Item | Finding | Effect |
|---|---|---|
| Bearer key | Done on master (`8591afa`): the CORS proxy accepts `x-api-key` or `Authorization: Bearer`. This branch is fast-forwarded to it | Nothing to do |
| CORS proxy body | `forward()` reads the whole body and sends it on unchanged | Good |
| CORS proxy Content-Type | `upstream_headers()` sets `Content-Type: application/json` on every POST. The multipart boundary is lost, so the engine cannot parse the form | **Must change**: send the client Content-Type when there is one, else `application/json` |
| Body size | 10 min of 16 kHz 16-bit mono WAV is 19.2 MB. Limits: Cloud Run (the proxy) 32 MiB per HTTP/1 request; Modal web bodies up to 4 GiB; OpenAI itself 25 MB | Fits. The route accepts files up to 25 MB, as OpenAI |
| Multipart parser | FastAPI `request.form()` needs `python-multipart`. The STT-B image does not have it. STT-A probably has it from the vLLM base image (check in the build) | Add `python-multipart` to the STT-B requirements; pin it for STT-A if the base does not bring it |
| Gateway deadline | Modal targets: 300 s. Modal cuts a web request at 150 s with a 303; the proxy follows it (cold calls only) | Fits |
| Warm work time, 10 min | STT-B (measured, 16.5 min file, L4): asr 27.6 s, diarize 26.1 s, so about 17 s for 10 min without speakers, 33 s with them. STT-A: only a 12.6 s file is measured (1.0 s warm) | STT-B fits 120 s. STT-A must be measured on a 10 min file in the SDK test |
| Cold start | Modal: STT-A 157 to 169 s, STT-B 202 s to the answer | Above the 120 s Meetily wait. Meetily calls `/<platform>/health` first (decision 2026-12-06); its retry rule covers the rest. No server change |
| Segments | `build_response` keeps only word annotations and `"\n"`-joined text, not the turns. STT-A turns without speakers are up to 180 s long | Build segments from word times (see below) |
| Language in the answer | STT-B returns `language` (Whisper code). STT-A returns no language | STT-A `transcribe` adds `language` (ISO code of the detected or requested language) |
| Vertex AI | STT-A uses a fixed `:rawPredict` route to `/v1beta/interactions` (Vertex AI serve: false). STT-B uses `:invoke` with `/*` (serve: true) | STT-A: the `/vertex/` OpenAI path does not work until STT-A moves to `:invoke`. STT-B: the path should work; multipart through `:invoke` is not tested. Done means Modal only (card) |

## Design

### Route (shared code in `speech_engine/main.py`, so STT-B gets it through `create_app`)

`POST /v1/audio/transcriptions`, form fields:

| Field | Rule |
|---|---|
| `file` | Required. Any format ffmpeg decodes (the engine already uses ffmpeg). At most 25 MB, else 400 |
| `model` | Required by OpenAI clients. The value is not checked: 1 model per service |
| `language` | Optional. The same check as `language_codes` (`_language`), so an unknown code gives 400. Omitted: auto-detect |
| `response_format` | `json` (only `text`) or `verbose_json`. Other values (`text`, `srt`, `vtt`): 400 |
| `timestamp_granularities[]` | `segment` (default) and/or `word`. `word` adds `words[]` |
| `diarize` | Extension (user decision 2026-12-06): `true` runs Pyannote and adds `speaker` to each segment. Default `false` |
| `temperature`, `prompt` | Accepted and ignored (OpenAI clients may send them) |

The route builds a `Job` (`data` = file bytes, `words = True`, `diarize` from the form), runs the same `run` under the
same GPU lock as `/v1beta/interactions`, then maps the Gemini answer to `verbose_json`.

### Answer

```json
{"task": "transcribe", "language": "en", "duration": 600.0, "text": "...",
 "segments": [{"id": 0, "seek": 0, "start": 0.0, "end": 4.2, "text": "Hello all.", "tokens": [],
               "temperature": 0.0, "avg_logprob": 0.0, "compression_ratio": 0.0, "no_speech_prob": 0.0}]}
```

The OpenAI fields that our engines do not have (`seek`, `tokens`, `temperature`, `avg_logprob`, `compression_ratio`,
`no_speech_prob`) get neutral values, so strict OpenAI clients parse the answer. With `diarize=true`, each segment also
has `speaker` (`spk_1`, ...). `language` is the ISO code (OpenAI Whisper sends a name such as `english`; Meetily
does not read it). The `setup` and `timings` of the engine are not in this answer.

### Segments from word times (user decision 2026-12-06)

1 pure function in `speech_engine/logic.py`, for both models. It reads the `word_info` annotations in order and
starts a new segment when:

1. the speaker changes (only with `diarize=true`),
2. the pause to the next word is 0.8 s or more,
3. the last word ends a sentence (`.`, `?`, `!`, `。`, `？`, `！`) and the segment is 2 s or longer, or
4. the segment is 30 s long.

`text` of a segment is its words joined with a space (no space for Chinese, Japanese, Cantonese, Thai). Top-level
`text` is the segment texts joined the same way. The STT-A aligner drops punctuation, but `output_text` keeps it: when
`output_text` has 1 token per word, each word takes its token where both are the same word without punctuation. So
STT-A segments also end at sentences and keep their punctuation. A file with no words (silence, "Test connection") gives `segments: []` and `text: ""`.

### Errors (OpenAI shape)

`{"error": {"message", "type": "invalid_request_error", "param", "code"}}`. `BadRequest` (bad audio, bad language,
bad field, too large) gives 400. Models still loading gives 503 (Meetily retries). Other errors give 500. The proxy
keeps giving 401 for a bad key and 429 for a cold Runpod or Modal start.

## Plan

1. CORS proxy: `upstream_headers(method, authorization, content_type)` sends the client Content-Type. Unit test with
   a multipart Content-Type. (`infra/modules/cors-proxy/cors_proxy.py`, `tests/test_cors_proxy.py`)
2. Engine: `openai_job()` and `to_verbose_json()` (with the segment rules) in `speech_engine/logic.py`; the route in
   `speech_engine/main.py`; `language` in the STT-A answer (`pipeline.py`). Unit tests with the fake models, for
   STT-A and STT-B (FastAPI `TestClient`, a multipart body, silence, a bad language, a too-large file, `diarize`).
3. Images: add `python-multipart` (pinned) to STT-B, and to STT-A if the base lacks it. New image tags, Cloud Build.
4. Terraform: add `/v1/audio/transcriptions` to `spec.routes` in both `main.tf`; write
   `infra/api/openai-transcriptions.yaml` (multipart request, `verbose_json` answer, errors); add it to
   `api_docs.contracts`; update the gateway tests of both deployments. Run `./scripts/check.py`.
5. Docs: a test call (openai SDK and curl) in both deployment READMEs; an STT section in `docs/openai-clients.md`.
6. Apply and deploy both deployments to Modal (the user or the card asks for it: say the cost first). Then the SDK
   test: `client.audio.transcriptions.create(model=..., file=..., response_format="verbose_json",
   timestamp_granularities=["segment"])` on a 1 s silent WAV and on a 10 min WAV per model. Write down the warm time
   of the 10 min file (it must stay below 120 s).

## Cost of the checks

2 Cloud Builds (about $0.10 each). Modal test: per model 1 cold start (about 3 min) plus the 5 min idle on an L4 at
about $0.80/h, about $0.15 each. Total about $0.50.

## Out of scope

- `response_format` `text`, `srt`, `vtt`; streaming transcription (own card).
- The `/vertex/` path on STT-A (needs the `:invoke` mode) and a multipart test on Vertex AI or Runpod.
- A UI panel for this route.

## Results (2026-12-06)

Step 6 ran: images STT-A `0.2.9` and STT-B `0.1.1` built, both roots applied (gateway updated in place, URL kept),
both Modal apps deployed. The openai SDK `client.audio.transcriptions.create(..., response_format="verbose_json")`
returned segments through `<gateway>/modal/v1` on both models. Warm, 10 minutes of WAV (19.2 MB): STT-A 20 to 22 s,
STT-B 39 to 41 s. Silence gives `segments: []`; `language=xx` gives `400`. Details: the deployment READMEs.
The vLLM base of STT-A already has `python-multipart` 0.0.21. After the test, the user put both STT models on Modal only:
the STT-B Vertex AI model is undeployed and `vertex` has `serve: false` (STT-A Vertex AI and Runpod, and STT-B Runpod,
were already out of service). So the gateways and the Swagger UI documents list only the `/modal/` server.
