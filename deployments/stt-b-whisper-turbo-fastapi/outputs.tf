output "endpoint_id" {
  description = "Numeric Vertex AI endpoint ID."
  value       = module.model.vertex_endpoint_id
}

output "endpoint_dns" {
  description = "Dedicated Vertex AI endpoint DNS."
  value       = module.model.vertex_endpoint_dns
}

output "image" {
  description = "Image name and tag in the models repo. services/whisper_engine/cloudbuild.yaml must push this tag before apply and deploy."
  value       = "stt-b-whisper-turbo-fastapi:${var.image_tag}"
}

# scripts/platforms/vertex.py reads this output.
output "vertex" {
  value = module.model.vertex
}

# scripts/platforms/modal.py reads this output.
output "modal" {
  value = module.model.modal
}

# scripts/deploy.py reads these outputs.
output "platforms" {
  description = "Platform ids in order. The first one is the default."
  value       = module.model.serving_platforms # serve = false platforms are left out
}

output "targets" {
  description = "Platform id -> target (url, auth, post_apply, ...)."
  value       = module.model.targets
}

output "gateway_url" {
  description = "Public gateway URL. Calls need the x-api-key header (infra/core output api_key)."
  value       = module.model.gateway_url
}

output "gateway_id" {
  description = "Gateway ID."
  value       = module.model.gateway_id
}

output "gateway_region" {
  description = "Gateway region."
  value       = module.model.gateway_region
}

output "api_config" {
  description = "Full API config name."
  value       = module.model.api_config
}

output "gateway_address" {
  description = "State address of the gateway."
  value       = "module.model.${module.model.gateway_address}"
}

output "proxy_url" {
  description = "CORS proxy URL (private). The STT-A STT API service calls <proxy_url>/<platform>/v1beta/interactions."
  value       = module.model.proxy_url
}

# The test UI reads this output (scripts/ui-deploy.py -> models.json). Schema: .claude/skills/model-ui/SKILL.md.
# The same STT panel as STT-A. The files paths of this gateway go to the STT-A files service (main.tf), so both tabs
# show the same files; each run of this tab uses STT-B, and Wake up starts STT-B.
output "ui" {
  description = "Tab of this model in the test UI."
  value = {
    id       = module.model.gateway_id
    title    = "STT-B Whisper turbo + speakers"
    type     = "stt"
    base_url = module.model.ui_platforms[0].base_url # the default platform (the first in local.platforms)
    model    = "whisper-large-v3-turbo"
    features = {
      max_mb = 20        # larger files go through /v1beta/uploads
      wake   = "/health" # the wake-up route (model option wake = true): it starts the STT-B GPU engine
      models = [{ id = "stt-b", label = "STT-B Whisper turbo" }]
    }
    platforms = module.model.ui_platforms
    status    = module.model.ui_status
  }
}

# The Swagger UI documentation (scripts/ui-deploy.py -> api/<id>.json).
output "api_docs" {
  description = "OpenAPI 3.0.3 document of the gateway."
  value       = module.model.api_docs
}
