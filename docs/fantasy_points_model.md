# Fantasy Points Prediction Model

This model predicts NBA player fantasy points based on the TTFL (TrashTalk Fantasy League) scoring system. It leverages historical performance, opponent strength, and advanced stats to generate daily projections.

## 🎯 Target Variable: Fantasy Points (TTFL)

The target variable is calculated using the TTFL formula:

$$
\text{Fantasy Points} = \text{PTS} + \text{REB} + \text{AST} + \text{STL} + \text{BLK} + \text{FGM} + \text{3PM} + \text{FTM} - \text{TOV} - (\text{FGA} - \text{FGM}) - (\text{3PA} - \text{3PM}) - (\text{FTA} - \text{FTM})
$$

*Note: Missed shots (FG, 3P, FT) and turnovers are penalized.*

## 🧠 Model Architecture

- **Algorithm**: LightGBM Regressor
- **Objective**: quantile regression on the **median** (`objective='quantile'`, `alpha=0.5`), tuned and evaluated with the pinball loss. The quantile is `FANTASY_QUANTILE_ALPHA` in [common/constants.py](../common/constants.py).
    - The model used `alpha=0.75` until v0.6.5. That was added to fix predictions that were too low, but the real cause was the DNP rows kept in training (see below). With DNPs removed, the 75th percentile built in an upward bias of about +5 TTFL points, worst for volatile players.
    - Floor / ceiling models can be trained without code changes: `UnifiedModelTrainer("fantasy_points", model_path=..., quantile_alpha=0.25)` (or `0.75`), saved to a separate `model_path`. The daily pipeline only trains the median model.
