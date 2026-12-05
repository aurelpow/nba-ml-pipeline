# ☁️ Google Cloud Job Management Guide

This guide explains how to create, manage, and execute Cloud Run jobs for NBA ML training pipeline.

## 📁 Prerequisites

### 1. Configure GCP Settings

Edit `scripts/gcp_config.sh` with your GCP details:

```bash
# Required configurations
export PROJECT_ID="your-project-id"              # Your GCP project ID
export REGION="us-central1"                      # Your region
export BUCKET_NAME="your-bucket-name"            # Legacy bucket (prod models until migrated)
export REPO_NAME="your-artifact-repo"            # Artifact Registry repo
export IMAGE_NAME="your-image-name"              # Docker image name

# Per-environment resources (created by infra/, Terraform)
export MODEL_BUCKET_PROD="your-project-id-models-prod"
export MODEL_BUCKET_DEV="your-project-id-models-dev"
export PROD_MODEL_PATH="gs://${BUCKET_NAME}/${MODELS_FOLDER}/prod"
export BQ_SOURCE_DATASET="nba_dataset"           # raw tables, read by both envs
export BQ_OUTPUT_DATASET_PROD="nba_dataset"
export BQ_OUTPUT_DATASET_DEV="nba_dataset_dev"
export PROD_SERVICE_ACCOUNT="nba-pipeline-prod@your-project-id.iam.gserviceaccount.com"
export DEV_SERVICE_ACCOUNT="nba-pipeline-dev@your-project-id.iam.gserviceaccount.com"
```

The create scripts stop with `Set DEV_SERVICE_ACCOUNT in gcp_config.sh` (or similar) if one of these is missing. In Jenkins, re-upload `gcp_config.sh` to the `gcp-config-sh` credential after changing it.

### 2. Verify Configuration

```bash
# View current configuration
source scripts/gcp_config.sh --show
```

---

## 🌍 Environments

Dev and prod are isolated: separate service accounts, output datasets and model buckets. Dev reads the prod **raw** tables (read-only) and writes its **outputs** to its own dataset. Infra is in [infra/](../infra/README.md) (Terraform).

| | `nba-training-develop` / `nba-post-evaluation-develop` | `nba-training-prod` |
|---|---|---|
| `ENV` | `dev` | `prod` |
| Service account | `nba-pipeline-dev` | `nba-pipeline-prod` |
| Raw tables from | `nba_dataset` (read-only) | `nba_dataset` |
| Outputs to | `nba_dataset_dev` | `nba_dataset` |
| Collectors (`get_nba_*`, injury report, availability) | skipped | run |

Output tables (`nba_predictions_df`, `model_training_metrics_df`, `nba_model_evaluation`, `nba_model_evaluation_detail`) have an `environment` column.

## 🏗️ Model Storage Structure

One versioned bucket per environment (30 previous versions kept per model):

```
gs://<MODEL_BUCKET_DEV>/models_trained/
├── points_model.pkl
└── fantasy_points_model.pkl

gs://<MODEL_BUCKET_PROD>/models_trained/       # after the migration
├── points_model.pkl
└── fantasy_points_model.pkl
```

