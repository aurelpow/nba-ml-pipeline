#!/bin/bash

###############################################################################
# Create Cloud Run Job - Post Evaluation (Develop)
# Purpose: Dedicated job that runs ONLY `post_evaluation` for a given date.
#          Bypasses run_all.sh by overriding the container ENTRYPOINT.
#
# Usage:
#   ./scripts/create_post_evaluation_job_develop.sh
#
# After creation, trigger runs with:
#   ./scripts/run_post_evaluation_job_develop.sh <YYYY-MM-DD>
###############################################################################

set -e  # Exit on any error

# Load GCP configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${SCRIPT_DIR}/gcp_config.sh" ]; then
    source "${SCRIPT_DIR}/gcp_config.sh"
else
    echo "gcp_config.sh not found, relying on environment variables."
fi

JOB_NAME="nba-post-evaluation-develop"

# Default date stored on the job (overridden at execute time).
# Falls back to yesterday in Europe/Madrid so a bare `gcloud run jobs execute` still works.
DEFAULT_DATE="$(TZ='Europe/Madrid' date -d 'yesterday' +%Y-%m-%d)"

# Lightweight resources — post-eval reads BigQuery and writes two small tables, finishes in seconds.
POST_EVAL_MEMORY="${POST_EVAL_MEMORY:-1Gi}"
POST_EVAL_CPU="${POST_EVAL_CPU:-1}"
POST_EVAL_TIMEOUT="${POST_EVAL_TIMEOUT:-900s}"
POST_EVAL_MAX_RETRIES="${POST_EVAL_MAX_RETRIES:-1}"

# Only DISCORD_WEBHOOK_URL is needed — no NBA API proxy required for post-eval.
DISCORD_WEBHOOK_URL_SECRET="${DISCORD_WEBHOOK_URL_SECRET:-discord-webhook-url}"

# ENV=dev: reads boxscores from BQ_SOURCE_DATASET (prod) and the dev predictions
# from BQ_OUTPUT_DATASET_DEV, writes the evaluation tables to BQ_OUTPUT_DATASET_DEV.
# Must match infra/envs/dev (Terraform), or the next `terraform plan` shows a diff.
: "${DEV_SERVICE_ACCOUNT:?Set DEV_SERVICE_ACCOUNT in gcp_config.sh (see gcp_config.sh.example)}"
: "${MODEL_BUCKET_DEV:?Set MODEL_BUCKET_DEV in gcp_config.sh (see gcp_config.sh.example)}"
: "${BQ_OUTPUT_DATASET_DEV:?Set BQ_OUTPUT_DATASET_DEV in gcp_config.sh (see gcp_config.sh.example)}"
BQ_SOURCE_DATASET="${BQ_SOURCE_DATASET:-nba_dataset}"
ENV_VARS="BQ_OUTPUT_DATASET=${BQ_OUTPUT_DATASET_DEV},BQ_SOURCE_DATASET=${BQ_SOURCE_DATASET},ENV=dev,GCP_PROJECT_ID=${PROJECT_ID},MODEL_BUCKET=${MODEL_BUCKET_DEV},SAVE_MODE=bq"

echo "=================================================="
echo "CREATE CLOUD RUN JOB - POST EVALUATION (DEVELOP)"
echo "=================================================="
echo ""
echo "Job Configuration:"
echo "   * Name: ${JOB_NAME}"
echo "   * Image: ${DEV_IMAGE_URI}"
echo "   * Region: ${REGION}"
echo "   * Service Account: ${DEV_SERVICE_ACCOUNT}"
echo "   * Outputs: ${PROJECT_ID}.${BQ_OUTPUT_DATASET_DEV}"
echo "   * Memory: ${POST_EVAL_MEMORY}"
echo "   * CPU: ${POST_EVAL_CPU}"
echo "   * Timeout: ${POST_EVAL_TIMEOUT}"
echo "   * Default date: ${DEFAULT_DATE}"
echo ""

# --command + --args override the Dockerfile ENTRYPOINT (run_all.sh)
# so this job runs ONLY `python main.py -p post_evaluation ...`.
COMMAND="python"
ARGS="main.py,-p,post_evaluation,-sm,bq,-d,${DEFAULT_DATE}"

JOB_FLAGS=(
    --image="${DEV_IMAGE_URI}"
    --region="${REGION}"
    --project="${PROJECT_ID}"
    --service-account="${DEV_SERVICE_ACCOUNT}"
    --memory="${POST_EVAL_MEMORY}"
    --cpu="${POST_EVAL_CPU}"
    --task-timeout="${POST_EVAL_TIMEOUT}"
    --max-retries="${POST_EVAL_MAX_RETRIES}"
    --command="${COMMAND}"
    --args="${ARGS}"
    --set-env-vars="${ENV_VARS}"
    --set-secrets="DISCORD_WEBHOOK_URL=${DISCORD_WEBHOOK_URL_SECRET}:latest"
    --quiet
)

if gcloud run jobs describe "${JOB_NAME}" --region="${REGION}" --project="${PROJECT_ID}" &>/dev/null; then
    echo "Job exists. Updating configuration..."
    gcloud run jobs update "${JOB_NAME}" "${JOB_FLAGS[@]}"
else
    echo "Job not found. Creating new job..."
    gcloud run jobs create "${JOB_NAME}" "${JOB_FLAGS[@]}"
fi

echo ""
echo "=================================================="
echo "CLOUD RUN JOB READY"
echo "=================================================="
echo ""
echo "Trigger a run for a specific date:"
echo "   ./scripts/run_post_evaluation_job_develop.sh 2026-05-09"
echo ""
echo "Monitor executions:"
echo "   gcloud run jobs executions list --job=${JOB_NAME} --region=${REGION}"
echo ""
