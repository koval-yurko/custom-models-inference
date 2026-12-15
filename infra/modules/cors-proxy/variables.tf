variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "region" {
  description = "Region of the service (the same as the Vertex AI endpoint)."
  type        = string
}

variable "name" {
  description = "Cloud Run service name, for example \"<gateway_id>-proxy\"."
  type        = string
}

variable "targets" {
  description = "Platform id -> {url, append_path, auth}. The first path segment of a request picks the target (/vertex/v1/x). append_path = true: the proxy appends the rest of the path to url (Vertex AI :invoke base, Runpod), so the gateway must use APPEND_PATH_TO_ADDRESS. false: url is one fixed URL (Vertex AI :rawPredict). auth: google (the proxy SA token), runpod (an API key from secret_env)."
  type = map(object({
    url         = string
    append_path = bool
    auth        = string
  }))

  validation {
    condition     = alltrue([for t in values(var.targets) : startswith(t.url, "https://")])
    error_message = "Every target url must be an https URL."
  }
  validation {
    condition     = alltrue([for t in values(var.targets) : contains(["google", "runpod", "modal"], t.auth)])
    error_message = "Every target auth must be google, runpod or modal."
  }
}

variable "default_platform" {
  description = "Platform id for a path without a platform prefix (the old paths)."
  type        = string

  validation {
    condition     = contains(keys(var.targets), var.default_platform)
    error_message = "default_platform must be a key of targets."
  }
}

variable "secret_env" {
  description = "Provider API keys: env var name (RUNPOD_API_KEY) -> Secret Manager secret ID."
  type        = map(string)
  default     = {}
}

variable "timeout" {
  description = "Request timeout of the proxy, for example \"300s\". Use the largest gateway deadline of the targets."
  type        = string
  default     = "300s"
}

variable "post_wait" {
  description = "Seconds that the proxy waits for the answer headers of a POST to Modal or Runpod. null: 280 s (COLD_WAIT). Set it for long jobs (STT-B), below the gateway deadline of the platform. At most 1800 (the redirect limit for Modal)."
  type        = number
  default     = null

  validation {
    condition     = var.post_wait == null ? true : var.post_wait > 0 && var.post_wait <= 1800
    error_message = "post_wait must be 1 to 1800 seconds."
  }
}

variable "gateway_service_account_email" {
  description = "Service account of the API Gateway. It gets roles/run.invoker on the proxy. Only this one can call it."
  type        = string
}

variable "extra_invokers" {
  description = "More service accounts that may call the proxy (for example the STT-A stt_api service). The emails can be unknown at plan time."
  type        = list(string)
  default     = []
}

variable "image" {
  description = "Stock image that runs cors_proxy.py (standard library only). Use the dockerhub proxy repo of infra/core."
  type        = string
}

variable "wake_path" {
  description = "The health route of the model when the gateway has a wake-up route, else \"\". A GET on it to a Vertex AI target (auth google) becomes POST {}: Vertex AI routes no GET, and any POST at 0 replicas starts the scale-up."
  type        = string
  default     = ""
}
