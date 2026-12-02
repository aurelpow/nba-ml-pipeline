# Creates the GCS bucket holding the Terraform state of infra/envs/*.
# Uses LOCAL state (terraform.tfstate here, gitignored): it is applied once and
# the bucket is protected against deletion.

terraform {
  required_version = ">= 1.7.0, < 2.0.0"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 8.12"
    }
  }
}

variable "project_id" {
  description = "GCP project id."
  type        = string
  default     = "ml-nba-project"
}

variable "state_bucket_name" {
  description = "Name of the Terraform state bucket (must match the backend blocks in infra/envs/*/versions.tf)."
  type        = string
  default     = "ml-nba-project-tfstate"
}

variable "location" {
  description = "Location of the state bucket."
  type        = string
  default     = "US-CENTRAL1"
}

provider "google" {
  project = var.project_id
}

resource "google_storage_bucket" "tfstate" {
  project                     = var.project_id
  name                        = var.state_bucket_name
  location                    = var.location
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  deletion_policy             = "PREVENT"

  # Every state write keeps the previous version: a bad apply can be rolled back.
  versioning {
    enabled = true
  }

  lifecycle {
    prevent_destroy = true
  }
}

output "state_bucket" {
  description = "Terraform state bucket."
  value       = google_storage_bucket.tfstate.name
}
