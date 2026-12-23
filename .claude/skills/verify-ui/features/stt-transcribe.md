# STT transcribe and history

The STT tab keeps every uploaded audio file and every transcript run (specs: `docs/specs/2026-11-21-stt-a-design.md`, layout: `docs/specs/2026-11-24-stt-ui-layout-design.md`). The tab has 3 columns: files | history | work area. The history column starts with the reference row of the file (optional, 1 per file), then "＋ New run", then 1 card per version (newest first). A version shows the Transcript tab. The reference row shows Evaluation and Speakers (with a saved reference) and a `✎ Edit reference` button. The editor is a full-width page (`.../ref/edit`): 1 card per turn (speaker picker, start and end, ▶, text), a speaker bar that renames a speaker in every turn, add, merge and delete buttons, and a `Raw text` mode. A file without a reference opens the editor page directly. A sticky player is at the top of the work area. The URL is `#/stt-mock/<file id>[/<version id>|/ref/<edit|evaluation|speakers>?v=<version id>]`; `#/stt-mock/all` is the All files view.

## Sub-features

- `stt-upload` sends `POST /v1beta/uploads` (with `name`), the signed `PUT`, then `POST /v1beta/files/<id>/transcribe`. The file card appears with 1 version and `no reference`, and the URL gets the file id and the version id.
- `stt-again` sends `transcribe` again with the values of "＋ New run": `Language`, `Speakers`, `Number of speakers`, `Use speaker library`, `Label` (and `VAD` on STT-B). A new card appears at the top of the history. The URL selects it.
- `stt-model` (STT-B, spec `docs/specs/2026-11-28-stt-b-design.md`): a `Model` select shows only with 2 or more entries in `features.models`. No mock tab has 2, so the mock never shows it. The tab `STT-B mock` (`stt-b-mock`, model `stt-b`, default platform Modal) shows a `VAD` checkbox. `transcribe` gets `"model":"stt-b"` (and `"vad":true` when ticked). The version card shows `stt-b +VAD`.
- `stt-shared-files`: `stt-mock` and `stt-b-mock` use the same mock file store, so a file uploaded on one tab shows on the other after `Refresh`.
- `stt-compare` shows the selected version and 1 ticked version (`Compare <time>`) side by side.
- `stt-link` opens a copied URL in a new tab and shows the same file, row and tab.
- `stt-rename` without a reference: saves names for the speakers of 1 version (`PUT .../versions/<id>/names`) from the Transcript tab.
- `stt-play` plays 1 speaker turn: `GET /v1beta/files/<id>/audio`, then the signed `GET` (`/mock-audio/<id>`, with a `Range` header). The turn row is highlighted and the audio stops at the end of the turn. The player button plays on to the end of the file.
- `stt-reference` on the editor page: Import (TXT, JSON or Speechmatics JSON), Draft from version, the turn cards, Save or Cmd+S (`PUT .../reference`). The reference row then shows the summary, and each card a cpWER chip.
- `stt-evaluation` shows 3 score cards (cpWER, WER, DER) for the working version and 1 row per version.
- `stt-speakers` renames a reference speaker (`PUT .../reference` with the new name) and the names of the working version ("Use the matches", "Save").
- `stt-all` shows the setup table at full width.
- `stt-compare-page` (`⇆ Compare` in the file header, spec `docs/specs/2026-11-24-stt-compare-design.md`): a full-width page with the reference (or a version) and a version as aligned rows. Words: wrong (amber), missed (struck through), extra (green), wrong speaker (red dashed). A speaker map shows who is who. A click on a speaker chip opens a box with up to 3 samples and a name field (`PUT .../reference` for a reference speaker, `PUT .../versions/<id>/names` for a version label). URL: `.../compare?a=ref&b=<version id>`.
- `stt-delete`: the 🗑 button of a file card, a version card or the reference row opens a confirm box. "Delete …" sends `DELETE /v1beta/files/<id>` (or `.../versions/<id>`, `.../reference`). Cancel and Escape send nothing.
- `stt-speaker-sample`: the ＋ of a turn (`Save turn <n> as speaker sample`) opens the box "Save as speaker sample". Pick `＋ New speaker` and type a `Name` (or pick a known speaker), then `Save sample`. The mock log shows `POST /v1beta/speakers`, `POST /v1beta/speakers/<id>/samples` (with `start`, `end`, `size_bytes`) and the signed `PUT /mock-sample-upload/...` with about 32000 bytes per second (16 kHz, 16 bit). The page then shows `Sample saved`. The ＋ shows only on a version that has speakers. Every run with `Speakers` ticked sends `"speakers":true` (and `num_speakers` when "Number of speakers" is set). After a sample is saved, the mock names `spk_1` with the known speaker (`🗣 <name>`).
- `stt-speaker-library`: the card `🗣 Speaker library` in the files column opens `#/stt-mock/library`. Each speaker has a name field with `Rename`, its samples (▶ plays the WAV clip, the file name opens the file) and 🗑 buttons for a sample and the speaker (each with a confirm box: `Delete sample`, `Delete speaker`).
- `stt-curl` shows the `transcribe` call as curl with `$KEY` in "Request details".

## How to get to it (user POV)

- Choose the tab link `STT-A mock` or `STT-B mock` in the header, or the model name on the Home page.
- Open `<ui_url>#/stt-mock`, `<ui_url>#/stt-b-mock` or a deep link (see above) directly.

