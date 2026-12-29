# Infrastructure (Terraform)

Terraform for the two environments of the NBA ML pipeline in GCP project `ml-nba-project`.

| | **prod** | **dev** |
|---|---|---|
| Cloud Run jobs | `nba-training-prod` (+ schedulers at 09:00 Europe/Madrid: `nba-ml-daily` Tuesday to Sunday, `nba-ml-weekly-tuning` on Monday) | `nba-training-develop`, `nba-post-evaluation-develop` (no schedule) |
| Service account | `nba-pipeline-prod` | `nba-pipeline-dev` |
| Reads raw tables from | `nba_dataset` | `nba_dataset` (read-only) |
| Writes outputs to | `nba_dataset` | `nba_dataset_dev` |
| Models | `gs://ml-nba-project-models-prod/models_trained` | `gs://ml-nba-project-models-dev/models_trained` |
| Job env | `ENV=prod` | `ENV=dev` |

**Raw tables** (boxscores, players, teams, schedule, future games, injury report, availability, actual scores, historic TTFL max) come from the NBA API. **Output tables** (predictions, training metrics, model evaluation and detail) come from the models. The mapping lives in `TABLE_KINDS` in [common/io_utils.py](../common/io_utils.py). In dev, the code refuses any write to `BQ_SOURCE_DATASET` and skips the collectors unless `ALLOW_DEV_RAW_WRITES=true`. With that override, the collectors write to the dev dataset, never to prod. Every output row carries an `environment` column (`prod` / `dev`).

## Layout

```
infra/
  bootstrap/          state bucket ml-nba-project-tfstate (local state, applied once)
  modules/nba_env/    one environment: dataset, bucket, SA, IAM, jobs, schedulers
  envs/prod/          prod + shared resources (Artifact Registry nba-docker-repo); state prefix envs/prod
  envs/dev/           dev; state prefix envs/dev
```

Each env's `variables.tf` holds the real values as defaults (nothing in them is secret), so `terraform plan` needs no tfvars file. To override a value, copy `terraform.tfvars.example` to `terraform.tfvars`, which is gitignored.

## Who owns what

| Resource | Owner | Notes |
|---|---|---|
| Output datasets, model buckets, service accounts, IAM | **Terraform** | Every IAM binding is additive: nothing granted by hand is removed. |
| Cloud Run job config (SA, env vars, CPU/memory, timeout, command) | **Terraform**, re-applied by Jenkins | `scripts/create_*.sh` run `gcloud run jobs update` with the same values on each deploy. **Change a value in both places** (tfvars + `gcp_config.sh`), or the next plan shows a diff. |
| Deployed container image | **Jenkins / Cloud Build** | Terraform sets it only at creation (`ignore_changes` on the image). |
| Cloud Scheduler `nba-ml-daily`, `nba-ml-weekly-tuning` | **Terraform** | Both run `nba-training-prod`. The Monday one overrides `TUNE_PARAMS=true` for that run only (`env_overrides`), which needs `roles/run.jobsExecutorWithOverrides` on the job. |
| Artifact Registry `nba-docker-repo` | **Terraform** (envs/prod) | Shared by both environments. |
| Legacy bucket `ml-nba-project_cloudbuild` | **Terraform** (envs/prod), settings frozen | It is also the Cloud Build staging bucket. Imported as is (ACLs, no versioning, `source/` lifecycle); do not change it. |
| **BigQuery tables and schemas** | **The pipeline** | Terraform does **not** manage tables. The pipeline creates them on first write; appends to output tables may add new nullable columns (`ALLOW_FIELD_ADDITION`). |
| Source dataset `nba_dataset` contents | **The pipeline** (prod collectors) | Dev only reads it. |
| Secrets (`nba-proxy-user`, `nba-proxy-pass`, `discord-webhook-url`, `discord-cards-webhook-url`, `discord-cards-webhook-url-dev`) | **By hand** (Secret Manager) | Terraform only grants `secretAccessor` on them. |

Datasets, buckets, jobs and the repo have `deletion_policy = "PREVENT"` and/or `prevent_destroy`. A plan that would delete them fails instead.

