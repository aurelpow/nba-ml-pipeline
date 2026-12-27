variable "env" {
  description = "Environment name: \"prod\" or \"dev\". Passed to the jobs as ENV."
  type        = string

  validation {
    condition     = contains(["prod", "dev"], var.env)
    error_message = "env must be \"prod\" or \"dev\" (common/config.py rejects anything else)."
  }
}

variable "project_id" {
  description = "GCP project id."
  type        = string
}

variable "region" {
  description = "Region of the Cloud Run jobs and Cloud Scheduler jobs."
  type        = string
}

variable "source_dataset_id" {
  description = "BigQuery dataset holding the raw tables (read by every environment). Not managed by this module."
  type        = string
}

variable "output_dataset_id" {
  description = "BigQuery dataset receiving this environment's outputs (predictions, metrics, evaluations). Managed by this module."
  type        = string
}

variable "dataset_location" {
  description = "Location of the output dataset."
  type        = string
  default     = "US"
}

variable "output_dataset_description" {
  description = "Description of the output dataset (null keeps it empty, which matches the imported prod dataset)."
  type        = string
  default     = null
}

variable "model_bucket_name" {
  description = "Name of this environment's model bucket (created by this module)."
  type        = string
}

variable "bucket_location" {
  description = "Location of the model bucket."
  type        = string
  default     = "US-CENTRAL1"
}

variable "noncurrent_versions_to_keep" {
  description = "Number of noncurrent model versions kept per object before older ones are deleted."
  type        = number
  default     = 30
}

variable "model_path" {
  description = "Model directory passed to the training job as MODEL_PATH. Null means gs://<model_bucket_name>/models_trained."
  type        = string
  default     = null
}

variable "image" {
  description = "Container image used when a job is created. Jenkins/Cloud Build own the deployed image afterwards (ignored on updates)."
  type        = string
}

variable "jobs" {
  description = <<-EOT
    Cloud Run jobs of this environment, keyed by a short name. Common env vars
    (BQ_OUTPUT_DATASET, BQ_SOURCE_DATASET, ENV, GCP_PROJECT_ID, MODEL_BUCKET,
    plus MODEL_PATH when with_model_path = true) are added by the module.
    secrets maps ENV_NAME => Secret Manager secret id (version "latest").
    Values must match the scripts/create_*.sh --set-env-vars flags.
  EOT
  type = map(object({
    name            = string
    command         = optional(list(string))
    args            = optional(list(string))
    cpu             = optional(string, "2")
    memory          = optional(string, "4Gi")
    timeout         = optional(string, "3600s")
    max_retries     = optional(number, 1)
    with_model_path = optional(bool, false)
    env             = optional(map(string), {})
    secrets         = optional(map(string), {})
  }))
}

variable "schedules" {
  description = "Cloud Scheduler jobs, keyed by name. job_key refers to a key of var.jobs."
  type = map(object({
    job_key          = string
    schedule         = string
    time_zone        = string
    description      = optional(string)
    attempt_deadline = optional(string, "180s")
    env_overrides    = optional(map(string), {})
    retry = optional(object({
      retry_count          = optional(number, 0)
      max_retry_duration   = optional(string, "0s")
      min_backoff_duration = optional(string, "5s")
      max_backoff_duration = optional(string, "3600s")
      max_doublings        = optional(number, 5)
    }), {})
  }))
  default = {}
}

variable "scheduler_service_account_email" {
  description = "Service account Cloud Scheduler uses to call jobs:run (needs run.jobs.run). Kept as the current invoker."
  type        = string
  default     = null
}

variable "secret_ids" {
  description = "Secret Manager secret ids the pipeline service account may read."
  type        = list(string)
  default     = []
}

variable "deployer_members" {
  description = "Members allowed to deploy jobs running as the pipeline SA (roles/iam.serviceAccountUser), e.g. the Jenkins SA."
  type        = list(string)
  default     = []
}
