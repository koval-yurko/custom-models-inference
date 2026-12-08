# No providers: the module has only an output. The gateway document here has the shape of infra/modules/gateway.
variables {
  title     = "Test model"
  base_url  = "https://gw.example"
  platforms = ["modal", "runpod"]
  contracts = ["../../api/common.yaml", "../../api/gemini-interactions.yaml", "../../api/stt-files.yaml"]
  gateway_openapi = {
    paths = {
      "/v1beta/interactions"        = { post = {}, options = {} }
      "/modal/v1beta/interactions"  = { post = {}, options = {} }
      "/runpod/v1beta/interactions" = { post = {}, options = {} }
      "/health"                     = { get = {}, options = {} }
      "/modal/health"               = { get = {}, options = {} }
      "/v1beta/files/{id}"          = { get = {}, delete = {}, options = {} }
    }
  }
}

run "paths_without_prefix_and_only_gateway_operations" {
  command = plan

  assert {
    condition     = keys(output.openapi.paths) == ["/health", "/v1beta/files/{id}", "/v1beta/interactions"]
    error_message = "paths must be the gateway paths without the platform prefix"
  }
  assert {
    # gemini-interactions.yaml also has /predict, which this gateway does not pass.
    condition     = !contains(keys(output.openapi.paths), "/predict")
    error_message = "a contract operation without a gateway path must stay out"
  }
  assert {
    condition     = keys(output.openapi.paths["/v1beta/interactions"]) == ["post"]
    error_message = "OPTIONS (CORS preflight) must stay out of the documentation"
  }
  assert {
    condition     = output.openapi.paths["/v1beta/files/{id}"].parameters[0].name == "id"
    error_message = "each {name} in a path must become a path parameter"
  }
}

run "one_server_per_platform_plus_default" {
  command = plan

  assert {
    condition     = [for s in output.openapi.servers : s.url] == ["https://gw.example", "https://gw.example/modal", "https://gw.example/runpod"]
    error_message = "servers: the default (no prefix), then 1 per platform"
  }
  assert {
    condition     = output.openapi.servers[0]["x-platform"] == "modal"
    error_message = "the default server belongs to the first platform"
  }
  assert {
    condition     = output.openapi.components.securitySchemes.api_key.name == "x-api-key" && jsonencode(output.openapi.security) == jsonencode([{ api_key = [] }])
    error_message = "every operation needs the x-api-key header"
  }
  assert {
    condition     = !contains(keys(output.openapi.components.securitySchemes), "bearer")
    error_message = "without bearer = true, the document shows only the x-api-key scheme"
  }
}

run "undocumented_route_fails" {
  command = plan

  variables {
    gateway_openapi = {
      paths = {
        "/v1beta/interactions" = { post = {}, options = {} }
        "/v1beta/new-route"    = { post = {}, options = {} }
      }
    }
  }

  expect_failures = [output.openapi]
}

run "no_platforms_one_server" {
  command = plan

  variables {
    platforms = []
    contracts = ["../../api/common.yaml", "../../api/openai-speech.yaml"]
    gateway_openapi = {
      paths = {
        "/v1/audio/speech" = { post = {}, options = {} }
        "/v1/audio/voices" = { get = {}, options = {} }
      }
    }
  }

  assert {
    condition     = output.openapi.servers == [{ url = "https://gw.example", description = "Gateway" }]
    error_message = "without platforms there is 1 server (the gateway URL) and no x-platform"
  }
  assert {
    condition     = keys(output.openapi.paths) == ["/v1/audio/speech", "/v1/audio/voices"]
    error_message = "without platforms every gateway path is a route"
  }
}

run "bearer_is_an_alternative" {
  command = plan

  variables {
    bearer = true
  }

  assert {
    condition     = jsonencode(output.openapi.security) == jsonencode([{ api_key = [] }, { bearer = [] }]) && output.openapi.components.securitySchemes.bearer.scheme == "bearer"
    error_message = "with bearer = true, x-api-key or Authorization: Bearer (either one)"
  }
}

run "direct_path_has_own_server" {
  command = plan

  variables {
    contracts    = ["../../api/common.yaml", "../../api/gemini-interactions.yaml", "../../api/stt-files.yaml", "../../api/live-listen.yaml"]
    direct_paths = { "/v1/listen" = { url = "https://ws--app.modal.run", platform = "modal" } }
  }

  assert {
    condition     = contains(keys(output.openapi.paths), "/v1/listen") && keys(output.openapi.paths["/v1/listen"].get) != []
    error_message = "a direct path (no gateway route) must be in the document with its contract operation"
  }
  assert {
    condition     = output.openapi.paths["/v1/listen"].servers == [{ url = "https://ws--app.modal.run", description = "modal (direct, not the gateway)", x-platform = "modal" }]
    error_message = "a direct path must have its own server (the platform URL), not the gateway servers"
  }
  assert {
    condition     = output.openapi.components.securitySchemes.modal_key.name == "Modal-Key"
    error_message = "security schemes of the contracts must be in the document"
  }
}

run "direct_path_without_contract_fails" {
  command = plan

  variables {
    direct_paths = { "/v1/listen" = { url = "https://ws--app.modal.run", platform = "modal" } }
  }

  expect_failures = [output.openapi]
}
