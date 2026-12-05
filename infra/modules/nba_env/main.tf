# One NBA pipeline environment: output dataset, model bucket, service account,
# IAM, Cloud Run jobs and (prod only) Cloud Scheduler triggers.
#
# Not managed here: table schemas (the pipeline creates the tables on first
# write), the source dataset (owned by the prod stack) and the deployed image
# (Jenkins / Cloud Build).

data "google_project" "this" {
  project_id = var.project_id
}

locals {
  model_path = coalesce(var.model_path, "gs://${var.model_bucket_name}/models_trained")

  # Same variables, same names as common/config.py and scripts/create_*.sh.
  common_env = {
    BQ_OUTPUT_DATASET = var.output_dataset_id
    BQ_SOURCE_DATASET = var.source_dataset_id
    ENV               = var.env
    GCP_PROJECT_ID    = var.project_id
    MODEL_BUCKET      = var.model_bucket_name
  }

  # Terraform iterates maps in lexical key order, so env vars come out sorted.
  job_env = {
    for key, job in var.jobs : key => merge(
      local.common_env,
      job.with_model_path ? { MODEL_PATH = local.model_path } : {},
      job.env,
    )
  }

  separate_source = var.source_dataset_id != var.output_dataset_id
}

# ── Service account ──────────────────────────────────────────────────────────

resource "google_service_account" "pipeline" {
  project      = var.project_id
  account_id   = "nba-pipeline-${var.env}"
  display_name = "NBA pipeline (${var.env})"
  description  = "Runs the ${var.env} Cloud Run jobs of the NBA ML pipeline. Managed by Terraform (infra/)."
}

# ── BigQuery output dataset ──────────────────────────────────────────────────

resource "google_bigquery_dataset" "output" {
  project     = var.project_id
  dataset_id  = var.output_dataset_id
  location    = var.dataset_location
  description = var.output_dataset_description

  # Never drop tables from Terraform: the data belongs to the pipeline.
  delete_contents_on_destroy = false
  deletion_policy            = "PREVENT"

  lifecycle {
    prevent_destroy = true
    # Access entries are added with google_bigquery_dataset_access (additive);
    # managing the list here would fight with them.
    ignore_changes = [access]
  }
}

# ── Model bucket ─────────────────────────────────────────────────────────────

resource "google_storage_bucket" "models" {
  project                     = var.project_id
  name                        = var.model_bucket_name
  location                    = var.bucket_location
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false
  deletion_policy             = "PREVENT"

  versioning {
    enabled = true
  }

  # Keep the live model plus `noncurrent_versions_to_keep` previous versions.
  # num_newer_versions counts the live version too, hence the +1.
  lifecycle_rule {
    condition {
      with_state         = "ARCHIVED"
      num_newer_versions = var.noncurrent_versions_to_keep + 1
    }
    action {
      type = "Delete"
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}
