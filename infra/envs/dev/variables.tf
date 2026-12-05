# Defaults are the real dev values (nothing secret), so `terraform plan` works
# without a tfvars file. Override in terraform.tfvars (gitignored) if needed.

variable "project_id" {
  description = "GCP project id."
  type        = string
  default     = "ml-nba-project"
}

variable "region" {
  description = "Region of the Cloud Run jobs."
  type        = string
  default     = "us-central1"
}

variable "source_dataset_id" {
  description = "Raw tables, read-only for dev (owned by the prod stack)."
  type        = string
  default     = "nba_dataset"
}

variable "output_dataset_id" {
  description = "Dev outputs: predictions, metrics, evaluations."
  type        = string
  default     = "nba_dataset_dev"
}

variable "model_bucket_name" {
  description = "Dev model bucket."
  type        = string
  default     = "ml-nba-project-models-dev"
}

variable "image" {
  description = "Image used only if a job has to be created; Jenkins owns the deployed image."
  type        = string
  default     = "us-central1-docker.pkg.dev/ml-nba-project/nba-docker-repo/nba_project:develop"
}

variable "season" {
  description = "NBA season (SEASON). Must match SEASON in gcp_config.sh."
  type        = string
  default     = "2026-27"
}

variable "tune_params" {
  description = "TUNE_PARAMS of the dev training job."
  type        = string
  default     = "false"
}

variable "post_evaluation_default_date" {
  description = "Date stored in the post-evaluation job args (each execution overrides it with --args)."
  type        = string
  default     = "2026-05-15"
}

variable "deployer_members" {
  description = "Members allowed to deploy jobs as the dev SA (Jenkins)."
  type        = list(string)
  default     = ["serviceAccount:jenkins-ci@ml-nba-project.iam.gserviceaccount.com"]
}
