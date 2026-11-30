terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  # The state holds no keys, only ids; keep it local and out of git (see .gitignore) and back it up in the password manager.
}

provider "aws" {
  region = var.region
  default_tags {
    tags = {
      project = "comic-shop"
      managed = "terraform"
    }
  }
}
