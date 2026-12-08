variable "title" {
  description = "Title of the document, for example \"LLM-A Gemma 4 12B\"."
  type        = string
}

variable "description" {
  description = "Text about this model, before the common text of the first contract file."
  type        = string
  default     = ""
}

variable "base_url" {
  description = "Gateway URL without a platform prefix."
  type        = string
}

variable "platforms" {
  description = "Serving platform ids in order. The first one is the default (the paths without a prefix). Empty: a gateway without platform prefixes (1 Cloud Run service)."
  type        = list(string)
  default     = []
}

variable "gateway_openapi" {
  description = "The OpenAPI 2.0 document of the gateway (output openapi of infra/modules/gateway). Only paths is read."
  type        = any
}

variable "contracts" {
  description = "Contract files (OpenAPI 3 fragments in YAML: info.description, tags, paths, components). The first one gives the common text (infra/api/common.yaml)."
  type        = list(string)
}

variable "bearer" {
  description = "true: the routes also take the key as Authorization: Bearer <key> (the CORS proxy checks it; the model module). false: only x-api-key (a gateway in front of 1 Cloud Run service, TTS-A)."
  type        = bool
  default     = false
}

variable "direct_paths" {
  description = "Routes that the client calls on a platform directly, without the gateway (for example the WebSocket /v1/listen on Modal): path => the platform URL and id. Each one must have an operation in the contracts, and gets its own server."
  type = map(object({
    url      = string
    platform = string
  }))
  default = {}
}
