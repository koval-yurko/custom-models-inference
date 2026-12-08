mock_provider "google" {
  # The gateway module needs an https backend URL.
  mock_resource "google_cloud_run_v2_service" {
    defaults = { uri = "https://proxy" }
  }
}
mock_provider "google-beta" {}
mock_provider "runpod" {}

override_data {
  target = data.google_monitoring_notification_channel.slack
  values = { name = "projects/p/notificationChannels/1" }
}

variables {
  project_id      = "p"
  modal_workspace = "ws"
}

run "modal_app" {
  command = apply

  assert {
    condition     = output.platforms == tolist(["modal"]) && output.targets.modal.url == "https://ws--tts-b-qwen3-tts-vllm-omni.modal.run"
    error_message = "Modal is the only platform; the app name is the web label"
  }
  assert {
    condition     = output.modal.image == "us-central1-docker.pkg.dev/p/models/tts-b-qwen3-tts-vllm-omni:0.1.0" && output.modal.volume == "tts-b-weights"
    error_message = "the thin image from the models repo; the Volume of the spike"
  }
  assert {
    condition     = slice(output.modal.command, 0, 4) == ["vllm", "serve", "/models/tts-b-qwen3-tts/base", "--omni"] && output.modal.hf_repos == { base = "Qwen/Qwen3-TTS-12Hz-1.7B-Base" }
    error_message = "vllm serve --omni on the Base checkpoint that modal.py fills into base/"
  }
  assert {
    condition     = contains(output.modal.command, "--disable-websocket-compression")
    error_message = "Modal closes a WebSocket at once when the server accepts permessage-deflate (research 16, fact 4)"
  }
  assert {
    condition     = jsondecode(element(output.modal.command, length(output.modal.command) - 1))["0"].gpu_memory_utilization == 0.4
    error_message = "the stage overrides are the last argument, as JSON"
  }
  assert {
    condition     = output.modal.timeout == 3600 && output.targets.modal.deadline == 3600 && output.modal.max_inputs == 10
    error_message = "long streams (3600 s) and 10 parallel requests"
  }
}

run "gateway" {
  command = apply

  assert {
    condition     = toset(keys(module.model.openapi.paths)) == toset(["/v1/audio/speech", "/modal/v1/audio/speech", "/health", "/modal/health", "/v1/audio/speech/stream", "/modal/v1/audio/speech/stream"])
    error_message = "the speech route, the WebSocket route and the wake route (GET /health), old paths and /modal/"
  }
  assert {
    condition     = keys(module.model.openapi.paths["/health"]) == ["get", "options"] && module.model.openapi.paths["/v1/audio/speech"].post["x-google-backend"].deadline == 3600
    error_message = "GET for the wake route; the speech route has the 3600 s deadline"
  }
  assert {
    condition     = length(module.scale_alerts) == 0
    error_message = "no Vertex AI endpoint, so no log alert"
  }
}

run "first_apply_deadline" {
  command = plan

  variables {
    deadline = 600
  }

  assert {
    condition     = output.targets.modal.deadline == 600 && output.modal.timeout == 3600
    error_message = "the first apply (gateway without streaming) uses 600; the Modal function keeps 3600"
  }
}

run "ui_tab" {
  command = apply

  assert {
    condition     = output.ui.type == "tts" && output.ui.model == "Qwen/Qwen3-TTS-12Hz-1.7B-Base" && output.ui.features.clone && output.ui.features.wake == "/health"
    error_message = "the TTS panel with voice clone and the wake-up route"
  }
  assert {
    condition     = [for p in output.ui.platforms : p.id] == ["modal"] && endswith(output.ui.base_url, "/modal")
    error_message = "1 platform tab entry: Modal"
  }
}

run "api_docs" {
  command = apply

  assert {
    condition     = keys(output.api_docs.paths) == ["/health", "/v1/audio/speech", "/v1/audio/speech/stream"] && [for s in output.api_docs.servers : s["x-platform"]] == ["modal", "modal"]
    error_message = "the Swagger UI document has the speech route, the WebSocket route and the wake route, without the voice list (TTS-B has no fixed voices)"
  }
  assert {
    condition     = !contains(keys(output.api_docs.paths["/v1/audio/speech/stream"]), "servers") && !contains(keys(output.api_docs.paths["/v1/audio/speech/stream"].get), "security") && module.model.openapi.paths["/modal/v1/audio/speech/stream"].get["x-google-backend"].protocol == "http/1.1"
    error_message = "the WebSocket route is on the gateway (its servers, the API key), never on the Modal URL"
  }
}
