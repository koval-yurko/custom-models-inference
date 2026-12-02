output "image" {
  description = "Image name and tag in the models repo. image/cloudbuild.yaml must push this tag before deploy."
  value       = "tts-b-qwen3-tts-vllm-omni:${var.image_tag}"
}

# scripts/platforms/modal.py reads this output.
output "modal" {
  value = module.model.modal
}

# scripts/deploy.py reads these outputs.
output "platforms" {
  description = "Platform ids in order. The first one is the default."
  value       = module.model.serving_platforms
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
  description = "State address of the gateway (scripts/gateway-streaming.py)."
  value       = "module.model.${module.model.gateway_address}"
}

# The test UI reads this output (scripts/ui-deploy.py -> models.json). Schema: .claude/skills/model-ui/SKILL.md.
output "ui" {
  description = "Tab of this model in the test UI."
  value = {
    id       = module.model.gateway_id
    title    = "TTS-B Qwen3-TTS (voice clone)"
    type     = "tts"                                 # the same panel as TTS-A
    base_url = module.model.ui_platforms[0].base_url # the default platform (the first in local.platforms)
    model    = local.served_model
    features = {
      stream        = true      # gateway streaming: needs scripts/gateway-streaming.py
      stream_format = "audio"   # vLLM-Omni: raw PCM; without it the stream is SSE
      clone         = true      # Base checkpoint: no fixed voices, ref_audio (data URL) + ref_text per request
      wake          = "/health" # the wake-up route (model option wake = true); the user clicks it, never on load
      formats       = ["wav", "mp3", "flac", "pcm", "opus"]
      sample_rate   = 24000 # of the "pcm" format: 16-bit mono
    }
    # 1 entry per platform: { id, label, base_url, cold_start }. Modal: retry-429 (the proxy answers 429 after 280 s).
    platforms = module.model.ui_platforms
    # The Home page of the UI: the image and every platform of deploy.yaml with its serve flag.
    status = module.model.ui_status
  }
}

# The Swagger UI documentation (scripts/ui-deploy.py -> api/<id>.json).
output "api_docs" {
  description = "OpenAPI 3.0.3 document of the gateway."
  value       = module.model.api_docs
}
