mock_provider "google" {
  # The gateway module needs an https backend URL.
  mock_resource "google_cloud_run_v2_service" {
    defaults = { uri = "https://proxy" }
  }
}
mock_provider "google-beta" {}
mock_provider "runpod" {
  mock_resource "runpod_serverless_endpoint" {
    defaults = { request_urls = { base = "https://ep1.api.runpod.ai" } }
  }
}

# The registry credential of infra/core, found by name. The mock provider cannot fill the data source.
override_module {
  target  = module.model.module.runpod[0].module.registry[0]
  outputs = { id = "reg1" }
}

variables {
  project_id      = "p"
  modal_workspace = "ws"
}

run "gateway_requires_api_key" {
  command = apply

  override_data {
    target = data.google_monitoring_notification_channel.slack
    values = { name = "projects/p/notificationChannels/1" }
  }

  assert {
    condition     = module.model.openapi.security == [{ api_key = [] }]
    error_message = "every path must need the api_key"
  }
  assert {
    condition     = module.model.openapi.securityDefinitions.api_key == { type = "apiKey", name = "x-api-key", in = "header" }
    error_message = "the API key must come from the x-api-key header"
  }
  assert {
    condition     = alltrue(flatten([for p in values(module.model.openapi.paths) : [for m, op in p : m == "options" || !contains(keys(op), "security")]]))
    error_message = "only the OPTIONS (CORS preflight) operations may override the global security"
  }
  assert {
    condition     = alltrue([for p in values(module.model.openapi.paths) : p.options.security == []])
    error_message = "every path needs an OPTIONS operation without the API key, for the browser CORS preflight"
  }
  assert {
    condition     = keys(output.api_docs.paths) == ["/health", "/v1/chat/completions"] && [for s in output.api_docs.servers : s["x-platform"]] == ["modal", "modal", "runpod"]
    error_message = "the Swagger UI document has every gateway route once (no platform prefix) and 1 server per serving platform plus the default"
  }
  assert {
    condition     = keys(module.model.openapi.paths) == ["/health", "/modal/health", "/modal/v1/chat/completions", "/runpod/health", "/runpod/v1/chat/completions", "/v1/chat/completions"]
    error_message = "the gateway exposes the chat route and the wake route (GET /health): the old path and 1 path per serving platform (modal, runpod; vertex has serve: false)"
  }
  assert {
    condition     = alltrue([for p in values(module.model.openapi.paths) : try(p.post, p.get)["x-google-backend"].address == "https://proxy" && try(p.post, p.get)["x-google-backend"].path_translation == "APPEND_PATH_TO_ADDRESS"])
    error_message = "the gateway must call the CORS proxy (it adds the CORS headers) and pass the path (it picks the platform)"
  }
}

run "service_accounts" {
  command = apply

  override_data {
    target = data.google_monitoring_notification_channel.slack
    values = { name = "projects/p/notificationChannels/1" }
  }

  assert {
    condition     = length("${module.model.gateway_id}-gw") <= 30
    error_message = "the gateway SA ID must be 30 chars or less"
  }
}

run "outputs_for_scripts" {
  command = apply

  override_data {
    target = data.google_monitoring_notification_channel.slack
    values = { name = "projects/p/notificationChannels/1" }
  }

  assert {
    condition     = output.gateway_address == "module.model.module.gateway.google_api_gateway_gateway.this"
    error_message = "gateway-streaming.py imports the gateway at this address"
  }
  assert {
    condition     = output.platforms == tolist(["modal", "runpod"]) && module.model.platforms == tolist(["modal", "vertex", "runpod"])
    error_message = "LLM-A serves on modal (default) and runpod; vertex stays with serve: false"
  }
  assert {
    condition     = output.vertex.name == "llm-a-gemma4-12b-vllm" && output.gateway_id == "llm-a-gemma4"
    error_message = "the Vertex AI name and the gateway ID must stay"
  }
  assert {
    condition     = output.ui.base_url == "${output.gateway_url}/modal" && output.ui.id == "llm-a-gemma4" && output.ui.features.wake == "/health"
    error_message = "the ui base_url is the default platform path"
  }
  assert {
    condition     = length(output.ui.platforms) == 2 && output.ui.platforms[0].id == "modal" && output.ui.platforms[1].id == "runpod" && !contains(keys(output.ui.features), "cold_start")
    error_message = "cold_start moves from features into each platform entry"
  }
}

run "runpod_flags" {
  command = apply

  override_data {
    target = data.google_monitoring_notification_channel.slack
    values = { name = "projects/p/notificationChannels/1" }
  }

  assert {
    condition     = !strcontains(module.model.runpod_args, "--kv-cache-dtype") && !strcontains(module.model.runpod_args, "runai_streamer")
    error_message = "Runpod gives Ampere GPUs (no FP8) and has no GCS weights: no vertex-only flags"
  }
  assert {
    condition     = strcontains(module.model.runpod_args, "--revision=1d2c2d7f2466070e69d6fb3fd5ce9a7d75f2f6ee") && strcontains(module.model.runpod_args, "--model=google/gemma-4-12B-it-qat-w4a16-ct")
    error_message = "Runpod downloads the pinned Hugging Face commit"
  }
  assert {
    condition     = strcontains(module.model.runpod_args, "--enable-auto-tool-choice") && strcontains(module.model.runpod_args, "--tool-call-parser=gemma4") && strcontains(module.model.runpod_args, "--reasoning-parser=gemma4")
    error_message = "Runpod serves OpenAI tool calls with the gemma4 tool and reasoning parsers"
  }
  assert {
    condition     = strcontains(module.model.runpod_args, "--logits-processors=gemma4_channel_guard:Gemma4ChannelGuard --override-generation-config.max_new_tokens=4096")
    error_message = "Runpod bans the <|channel> loop after text (issue #1) and caps the output tokens, as the Modal command"
  }
}

run "modal_image_and_weights" {
  command = apply

  override_data {
    target = data.google_monitoring_notification_channel.slack
    values = { name = "projects/p/notificationChannels/1" }
  }

  assert {
    condition     = output.modal.image == "us-central1-docker.pkg.dev/p/models/llm-a-gemma4-12b-vllm:0.2.1" && output.modal.hf_repos == { model = "google/gemma-4-12B-it-qat-w4a16-ct" }
    error_message = "Modal gets the thin own image of image/ and the weights in the Volume folder model"
  }
  assert {
    condition     = contains(output.modal.command, "/models/gemma-4-12b-it-qat-w4a16/model") && !contains(output.modal.command, "--kv-cache-dtype=fp8")
    error_message = "vllm serve reads the Volume folder; no FP8 KV cache (the A10 has no FP8)"
  }
  assert {
    condition     = contains(output.modal.command, "--enable-auto-tool-choice") && contains(output.modal.command, "--tool-call-parser=gemma4") && contains(output.modal.command, "--reasoning-parser=gemma4")
    error_message = "Modal serves OpenAI tool calls with the gemma4 tool and reasoning parsers, as spec.args"
  }
  assert {
    condition     = contains(output.modal.command, "--logits-processors=gemma4_channel_guard:Gemma4ChannelGuard") && contains(output.modal.command, "--override-generation-config={\"max_new_tokens\": 4096}")
    error_message = "Modal bans the <|channel> loop after text (issue #1) and caps the output tokens"
  }
  assert {
    condition     = strcontains(module.model.runpod_args, "--model=google/gemma-4-12B-it-qat-w4a16-ct")
    error_message = "Runpod downloads the weights from Hugging Face (own image, no volume)"
  }
}
