#!/usr/bin/env bash
set -euo pipefail

# ---- required/optional env ----
: "${SEASON:?Please set SEASON (e.g. 2024-25)}"
: "${SEASON_TYPE:=Regular Season}"      # default to Regular Season
: "${SAVE_MODE:=local}"                    # default to local (bq for Cloud)
: "${MODEL_PATH:=ml_dev/models}"            # default to local directory
: "${TARGETS:=points}"                      # default to points only
# Hyperparameter tuning (true|false). TUNE_PARAMS is what the Cloud Run jobs set
# (Terraform, create_cloud_run_job_*.sh); TUNE_HYPERPARAMETERS is the old name,
# still accepted for local runs. Default: no tuning.
: "${TUNE_PARAMS:=${TUNE_HYPERPARAMETERS:-false}}"

# Optional proxy creds (exported if present)
: "${NBA_PROXY_USER:=}"
: "${NBA_PROXY_PASS:=}"
: "${DISCORD_WEBHOOK_URL:=}"
export NBA_PROXY_USER NBA_PROXY_PASS DISCORD_WEBHOOK_URL PYTHONUNBUFFERED=1
# DISCORD_CARDS_WEBHOOK_URL (community channel) is read by the cards themselves.
# It is a secret: never print it or pass it as an argument.

# If DATE not provided, use "today" in Europe/Madrid
if [ -z "${DATE:-}" ]; then
  DATE="$(python - <<'PY'
from datetime import datetime
from zoneinfo import ZoneInfo
z = ZoneInfo("Europe/Madrid")
print(datetime.now(z).date().isoformat())
PY
)"
fi

# EVAL_DATE: date to evaluate predictions against actuals (defaults to yesterday)
if [ -z "${EVAL_DATE:-}" ]; then
  EVAL_DATE="$(python - <<'PY'
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
z = ZoneInfo("Europe/Madrid")
print((datetime.now(z).date() - timedelta(days=1)).isoformat())
PY
)"
fi

# ---- helpers ----
ts() { date -u +"%Y-%m-%dT%H:%M:%SZ"; }
log() { echo "[$(ts)] $*"; }
trap 'echo "[ERROR $(ts)] Failed at line $LINENO"; exit 1' ERR

# Post a card on Discord. A failure is logged and never stops the pipeline.
post_card() {
  log "➡️ Running $1 for $2..."
  if python main.py -p "$1" -sm "$SAVE_MODE" -d "$2"; then
    log "✅ Finished $1"
  else
    log "⚠️  $1 failed, the pipeline continues"
  fi
}


# ---- main ----

log "▶️ Running all processes for season=$SEASON, date=$DATE (season_type=$SEASON_TYPE, save_mode=$SAVE_MODE)"

# Log where every table is read from / written to (ENV, BQ_SOURCE_DATASET,
# BQ_OUTPUT_DATASET). In ENV=dev the raw-table collectors below are skipped.
python main.py -p show_config -sm "$SAVE_MODE"

# ── 1. Schedule refresh ───────────────────────────────────────────────────────
# The schedule must be refreshed BEFORE the games gate: otherwise a stale schedule
# (e.g. last season's at a season rollover) reports "no games" forever and the
# pipeline never reaches get_nba_schedule to fix it. It also tells the boxscore
# collector which of yesterday's games have ended.
log "➡️ Running get_nba_schedule..."
python main.py -p get_nba_schedule -s "$SEASON" -sm "$SAVE_MODE"
log "✅ Finished get_nba_schedule"

# ── 2. Yesterday's actuals + post-game evaluation (independent of today's games) ─
# Boxscores of yesterday's games are only collected by *this* run (the previous run
# started before those games were played), so they must be fetched BEFORE
# post_evaluation — otherwise it finds 0 actuals and silently skips (no metrics,
# no Discord alert). Runs before the games gate so it also happens on no-games days;
# the collector only fetches ended games it does not have yet.
log "➡️ Running get_nba_boxscore_basic (actuals for post_evaluation)..."
python main.py -p get_nba_boxscore_basic -s "$SEASON" -st "$SEASON_TYPE" -sm "$SAVE_MODE"
log "✅ Finished get_nba_boxscore_basic"

