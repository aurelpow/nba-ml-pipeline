output "service_account_email" {
  description = "DEV_SERVICE_ACCOUNT for gcp_config.sh."
  value       = module.nba_env.service_account_email
}

output "model_bucket" {
  description = "MODEL_BUCKET_DEV for gcp_config.sh."
  value       = module.nba_env.model_bucket
}

output "model_path" {
  description = "DEV_MODEL_PATH for gcp_config.sh."
  value       = module.nba_env.model_path
}

output "output_dataset" {
  description = "BQ_OUTPUT_DATASET_DEV for gcp_config.sh."
  value       = module.nba_env.output_dataset_id
}
