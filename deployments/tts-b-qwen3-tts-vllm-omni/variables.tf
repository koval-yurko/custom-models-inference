variable "project_id" {
  description = "GCP project ID (the infra/core project)."
  type        = string
}

variable "region" {
  description = "Region. Must match the infra/core region."
  type        = string
  default     = "us-central1"
}

variable "image_tag" {
  description = "Tag of the image that image/cloudbuild.yaml pushed to the models repo. Change it for each new build."
  type        = string
  default     = "0.1.0"
}

variable "gateway_region" {
  description = "API Gateway region. API Gateway is not in every region; it can differ from var.region."
  type        = string
  default     = "europe-west1"
}

variable "modal_workspace" {
  description = "Modal workspace name (.env MODAL_PROFILE). The Modal web URL is https://<workspace>--tts-b-qwen3-tts-vllm-omni.modal.run."
  type        = string
}

variable "deadline" {
  description = "Gateway deadline and proxy timeout in seconds. A gateway without streaming rejects more than 600, so the first apply uses -var deadline=600; after scripts/gateway-streaming.py, apply again with the default (README, \"Deploy\")."
  type        = number
  default     = 3600
}
