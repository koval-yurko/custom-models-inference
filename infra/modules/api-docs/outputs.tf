output "openapi" {
  description = "OpenAPI 3.0.3 document for Swagger UI. scripts/ui-deploy.py publishes it as api/<id>.json."
  value       = local.openapi

  precondition {
    condition     = length(local.undocumented) == 0
    error_message = "Gateway routes or direct paths without an operation in the contract files (infra/api/): ${join(", ", local.undocumented)}. Add them to the contract of the model."
  }
}