## First-time setup: bootstrap → import → plan → apply

Prerequisites: Terraform ≥ 1.7, plus `gcloud auth application-default login` with an account that owns the project. Alternatively, export `GOOGLE_OAUTH_ACCESS_TOKEN=$(gcloud auth print-access-token)`.

```bash
# 1. Bootstrap the state bucket (local state; keep infra/bootstrap/terraform.tfstate safe)
cd infra/bootstrap
terraform init
terraform apply

# 2. Dev: creates nba_dataset_dev, the dev bucket, the dev SA and IAM; imports the 2 develop jobs
cd ../envs/dev
terraform init
terraform plan        # expect: 2 to import, 12 to add, 2 to change, 0 to destroy
terraform apply

# 3. Prod: imports nba_dataset, nba-training-prod, nba-ml-daily, nba-docker-repo, the legacy bucket
cd ../prod
terraform init
terraform plan        # expect: 5 to import, 11 to add, 4 to change, 0 to destroy
terraform apply
```

The import blocks are in `envs/*/imports.tf`. Their IDs come from:

```bash
gcloud run jobs list --project=ml-nba-project
gcloud scheduler jobs list --project=ml-nba-project --location=us-central1
gcloud artifacts repositories list --project=ml-nba-project
gcloud storage buckets list --project=ml-nba-project
bq ls --project_id=ml-nba-project
```

Once everything is applied, `terraform plan` in each env should show no changes. A plan that destroys or replaces a resource is a blocker: do not apply it.

## History

- **2026-11-29**: dev/prod separation. Prod switched to the `nba-pipeline-prod` service account. To roll back its identity: `gcloud run jobs update nba-training-prod --region=us-central1 --service-account=1098744148287-compute@developer.gserviceaccount.com`, then revert it in Terraform, or the next apply sets it again.
- **2026-12-06**: models copied from `gs://ml-nba-project_cloudbuild/models_trained/{prod,develop}` to the new buckets. The old copies are still there; the prod SA no longer has write access to the legacy bucket.

## Validation after a dev run

```bash
# Routing, no GCP calls:
ENV=dev BQ_OUTPUT_DATASET=nba_dataset_dev MODEL_BUCKET=ml-nba-project-models-dev \
  python main.py -p show_config -sm bq
```

No dev row may land in the prod dataset. This query works even before the `environment` column exists in a table:

```sql
SELECT 'model_training_metrics_df' AS t, COUNT(*) AS dev_rows FROM `ml-nba-project.nba_dataset.model_training_metrics_df` x WHERE JSON_VALUE(TO_JSON_STRING(x), '$.environment') = 'dev'
UNION ALL SELECT 'nba_predictions_df', COUNT(*) FROM `ml-nba-project.nba_dataset.nba_predictions_df` x WHERE JSON_VALUE(TO_JSON_STRING(x), '$.environment') = 'dev'
UNION ALL SELECT 'nba_model_evaluation', COUNT(*) FROM `ml-nba-project.nba_dataset.nba_model_evaluation` x WHERE JSON_VALUE(TO_JSON_STRING(x), '$.environment') = 'dev'
UNION ALL SELECT 'nba_model_evaluation_detail', COUNT(*) FROM `ml-nba-project.nba_dataset.nba_model_evaluation_detail` x WHERE JSON_VALUE(TO_JSON_STRING(x), '$.environment') = 'dev';
-- expected: 0 everywhere
```

## Adding an environment (e.g. `staging`)

1. Allow the name in `common/config.py` (`VALID_ENVS`) and in the module's `env` validation (`modules/nba_env/variables.tf`).
2. `cp -r envs/dev envs/staging`. Change the backend `prefix` to `envs/staging`, set new defaults (`output_dataset_id`, `model_bucket_name`, job names), and empty `imports.tf`, since nothing exists yet.
3. `terraform init && terraform plan && terraform apply` in `envs/staging`.
4. Add the matching `create_cloud_run_job_<env>.sh` / variables in `gcp_config.sh`, and a branch mapping in the Jenkinsfile if Jenkins should deploy it.
