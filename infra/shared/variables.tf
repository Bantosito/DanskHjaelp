variable "environments" {
  description = "Environments that get their own database on the shared server."
  type        = set(string)
  default     = ["dev", "prod"]
}

variable "postgres_sku" {
  description = "Postgres compute size. B_Standard_B1ms is the smallest."
  type        = string
  default     = "B_Standard_B1ms"
}

variable "location" {
  description = "Region for everything in this stack and the app stacks. Sweden Central refused Postgres and Container Apps for the student subscription, so this differs from the resource groups' region."
  type        = string
  default     = "francecentral"
}
