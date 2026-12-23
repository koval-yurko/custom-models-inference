# TTS speech

The TTS tab turns text into speech. The user picks a voice, speed and format, then either waits for the full file or streams PCM and hears it while it arrives. The result has an audio player, a download link and timings (first byte, total, size).

## Sub-features

- `tts-voices` loads the voice list from `GET /v1/audio/voices` only when you click `Reload voices`.
- `tts-full` asks for the full file (`Wait for the full file`) and shows a player and a `Download <format>` link.
- `tts-stream` streams PCM (`Stream and play at once (PCM)`), plays it at once and offers a WAV for replay.
- `tts-long-text` fills about 3 minutes of text with one click.
- `tts-curl` shows the request as curl with `$KEY`, in the closed `Request as curl` box with a `Copy` button.
- `tts-stop` stops a running request with `Stop`. While a full-file request runs, the line `Waiting for the audio…` shows (`Playing while it streams…` in stream mode).
- `tts-clone` (tab `TTS-B mock (clone)`, `features.clone`): no voice list. The user picks a voice clip (`Voice to clone`) and types its transcript (`What the clip says`). The body has `ref_audio` (a data URL) and `ref_text` instead of `voice`. `Generate` stays disabled until a clip is picked.
- `tts-wake` (tab `TTS-B mock (clone)`, `features.wake`): the shared `Wake up` control (every tab with `features.wake`, see `model-tabs.md`) calls `GET /modal/health`. The tab never calls it on open. Status: `Not checked. A cold start on Modal takes...`, then the waiting line, then `Awake: it answered after <n> s, at <time>...`, or `Wake-up failed: ...`.

## How to get to it (user POV)

- Choose the tab link `TTS mock` or `TTS-B mock (clone)` in the header, or the model name on the Home page. `<ui_url>` with no hash opens the Home page, not this tab.
- Open `<ui_url>#/tts-mock` or `<ui_url>#/tts-b-mock` directly.

## Driving it with Paseo browser

Preconditions:

- `./scripts/verify-ui.py doctor` passes.
- The API key `test` is entered (see `api-key.md`).

The labels wrap their fields, so the accessible name of a field includes its content. In the snapshot, the `Text` textbox is `TextHello from the test UI.`, the `Voice` combobox is `Voiceaf_heart` (`Voiceaf_heartam_adam` after the voices load), and the `Format` combobox is `Formatmp3wavpcm`. Find these by role and the start of the name (`Text`, `Voice`, `Format`). The buttons, radios, `Speed` and the `Download <format>` link have plain names.

- **Open the tab.** Run `browser_new_tab` with `<ui_url>#/tts-mock` and `browser_wait` for `Fill a long text`. The heading reads `TTS mock tts · kokoro · <mock_url>`.
- **Load voices.** After you enter the key, click `Reload voices`. The `Voice` combobox lists `af_heart` and `am_adam`, and no `Voices:` error shows. `mock.log` has a `GET /v1/audio/voices` line with no `403`.
- **Full file.** Keep the radio `Wait for the full file`. Run `browser_select` on the `Format` combobox with `wav`, click `Generate`, then `browser_wait` for `Download`. The result reads `Download wav`, `HTTP 200`, `First byte`, `Total` (about 1.5 s) and `Size 117 KB`. `mock.log` has `POST /v1/audio/speech` with `"response_format":"wav"` and `"stream":false`.
- **Stream.** Click the radio `Stream and play at once (PCM)`. The `Format` combobox shows `pcm` and is disabled: it has no ref in the snapshot. Check it with `browser_evaluate` on `[...document.querySelectorAll('main > div:not([hidden]) select')][1]` (`value` is `"pcm"`, `disabled` is `true`). Click `Generate`, then `browser_wait` for `Download wav`. The result shows `Size 117 KB`. `mock.log` has `"response_format":"pcm"` and `"stream":true`.
- **Check the WAV.** Run `browser_evaluate` with `async () => { const a = document.querySelector('main > div:not([hidden]) audio'); const b = await (await fetch(a.src)).arrayBuffer(); return [b.byteLength, new TextDecoder().decode(new Uint8Array(b, 0, 4))]; }`. It returns `[120044, "RIFF"]` (a 44-byte WAV header and 120000 bytes of PCM).
- **Long text.** Click `Fill a long text (about 3 min of audio, to see streaming)`. The `Text` textbox starts with `This is sentence number 1 of a long text to test streaming.`.
- **Proof.** Save the screenshot, the result text, the WAV check and the `mock.log` lines as `tts-speech.*` in `<run_dir>/evidence/`.

## Gotchas

- The tab does not load voices when it opens, so the `Voice` combobox shows only the default voice. Click `Reload voices` to load the list. This is expected, not a bug: a load on open starts the real TTS service on every UI open.
- The mock always returns the same 2.5 s of a 440 Hz tone (5 x 24000 bytes of PCM), whatever the text, voice or speed. For `"response_format":"wav"` it puts a 44-byte WAV header first, so that file plays. For the other formats it sends raw PCM, and the UI labels it as the chosen format (`mp3`), so the player cannot play it. Stream mode always gives a playable file: the UI wraps the PCM in a WAV header. Check the request fields in `mock.log`.
- The text `Playing while it streams…` shows for only about 1.5 s. `browser_wait` for it usually misses it. Wait for `Download wav` instead.
- The `<audio>` player is not in the snapshot. Read it with `browser_evaluate`.
- Browsers start audio only after a user gesture. Whether a `browser_click` counts as a gesture for audio is not verified. Prove the result by the WAV check and the size, not by sound.
- The mock never returns 429, so the cold-start retry cannot be driven here.
- `TTS mock` also has `Wake up` (status `Not checked. A cold start takes a few seconds.`). It calls `GET /v1/audio/voices`, the same request as `Reload voices`, so that `mock.log` line alone does not prove which button was clicked.

## TTS-B tab (clone and wake)

- **Open the tab.** `browser_new_tab` with `<ui_url>#/tts-b-mock`. The heading reads `TTS-B mock (clone) tts · Qwen/Qwen3-TTS-12Hz-1.7B-Base · Modal · <mock_url>/modal`. The status reads `Not checked.` and `mock.log` has no `/health` line.
- **Wake (cold).** Click `Wake up`. `browser_wait` for `Waiting for`, then for `Awake: it answered` (the mock waits `MOCK_WAKE_MS`, default 5000 ms, at the first call per platform prefix). `mock.log` has `GET /modal/health` and `mock cold start: wake modal 5000 ms`.
- **Wake (warm).** Click `Wake up` again. The status reads `Awake: it answered after 0.0 s`.
- **Clone.** The file input `Voice to clone (a clip of 5 to 10 s)` is a textbox in the snapshot. Make a clip with `say -o <run_dir>/evidence/ref.wav --data-format=LEI16@24000 "Hello, my name is Sam."` (`browser_upload` takes only workspace files), upload it, and `browser_type` the text into `What the clip says`. Click `Generate`, then `browser_wait` for `Download wav`.
- **Clone stream.** Click `Stream and play at once (PCM)`, then `Generate`. The mock log cuts bodies above 2000 characters, so read the fields in the curl text: `browser_evaluate` with `() => document.querySelector('main > div:not([hidden]) .curl pre').textContent`. It has `"ref_audio":"<data URL of ref.wav>"`, `"ref_text"`, `"response_format":"pcm"`, `"stream":true` and `"stream_format":"audio"`.
