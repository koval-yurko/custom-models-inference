terraform {
  required_version = ">= 1.11"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.10"
    }
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 8.10"
    }
    runpod = {
      source  = "runpod/runpod"
      version = "~> 2.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

provider "google-beta" {
  project = var.project_id
  region  = var.region
}

locals {
  deploy    = yamldecode(file("${path.module}/deploy.yaml"))
  platforms = [for p in local.deploy.platforms : p.id]
  cfg       = { for p in local.deploy.platforms : p.id => p }
  # The weights folder: on Modal the Volume path /models/<model_dir>/base (filled from Hugging Face by modal.py).
  model_dir    = "tts-b-qwen3-tts"
  served_model = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
  # The 2 stages of vLLM-Omni (0: talker, 1: codec decoder) share 1 GPU. 0.4 + 0.3 of a 24 GB GPU worked in the spike
  # (docs/research/13-tts-b-qwen3-tts-vllm-omni-modal.md). enforce_eager: no CUDA graphs, a shorter cold start.
  stage_overrides = {
    "0" = { enforce_eager = true, gpu_memory_utilization = 0.4 }
    "1" = { enforce_eager = true, gpu_memory_utilization = 0.3 }
  }
}

module "model" {
  source = "../../infra/modules/model"

  project_id     = var.project_id
  region         = var.region
  gateway_region = var.gateway_region
  name           = "tts-b-qwen3-tts-vllm-omni"
  gateway_id     = "tts-b-qwen3-tts"
  platforms      = local.platforms
  # GET /health on the gateway: the wake-up call of the UI (answers at once when warm, waits for the start when cold).
  wake = true
  # The stock vLLM-Omni WebSocket for text in parts: on the gateway; the CORS proxy checks the API key and adds the Modal token.
  websocket_routes = ["/v1/audio/speech/stream"]
  # Swagger UI documentation (infra/api/): the HTTP speech route and the WebSocket route.
  api_docs = {
    title       = "TTS-B Qwen3-TTS (voice clone)"
    description = "Qwen3-TTS 1.7B Base on vLLM-Omni. Model name: `Qwen/Qwen3-TTS-12Hz-1.7B-Base`. No fixed voices: each request clones the voice of `ref_audio` with its transcript `ref_text`. A stream can run up to 3600 s. Text that arrives in parts (for example from an LLM) goes to the WebSocket `/v1/audio/speech/stream`."
    contracts   = ["openai-speech", "speech-stream"]
  }

  spec = {
    image        = { own = "tts-b-qwen3-tts-vllm-omni:${var.image_tag}" }
    args         = []
    port         = 8080
    health_route = "/health"
    routes       = ["/v1/audio/speech"]
    gpu          = "L4"
    max_replicas = 1
    idle_seconds = 300
    weights      = { hf_repo = local.served_model, revision = "fd4b254389122332181a7c3db7f27e918eec64e3", gcs_dir = local.model_dir }
  }

  platform_options = {
    modal = {
      serve     = try(local.cfg.modal.serve, true)
      workspace = var.modal_workspace
      # The image has no ENTRYPOINT (stock vllm/vllm-omni). The Base checkpoint clones a voice from ref_audio + ref_text.
      command = [
        "vllm", "serve", "/models/${local.model_dir}/base", "--omni", "--host", "0.0.0.0", "--port", "8080",
        "--trust-remote-code", "--served-model-name", local.served_model,
        # Modal closes a WebSocket at once when the server accepts permessage-deflate, and browsers always ask for it.
        "--disable-websocket-compression",
        "--stage-overrides", jsonencode(local.stage_overrides),
      ]
      workdir = "/app"
      volume  = "tts-b-weights"
      # L4 first ($0.80/h), then A10 or A10G ($1.10/h). The spike got a plain A10 every time.
      gpus     = ["L4", "A10"]
      hf_repos = { base = local.served_model } # the repo has the speech tokenizer too (speech_tokenizer/)
      # Long streams (user decision 2026-11-28): the Modal function, the gateway deadline and the proxy timeout.
      timeout  = 3600
      deadline = var.deadline # 600 for the first apply: a gateway without streaming allows no more
      # 10 parallel streams on 1 A10 stayed faster than real time (real-time factor 0.84 to 0.86, 2026-11-29).
      max_inputs = 10
      # The stock vLLM-Omni server has no Slack code, so scripts/platforms/modal_app.py posts "ready" and "scaled to 0".
      slack_title = "TTS-B Qwen3-TTS on Modal"
    }
  }
}
