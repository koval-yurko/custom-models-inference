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
  mock_resource "runpod_network_volume" {
    defaults = { id = "vol1" }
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

variables {
  project_id      = "p"
  modal_workspace = "ws"
}

run "gateway_requires_api_key" {
  command = apply

  assert {
    condition     = module.model.openapi.security == [{ api_key = [] }]
    error_message = "every path must need the api_key"
  }
  assert {
    # The proxy checks the key on its paths (interactions, transcriptions, /health); the gateway checks it on the stt_api paths.
    condition = alltrue([for path, p in module.model.openapi.paths : alltrue([for m, op in p :
      m == "options" || length(regexall("/(v1beta/interactions|v1/audio/transcriptions|health)$", path)) > 0 ? op.security == [] : !contains(keys(op), "security")
    ])])
    error_message = "OPTIONS and the proxy paths have no gateway key check; the stt_api paths keep it"
  }
  assert {
    condition = toset(keys(module.model.openapi.paths)) == toset(flatten([for prefix in concat([""], [for p in module.model.serving_platforms : "/${p}"]) : [
      for p in ["/v1beta/files", "/v1beta/files/{id}", "/v1beta/files/{id}/audio", "/v1beta/files/{id}/reference", "/v1beta/files/{id}/transcribe", "/v1beta/files/{id}/versions/{version_id}", "/v1beta/files/{id}/versions/{version_id}/names", "/v1beta/files/{id}/versions/{version_id}/score", "/v1beta/interactions", "/v1beta/scores", "/v1beta/speakers", "/v1beta/speakers/known", "/v1beta/speakers/{id}", "/v1beta/speakers/{id}/samples", "/v1beta/speakers/{id}/samples/{sample_id}", "/v1beta/speakers/{id}/samples/{sample_id}/audio", "/v1beta/uploads", "/v1/audio/transcriptions", "/health"] : "${prefix}${p}"
    ]]))
    error_message = "the gateway exposes the interactions, OpenAI transcriptions and files paths, the old ones and /<platform>/ for each platform that serves in deploy.yaml, plus the wake-up route GET /health"
  }
  assert {
    # The api_docs precondition already fails on an undocumented route; this checks the document itself.
    condition     = length(output.api_docs.paths) == 19 && keys(output.api_docs.paths["/v1beta/files/{id}/reference"]) == ["delete", "get", "parameters", "put"]
    error_message = "the Swagger UI document has every gateway path once, with its methods and path parameters"
  }
  assert {
    condition = alltrue(flatten([for path, ops in module.model.openapi.paths : [
      for op in values(ops) : op["x-google-backend"].address == module.stt_api.url && op["x-google-backend"].path_translation == "APPEND_PATH_TO_ADDRESS"
    ] if !endswith(path, "/v1beta/interactions") && !endswith(path, "/v1/audio/transcriptions") && !endswith(path, "/health")]))
    error_message = "every operation of the STT API service paths must carry its own backend (API Gateway ignores it on a path)"
  }
  assert {
    condition = alltrue(flatten([for path in ["/v1beta/interactions", "/modal/v1beta/interactions", "/v1/audio/transcriptions", "/modal/v1/audio/transcriptions"] : [
      for op in values(module.model.openapi.paths[path]) : op["x-google-backend"].address == module.model.proxy_url && op["x-google-backend"].deadline == 300
    ]]))
    error_message = "transcription calls go to the CORS proxy with the 300 s deadline"
  }
  assert {
    condition     = module.model.openapi.paths["/modal/health"].get["x-google-backend"].address == module.model.proxy_url
    error_message = "the wake-up route starts the GPU engine through the CORS proxy, not the STT API service"
  }
  assert {
    condition = alltrue([for prefix in ["", "/modal"] : (
      module.model.openapi.paths["${prefix}/v1beta/files/{id}/transcribe"].post["x-google-backend"].deadline == 300
      && module.model.openapi.paths["${prefix}/v1beta/scores"].get["x-google-backend"].deadline == 300
      && module.model.openapi.paths["${prefix}/v1beta/files"].get["x-google-backend"].deadline == 30
      && module.model.openapi.paths["${prefix}/v1beta/uploads"].post["x-google-backend"].deadline == 30
      && module.model.openapi.paths["${prefix}/v1beta/files/{id}/reference"].put["x-google-backend"].deadline == 30
    )])
    error_message = "transcribe and scores wait up to 300 s, the other files routes 30 s"
  }
  assert {
    condition = alltrue([
      for op in concat(values(module.model.openapi.paths["/v1beta/files/{id}/versions/{version_id}"]), values(module.model.openapi.paths["/modal/v1beta/files/{id}/versions/{version_id}/score"])) :
      toset([for p in op.parameters : "${p.name}:${p["in"]}:${p.required}:${p.type}"]) == toset(["id:path:true:string", "version_id:path:true:string"])
    ])
    error_message = "the path parameters id and version_id must be declared on each operation"
  }
  assert {
    condition = alltrue([
      for path in ["/v1beta/files/{id}", "/v1beta/files/{id}/transcribe", "/modal/v1beta/files/{id}/audio", "/modal/v1beta/files/{id}/reference"] : alltrue([
        for op in values(module.model.openapi.paths[path]) : [for p in op.parameters : p.name] == ["id"]
      ])
    ])
    error_message = "the path parameter id must be declared on each operation that uses it"
  }
  assert {
    condition     = google_cloud_run_v2_service_iam_member.stt_api_gateway.member == "serviceAccount:${module.model.gateway_service_account_email}"
    error_message = "the gateway SA may call the STT API service"
  }
}
