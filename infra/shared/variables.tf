variable "location" {
  description = "Region for everything in this stack and the app stacks. Kept separate from the resource groups' region so it can move if a region refuses a resource."
  type        = string
  default     = "swedencentral"
}
