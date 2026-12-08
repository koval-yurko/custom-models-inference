# REST API documentation of 1 gateway (OpenAPI 3.0.3, for Swagger UI). No resources: only an output.
# Paths and methods come from the gateway OpenAPI 2.0 document, so the documentation never shows a path that the
# gateway does not pass. Operations (bodies, answers, text) come from the contract files in infra/api/.
# Each serving platform is 1 entry in servers; the paths have no platform prefix.
# Research: docs/research/15-rest-api-docs-swagger.md.

locals {
  http_methods = ["get", "put", "post", "delete", "patch", "head"]
  contracts    = [for f in var.contracts : yamldecode(file(f))]

  # The gateway paths without a platform prefix (the "old" paths). Each also exists as /<platform><path>.
  gateway_paths = {
    for path, item in var.gateway_openapi.paths : path => [for m in keys(item) : m if m != "options"]
    if !anytrue([for p in var.platforms : startswith(path, "/${p}/")])
  }
  gateway_ops = toset(flatten([for path, ms in local.gateway_paths : [for m in ms : "${m} ${path}"]]))

  # 1 path belongs to 1 contract file: a later file replaces the whole path item of an earlier one.
  contract_paths = merge([for c in local.contracts : try(c.paths, {})]...)
  contract_ops = toset(flatten([
    for path, item in local.contract_paths : [for m in keys(item) : "${m} ${path}" if contains(local.http_methods, m)]
  ]))
  # The drift check: a gateway route or a direct path without a documented operation.
  undocumented = sort(concat(
    tolist(setsubtract(local.gateway_ops, local.contract_ops)),
    [for path in keys(var.direct_paths) : "direct ${path}" if !contains(keys(local.contract_paths), path)],
  ))

  # Contract operations the gateway does not pass (a shared contract, for example) stay out.
  # Each {name} in a path becomes a path parameter here, so the contracts do not repeat them.
  paths = merge({
    for path, ms in local.gateway_paths : path => merge(
      { for m in ms : m => local.contract_paths[path][m] if contains(local.contract_ops, "${m} ${path}") },
      { for k, v in {
        parameters = [for n in flatten(regexall("{([A-Za-z0-9_]+)}", path)) : {
          name = n, in = "path", required = true, schema = { type = "string" }
        }]
      } : k => v if length(v) > 0 },
    )
    }, {
    # A direct path: the contract path item with 1 server (the platform URL). The gateway servers do not apply.
    for path, d in var.direct_paths : path => merge(try(local.contract_paths[path], {}), {
      servers = [{ url = d.url, description = "${d.platform} (direct, not the gateway)", x-platform = d.platform }]
    })
  })

  openapi = {
    openapi = "3.0.3"
    info = {
      title       = var.title
      version     = "1.0.0"
      description = join("\n\n", compact([var.description, try(local.contracts[0].info.description, "")]))
    }
    # x-platform: the platform id of the server. scripts/ui-deploy.py drops the servers of platforms that are not deployed.
    # No platforms (a gateway in front of 1 Cloud Run service): only the gateway URL, without x-platform.
    servers = [for s in concat(
      [{
        url         = var.base_url
        description = length(var.platforms) == 0 ? "Gateway" : "Default platform (${var.platforms[0]})"
        x-platform  = try(var.platforms[0], null)
      }],
      [for p in var.platforms : { url = "${var.base_url}/${p}", description = p, x-platform = p }],
    ) : { for k, v in s : k => v if v != null }]
    # OR: either scheme works. The STT files routes (stt_api) still need x-api-key: the gateway checks them.
    security = var.bearer ? [{ api_key = [] }, { bearer = [] }] : [{ api_key = [] }]
    tags     = flatten([for c in local.contracts : try(c.tags, [])])
    paths    = local.paths
    components = {
      securitySchemes = merge(
        merge([for c in local.contracts : try(c.components.securitySchemes, {})]...),
        { api_key = { type = "apiKey", in = "header", name = "x-api-key" } },
        var.bearer ? { bearer = { type = "http", scheme = "bearer", description = "The same API key as Authorization: Bearer <key> (OpenAI SDK api_key)." } } : {},
      )
      schemas   = merge([for c in local.contracts : try(c.components.schemas, {})]...)
      responses = merge([for c in local.contracts : try(c.components.responses, {})]...)
    }
  }
}