log "➡️ Running post_evaluation for eval_date=$EVAL_DATE..."
POST_EVALUATION_ARGS=(-p post_evaluation -sm "$SAVE_MODE" -d "$EVAL_DATE")
if [ -n "${DISCORD_WEBHOOK_URL:-}" ]; then
  POST_EVALUATION_ARGS+=(--discord_webhook_url "$DISCORD_WEBHOOK_URL")
fi
python main.py "${POST_EVALUATION_ARGS[@]}"
log "✅ Finished post_evaluation"

post_card bilan_card "$EVAL_DATE"

# ── 3. Games gate ─────────────────────────────────────────────────────────────
# Exit code 2 = no games for DATE → nothing to collect, train, or predict.
log "➡️ Checking if games are scheduled for $DATE..."
# Run it in an || list: the ERR trap fires on any failing command, even with
# set +e, and would turn exit code 2 into a failure.
GAMES_RC=0
python main.py -p check_games_scheduled -d "$DATE" -sm "$SAVE_MODE" || GAMES_RC=$?

if [ "$GAMES_RC" -eq 2 ]; then
  log "⏭️  No games for $DATE — skipping data collection, training, and predictions."
  log "✅ All processes completed (no-games day).✅"
  exit 0
elif [ "$GAMES_RC" -ne 0 ]; then
  log "❌ check_games_scheduled failed (exit $GAMES_RC) — aborting."
  exit "$GAMES_RC"
fi
log "✅ Games found for $DATE — running full pipeline."
# ─────────────────────────────────────────────────────────────────────────────

# ── 4. Full pipeline ──────────────────────────────────────────────────────────

# ── Proxy pre-flight (always runs; prints diagnostics, never blocks) ────────
if [ -n "${NBA_PROXY_USER:-}" ] && [ -n "${NBA_PROXY_PASS:-}" ]; then
  log "🔍 Running proxy pre-flight check..."
  python scripts/test_proxy.py || log "⚠️  Proxy pre-flight reported issues – check logs above"
else
  log "⚠️  NBA_PROXY_USER / NBA_PROXY_PASS not set – skipping proxy pre-flight"
fi
# ────────────────────────────────────────────────────────────────────────────

log "➡️ Running get_nba_players..."
python main.py -p get_nba_players -s "$SEASON" -sm "$SAVE_MODE"
log "✅ Finished get_nba_players"

log "➡️ Running get_nba_teams..."
python main.py -p get_nba_teams -sm "$SAVE_MODE"
log "✅ Finished get_nba_teams"

log "➡️ Running get_nba_advanced_boxscore..."
python main.py -p get_nba_advanced_boxscore -s "$SEASON" -st "$SEASON_TYPE" -sm "$SAVE_MODE"
log "✅ Finished get_nba_advanced_boxscore"

log "➡️ Running get_injury_report..."
python main.py -p get_injury_report -sm "$SAVE_MODE" -d "$DATE"
log "✅ Finished get_injury_report"

log "➡️ Running compute_availability..."
python main.py -p compute_availability -sm "$SAVE_MODE" -d "$DATE"
log "✅ Finished compute_availability"

log "➡️ Running train..."
# Convert space-separated targets to individual arguments
python main.py -p train -sm "$SAVE_MODE" -m "$MODEL_PATH" -t $TARGETS --tune_params "$TUNE_PARAMS"
log "✅ Finished train"

log "➡️ Running get_predictions_stats_points..."
python main.py -p get_predictions_stats_points -sm "$SAVE_MODE" -d "$DATE" -m "$MODEL_PATH"
log "✅ Finished get_predictions_stats_points"

log "➡️ Running get_predictions_fantasy_points..."
python main.py -p get_predictions_fantasy_points -sm "$SAVE_MODE" -d "$DATE" -m "$MODEL_PATH"
log "✅ Finished get_predictions_fantasy_points"

post_card predictions_card "$DATE"

log "✅ All processes completed.✅"