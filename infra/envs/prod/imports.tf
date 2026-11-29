# Existing prod resources, adopted into Terraform state on the first apply.
# List them with:
#   gcloud run jobs list --project=ml-nba-project
#   gcloud scheduler jobs list --project=ml-nba-project --location=us-central1
#   gcloud artifacts repositories list --project=ml-nba-project
#   gcloud storage buckets list --project=ml-nba-project
#   bq ls --project_id=ml-nba-project
#
# The plan must show these as "will be imported" with no destroy/replace.
# The import blocks can stay after the apply (they are no-ops once imported).

import {
  to = module.nba_env.google_bigquery_dataset.output
  id = "projects/ml-nba-project/datasets/nba_dataset"
}

import {
  to = module.nba_env.google_cloud_run_v2_job.this["training"]
  id = "projects/ml-nba-project/locations/us-central1/jobs/nba-training-prod"
}

import {
  to = module.nba_env.google_cloud_scheduler_job.this["nba-ml-daily"]
  id = "projects/ml-nba-project/locations/us-central1/jobs/nba-ml-daily"
}

import {
  to = google_artifact_registry_repository.docker
  id = "projects/ml-nba-project/locations/us-central1/repositories/nba-docker-repo"
}

import {
  to = google_storage_bucket.legacy
  id = "ml-nba-project_cloudbuild"
}
