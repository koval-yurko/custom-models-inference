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
