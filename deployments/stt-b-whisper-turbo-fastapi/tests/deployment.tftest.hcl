mock_provider "google" {
  # The gateway module needs an https backend URL.
  mock_resource "google_cloud_run_v2_service" {
    defaults = { uri = "https://svc" }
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

override_data {
  target = data.google_monitoring_notification_channel.slack
  values = { name = "projects/p/notificationChannels/1" }
}

override_data {
  target = data.google_service_account.stt_api
  values = { email = "stt-a-qwen3-asr-diar-api@p.iam.gserviceaccount.com" }
}

override_data {
  target = data.google_cloud_run_v2_service.stt_api
  values = { name = "stt-a-qwen3-asr-diar-api", uri = "https://stt-api" }
}

variables {
  project_id      = "p"
  modal_workspace = "ws"
}

run "vertex_invoke_routes" {
  command = apply

  assert {
    condition     = output.vertex.model_upload.model.containerSpec.imageUri == "us-central1-docker.pkg.dev/p/models/stt-b-whisper-turbo-fastapi:0.3.2"
    error_message = "the image must come from the models repo with the image_tag"
  }
  assert {
    condition     = output.vertex.model_upload.model.containerSpec.predictRoute == null && output.vertex.model_upload.model.containerSpec.invokeRoutePrefix == "/*"
    error_message = "invoke routes: 1 endpoint serves /v1beta/interactions and /predict"
  }
  assert {
    condition     = output.vertex.model_upload.model.artifactUri == "gs://p-models/stt-a-qwen3-asr-diar/pyannote/"
    error_message = "AIP_STORAGE_URI must point at the STT-A Pyannote copy"
  }
  assert {
    condition     = output.vertex.deployed_model.dedicatedResources.minReplicaCount == 0 && output.vertex.deployed_model.dedicatedResources.maxReplicaCount == 1
    error_message = "scale to 0, at most 1 replica"
  }
  assert {
    condition     = google_storage_bucket_iam_member.model_audio.bucket == "p-stt-audio" && google_storage_bucket_iam_member.model_audio.role == "roles/storage.objectViewer"
    error_message = "the Vertex AI SA reads gs:// audio in the STT audio bucket only"
  }
}

run "platforms_and_modal" {
  command = apply

  assert {
    condition     = tolist(output.platforms) == tolist(["modal"])
    error_message = "only modal serves; vertex and runpod have serve: false"
  }
  assert {
    condition     = output.modal.command == ["python3", "-m", "whisper_engine.main"] && output.modal.volume == "stt-a-weights" && output.modal.hf_repos == {}
    error_message = "Modal starts whisper_engine and reads Pyannote from the STT-A Volume, with no fill"
  }
  assert {
    condition     = output.modal.env.MODEL == "/models/stt-a-qwen3-asr-diar/pyannote" && output.modal.env.SETUP_ASR == "whisper-large-v3-turbo"
    error_message = "MODEL is the Pyannote folder on the Volume; the setup record names Whisper"
  }
  assert {
    condition     = output.targets.modal.url == "https://ws--stt-b-whisper-turbo-fastapi.modal.run"
    error_message = "the Modal URL follows the app name"
  }
  assert {
    condition     = output.modal.max_inputs == 3 && output.modal.timeout == 7200 && output.modal.gpus == ["L4"]
    error_message = "live mode: 2 live sessions and 1 file job per container, sessions up to 2 h, L4 only"
  }
}

run "long_audio" {
  command = apply

  assert {
    condition = alltrue([for p in ["/v1beta/interactions", "/modal/v1beta/interactions", "/modal/v1/audio/transcriptions"] :
    module.model.openapi.paths[p].post["x-google-backend"].deadline == 1800])
    error_message = "2 hours of audio take minutes: the gateway must wait 1800 s for the GPU routes"
  }
  assert {
    condition     = module.model.openapi.paths["/modal/v1beta/files/{id}/transcribe"].post["x-google-backend"].deadline == 900 && module.model.openapi.paths["/v1beta/files"].get["x-google-backend"].deadline == 30
    error_message = "transcribe in the files flow waits as long as the STT API service (900 s)"
  }
}

run "own_ui_page" {
  command = apply

  assert {
    condition     = output.ui.type == "stt" && [for m in output.ui.features.models : m.id] == ["stt-b"] && output.ui.features.wake == "/health"
    error_message = "STT-B has its own STT tab: every run uses stt-b, and Wake up calls the STT-B /health"
  }
  assert {
    condition     = [for p in output.ui.platforms : p.id] == ["modal"]
    error_message = "the platform picker lists the STT-B platforms that serve"
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.stt_api_gateway.name == "stt-a-qwen3-asr-diar-api" && google_cloud_run_v2_service_iam_member.stt_api_gateway.role == "roles/run.invoker"
    error_message = "the STT-B gateway may call the STT-A files service"
  }
}

run "api_docs" {
  command = apply

  assert {
    condition     = jsonencode(keys(output.api_docs.paths)) == jsonencode(sort(concat(["/health", "/predict", "/v1/audio/transcriptions", "/v1/listen", "/v1/listen/speakers", "/v1beta/interactions"], keys(yamldecode(file("../stt-a-qwen3-asr-diar/files_paths.yaml")).paths)))) && [for s in output.api_docs.servers : s["x-platform"]] == ["modal", "modal"]
    error_message = "the Swagger UI document has the GPU routes, the wake route, the live route and every STT API path, and 1 server per serving platform plus the default"
  }
  assert {
    condition     = !contains(keys(output.api_docs.paths["/v1/listen"]), "servers") && !contains(keys(output.api_docs.paths["/v1/listen"].get), "security") && module.model.openapi.paths["/modal/v1/listen"].get["x-google-backend"].protocol == "http/1.1"
    error_message = "the live route is on the gateway (its servers, the API key), never on the Modal URL"
  }
}
