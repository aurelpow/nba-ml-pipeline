# Defaults are the real prod values (nothing secret), so `terraform plan` works
# without a tfvars file. Override in terraform.tfvars (gitignored) if needed.

variable "project_id" {
  description = "GCP project id."
  type        = string
  default     = "ml-nba-project"
}

variable "region" {
  description = "Region of the Cloud Run jobs, scheduler and Artifact Registry."
  type        = string
  default     = "us-central1"
}

variable "dataset_id" {
  description = "Prod dataset: raw tables and prod outputs (BQ_SOURCE_DATASET = BQ_OUTPUT_DATASET)."
  type        = string
  default     = "nba_dataset"
}

variable "model_bucket_name" {
  description = "New prod model bucket."
  type        = string
  default     = "ml-nba-project-models-prod"
}

variable "legacy_bucket_name" {
  description = "Current model bucket (also the Cloud Build staging bucket). Imported, never modified."
  type        = string
  default     = "ml-nba-project_cloudbuild"
}

variable "prod_model_path" {
  description = <<-EOT
    MODEL_PATH of the prod job. Models were copied from the legacy bucket
    (gs://ml-nba-project_cloudbuild/models_trained/prod) to the new prod bucket.
    Keep it equal to PROD_MODEL_PATH in gcp_config.sh.
  EOT
  type        = string
  default     = "gs://ml-nba-project-models-prod/models_trained"
}

variable "image" {
  description = "Image used only if the job has to be created; Jenkins owns the deployed image."
  type        = string
  default     = "us-central1-docker.pkg.dev/ml-nba-project/nba-docker-repo/nba_project:latest"
}

variable "season" {
  description = "NBA season (SEASON). Must match SEASON in gcp_config.sh."
  type        = string
  default     = "2026-27"
}

variable "tune_params" {
  description = "TUNE_PARAMS of the prod job. Keep it equal to gcp_config.sh, which every master build re-applies. No effect today: run_all.sh reads TUNE_HYPERPARAMETERS."
  type        = string
  default     = "false"
}

variable "scheduler_service_account_email" {
  description = "Identity Cloud Scheduler uses to call jobs:run (the current one is kept)."
  type        = string
  default     = "1098744148287-compute@developer.gserviceaccount.com"
}

variable "deployer_members" {
  description = "Members allowed to deploy jobs as the prod SA (Jenkins)."
  type        = list(string)
  default     = ["serviceAccount:jenkins-ci@ml-nba-project.iam.gserviceaccount.com"]
}
