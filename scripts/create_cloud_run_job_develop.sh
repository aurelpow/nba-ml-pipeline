#!/bin/bash

###############################################################################
# 🚀 Create Cloud Run Job - Develop Environment
# Purpose: Create a job to train BOTH models (points + fantasy_points)
#
# Develop runs with ENV=dev: it reads the raw tables from BQ_SOURCE_DATASET
# (prod), writes predictions/metrics/evaluations to BQ_OUTPUT_DATASET_DEV and
# models to MODEL_BUCKET_DEV, under its own service account.
#
# The env vars below must match infra/envs/dev (Terraform), or the next
# `terraform plan` shows a diff. (Order does not matter: the provider compares
# env vars sorted by name; they are listed alphabetically for readability.)
#
# Usage:
#   ./scripts/create_cloud_run_job_develop.sh [tune_params]
#
# Examples:
#   ./scripts/create_cloud_run_job_develop.sh false  # Quick training without tuning
#   ./scripts/create_cloud_run_job_develop.sh true   # Full hyperparameter tuning
###############################################################################

set -e  # Exit on any error

# Load GCP configuration
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${SCRIPT_DIR}/gcp_config.sh" ]; then
    source "${SCRIPT_DIR}/gcp_config.sh"
else
    echo "⚠️  gcp_config.sh not found, relying on environment variables."
fi

# Fail fast if gcp_config.sh predates the dev/prod split (e.g. the Jenkins
# credential gcp-config-sh was not re-uploaded).
: "${DEV_SERVICE_ACCOUNT:?Set DEV_SERVICE_ACCOUNT in gcp_config.sh (see gcp_config.sh.example)}"
: "${MODEL_BUCKET_DEV:?Set MODEL_BUCKET_DEV in gcp_config.sh (see gcp_config.sh.example)}"
: "${BQ_OUTPUT_DATASET_DEV:?Set BQ_OUTPUT_DATASET_DEV in gcp_config.sh (see gcp_config.sh.example)}"
BQ_SOURCE_DATASET="${BQ_SOURCE_DATASET:-nba_dataset}"

# Parse arguments (override config if provided)
TUNE_PARAMS="${1:-${TUNE_PARAMS:-false}}"

# Job name
JOB_NAME="nba-training-develop"

# Define targets and model directory
TARGETS="${TARGETS:-points fantasy_points}"
MODEL_PATH="${DEV_MODEL_PATH:-gs://${MODEL_BUCKET_DEV}/${MODELS_FOLDER:-models_trained}}"

echo "=================================================="
echo "🔧 CREATE CLOUD RUN JOB - DEVELOP"
echo "=================================================="
echo ""
echo "📦 Job Configuration:"
echo "   • Name: ${JOB_NAME}"
echo "   • Targets: ${TARGETS}"
echo "   • Model Path: ${MODEL_PATH}"
echo "   • Tune Params: ${TUNE_PARAMS}"
echo "   • Region: ${REGION}"
echo "   • Image: ${DEV_IMAGE_URI}"
echo "   • Service Account: ${DEV_SERVICE_ACCOUNT}"
echo "   • Reads raw from: ${PROJECT_ID}.${BQ_SOURCE_DATASET}"
echo "   • Writes outputs to: ${PROJECT_ID}.${BQ_OUTPUT_DATASET_DEV}"
echo ""

echo "📦 Managing Cloud Run Job: ${JOB_NAME}..."

# Ensure secrets are defined (default to standard names if missing in config)
NBA_PROXY_USER_SECRET="${NBA_PROXY_USER_SECRET:-nba-proxy-user}"
NBA_PROXY_PASS_SECRET="${NBA_PROXY_PASS_SECRET:-nba-proxy-pass}"
DISCORD_WEBHOOK_URL_SECRET="${DISCORD_WEBHOOK_URL_SECRET:-discord-webhook-url}"
# Webhook of the community channel, another one in dev. The secret must exist.
DISCORD_CARDS_WEBHOOK_URL_SECRET_DEV="${DISCORD_CARDS_WEBHOOK_URL_SECRET_DEV:-discord-cards-webhook-url-dev}"

ENV_VARS="BQ_OUTPUT_DATASET=${BQ_OUTPUT_DATASET_DEV},BQ_SOURCE_DATASET=${BQ_SOURCE_DATASET},ENV=dev,GCP_PROJECT_ID=${PROJECT_ID},MODEL_BUCKET=${MODEL_BUCKET_DEV},MODEL_PATH=${MODEL_PATH},SAVE_MODE=${SAVE_MODE},SEASON=${SEASON},SEASON_TYPE=${SEASON_TYPE},TARGETS=${TARGETS},TUNE_PARAMS=${TUNE_PARAMS}"
SECRETS="DISCORD_CARDS_WEBHOOK_URL=${DISCORD_CARDS_WEBHOOK_URL_SECRET_DEV}:latest,DISCORD_WEBHOOK_URL=${DISCORD_WEBHOOK_URL_SECRET}:latest,NBA_PROXY_PASS=${NBA_PROXY_PASS_SECRET}:latest,NBA_PROXY_USER=${NBA_PROXY_USER_SECRET}:latest"

JOB_FLAGS=(
    --image="${DEV_IMAGE_URI}"
    --region="${REGION}"
    --project="${PROJECT_ID}"
    --service-account="${DEV_SERVICE_ACCOUNT}"
    --memory="${MEMORY}"
    --cpu="${CPU}"
    --task-timeout="${TIMEOUT}"
    --max-retries="${MAX_RETRIES}"
    --set-env-vars="${ENV_VARS}"
    --set-secrets="${SECRETS}"
    --quiet
)

# Check if the job already exists and update it if so
if gcloud run jobs describe "${JOB_NAME}" --region="${REGION}" --project="${PROJECT_ID}" &>/dev/null; then
    echo "🔄 Job exists. Updating configuration..."
    gcloud run jobs update "${JOB_NAME}" "${JOB_FLAGS[@]}"
else
    echo "✨ Job not found. Creating new job..."
    gcloud run jobs create "${JOB_NAME}" "${JOB_FLAGS[@]}"
fi

echo ""
echo "=================================================="
echo "✅ CLOUD RUN JOB CREATED!"
echo "=================================================="
echo ""
echo "📋 Job Summary:"
echo "   • Job Name: ${JOB_NAME}"
echo "   • Environment: DEVELOP (ENV=dev)"
echo "   • Trains: Points + Fantasy Points"
echo "   • Tuning: ${TUNE_PARAMS}"
echo "   • Season: ${SEASON} (${SEASON_TYPE})"
echo ""
echo "🚀 Execute job:"
echo "   ./scripts/run_cloud_job_develop.sh"
echo ""
echo "🔍 Monitor job execution:"
echo "   gcloud run jobs executions list --job=${JOB_NAME} --region=${REGION}"
echo ""
