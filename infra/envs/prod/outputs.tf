output "service_account_email" {
  description = "PROD_SERVICE_ACCOUNT for gcp_config.sh."
  value       = module.nba_env.service_account_email
}

output "model_bucket" {
  description = "MODEL_BUCKET_PROD for gcp_config.sh."
  value       = module.nba_env.model_bucket
}

output "model_path" {
  description = "PROD_MODEL_PATH for gcp_config.sh."
  value       = module.nba_env.model_path
}

output "output_dataset" {
  description = "BQ_OUTPUT_DATASET_PROD for gcp_config.sh."
  value       = module.nba_env.output_dataset_id
}