Until the models are migrated, prod still uses the legacy path `gs://<BUCKET_NAME>/models_trained/prod/` (`PROD_MODEL_PATH`). The copy commands are in [infra/README.md](../infra/README.md#model-migration-prod). Dev can only write models to `MODEL_BUCKET` (code guard + IAM).

---

## 🧪 Development Jobs

### Create Development Job

```bash
# Create fantasy points job (fast, no tuning)
./scripts/create_cloud_run_job_develop.sh fantasy_points false

# Create points job with tuning
./scripts/create_cloud_run_job_develop.sh points true
```

**What happens:**
- Creates job: `nba-training-fantasy_points-develop` or `nba-training-points-develop`
- Uses `:develop` image tag
- Saves to `develop/` folder in Cloud Storage
- Executes immediately for testing

### Run Existing Development Job

```bash
# Run fantasy points training
./scripts/run_cloud_job_develop.sh fantasy_points

# Run points training
./scripts/run_cloud_job_develop.sh points
```

### Update Development Job

```bash
# Update fantasy job, enable tuning
./scripts/update_cloud_job_develop.sh fantasy_points true

# Update points job, disable tuning
./scripts/update_cloud_job_develop.sh points false
```

### Delete Development Job

```bash
./scripts/delete_cloud_job_develop.sh fantasy_points
./scripts/delete_cloud_job_develop.sh points
```

---

## 🚀 Production Jobs

### Create Production Job

```bash
# Create fantasy points job
./scripts/create_cloud_run_job_production.sh fantasy_points false

# Create points job with tuning
./scripts/create_cloud_run_job_production.sh points true
```

**What happens:**
- Creates job: `nba-training-fantasy_points-prod` or `nba-training-points-prod`
- Uses `:latest` image tag
- Saves to `prod/` folder in Cloud Storage
- Requires confirmation prompt

### Run Production Job

```bash
# Run fantasy points training
./scripts/run_cloud_job_production.sh fantasy_points

# Run points training
./scripts/run_cloud_job_production.sh points
```

**Safety Features:**
- ⚠️ Confirmation prompt before execution
- 📊 Automatic log display after completion
- 🔍 Direct link to Cloud Console logs

---

## 📊 Job Configuration

All jobs use settings from `gcp_config.sh`:

| Setting | Default | Description |
|---------|---------|-------------|
| Memory | 4Gi | RAM allocated |
| CPU | 2 | CPU cores |
| Timeout | 3600s | Max execution time (1 hour) |
| Max Retries | 1 | Retry on failure |

### Environment Variables Passed to Jobs

```bash
BQ_OUTPUT_DATASET=nba_dataset_dev   # Outputs (dev: nba_dataset_dev, prod: nba_dataset)
BQ_SOURCE_DATASET=nba_dataset       # Raw tables (both envs)
ENV=dev|prod                        # Environment (common/config.py)
GCP_PROJECT_ID=ml-nba-project       # Project of the datasets
MODEL_BUCKET=<env model bucket>     # Dev models can only be written here
MODEL_PATH=gs://...                 # Model directory (training job only)
SAVE_MODE=bq                        # Always BigQuery mode
SEASON=2026-27                      # NBA season
SEASON_TYPE=Regular Season          # Season type
TARGETS=points fantasy_points       # What to train
TUNE_PARAMS=true|false              # Note: run_all.sh reads TUNE_HYPERPARAMETERS
# Secrets: DISCORD_WEBHOOK_URL, NBA_PROXY_PASS, NBA_PROXY_USER
```

These are set by Terraform (`infra/envs/*`) **and** re-applied by `scripts/create_*.sh` on every Jenkins deploy. Keep both in sync, or the next `terraform plan` shows a diff. `python main.py -p show_config -sm bq` (first step of `run_all.sh`) logs the resolved table ids.

---

## 🔄 Typical Workflow

### Development Cycle

1. **Deploy develop image**
   ```bash
   ./scripts/deploy_develop.sh
   ```

2. **Create and test fantasy points job**
   ```bash
   ./scripts/create_cloud_run_job_develop.sh fantasy_points false
   ```

3. **Verify model in Cloud Storage**
   ```bash
   gsutil ls gs://${MODEL_BUCKET_DEV}/models_trained/
   ```

4. **Test points model**
   ```bash
   ./scripts/create_cloud_run_job_develop.sh points false
   ```

5. **When satisfied, deploy to production**
   ```bash
   # Merge to main branch first
   git checkout main
   git merge feature/fantsay-points-prediction
   git push origin main
   
   # Deploy production image
   ./scripts/deploy_production.sh
   
   # Create production jobs
   ./scripts/create_cloud_run_job_production.sh fantasy_points true
   ./scripts/create_cloud_run_job_production.sh points true
   ```

---

## 🔍 Monitoring and Debugging

### View Job Executions

```bash
# List all executions for fantasy points develop job
gcloud run jobs executions list \
  --job=nba-training-fantasy_points-develop \
  --region=us-central1

# List all executions for points production job
gcloud run jobs executions list \
  --job=nba-training-points-prod \
  --region=us-central1
```

### View Logs

```bash
# Get logs from latest execution
gcloud run jobs executions logs $(
  gcloud run jobs executions list \
    --job=nba-training-fantasy_points-develop \
    --region=us-central1 \
    --limit=1 \
    --format='value(name)'
) --region=us-central1
```

### Check Model Files

```bash
# List develop models
gsutil ls -lh gs://${MODEL_BUCKET_DEV}/models_trained/

# List production models (legacy path until migrated, see PROD_MODEL_PATH)
gsutil ls -lh ${PROD_MODEL_PATH}/

# Download model for inspection (add -a to list previous versions)
gsutil cp gs://${MODEL_BUCKET_DEV}/models_trained/fantasy_points_model.pkl .
```

---

## 🗓️ Scheduling Jobs

### Production schedule

The only schedule is `nba-ml-daily` (`0 9 * * *`, Europe/Madrid), which triggers `nba-training-prod` (the full `run_all.sh`). It is managed by Terraform in [infra/envs/prod](../infra/envs/prod/main.tf) (`schedules`). Change it there, not with `gcloud scheduler`. Dev jobs have no schedule.

---

## ⚙️ Configuration Examples

### Example: gcp_config.sh (filled out)

```bash
export PROJECT_ID="ml-nba-project"
export REGION="us-central1"
export BUCKET_NAME="ml-nba-project_cloudbuild"
export MODELS_FOLDER="models_trained"
export REPO_NAME="nba-docker-repo"
export IMAGE_NAME="nba_project"
export SAVE_MODE="bq"

export MODEL_BUCKET_PROD="ml-nba-project-models-prod"
export MODEL_BUCKET_DEV="ml-nba-project-models-dev"
export PROD_MODEL_PATH="gs://${BUCKET_NAME}/${MODELS_FOLDER}/prod"   # legacy until migrated
export DEV_MODEL_PATH="gs://${MODEL_BUCKET_DEV}/${MODELS_FOLDER}"
export BQ_SOURCE_DATASET="nba_dataset"
export BQ_OUTPUT_DATASET_PROD="nba_dataset"
export BQ_OUTPUT_DATASET_DEV="nba_dataset_dev"
export PROD_SERVICE_ACCOUNT="nba-pipeline-prod@ml-nba-project.iam.gserviceaccount.com"
export DEV_SERVICE_ACCOUNT="nba-pipeline-dev@ml-nba-project.iam.gserviceaccount.com"
```

---

## 🆘 Troubleshooting

### Job Creation Fails

```bash
# Verify configuration
source scripts/gcp_config.sh --show

# Check if image exists
gcloud artifacts docker images list \
  ${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO_NAME}

# Verify service account permissions
gcloud projects get-iam-policy ${PROJECT_ID} \
  --flatten="bindings[].members" \
  --filter="bindings.members:serviceAccount:${DEV_SERVICE_ACCOUNT}"
```

`ENV=dev: refusing to write …` (`DevWriteError`) means a dev run tried to write to the source dataset or outside `MODEL_BUCKET`, or to upload a model with `MODEL_BUCKET` unset. Check `BQ_OUTPUT_DATASET` / `MODEL_BUCKET` / `MODEL_PATH` on the job; `show_config` prints the routing.

### Job Execution Fails

```bash
# View detailed logs
gcloud run jobs executions describe EXECUTION_NAME \
  --region=${REGION}

# Check environment variables
gcloud run jobs describe JOB_NAME \
  --region=${REGION} \
  --format="value(template.template.containers[0].env)"
```

### Model Not Saved

```bash
# Verify bucket exists and is accessible
gsutil ls gs://${MODEL_BUCKET_DEV}/

# Check service account has storage permissions
gsutil iam get gs://${MODEL_BUCKET_DEV}/
```

---

## 📚 Quick Reference

| Task | Command |
|------|---------|
| Configure GCP | Edit `scripts/gcp_config.sh` |
| View config | `source scripts/gcp_config.sh --show` |
| Create dev job | `./scripts/create_cloud_run_job_develop.sh <target> <tune>` |
| Run dev job | `./scripts/run_cloud_job_develop.sh <target>` |
| Create prod job | `./scripts/create_cloud_run_job_production.sh <target> <tune>` |
| Run prod job | `./scripts/run_cloud_job_production.sh <target>` |
| List models | `gsutil ls gs://${MODEL_BUCKET_DEV}/models_trained/` / `gsutil ls ${PROD_MODEL_PATH}/` |
| View logs | Check script output or Cloud Console |

---

## 🎯 Next Steps

1. ✅ Configure `gcp_config.sh` with your values
2. ✅ Test with develop jobs first
3. ✅ Verify models are saved correctly
4. ✅ When confident, create production jobs
5. ✅ Set up Cloud Scheduler for automation