## Driving it with Paseo browser

Preconditions:

- `./scripts/verify-ui.py doctor` passes.
- The API key `test` is entered (see `api-key.md`).
- A WAV file inside the worktree, because `browser_upload` takes workspace paths only. Make it in `<run_dir>` with `python3 -c "import wave; w=wave.open('<run_dir>/stt-small.wav','wb'); w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b'\x00\x00'*96000); w.close()"` (6 s, so turn 2 of the mock can play to its end). Delete it after the run.
- For the import: a small Speechmatics JSON in `<run_dir>` (`{"metadata":{"transcription_config":{"language":"en"}},"results":[...]}` with `type`, `start_time`, `end_time`, `alternatives[0].content` and `.speaker`; punctuation has `"attaches_to":"previous"`).

Steps:

- **Open the tab.** Run `browser_new_tab` with `<ui_url>#/stt-mock` and `browser_wait` for `Drop an audio file`. Before the key is entered, the tab shows an error such as `Scores: Error: HTTP 403: bad key` or `Speaker library: Error: HTTP 403: bad key`. This is expected. After you enter the key, click `Refresh`: a tab that loaded before the key does not load the files again by itself.
- **Upload (state 1).** Enter the key, then run `browser_upload` on the textbox `Upload a file` with `<run_dir>/stt-small.wav`, and `browser_wait` for `mock run 1`. The card shows `no reference`. The history shows the dashed `＋ Add reference`, no score chip. The work area has only the tab `Transcript` and the name fields.
- **Again.** Click `＋ New run`, type `t2` in `Label`, click `Transcribe`, and `browser_wait` for `mock run 2`. `mock.log` has `transcribe {"diarization":true,"label":"t2","speakers":true,"model":"stt-a"}` (`Speakers` and `Use speaker library` are ticked by default).
- **STT-B and VAD.** Open `<ui_url>#/stt-b-mock`, click `Refresh` and click the file. Click `＋ New run`: there is no `Model` select. Tick `VAD`, click `Transcribe`, and `browser_wait` for `stt-b +VAD`. `mock.log` has `POST /modal/v1beta/files/<id>/transcribe {"diarization":true,"speakers":true,"model":"stt-b","vad":true}`.
- **Reference (state 3).** Click the `📌 ＋ Add reference` row. Run `browser_upload` on `Import a reference` with the Speechmatics file; the editor page shows 1 card per turn, for example `S1` with `00:00:00.1 – 00:00:03.0` and `Hello there.` Click `Save`, and `browser_wait` for `✓ saved`. Click `← Back`: the tabs `Evaluation` and `Speakers` and the button `✎ Edit reference` show, and each card has a `cpWER` chip.
- **Speakers.** In `Speakers`, replace `Reference name of S1` with `Alice` and click `Rename in reference`; the match of `spk_1` becomes `Alice`. Click `Use the matches`, then `Save`. `mock.log` has 1 `PUT .../names` line.
- **Reload.** Reload the page on `.../ref/speakers?v=<id>`. The same tab and version show.
- **Compare (state 2).** Tick `Compare <time>` of the older card and click the newer card. 2 transcripts show side by side with the saved names.
- **Play.** Click `Play turn 2`. Expect the audio to start at 2.5 s and pause within 0.3 s after 4.45 s, with the turn highlighted in both transcripts.
- **Compare page.** Import a reference that differs from the mock answer (for example `Bob: Goodbye.` where the mock has spk_1, and an extra turn `Carol: Thanks everyone.`). Click `⇆ Compare`. Expect the wrong-speaker mark on `Goodbye.`, `not in the right side` for Carol, and the speaker map rows `spk_1 → Alice` and `spk_2 → Bob`. Click the framed chip, type a name in the box, press Enter; `mock.log` has `PUT .../names`. Pick a version as the left side: 2 versions compare.
- **Delete.** Click the 🗑 of the selected version, then `Delete version`. The card goes, the newest version is selected, and the file card shows 1 version less. Delete the reference: the row shows `＋ Add reference` and the chips go. Delete the selected file: the URL is `#/stt-mock` and the card goes. `mock.log` has 3 `DELETE` lines.
- **All files.** Click `📊 All files: scores`. The URL ends with `/all`, the history column hides, and the setup table shows 1 row.
- **Proof.** Save the screenshots, the panel text and the `mock.log` lines as `stt-*.*` in `<run_dir>/evidence/`.

## Gotchas

- The mock answer is fixed: 3 turns of 2 speakers. Only `run N` in the first line changes, so 2 versions differ. Check the requests in `mock.log`.
- The mock `/mock-audio/<id>` route needs no API key, as a real signed GCS URL. It answers `Range` requests (`206`), because the `<audio>` element seeks with them.
- The mock keeps files in memory. `down` and `up` start with an empty list.
- The mock `PUT` route needs no API key, as a real signed GCS URL. The browser sends it with plain `fetch`.
- A pass here proves the UI logic. It does not prove the real files service, GCS, the GCS CORS rule or the model.
- Both STT mock tabs have `Wake up` (see `model-tabs.md`). `STT-B mock` calls `GET /modal/health` by default.
- The STT mock tab has 2 platforms. With the default platform, `mock.log` shows each API path with the `/vertex` prefix (for example `POST /vertex/v1beta/uploads`). The signed URLs (`/mock-upload/`, `/mock-audio/`) have no prefix.
