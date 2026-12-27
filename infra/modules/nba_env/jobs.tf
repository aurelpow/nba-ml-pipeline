# Cloud Run jobs. Terraform owns their configuration (service account, env
# vars, resources); Jenkins / Cloud Build own the deployed image.
#
# scripts/create_*.sh also re-apply the env vars on every deploy: they must set
# the same values, or the next plan shows a diff. (Order does not matter: the
# provider compares env vars sorted by name.)

resource "google_cloud_run_v2_job" "this" {
  for_each = var.jobs

  project             = var.project_id
  location            = var.region
  name                = each.value.name
  deletion_protection = true

  template {
    task_count = 1

    template {
      service_account       = google_service_account.pipeline.email
      timeout               = each.value.timeout
      max_retries           = each.value.max_retries
      execution_environment = "EXECUTION_ENVIRONMENT_GEN2"

      containers {
        name    = "nba-project-1"
        image   = var.image
        command = each.value.command
        args    = each.value.args

        resources {
          limits = {
            cpu    = each.value.cpu
            memory = each.value.memory
          }
        }

        dynamic "env" {
          for_each = local.job_env[each.key]
          content {
            name  = env.key
            value = env.value
          }
        }

        dynamic "env" {
          for_each = each.value.secrets
          content {
            name = env.key
            value_source {
              secret_key_ref {
                secret  = env.value
                version = "latest"
              }
            }
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      template[0].template[0].containers[0].image, # deployed by Jenkins / Cloud Build
      client,                                      # set by gcloud / the console on each update
      client_version,
    ]
  }

  # The job must not run as the new SA before it can read its data.
  depends_on = [
    google_project_iam_member.pipeline,
    google_bigquery_dataset_access.output_writer,
    google_bigquery_dataset_access.source_reader,
    google_storage_bucket_iam_member.models_admin,
    google_secret_manager_secret_iam_member.pipeline,
  ]
}

resource "google_cloud_scheduler_job" "this" {
  for_each = var.schedules

  project          = var.project_id
  region           = var.region
  name             = each.key
  description      = each.value.description
  schedule         = each.value.schedule
  time_zone        = each.value.time_zone
  attempt_deadline = each.value.attempt_deadline

  retry_config {
    retry_count          = each.value.retry.retry_count
    max_retry_duration   = each.value.retry.max_retry_duration
    min_backoff_duration = each.value.retry.min_backoff_duration
    max_backoff_duration = each.value.retry.max_backoff_duration
    max_doublings        = each.value.retry.max_doublings
  }

  http_target {
    http_method = "POST"
    uri         = "https://${var.region}-run.googleapis.com/apis/run.googleapis.com/v1/namespaces/${data.google_project.this.number}/jobs/${google_cloud_run_v2_job.this[each.value.job_key].name}:run"
    body = base64encode(length(each.value.env_overrides) == 0 ? "{}" : jsonencode({
      overrides = {
        containerOverrides = [{
          env = [for k, v in each.value.env_overrides : { name = k, value = v }]
        }]
      }
    }))
    headers = {
      "Content-Type" = "application/json"
    }

    oauth_token {
      service_account_email = var.scheduler_service_account_email
      scope                 = "https://www.googleapis.com/auth/cloud-platform"
    }
  }
}
