module "nba_env" {
  source = "../../modules/nba_env"

  env        = "prod"
  project_id = var.project_id
  region     = var.region

  # Prod reads its raw tables and writes its outputs in the same dataset.
  source_dataset_id = var.dataset_id
  output_dataset_id = var.dataset_id

  model_bucket_name = var.model_bucket_name
  model_path        = var.prod_model_path
  image             = var.image

  secret_ids       = ["nba-proxy-user", "nba-proxy-pass", "discord-webhook-url", "discord-cards-webhook-url"]
  deployer_members = var.deployer_members

  jobs = {
    training = {
      name            = "nba-training-prod"
      with_model_path = true
      env = {
        SAVE_MODE   = "bq"
        SEASON      = var.season
        SEASON_TYPE = "Regular Season"
        TARGETS     = "points fantasy_points"
        TUNE_PARAMS = var.tune_params
      }
      secrets = {
        DISCORD_CARDS_WEBHOOK_URL = "discord-cards-webhook-url"
        DISCORD_WEBHOOK_URL       = "discord-webhook-url"
        NBA_PROXY_PASS            = "nba-proxy-pass"
        NBA_PROXY_USER            = "nba-proxy-user"
      }
    }
  }

  # Copied from the live nba-ml-daily job (gcloud scheduler jobs describe).
  scheduler_service_account_email = var.scheduler_service_account_email
  schedules = {
    nba-ml-daily = {
      job_key          = "training"
      schedule         = "0 9 * * 0,2-6" # Monday is the tuning run
      time_zone        = "Europe/Madrid"
      description      = "Daily run, reusing the params of Monday's tuning run."
      attempt_deadline = "180s"
    }
    nba-ml-weekly-tuning = {
      job_key          = "training"
      schedule         = "0 9 * * 1"
      time_zone        = "Europe/Madrid"
      description      = "Monday run with hyperparameter tuning."
      attempt_deadline = "180s"
      env_overrides    = { TUNE_PARAMS = "true" }
    }
  }
}

# ── Shared: Artifact Registry (images for both environments) ────────────────

resource "google_artifact_registry_repository" "docker" {
  project         = var.project_id
  location        = var.region
  repository_id   = "nba-docker-repo"
  format          = "DOCKER"
  mode            = "STANDARD_REPOSITORY"
  deletion_policy = "PREVENT"

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_cloud_run_v2_job_iam_member" "scheduler_overrides" {
  project  = var.project_id
  location = var.region
  name     = module.nba_env.job_names["training"]
  role     = "roles/run.jobsExecutorWithOverrides"
  member   = "serviceAccount:${var.scheduler_service_account_email}"
}

# ── Legacy model bucket ──────────────────────────────────────────────────────
# Holds the prod models (models_trained/prod) until they are migrated, and is
# the Cloud Build staging bucket (source/ deleted after 7 days). Imported with
# its current settings: fine-grained ACLs, no versioning. Do not "clean it up".

resource "google_storage_bucket" "legacy" {
  project                     = var.project_id
  name                        = var.legacy_bucket_name
  location                    = "EUROPE-SOUTHWEST1"
  storage_class               = "STANDARD"
  uniform_bucket_level_access = false
  public_access_prevention    = "inherited"
  force_destroy               = false
  deletion_policy             = "PREVENT"

  lifecycle_rule {
    condition {
      age            = 7
      matches_prefix = ["source/"]
    }
    action {
      type = "Delete"
    }
  }

  soft_delete_policy {
    retention_duration_seconds = 604800
  }

  lifecycle {
    prevent_destroy = true
  }
}
