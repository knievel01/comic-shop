variable "region" {
  type    = string
  default = "eu-central-1"
}

variable "leser_user" {
  description = "Existing IAM users whose credentials the comic helper uses; they may assume the read-only role"
  type        = list(string)
  default     = ["comics-prod-app", "comics-sandbox-app"]
}
