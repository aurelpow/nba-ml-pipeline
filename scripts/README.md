# Scripts

| Script | Use |
|---|---|
| `run_all.sh` | the daily pipeline, entry point of the Docker image |
| `gcp_config.sh.example`, `setup_gcp_config.sh` | create `gcp_config.sh` (gitignored), read by every cloud script |
| `deploy_develop.sh`, `deploy_production.sh` | build and push the `develop` / `latest` image with Cloud Build |
| `create_cloud_run_job_develop.sh`, `create_cloud_run_job_production.sh` | create or update `nba-training-develop` / `nba-training-prod`; optional argument `true` to tune |
| `run_cloud_job_develop.sh`, `run_cloud_job_production.sh` | run the job and print its logs |
| `create_post_evaluation_job_develop.sh`, `run_post_evaluation_job_develop.sh <date>` | run only the evaluation of a date in dev |
| `run_historic_ttfl_max_once.sh` | rebuild `nba_historic_ttfl_max` once |
| `backtest_fantasy.py` | local backtest of the fantasy model |
| `test_proxy.py` | check the NBA API proxy |

Jenkins runs `deploy_*`, `create_cloud_run_job_*` and `run_cloud_job_*` on every push. See [docs/DEPLOYMENT_GUIDE.md](../docs/DEPLOYMENT_GUIDE.md).
