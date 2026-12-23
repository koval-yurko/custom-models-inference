# LLM routes

The LLM-B tab (type `llm-routes`) calls the model through fixed routes, not a chat. The user picks a route with a radio button (`/extract` or `/generate`), fills its fields and clicks `Send`. The answer shows as text or JSON, with HTTP status, answer time, total time and the request as curl.

## Sub-features

- `routes-pick` shows 1 radio per entry in `features.routes`. The first route (`/extract`) is selected by default.
- `routes-extract` sends `POST /extract` with `text`, `max_tokens` and an optional `schema`, and shows the JSON answer.
- `routes-schema` checks the `JSON schema` field before the call. Invalid JSON shows `The schema is not valid JSON: ...`, and a value that is not an object shows `The schema must be a JSON object.`. An empty field sends no `schema`.
- `routes-generate` sends `POST /generate` with `prompt`, `max_tokens` and `temperature`, and shows the text answer.
- `routes-curl` shows the request as curl with `$KEY` in the closed `Request as curl` box.
- `routes-wake` shows the shared `Wake up` control (see `model-tabs.md`). It calls `GET /health`.

## How to get to it (user POV)

- Choose the tab link `LLM-B mock` in the header, or the model name on the Home page.
- Open `<ui_url>#/llm-routes-mock` directly.

## Driving it with Paseo browser

Preconditions:

- `./scripts/verify-ui.py doctor` passes.
- The API key `test` is entered (see `api-key.md`).

- **Open the tab.** Run `browser_new_tab` with `<ui_url>#/llm-routes-mock` and `browser_wait` for `JSON schema`. The heading reads `LLM-B mock llm-routes · qwen3.5-9b · <mock_url>`. The radio `/extract` is checked. The `Text` field holds `Ada Lovelace met Charles Babbage in London on 5 June 1833. Both later worked with the Royal Society.`.
- **Extract.** Click `Send`, then `browser_wait` for `schema_given`. The answer is `{"people":["Ada Lovelace","Charles Babbage"],"organizations":["Royal Society"],"places":["London"],"dates":["5 June 1833"],"schema_given":false}`. The timings show `HTTP 200`, `Answer` and `Total`. `mock.log` has `POST /extract {"text":"Ada Lovelace met ...","max_tokens":512}`.
- **Generate.** Click the radio `/generate`. The fields change to `Prompt` (`Say hello in 5 words.`), `max_tokens` and `temperature`. Click `Send`, then `browser_wait` for `Echo: Say hello in 5 words.`. `mock.log` has `POST /generate {"prompt":"Say hello in 5 words.","max_tokens":512,"temperature":0.7}`.
- **Proof.** Save the screenshot, the panel `innerText` after each `Send` and the `mock.log` lines as `llm-routes.*` in `<run_dir>/evidence/`.

## Gotchas

- This model has 1 platform and no picker, so the `mock.log` paths have no platform prefix (`POST /extract`).
- The mock `/extract` answer is fixed for the default text. Check the request body in `mock.log`, not only the answer.
- The schema check runs in the browser. An invalid schema sends no request, so `mock.log` has no new line.
