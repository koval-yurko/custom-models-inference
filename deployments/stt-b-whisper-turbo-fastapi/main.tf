terraform {
  required_version = ">= 1.11"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.10"
    }
    # API Gateway resources are only in google-beta.
    google-beta = {
      source  = "hashicorp/google-beta"
      version = "~> 8.10"
    }
    # Runpod platform. It reads RUNPOD_API_KEY from the env (scripts/hcp-sync.py sets it in the HCP workspace).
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
  # Platforms and their common settings come from deploy.yaml. See infra/README.md, "Module: model (platforms)".
  deploy    = yamldecode(file("${path.module}/deploy.yaml"))
  platforms = [for p in local.deploy.platforms : p.id]
  cfg       = { for p in local.deploy.platforms : p.id => p }
  # Whisper is inside the image. Pyannote is the STT-A copy (user decision 2026-11-28): this folder in GCS (Vertex AI
  # copies it at start through AIP_STORAGE_URI) and on the STT-A Modal Volume stt-a-weights.
  pyannote_dir = "stt-a-qwen3-asr-diar/pyannote"
  # Made by infra/core. The STT-A STT API service uploads the audio there and sends signed URLs.
  audio_bucket = "${var.project_id}-stt-audio"
  gateway_id   = "stt-b-whisper-turbo-fastapi"
}

# The STT-A STT API service calls this model through its proxy ("transcribe" with model stt-b). Apply STT-A first.
data "google_service_account" "stt_api" {
  account_id = "stt-a-qwen3-asr-diar-api"
}

# The own UI page of STT-B uses the STT-A files service (the same files and speaker library as the STT-A page). This
# gateway routes its paths to that service, so the page needs only this gateway: its Wake up button starts STT-B.
data "google_cloud_run_v2_service" "stt_api" {
  project  = var.project_id
  location = var.region
  name     = "stt-a-qwen3-asr-diar-api"
}

locals {
  files = yamldecode(file("${path.module}/../stt-a-qwen3-asr-diar/files_paths.yaml"))
}

resource "google_cloud_run_v2_service_iam_member" "stt_api_gateway" {
  project  = var.project_id
  location = var.region
  name     = data.google_cloud_run_v2_service.stt_api.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${module.model.gateway_service_account_email}"
}

module "model" {
  source = "../../infra/modules/model"

  project_id     = var.project_id
  region         = var.region
  gateway_region = var.gateway_region
  name           = local.gateway_id
  gateway_id     = local.gateway_id
  platforms      = local.platforms
  # GET /health on the gateway: the wake-up call of the UI (Modal gets the GET; for Vertex AI the proxy sends POST {}).
  wake = true
  # The answer of a long file comes only at the end: the proxy waits almost as long as the gateway (modal deadline).
  post_wait = 1780
  # Live STT (whisper_engine/listen.py): WebSocket on the gateway; the CORS proxy checks the API key and adds the Modal
  # token. services/whisper_engine/tests/test_routes_documented.py fails when an engine route is not here or in spec.routes.
  # /v1/listen/speakers: the same, plus a speaker on each word (Nemotron 3 Diarization, research 17).
  websocket_routes = ["/v1/listen", "/v1/listen/speakers"]
  # Swagger UI documentation (infra/api/): the GPU routes, the STT API paths (the STT-A files_paths.yaml) and the live route.
  api_docs = {
    title       = "STT-B Whisper turbo + speakers"
    description = "Whisper large-v3-turbo (faster-whisper, word timestamps) and Pyannote community-1 speaker diarization. The same contract as STT-A."
    contracts   = ["gemini-interactions", "openai-transcriptions", "stt-files", "live-listen"]
  }

