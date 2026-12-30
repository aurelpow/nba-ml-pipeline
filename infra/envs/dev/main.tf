module "nba_env" {
  source = "../../modules/nba_env"

  env        = "dev"
  project_id = var.project_id
  region     = var.region

  # Dev reads the prod raw tables and writes its outputs to its own dataset.
  source_dataset_id          = var.source_dataset_id
  output_dataset_id          = var.output_dataset_id
  output_dataset_description = "Dev outputs of the NBA ML pipeline (predictions, metrics, evaluations). Tables are created by the pipeline."

  model_bucket_name = var.model_bucket_name
  image             = var.image

  secret_ids       = ["nba-proxy-user", "nba-proxy-pass", "discord-webhook-url", "discord-cards-webhook-url-dev"]
  deployer_members = var.deployer_members

  jobs = {
    training = {
      name            = "nba-training-develop"
      with_model_path = true
      env = {
        SAVE_MODE   = "bq"
        SEASON      = var.season
        SEASON_TYPE = "Regular Season"
        TARGETS     = "points fantasy_points"
        TUNE_PARAMS = var.tune_params
      }
      secrets = {
        DISCORD_CARDS_WEBHOOK_URL = "discord-cards-webhook-url-dev" # not the community channel
        DISCORD_WEBHOOK_URL       = "discord-webhook-url"
        NBA_PROXY_PASS            = "nba-proxy-pass"
        NBA_PROXY_USER            = "nba-proxy-user"
      }
    }

    # Runs only post_evaluation (overrides the run_all.sh entrypoint).
    post_evaluation = {
      name        = "nba-post-evaluation-develop"
      command     = ["python"]
      args        = ["main.py", "-p", "post_evaluation", "-sm", "bq", "-d", var.post_evaluation_default_date]
      cpu         = "1"
      memory      = "1Gi"
      timeout     = "900s"
      max_retries = 1
      env = {
        SAVE_MODE = "bq"
      }
      secrets = {
        DISCORD_WEBHOOK_URL = "discord-webhook-url"
      }
    }
  }

  # No schedules in dev: jobs run from Jenkins smoke tests or by hand.
}
