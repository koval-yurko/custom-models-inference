# Model tabs

The UI reads `models.json` and shows one tab per model, between a `Home` link and a `REST API` link. The URL hash selects the tab. With no tab in the hash, the Home page shows a status table of all models and platforms. Each tab shows its title, type, model name, platform and base URL, and keeps its state when the user switches tabs. A type with no panel shows a clear message.

## Sub-features

- `tabs-list` shows `Home`, then one link per entry in `models.json` in order, then `REST API`.
- `tabs-home` shows the Home page (`Models and platforms`) for no hash, `#/` or `#/home`. The table has one row per model (columns Model, Type, Version, Vertex AI, Runpod, Modal, Cloud Run) and the status of each platform (`Serving`, `Parked`, `Not deployed`, `Out of service`, `-`). A `Serving` cell links to `#/<id>@<platform>` (no `@` for a model with 1 platform). A status row with no tab (`Mock without a tab`) has no link.
- `tabs-hash` selects the tab from `#/<id>` and updates when the hash changes. An unknown `#/<id>` falls back to the first model tab.
- `tabs-api-docs` opens the Swagger UI page `api.html` from the `REST API` link.
- `tabs-keep-state` keeps a chat or audio result when the user switches tabs and back.
- `tabs-no-panel` shows `No panel for type "<type>" yet. Add one with the model-ui skill.` for an unknown type.
- `tabs-bad-config` shows an error when `models.json` is missing or invalid.
- `tabs-wake` shows the shared `Wake up` control under the platform picker of every tab with `features.wake` (all mock tabs). The text names the cold-start time of the chosen platform. A click calls `GET <base_url><wake>` (`/<platform>/health`, TTS mock: `/v1/audio/voices`); the tab never calls it on open. A platform switch resets the status to `Not checked...`. A parked Runpod (status `parked`) shows a note, no button.

## How to get to it (user POV)

- Choose a tab link (`Home`, `TTS mock`, `TTS-B mock (clone)`, `LLM mock`, `LLM-B mock`, `STT-A mock`, `STT-B mock`) in the header.
- Choose a model name or a `Serving` cell on the Home page.
- Open `<ui_url>`, `<ui_url>#/llm-mock` or another `#/<id>` URL directly.
- Choose `REST API` in the header (opens `api.html`).

## Driving it with Paseo browser

Preconditions:

- `./scripts/verify-ui.py doctor` passes.

Read the active tab with `browser_evaluate` `() => document.querySelector('nav a.active')?.textContent`. The snapshot does not show which link is active.

- **List and Home.** Open `<ui_url>` and `browser_wait` for `Models and platforms`. The `navigation` has the links `Home`, `TTS mock`, `TTS-B mock (clone)`, `LLM mock`, `LLM-B mock`, `STT-A mock`, `STT-B mock`, `REST API`. The table has 6 model rows and the row `Mock without a tab` (version `gone:1`).
- **Home link.** Click `Serving` in the `Runpod` column of the `LLM mock` row. The hash is `#/llm-mock@runpod` and the visible heading reads `LLM mock llm · gemma-4-12b · Runpod · <mock_url>/runpod`.
- **Fallback.** Run `browser_navigate` to `<ui_url>#/nope`. The active link is `TTS mock` and the TTS tab shows.
- **No panel.** Since 2026-11-20 every mock type has a panel. To check it, add a temporary entry with `"type":"none"` to `<run_dir>/models.json` and to `ui/public/models.json`, reload, and click its link. The visible tab text ends with `No panel for type "none" yet. Add one with the model-ui skill.`. Run `down` after it: it restores `models.json`.
- **Hash.** Run `browser_navigate` to `<ui_url>#/llm-mock`. The active link is `LLM mock`, and the visible heading reads `LLM mock llm · gemma-4-12b · Vertex AI · <mock_url>/vertex` (or the platform that was picked last, see `platform-picker.md`).
- **Keep state.** With the key `test`, send `keep me` on `LLM mock` and `browser_wait` for `tok/s`. Click `TTS mock`, then `LLM mock`. The chat still shows `keep me` and `Echo: keep me. The sea is wide and deep.`.
- **Wake.** With the key `test`, open `<ui_url>#/llm-mock@runpod`, click `Wake up` and `browser_wait` for `Awake:` (about 5 s: the first call per platform waits `MOCK_WAKE_MS`). `mock.log` has `GET /runpod/health` and `mock cold start: wake runpod`. Click `Vertex AI`: the status reads `Not checked. Vertex AI waits for a free L4...`. Check that `mock.log` has no `/health` line from before the click.
- **Proof.** Save the screenshot after the keep-state step, the results of the `browser_evaluate` checks and the `mock.log` line of `keep me` as `model-tabs.*` in `<run_dir>/evidence/`.

## Gotchas

- `tabs-api-docs` cannot be checked against the mock. `api.html` reads `api/index.json`, which only `scripts/ui-deploy.py` writes, and the mock has no route for it. Report it as unreachable with that prerequisite.
- All tab panels stay mounted, so `main` has one `h1` per tab. Read the visible heading with `() => [...document.querySelectorAll('main h1')].filter(h => h.offsetParent).map(h => h.innerText)`.
- `tabs-bad-config` needs a broken `ui/public/models.json`, which `verify-ui.py` owns during a run. Do not edit it by hand in a shared run. Unit tests in `ui/src/lib.test.ts` cover `parseModels`.
- A `base_url` must start with `https://`, `http://localhost` or `http://127.0.0.1`, or the whole config fails to load.
- Every tab stays mounted. The TTS tab loads voices when the page opens, even when you open another tab. With no key, that call adds a `GET /v1/audio/voices 403 bad key` line to `mock.log`.
- `stt-mock` has a panel since 2026-11-20 (see `stt-transcribe.md`). `tabs-no-panel` needs the temporary entry above.
