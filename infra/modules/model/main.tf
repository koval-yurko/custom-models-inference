# One model spec on a list of platforms. One adapter per platform (vertex, runpod, modal), one CORS proxy and
# one API Gateway. The gateway, the proxy and the scripts read only local.targets, never the platform id.
module "vertex" {
  source = "../platform-vertex"
  count  = contains(var.platforms, "vertex") ? 1 : 0

  project_id = var.project_id
  region     = var.region
  name       = var.name
  spec       = var.spec
  options    = try(var.platform_options.vertex, {})
}

module "runpod" {
  source = "../platform-runpod"
  count  = contains(var.platforms, "runpod") ? 1 : 0

  project_id = var.project_id
  region     = var.region
  name       = var.name
  spec       = var.spec
  options    = try(var.platform_options.runpod, {})
}

module "modal" {
  source = "../platform-modal"
  count  = contains(var.platforms, "modal") ? 1 : 0

  project_id = var.project_id
  region     = var.region
  name       = var.name
  spec       = var.spec
  options    = try(var.platform_options.modal, {})
}

locals {
  # One entry per adapter.
  all_targets = merge(
    contains(var.platforms, "vertex") ? { vertex = module.vertex[0].target } : {},
    contains(var.platforms, "runpod") ? { runpod = module.runpod[0].target } : {},
    contains(var.platforms, "modal") ? { modal = module.modal[0].target } : {},
  )
  # Platforms that serve calls: platform_options.<id>.serve = false keeps the resources of a platform (for example the
  # Runpod volumes with the weights) but gives it no target, so the proxy and the gateway leave it out.
  serving = [for p in var.platforms : p if try(var.platform_options[p].serve, true) && local.all_targets[p] != null]
  targets = { for p in local.serving : p => local.all_targets[p] }
}

module "cors_proxy" {
  source = "../cors-proxy"

  project_id       = var.project_id
  region           = var.region
  name             = "${var.gateway_id}-proxy"
  image            = "${var.region}-docker.pkg.dev/${var.project_id}/dockerhub/library/python:3.13.9-slim"
  targets          = { for p, t in local.targets : p => { url = t.url, append_path = t.append_path, auth = t.auth } }
  default_platform = local.serving[0]
  # 1 provider key per non-google auth: env RUNPOD_API_KEY (MODAL_API_KEY) from the infra/core secret runpod-api-key (modal-api-key).
  # API_KEY: the gateway API key (infra/core secret gateway-api-key). The proxy checks it, not the gateway.
  secret_env = merge(
    { for a in distinct([for t in values(local.targets) : t.auth if t.auth != "google"]) : "${upper(a)}_API_KEY" => "${a}-api-key" },
    { API_KEY = "gateway-api-key" },
  )
  # A WebSocket stays open up to 1 hour (the gateway cuts it at 3,600 s).
  timeout                       = "${max(concat([for t in values(local.targets) : t.deadline], length(var.websocket_routes) > 0 ? [3600] : [])...)}s"
  post_wait                     = var.post_wait
  gateway_service_account_email = module.gateway.service_account_email
  extra_invokers                = var.proxy_invokers
  wake_path                     = var.wake ? var.spec.health_route : ""
}

module "gateway" {
  source = "../gateway"

  project_id  = var.project_id
  region      = var.gateway_region
  gateway_id  = var.gateway_id
  backend_url = module.cors_proxy.url
  platforms   = local.serving
  routes      = var.spec.routes
  deadlines   = { for p, t in local.targets : p => t.deadline }
  # wake: GET <health_route> (and /<platform><health_route>) through the proxy. Warm: it answers at once. Cold: the
  # platform starts a container first (Modal holds the request; the proxy follows its 303 and answers 429 after COLD_WAIT).
  # Vertex AI routes no GET: the proxy sends POST {} instead and answers 429 (starting) or 200 (wake_path).
  extra_paths = merge(var.extra_paths, var.wake ? {
    (var.spec.health_route) = { backend_url = module.cors_proxy.url, methods = ["get"], deadline = 300, proxy = true }
    } : {}, {
    # WebSocket: the upgrade is a GET; the proxy checks the key and passes the bytes. Spike values: http/1.1, 3600 s.
    for r in var.websocket_routes : r => { backend_url = module.cors_proxy.url, methods = ["get"], deadline = 3600, proxy = true, protocol = "http/1.1" }
  })
}

# The REST API documentation of the gateway (only an output, no resource). It fails the plan when a gateway route has
# no operation in the contracts (docs/research/15-rest-api-docs-swagger.md).
module "api_docs" {
  source = "../api-docs"
  count  = var.api_docs == null ? 0 : 1

  title           = var.api_docs.title
  bearer          = true # the CORS proxy takes x-api-key or Authorization: Bearer
  description     = var.api_docs.description
  base_url        = module.gateway.gateway_url
  platforms       = local.serving
  gateway_openapi = module.gateway.openapi
  contracts       = [for c in concat(["common"], var.api_docs.contracts) : "${path.module}/../../api/${c}.yaml"]
}
