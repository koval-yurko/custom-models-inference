# OpenAI-style clients (Meetily)

This page tells an OpenAI-compatible client how to call the models. The first client is Meetily. Its contract is
`docs/architecture/model-interfaces.md` in the `meetily-own` repo (commit `8379fc3`, 2026-12-06). This page compares
that contract with what the models serve today.

## Settings for the LLM (summaries)

Use LLM-A (Gemma 4 12B on vLLM). Meetily setting names are in brackets.

| Setting | Value |
|---|---|
| Provider (`MEETILY_LLM_PROVIDER`) | `openai-compatible` |
| Base URL (`MEETILY_LLM_BASE_URL`) | `<gateway>/modal` or `<gateway>/runpod`. `<gateway>` is the output `gateway_url` of `deployments/llm-a-gemma4-12b-vllm`. Meetily adds `/v1/chat/completions`. An OpenAI SDK client sets `base_url=<gateway>/modal/v1`. |
| API key (`MEETILY_LLM_API_KEY`) | The shared gateway API key (`infra/README.md`, "Get the API key"). Send it as `Authorization: Bearer <key>` (the OpenAI SDK default) or as `x-api-key`. |
| Model (`MEETILY_LLM_MODEL`) | `gemma-4-12b` |
| Context size (`MEETILY_LLM_CONTEXT_TOKENS`) | `32768` (`--max-model-len`). Meetily takes 300 tokens off for each chunk. |

Pick a platform in the base URL. A URL without a platform segment goes to the default platform (the first one that
serves in `deploy.yaml`). Vertex AI does not serve LLM-A now (`serve: false`).

## Field check: Meetily LLM contract and LLM-A

| Meetily needs | LLM-A | Status |
|---|---|---|
| `POST {base_url}/v1/chat/completions` | Gateway route `/v1/chat/completions` and `/<platform>/v1/chat/completions` | OK |
| `Authorization: Bearer <api_key>` | The CORS proxy takes the Bearer key (or `x-api-key`) | OK since this change |
| `model`, `messages` (system message first), `max_tokens`, `temperature` | Stock vLLM OpenAI server | OK |
| `stream: true`, text deltas | vLLM SSE. The gateway streams after `scripts/gateway-streaming.py` (deployment README, "Deploy"). The proxy streams the answer through. | OK |
| `response_format` JSON | vLLM structured output: `{"type": "json_object"}` or `json_schema` (`infra/api/openai-chat.yaml`) | OK |
| `usage.prompt_tokens`, `usage.completion_tokens` | vLLM fills `usage` in a non-streaming answer. In a stream, only with `stream_options: {"include_usage": true}`. | OK. Meetily must send `include_usage` to get tokens in a stream. |
| `finish_reason` `stop` or `length` | vLLM sends `stop`, `length` and `tool_calls` | OK |
| Answer text without thinking | `--reasoning-parser=gemma4` moves thinking out of `content`. Thinking is off by default. | OK |
| Errors: `401` wrong key | Proxy: `401`, OpenAI error body, `code: invalid_api_key` | OK |
| Errors: `429` and `5xx` | `429` with `Retry-After: 30` while a platform starts. `502` from the proxy, `504` when a warm request is too slow. | See "Limits" |

## Limits the client must know

- Cold start. Every platform scales to 0. The first call after an idle time starts a GPU: measured 228 s on Runpod and
  336 s to 343 s on Modal (2026-12-03 to 2026-12-05). The proxy answers `429` with `Retry-After: 30` until the model answers. Meetily
  retries a `429` only 3 times in about 7 s, and its LLM timeout is 120 s. So Meetily must wake the model before it
  needs it: `GET <gateway>/<platform>/health` with the key, then repeat until `200`. The wake-up is client work.
- Output length and time. The model writes about 25 tokens per second. Modal and Runpod stop an answer at 4096 new
  tokens (`--override-generation-config`), about 3 minutes. A non-streaming call with Meetily's 120 s timeout gets
  about 3000 tokens at most. Use `stream: true` for long summaries, or keep `max_tokens` at 2500 or less.
- Gateway deadline. One answer can take 300 s at most. After that the gateway closes the connection.
- 1 replica. Each platform runs 1 GPU (`workers_max: 1`, `max_replicas = 1`). Calls in parallel share it and get slower.

## Not served yet

- Batch STT (`POST /v1/audio/transcriptions`) and streaming STT (WebSocket) for Meetily. Each has its own Flowly card.
- LLM-B serves only `/generate` and `/extract`, not `/v1/chat/completions`. Use LLM-A for Meetily.
