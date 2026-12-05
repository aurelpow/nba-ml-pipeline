# Existing dev jobs (created by scripts/create_*_develop.sh), adopted into
# Terraform state on the first apply. List them with:
#   gcloud run jobs list --project=ml-nba-project
#
# Everything else in dev (dataset, bucket, SA, IAM) is new.

import {
  to = module.nba_env.google_cloud_run_v2_job.this["training"]
  id = "projects/ml-nba-project/locations/us-central1/jobs/nba-training-develop"
}

import {
  to = module.nba_env.google_cloud_run_v2_job.this["post_evaluation"]
  id = "projects/ml-nba-project/locations/us-central1/jobs/nba-post-evaluation-develop"
}
