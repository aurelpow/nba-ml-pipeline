#!/bin/bash

###############################################################################
# 🚀 Create Cloud Run Job - Production Environment
# Purpose: Create a job to train BOTH models (points + fantasy_points)
#
# Production runs with ENV=prod: raw tables and outputs both live in
# BQ_SOURCE_DATASET / BQ_OUTPUT_DATASET_PROD (nba_dataset), under its own
# service account. Models stay at PROD_MODEL_PATH (default: the legacy
# gs://${BUCKET_NAME}/${MODELS_FOLDER}/prod) until they are migrated to
# MODEL_BUCKET_PROD.
#
# The env vars below must match infra/envs/prod (Terraform), or the next
# `terraform plan` shows a diff. (Order does not matter: the provider compares
# env vars sorted by name; they are listed alphabetically for readability.)
###############################################################################

set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${SCRIPT_DIR}/gcp_config.sh" ]; then
    source "${SCRIPT_DIR}/gcp_config.sh"
else
    echo "⚠️  gcp_config.sh not found, relying on environment variables."
fi

# Fail fast if gcp_config.sh predates the dev/prod split (e.g. the Jenkins
# credential gcp-config-sh was not re-uploaded).
: "${PROD_SERVICE_ACCOUNT:?Set PROD_SERVICE_ACCOUNT in gcp_config.sh (see gcp_config.sh.example)}"
: "${MODEL_BUCKET_PROD:?Set MODEL_BUCKET_PROD in gcp_config.sh (see gcp_config.sh.example)}"
BQ_SOURCE_DATASET="${BQ_SOURCE_DATASET:-nba_dataset}"
BQ_OUTPUT_DATASET_PROD="${BQ_OUTPUT_DATASET_PROD:-nba_dataset}"

# Parse arguments (override config if provided)
TUNE_PARAMS="${1:-${TUNE_PARAMS:-false}}"

# Job name
JOB_NAME="nba-training-prod"

# Define targets and model directory (unchanged until the models are migrated)
TARGETS="${TARGETS:-points fantasy_points}"
MODEL_PATH="${PROD_MODEL_PATH:-gs://${BUCKET_NAME}/${MODELS_FOLDER:-models_trained}/prod}"

echo "=================================================="
echo "🔧 CREATE CLOUD RUN JOB - PRODUCTION"
echo "=================================================="
echo ""
echo "📦 Job Configuration:"
echo "   • Name: ${JOB_NAME}"
echo "   • Targets: ${TARGETS}"
echo "   • Model Path: ${MODEL_PATH}"
echo "   • Tune Params: ${TUNE_PARAMS}"
echo "   • Region: ${REGION}"
echo "   • Image: ${PROD_IMAGE_URI}"
echo "   • Service Account: ${PROD_SERVICE_ACCOUNT}"
echo "   • Datasets: ${PROJECT_ID}.${BQ_SOURCE_DATASET} (raw) / ${PROJECT_ID}.${BQ_OUTPUT_DATASET_PROD} (outputs)"
echo ""

echo "📦 Managing Cloud Run Job: ${JOB_NAME}..."

# Ensure secrets are defined
NBA_PROXY_USER_SECRET="${NBA_PROXY_USER_SECRET:-nba-proxy-user}"
NBA_PROXY_PASS_SECRET="${NBA_PROXY_PASS_SECRET:-nba-proxy-pass}"
DISCORD_WEBHOOK_URL_SECRET="${DISCORD_WEBHOOK_URL_SECRET:-discord-webhook-url}"
# Webhook of the community channel, another one in dev. The secret must exist.
DISCORD_CARDS_WEBHOOK_URL_SECRET="${DISCORD_CARDS_WEBHOOK_URL_SECRET:-discord-cards-webhook-url}"

ENV_VARS="BQ_OUTPUT_DATASET=${BQ_OUTPUT_DATASET_PROD},BQ_SOURCE_DATASET=${BQ_SOURCE_DATASET},ENV=prod,GCP_PROJECT_ID=${PROJECT_ID},MODEL_BUCKET=${MODEL_BUCKET_PROD},MODEL_PATH=${MODEL_PATH},SAVE_MODE=${SAVE_MODE},SEASON=${SEASON},SEASON_TYPE=${SEASON_TYPE},TARGETS=${TARGETS},TUNE_PARAMS=${TUNE_PARAMS}"
SECRETS="DISCORD_CARDS_WEBHOOK_URL=${DISCORD_CARDS_WEBHOOK_URL_SECRET}:latest,DISCORD_WEBHOOK_URL=${DISCORD_WEBHOOK_URL_SECRET}:latest,NBA_PROXY_PASS=${NBA_PROXY_PASS_SECRET}:latest,NBA_PROXY_USER=${NBA_PROXY_USER_SECRET}:latest"

JOB_FLAGS=(
    --image="${PROD_IMAGE_URI}"
    --region="${REGION}"
    --project="${PROJECT_ID}"
    --service-account="${PROD_SERVICE_ACCOUNT}"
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
echo "   • Environment: PRODUCTION (ENV=prod)"
echo "   • Trains: Points + Fantasy Points"
echo "   • Tuning: ${TUNE_PARAMS}"
echo "   • Season: ${SEASON} (${SEASON_TYPE})"
echo ""
echo "🚀 Execute job:"
echo "   ./scripts/run_cloud_job_production.sh"
echo ""
echo "🔍 Monitor job execution:"
echo "   gcloud run jobs executions list --job=${JOB_NAME} --region=${REGION}"
echo ""
