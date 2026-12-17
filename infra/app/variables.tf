variable "environment" {
  description = "Which environment this is."
  type        = string

  validation {
    condition     = contains(["dev"], var.environment)
    error_message = "Environment must be dev (prod was removed in Dec 2026)."
  }
}

variable "image" {
  description = "Full image reference to run. Passed by the pipeline."
  type        = string
}

variable "min_replicas" {
  description = "0 scales to zero when idle: cheapest, but the first message after idle is slower."
  type        = number
  default     = 0
}

variable "state_storage_account" {
  description = "Where the shared stack's state lives."
  type        = string
  default     = "stdanskhjaelp0r64ub"
}

variable "database_host" {
  description = "Direct (not pooled) host of the Neon Postgres project. Not secret. The app uses the danskhjaelp_<environment> database on it."
  type        = string
  default     = "ep-rapid-mountain-bgg28cdm.c-9.eu-central-1.aws.neon.tech"
}