- **Features** (built by `build_features` in [common/feature_engineering.py](../common/feature_engineering.py)):
    - **Rolling stats**: mean over the last 3, 7, 15 and 30 played games, raw and normalized per 36 minutes / per possession.
    - **Opponent / position averages**: average TTFL of starters of the same position group (G / F / C) against tonight's opponent, over its last 10 and 20 games (across seasons) and over the current season (`_all`).
    - **Context**: `is_home`, `rest_days` (days since the team's previous game, 3 for its first game, capped at 7), `games_into_season` (games the player played earlier this season), `position_group`, `game_type`.

### Played games only (DNP handling)

`preprocess_data` keeps only rows with `minutes > 0`. `parse_minutes` maps `""` (BigQuery), `NaN` (local CSV), `None` and `"0:00"` to `0.0`, so filtering on `notna()` kept every DNP. Before v0.7, about 17.5 % of the training rows were DNPs scored as 0 TTFL, which pulled the target and every rolling feature down. Training and inference both go through `preprocess_data`, so a DNP is never a 0-point game anywhere; `get_volatility` and `count_games_played` apply the same rule.

### Short appearances

Per-36 stats are only computed for appearances of at least `MIN_MINUTES_PER36` = 5 minutes (2 points in 1 minute would be 72 per 36), and per-possession stats only when `possessions > 0`. Other values are NaN, which the rolling means skip; whatever is left is filled with 0 in the model input.

### `game_type` vs `season`

Both come from the 10-digit `gameId` (`0022600187`), zero-padded first because local CSVs load it as the integer `22600187`:

| Column | Digits | Values | Use |
|---|---|---|---|
| `game_type` | 3rd (`2` / `4` / `5`) | `regular`, `playoffs`, `playin` (else `other`) | categorical feature (one-hot) |
| `season` | 4th-5th | `2000 + 26` = 2026 for 2026-27 | grouping only (season-specific averages, `games_into_season`) |

`season` is deliberately not one-hot encoded: a new season would be an unseen category (all zeros). Until v0.6.5 the `season` feature was `gameId[1:3]`, which is actually the game type (2002 = regular season, 2004 = playoffs).

## 🛠️ Training Pipeline

The training pipeline uses the unified trainer in `src/training/train.py` (class: `UnifiedModelTrainer`).

**Steps:**
1.  **Load Data**: Fetches Boxscores, Advanced Stats, and Player info.
2.  **Preprocessing**: Merges data, parses minutes, drops DNP rows, adds `game_type` / `season` / `is_home` / `opponent`.
3.  **Target Calculation**: Computes the `fantasy_points` column using `src/targets/fantasy_points.py`.
4.  **Feature Engineering**: `build_features` (shared with inference): rest days, games into season, opponent / position averages, per-36 / per-possession normalization, rolling means. Every feature only uses earlier games (`shift(1)`).
5.  **Encoding**: One-hot encodes `is_home`, `game_type`, `position_group`. The fitted encoder is saved in the artifact and reused at inference.
6.  **Split**: fixed time split, the last `TEST_SPLIT_GAME_DATES` = 30 game dates are the test set. The split is fixed so that daily runs are comparable; it used to be picked among 15 / 20 / 25 % by best test R², which made the metrics optimistic.
7.  **Hyperparameters**: tuned with RandomizedSearchCV + TimeSeriesSplit when `--tune_params true`, otherwise reused from the previous artifact (see below).
8.  **Evaluation**: trains on the train split and computes R², RMSE, MAE and pinball loss on the test split.
9.  **Refit**: the served model is refit on **train + test** with the same params, so it has seen the most recent games (before v0.7 the newest 15-25 % of dates, including the whole current season, never reached the served model).
10. **Saving**: saves the artifact (model, encoder, feature columns, `best_params`, metrics) to disk or GCS, and appends the metrics to `model_training_metrics_df`.

### Training metrics

`model_training_metrics_df` keeps the columns the dashboard reads, now filled from the fixed split: `best_test_size` (test share of the dates), `best_split_date` = `split_date`, `best_r2` / `best_rmse` (test R² / RMSE). New nullable columns: `refit_on_full_data`, `full_samples` (train + test rows the served model was fit on) and `params_source` (`tuned`, `previous_artifact` or `default`). `train_samples` / `test_samples` / `test_*` describe the evaluation fit, not the served model.

### Reusing tuned hyperparameters (weekly tuning)

Tuning (20 iterations × 3 folds) is too slow to run every day. The artifact stores the `best_params` the model was trained with. A run with `--tune_params false` reads the previous artifact at the same `model_path` and reuses its params **only if they came from tuning**: `params_source` is `tuned`, or `previous_artifact` (reused from a tuned run). Otherwise it uses `DEFAULT_PARAMS`: when there is no artifact, when the previous run was untuned (`params_source = default`, its `best_params` are just the defaults of that day) or when the artifact has no `params_source`. So an edit to `DEFAULT_PARAMS` applies on the next untuned run, unless a tuned artifact is in place. `objective` and `alpha` always come from the current `DEFAULT_PARAMS`, so a change of quantile applies even when old tuned params are reused.

Recommended schedule: run the training job with `TUNE_PARAMS=true` once a week (e.g. on Monday) and `false` on the other days. The job definitions and schedules are not changed by this; set the variable on a weekly execution or scheduler entry.

**Usage:**
```bash
# Fast training (reuses the previous artifact's params, or the defaults)
python main.py -p train -t fantasy_points -m "ml_dev/models/" -sm "local"

# With hyperparameter tuning
python main.py -p train -t fantasy_points -m "ml_dev/models/" -sm "local" --tune_params true
```

`-m` is a directory: the artifact is written to `<model_path>/fantasy_points_model.pkl`.

## 🔮 Inference Pipeline

The inference pipeline uses the unified predictor in `src/predictors/unified_predictor.py` (class: `UnifiedPredictor`).

**Steps:**
1.  **Load Model**: Loads the trained artifact (model + encoder) from local or GCS.
2.  **History**: Box scores strictly before the prediction date, preprocessed like training (DNPs dropped), with the target computed. Volatility and games played come from this history.
3.  **Schedule**: Tonight's games × roster players (players with `play_probability` below `PREDICTION_EXCLUDE_THRESHOLD` are excluded).
4.  **Feature Construction** (`build_inference_features`): one "tonight" row per player-game (tonight's `gameId`, opponent, `is_home`, team, `position_group`, no stats) is appended to the history, then the **same** `build_features` as training runs and only the tonight rows are kept. Because every feature is computed from earlier rows (`shift(1)`), a tonight row gets:
    - rolling means over the last N games **including the most recent one** (taking the last historical row instead would leave it out);
    - the opponent / position averages for **tonight's opponent**, using values from before the prediction date only;
    - `is_home`, `game_type` and `rest_days` of **tonight's game**.
    Only players with at least one played game get a prediction.
5.  **Encoding**: categorical features are encoded with the training encoder (legacy artifacts without one refit an encoder; columns are realigned to the model's feature names).
6.  **Prediction**: Generates point estimates and volatility metrics.
7.  **Output**: Saves predictions in narrow format (Measure + Predictions columns) to CSV or BigQuery.
    - Intelligent append logic prevents duplicates when re-running same dates

**Usage:**
```bash
python main.py -p get_predictions_fantasy_points -d "2025-04-13" -m "ml_dev/models/" -sm "local"
```

**Output Format:**
- `Measure`: 2 (fantasy predictions) or 4 (fantasy volatility)
- `Predictions`: Numeric prediction value
- Other columns: gameId, gameDate, teamId, opponentId, personId, player_slug

Artifacts trained before v0.7 used different features (`season` instead of `game_type`, no `games_into_season`, DNP rows, alpha 0.75). Prediction refuses an artifact that one-hot encoded `season` and asks to retrain it (C073); the daily job retrains before predicting, so this only affects manual runs with an old model file.

## 🧪 Backtest

`scripts/backtest_fantasy.py` replays the pipeline locally: it trains on data strictly before a start date, predicts every game day after it (features rebuilt each day from the data before that day), and scores the players who played against their actual TTFL (MAE, RMSE, bias = actual − predicted, share within ±10, per-night Spearman and top-10 overlap, by confidence tier). It never writes to BigQuery or GCS.

```bash
python scripts/backtest_fantasy.py export          # one-time read-only export to databases/
python scripts/backtest_fantasy.py run --label new
python scripts/backtest_fantasy.py run --label old --code-root /path/to/other/checkout
python scripts/backtest_fantasy.py compare --labels old new
```

Useful `run` options: `--start` / `--end` (predicted days), `--retrain-every N` (retrain every N game days), `--train-from` (limit the training history), `--tune` (tune the first training; the later retrains reuse those params, like the daily job). Past seasons can be replayed: the schedule and rosters are rebuilt from the boxscores. Outputs go to `ml_dev/backtests/` (gitignored); record the results below.

### Results

Exported data of 2026-12-07 (boxscores from 2024-25), default hyperparameters, retrain every 7 game days, players who played only, confidence tiers with `play_probability` = 0.97. "Old" is `dev` before the fixes (C060, `01443d1`), "new" is C061–C074. These runs read the boxscore slot of bench players as NaN (local CSV); see the follow-ups below for the BigQuery value.

| Period | Nights | Version | MAE | Bias (actual − pred) | Within ±10 | Spearman / night | Top-10 overlap / night |
|---|---:|---|---:|---:|---:|---:|---:|
| 2025-26 regular season (2025-10-21 → 2026-04-12) | 164 | old | 11.37 | −7.64 | 47.5 % | 0.597 | 0.417 |
| | | **new** | **8.46** | +0.94 | 67.7 % | 0.631 | 0.425 |
| 2026-27 (2026-10-23 → 2026-12-06) | 43 | old | 12.18 | −9.18 | 42.5 % | 0.590 | 0.437 |
| | | **new** | **8.25** | +0.39 | 68.7 % | 0.634 | 0.454 |
| | | new, trained on 2026-27 only | 8.31 | +0.31 | 68.5 % | 0.631 | 0.451 |

25,812 and 7,025 scored player-games. The new code is better in every confidence tier. Training on all seasons beats the current season alone, so the trainer keeps the full history.

#### Follow-ups: bench slots, position groups, tuning

Same data and settings. Since C079 the backtest reads the bench slot as `""`, the value BigQuery returns.

| Period | Version | MAE | Bias (actual − pred) | Within ±10 | Spearman / night | Top-10 overlap / night |
|---|---|---:|---:|---:|---:|---:|
| 2025-26 | new (bench slot NaN) | 8.46 | +0.94 | 67.7 % | 0.631 | 0.425 |
| | listed position groups (C077) | 8.47 | +0.90 | 67.6 % | 0.631 | 0.425 |
| | new + tuning | 8.45 | +0.98 | 67.8 % | 0.633 | 0.429 |
| 2026-27 | new (bench slot NaN) | 8.25 | +0.39 | 68.7 % | 0.634 | 0.453 |
| | new, bench slot `""` as in production | 9.40 | −2.89 | 58.4 % | 0.592 | 0.447 |
| | listed position groups (C077) | 8.27 | +0.30 | 68.5 % | 0.634 | 0.458 |
| | new + tuning | 8.26 | +0.37 | 68.8 % | 0.633 | 0.453 |

- **Bench slot.** Before C077, the `""` slot of bench players became a position group of its own, and their games went into the opponent / position averages. On BigQuery data this costs about 1.1 MAE and a −2.9 bias, so production was worse than the "new" rows above. With the listed position groups, the result is the same whether the slot is `""` or NaN.
- **Tuning.** The first training is tuned (20 iterations × 3 folds, about 11 minutes) and the weekly retrains reuse those params, like the daily job. The gain is at most 0.02 MAE, within noise. `DEFAULT_PARAMS` are as good, so weekly tuning is not needed. Tuning picked `max_depth` 5, `num_leaves` 31, `learning_rate` 0.01, `n_estimators` 800, `min_child_samples` 40, `colsample_bytree` 0.5, `reg_alpha` 0.5, `reg_lambda` 1.0 on both seasons. Its `subsample` has no effect without `subsample_freq`.

## 📊 EDA & Analysis

See `ml_dev/notebooks/fantasy_points_eda.ipynb` for exploratory data analysis, including:
- Distribution of fantasy points.
- Correlation analysis.
- Feature importance.
- Bonus achievement rates.
