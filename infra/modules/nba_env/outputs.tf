output "service_account_email" {
  description = "Email of the pipeline service account (DEV_/PROD_SERVICE_ACCOUNT in gcp_config.sh)."
  value       = google_service_account.pipeline.email
}

output "output_dataset_id" {
  description = "Output dataset (BQ_OUTPUT_DATASET)."
  value       = google_bigquery_dataset.output.dataset_id
}

output "model_bucket" {
  description = "Model bucket (MODEL_BUCKET)."
  value       = google_storage_bucket.models.name
}

output "model_path" {
  description = "MODEL_PATH passed to the training job."
  value       = local.model_path
}

output "job_names" {
  description = "Cloud Run job names, by key."
  value       = { for k, j in google_cloud_run_v2_job.this : k => j.name }
}
