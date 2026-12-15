variable "project_id" {
  description = "GCP project ID."
  type        = string
}

variable "region" {
  description = "Region of the Vertex AI endpoint and the CORS proxy."
  type        = string
}

variable "gateway_region" {
  description = "API Gateway region. It can differ from region."
  type        = string
}

variable "name" {
  description = "Base name of the model on every platform. platform_options.<id>.name overrides it for one platform."
  type        = string
}

variable "gateway_id" {
  description = "Gateway ID and API ID (the API in infra/core/gateways.tf). The proxy is \"<gateway_id>-proxy\"."
  type        = string
}

variable "platforms" {
  description = "Platform ids, in order. The first one is the default for the old paths without a prefix."
  type        = list(string)

  validation {
    condition     = length(var.platforms) > 0
    error_message = "platforms must not be empty."
  }
  validation {
    condition     = length(distinct(var.platforms)) == length(var.platforms)
    error_message = "platforms must not contain an id twice."
  }
  validation {
    condition     = alltrue([for p in var.platforms : contains(["vertex", "runpod", "modal"], p)])
    error_message = "Supported platform ids: vertex, runpod, modal."
  }
}

variable "spec" {
  description = "Platform-neutral model spec. See infra/README.md, \"Module: model (platforms)\"."
  type = object({
    image        = object({ stock = optional(string), own = optional(string) }) # exactly one is set
    args         = list(string)                                                 # may contain {model}
    env          = optional(map(string), {})
    port         = optional(number, 8080)
    health_route = string
    routes       = list(string) # gateway paths, each starts with /
    gpu          = optional(string)
    max_replicas = optional(number, 1)
    idle_seconds = optional(number, 300) # Vertex AI accepts 300 s or more
    weights = optional(object({
      hf_repo  = string
      revision = optional(string) # a commit sha; required on runpod
      gcs_dir  = optional(string) # vertex: folder in gs://<project_id>-models
    }))
  })

  validation {
    condition     = (var.spec.image.stock == null) != (var.spec.image.own == null)
    error_message = "spec.image must set exactly one of stock and own."
  }
}

variable "platform_options" {
  description = "Options per platform id. The shapes differ per platform, so the type is any."
  type        = any
  default     = {}
}

variable "extra_paths" {
  description = "Gateway paths to another backend (STT-A stt_api): path -> {backend_url, methods, deadline}. Each also gets /<platform><path>. The gateway checks the API key on them (proxy = false)."
  type = map(object({
    backend_url = string
    methods     = list(string)
    deadline    = number
    proxy       = optional(bool, false)
    protocol    = optional(string)
  }))
  default = {}
}

variable "websocket_routes" {
  description = "WebSocket routes of the model (STT-B /v1/listen). Each gets a GET gateway path (and /<platform><route>) to the CORS proxy, which checks the API key and passes the connection to the platform. Deadline and proxy timeout 3600 s. Clients never call a platform directly."
  type        = list(string)
  default     = []
}

variable "post_wait" {
  description = "Seconds that the proxy waits for the answer headers of a POST to Modal or Runpod. null: 280 s (COLD_WAIT). Set it for long jobs (STT-B), below the gateway deadline of the platform. At most 1800 (the redirect limit for Modal)."
  type        = number
  default     = null
}

variable "proxy_invokers" {
  description = "More service accounts that may call the CORS proxy (STT-A stt_api calls the GPU through it)."
  type        = list(string)
  default     = []
}


variable "wake" {
  description = "Expose spec.health_route as a GET route on the gateway (a wake-up call for the UI). Modal and Runpod get the GET as it is. Vertex AI routes no GET, so the proxy sends POST {} to the target instead (429: a replica is starting; any other answer: a replica runs)."
  type        = bool
  default     = false
}

variable "api_docs" {
  description = "REST API documentation (infra/modules/api-docs): the title, a text about the model and the contract names in infra/api/ (without .yaml; common is always first). null: no documentation and no drift check."
  type = object({
    title       = string
    description = optional(string, "")
    contracts   = list(string)
  })
  default = null
}
