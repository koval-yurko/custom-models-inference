mock_provider "google" {}
mock_provider "google-beta" {}

variables {
  project_id  = "p"
  region      = "us-central1"
  gateway_id  = "llm-a-gemma4"
  backend_url = "https://proxy"
  platforms   = ["vertex"]
  routes      = ["/v1/chat/completions"]
  deadlines   = { vertex = 300 }
}

run "paths_per_platform_plus_old" {
  command = apply

  assert {
    condition     = keys(output.openapi.paths) == ["/v1/chat/completions", "/vertex/v1/chat/completions"]
    error_message = "each route needs the old path and one path per platform"
  }
}

run "every_operation_calls_backend_with_append" {
  command = apply

  assert {
    condition     = alltrue(flatten([for p in values(output.openapi.paths) : [for m, op in p : op["x-google-backend"].address == "https://proxy" && op["x-google-backend"].path_translation == "APPEND_PATH_TO_ADDRESS" && op["x-google-backend"].deadline == 300]]))
    error_message = "every operation must call the backend with APPEND_PATH_TO_ADDRESS and the platform deadline"
  }
  assert {
    condition     = !contains(keys(output.openapi), "x-google-backend")
    error_message = "no top-level x-google-backend: each operation has its own"
  }
}

run "api_key_and_cors_preflight" {
  command = apply

  assert {
    condition     = output.openapi.security == [{ api_key = [] }]
    error_message = "the global default needs the api_key (paths to another backend use it)"
  }
  assert {
    condition     = output.openapi.securityDefinitions.api_key == { type = "apiKey", name = "x-api-key", in = "header" }
    error_message = "the API key must come from the x-api-key header"
  }
  assert {
    condition     = alltrue(flatten([for p in values(output.openapi.paths) : [for m, op in p : op.security == []]]))
    error_message = "the paths to the proxy have no gateway key check: the proxy checks x-api-key or Authorization: Bearer"
  }
  assert {
    condition     = alltrue([for p in values(output.openapi.paths) : p.options.security == []])
    error_message = "every path needs an OPTIONS operation without the API key, for the browser CORS preflight"
  }
}

run "operation_ids_unique" {
  command = apply

  variables {
    platforms   = ["vertex", "runpod"]
    deadlines   = { vertex = 300, runpod = 1200 }
    routes      = ["/v1/chat/completions", "/v1/models"]
    extra_paths = { "/v1beta/files" = { backend_url = "https://api", methods = ["get", "post"], deadline = 60 } }
  }

  assert {
    condition     = length(distinct(flatten([for p in values(output.openapi.paths) : [for op in values(p) : op.operationId]]))) == length(flatten([for p in values(output.openapi.paths) : [for op in values(p) : op.operationId]]))
    error_message = "operationId values must be unique"
  }
}

run "deadline_per_platform" {
  command = apply

  variables {
    platforms = ["vertex", "runpod"]
    deadlines = { vertex = 300, runpod = 1200 }
  }

  assert {
    condition     = output.openapi.paths["/runpod/v1/chat/completions"].post["x-google-backend"].deadline == 1200
    error_message = "a platform path uses the deadline of its platform"
  }
  assert {
    condition     = output.openapi.paths["/v1/chat/completions"].post["x-google-backend"].deadline == 300
    error_message = "the old path uses the deadline of the default (first) platform"
  }
}

run "extra_paths_get_prefix_and_own_backend" {
  command = apply

  variables {
    extra_paths = { "/v1beta/files" = { backend_url = "https://api", methods = ["get"], deadline = 60 } }
  }

  assert {
    condition     = alltrue([for k in ["/v1beta/files", "/vertex/v1beta/files"] : keys(output.openapi.paths[k]) == ["get", "options"]])
    error_message = "an extra path gets the old path and a prefixed path, each with its methods and options"
  }
  assert {
    condition     = alltrue([for k in ["/v1beta/files", "/vertex/v1beta/files"] : output.openapi.paths[k].get["x-google-backend"].address == "https://api" && output.openapi.paths[k].get["x-google-backend"].deadline == 60])
    error_message = "an extra path goes to its own backend"
  }
}

run "path_parameters" {
  command = apply

  variables {
    platforms = ["vertex", "runpod"]
    deadlines = { vertex = 300, runpod = 300 }
    extra_paths = {
      "/v1beta/files/{id}/versions/{version_id}" = { backend_url = "https://api", methods = ["get"], deadline = 30 }
    }
  }

  assert {
    condition = alltrue([for k in ["/v1beta/files/{id}/versions/{version_id}", "/runpod/v1beta/files/{id}/versions/{version_id}"] :
    alltrue([for m in ["get", "options"] : output.openapi.paths[k][m].parameters == [{ name = "id", in = "path", required = true, type = "string" }, { name = "version_id", in = "path", required = true, type = "string" }]])])
    error_message = "each {name} in a path is a required path parameter, on every method and on options"
  }
  assert {
    condition     = !contains(keys(output.openapi.paths["/v1/chat/completions"].post), "parameters") && !contains(keys(output.openapi.paths["/runpod/v1/chat/completions"].options), "parameters")
    error_message = "a path without {name} has no parameters key (the documents of the other models do not change)"
  }
}

run "sa_id_max_30" {
  command = apply

  assert {
    condition     = length(google_service_account.this.account_id) <= 30
    error_message = "the gateway SA ID must be 30 chars or less"
  }
  assert {
    condition     = output.address == "google_api_gateway_gateway.this" && output.gateway_url == "https://${google_api_gateway_gateway.this.default_hostname}"
    error_message = "outputs for scripts"
  }
}

run "gateway_id_max_27" {
  command = plan

  variables {
    gateway_id = "a-gateway-id-that-is-too-long"
  }
  expect_failures = [var.gateway_id]
}

run "extra_path_to_another_backend_keeps_the_gateway_key" {
  command = apply

  variables {
    extra_paths = {
      "/v1beta/files" = { backend_url = "https://stt-api", methods = ["get"], deadline = 30 }
      "/health"       = { backend_url = "https://proxy", methods = ["get"], deadline = 300, proxy = true }
    }
  }

  assert {
    condition     = !contains(keys(output.openapi.paths["/v1beta/files"].get), "security") && !contains(keys(output.openapi.paths["/vertex/v1beta/files"].get), "security")
    error_message = "a path to another backend keeps the global gateway key check"
  }
  assert {
    condition     = output.openapi.paths["/health"].get.security == [] && output.openapi.paths["/v1/chat/completions"].post.security == []
    error_message = "every path to the proxy (also an extra path such as the wake route) leaves the key check to the proxy"
  }
}

# A WebSocket path (STT-B /v1/listen) needs the backend protocol http/1.1 (research 16, platform spike).
run "extra_path_protocol" {
  command = apply

  variables {
    extra_paths = {
      "/v1/listen"   = { backend_url = "https://proxy", methods = ["get"], deadline = 3600, proxy = true, protocol = "http/1.1" }
      "/v1beta/file" = { backend_url = "https://api", methods = ["get"], deadline = 60 }
    }
  }

  assert {
    condition     = alltrue([for k in ["/v1/listen", "/vertex/v1/listen"] : output.openapi.paths[k].get["x-google-backend"].protocol == "http/1.1"])
    error_message = "an extra path with protocol sets it on its backend"
  }
  assert {
    condition     = !contains(keys(output.openapi.paths["/v1beta/file"].get["x-google-backend"]), "protocol")
    error_message = "a path without protocol has no protocol key (the other API configs stay the same)"
  }
}