  spec = {
    # Own image, built by services/whisper_engine/cloudbuild.yaml into the infra/core models repo.
    image = { own = "stt-b-whisper-turbo-fastapi:${var.image_tag}" }
    # No args: whisper_engine/main.py reads PORT (or AIP_HTTP_PORT) and MODEL (or AIP_STORAGE_URI) itself.
    args = []
    env = {
      AUDIO_BUCKET = local.audio_bucket
      # The setup record of each answer (speech_engine/main.py SETUP): the STT API scores group by it.
      SETUP_ASR = "whisper-large-v3-turbo"
      # No SETUP_ALIGNER (Whisper times the words): the engine reads a missing value as "". Runpod drops an empty value,
      # and the runpod provider then fails with "inconsistent result after apply".
      SETUP_DIARIZATION = "pyannote/speaker-diarization-community-1"
      SETUP_IMAGE_TAG   = var.image_tag
    }
    port         = 8080
    health_route = "/health"
    # /v1/audio/transcriptions: the OpenAI wrapper for Meetily batch STT (speech_engine/main.py).
    routes       = ["/v1beta/interactions", "/predict", "/v1/audio/transcriptions"]
    gpu          = "L4"
    max_replicas = 1
    idle_seconds = 300
    # revision: only Runpod without a volume reads it (serve: false now).
    weights = { hf_repo = "pyannote/speaker-diarization-community-1", gcs_dir = local.pyannote_dir, revision = "3533c8cf8e369892e6b79ff1bf80f7b0286a54ee" }
  }

  platform_options = {
    modal = {
      serve     = try(local.cfg.modal.serve, true)
      workspace = var.modal_workspace
      command   = ["python3", "-m", "whisper_engine.main"] # the image ENTRYPOINT (Modal does not run it)
      workdir   = "/srv"
      # The STT-A Volume: it has the Pyannote weights. hf_repos is empty, so scripts/platforms/modal.py copies nothing.
      volume   = "stt-a-weights"
      gpus     = ["L4"]
      hf_repos = {}
      env      = { SLACK_TITLE = "STT-B Whisper turbo + speakers on Modal" }
      # Up to 2 live sessions and 1 file job; live decodes do not wait for the file lock, and a file job waits while a live
      # decode runs (whisper_engine/listen.py, whisper_engine/priority.py).
      max_inputs = 3
      # 2 hours of audio (MAX_SECONDS): about 7 min of work (RTF 17), a cold start (3.5 min) and a wait for another job.
      deadline = 1800
      timeout  = 7200 # a live session lasts 1 hour or more (the engine sends Reconnect at 3,540 s)
    }
    vertex = {
      serve              = try(local.cfg.vertex.serve, true)
      machine_type       = "g2-standard-8"
      deployment_timeout = "1800s"
      # No predict_route: the module sets invokeRoutePrefix "/*", so 1 endpoint serves /v1beta/interactions and
      # /predict through :invoke (the proxy appends the path).
    }
    runpod = {
      serve          = try(local.cfg.runpod.serve, true)
      gpu_pools      = try(local.cfg.runpod.gpu_pools, ["AMPERE_24", "ADA_24"])
      excluded_types = try(local.cfg.runpod.excluded_types, [])
      env = {
        SLACK_BOT_TOKEN = "{{ RUNPOD_SECRET_slack_bot_token }}"
        SLACK_CHANNEL   = "{{ RUNPOD_SECRET_slack_channel }}"
        SLACK_TITLE     = "STT-B Whisper turbo + speakers on Runpod"
      }
      workers_max = try(local.cfg.runpod.workers_max, 1)
      flashboot   = try(local.cfg.runpod.flashboot, "OFF")
    }
  }

  extra_paths = { for p, methods in local.files.paths : p => {
    backend_url = data.google_cloud_run_v2_service.stt_api.uri
    methods     = methods
    deadline    = contains(local.files.long, p) ? 900 : 30 # 900 s: the limit of the STT API service (STT-A stt_api.tf)
  } }
  proxy_invokers = [data.google_service_account.stt_api.email]
}

# gs:// input (audio_uri, file_uri) on Vertex AI is read by the model SA. Read only. Other platforms get signed URLs.
resource "google_storage_bucket_iam_member" "model_audio" {
  bucket = local.audio_bucket
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${module.model.vertex_service_account_email}"
}
