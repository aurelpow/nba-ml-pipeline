# Cloud deployment

The pipeline runs as Cloud Run jobs in the GCP project `ml-nba-project` (region `us-central1`). The infrastructure is in Terraform ([infra/README.md](../infra/README.md)); CI/CD is a local Jenkins ([JENKINS_SETUP.md](JENKINS_SETUP.md)).

## Environments

| | Development | Production |
|---|---|---|
| Branches | `dev`, `hotfix-*`, `feature/*` | `master` |
| Image tag | `develop` | `latest` |
| Cloud Run jobs | `nba-training-develop`, `nba-post-evaluation-develop` | `nba-training-prod` |
| Schedule (09:00 Europe/Madrid) | none | `nba-ml-daily`, every day |
| `ENV` | `dev` | `prod` |
| Service account | `nba-pipeline-dev` | `nba-pipeline-prod` |
| Raw tables read from | `nba_dataset` (read-only) | `nba_dataset` |
| Outputs written to | `nba_dataset_dev` | `nba_dataset` |
| Models | `gs://ml-nba-project-models-dev/models_trained` | `gs://ml-nba-project-models-prod/models_trained` |

Each job runs [scripts/run_all.sh](../scripts/run_all.sh) and trains both targets. Models are saved as `points_model.pkl` and `fantasy_points_model.pkl`; the buckets keep 30 previous versions of each.

No scheduled run tunes the hyperparameters. A Monday run did in December 2026: it took 37 minutes instead of 9 and was not more accurate (see [fantasy_points_model.md](fantasy_points_model.md#results)).

An untuned run reuses the params of the saved model if they came from tuning. To go back to the defaults after a tuning run, delete the saved models; the next run trains with `DEFAULT_PARAMS`. The bucket keeps the deleted versions.

```bash
gcloud storage rm gs://ml-nba-project-models-prod/models_trained/points_model.pkl \
  gs://ml-nba-project-models-prod/models_trained/fantasy_points_model.pkl
```

[common/config.py](../common/config.py) picks the environment from these variables. The defaults are the production values:

| Variable | Default | Meaning |
|---|---|---|
| `ENV` | `prod` | `prod` or `dev`; anything else fails at startup |
| `GCP_PROJECT_ID` | `ml-nba-project` | project of the datasets |
| `BQ_SOURCE_DATASET` | `nba_dataset` | raw tables (box scores, players, schedule, injuries...) |
| `BQ_OUTPUT_DATASET` | `nba_dataset` | predictions, training metrics, evaluations, posted cards |
| `MODEL_BUCKET` | | in dev, the only bucket models can be written to |
| `ALLOW_DEV_RAW_WRITES` | `false` | in dev, run the collectors and write the raw tables to `BQ_OUTPUT_DATASET` |

With `ENV=dev`, the collectors are skipped and any write to the source dataset fails with `DevWriteError`. Output rows get an `environment` column (`prod` or `dev`). `python main.py -p show_config -sm bq`, the first step of `run_all.sh`, prints where each table is read and written.

## Configuration file

The scripts read `scripts/gcp_config.sh` (gitignored). Create it from the example, or with the wizard:

```bash
cp scripts/gcp_config.sh.example scripts/gcp_config.sh   # then fill in the REPLACE values
./scripts/setup_gcp_config.sh                            # or answer the prompts
source scripts/gcp_config.sh --show                      # check the values
```

Jenkins uses its own copy, stored in the credential `gcp-config-sh`: upload it again after every change. The job variables are set by Terraform and again by the `create_*` scripts on each deploy, so change a value in both places.

## Deploying

Jenkins deploys on every push: it runs the tests, builds the image with Cloud Build, updates the job and runs it once. To do the same by hand:

```bash
./scripts/deploy_develop.sh                 # build and push the :develop image
./scripts/create_cloud_run_job_develop.sh   # create or update nba-training-develop; optional argument: true to tune
./scripts/run_cloud_job_develop.sh          # run it and print the logs
```

Production uses the `_production` scripts; `run_cloud_job_production.sh` asks for confirmation. Outside Jenkins, `deploy_*.sh` first runs `git reset --hard origin/<DEV_BRANCH or PROD_BRANCH>` in `PROJECT_DIR`, so commit your work before using them.

Other scripts:

| Script | Use |
|---|---|
| `create_post_evaluation_job_develop.sh`, `run_post_evaluation_job_develop.sh <date>` | run only the evaluation of a date in dev |
| `run_historic_ttfl_max_once.sh` | rebuild `nba_historic_ttfl_max` once (creates, runs and deletes its own job) |
| `backtest_fantasy.py` | local backtest, see [fantasy_points_model.md](fantasy_points_model.md#backtest) |

To change a job variable without deploying (the next deploy sets it back from `gcp_config.sh`):

```bash
gcloud run jobs update nba-training-develop --region us-central1 --update-env-vars TUNE_PARAMS=true
```

Use `--update-env-vars`: `--set-env-vars` removes every variable not listed.

## New season

1. Set `SEASON` in `scripts/gcp_config.sh` and in the templates (`gcp_config.sh.example`, `setup_gcp_config.sh`), then upload the file to Jenkins again.
2. Deploy, or run `gcloud run jobs update <job> --update-env-vars SEASON=...` for an immediate change.
3. Run the develop job and check that the log shows `N game(s) scheduled`.

## Troubleshooting

```bash
# Logs of a job
gcloud logging read 'resource.type=cloud_run_job AND resource.labels.job_name=nba-training-prod' --limit 100 --format 'value(textPayload)'

# Variables of a job
gcloud run jobs describe nba-training-develop --region us-central1 --format 'value(template.template.containers[0].env)'

# Models
gcloud storage ls -l gs://ml-nba-project-models-prod/models_trained/
```

- `run_cloud_job_*.sh` can print the logs of an older execution; the pass / fail result is right, because they wait for the run to end (`--wait`). If the run fails, they stop before printing logs: use the command above.
- `ENV=dev: refusing to write ...` (`DevWriteError`): a dev run tried to write to the source dataset or outside `MODEL_BUCKET`. Check `BQ_OUTPUT_DATASET`, `MODEL_BUCKET` and `MODEL_PATH` on the job.
- `NBA API failed (...): continuing with the saved schedule`: the schedule call failed 5 times, so the run used the schedule saved by an earlier run. Last night's games are still marked as not finished in it, so their box scores are collected by the next run, and that night is not evaluated. To evaluate it afterwards: `python main.py -p post_evaluation -d <date> -sm bq`. If the saved schedule is more than 2 days old (`MAX_SCHEDULE_AGE_DAYS`), the run stops instead.
- `407 Proxy Authentication Required`: the proxy credentials (secrets `nba-proxy-user`, `nba-proxy-pass`) are wrong or the plan is used up. Jobs read the latest secret version, so a new version works on the next run.
- The deploy fails on `discord-cards-webhook-url` or `discord-cards-webhook-url-dev`: the secret does not exist or the job's service account cannot read it. See [DISCORD_CARDS.md](DISCORD_CARDS.md#webhook).
- Permission errors in Jenkins builds: see [JENKINS_SETUP.md](JENKINS_SETUP.md).
