# Fantasy points model

Predicts each player's TTFL score ([TrashTalk Fantasy League](https://fantasy.trashtalk.co/)) for tonight's games.

## Target

```
TTFL = PTS + REB + AST + STL + BLK + FGM + 3PM + FTM − TOV − (FGA − FGM) − (3PA − 3PM) − (FTA − FTM)
```

Computed in [src/targets/fantasy_points.py](../src/targets/fantasy_points.py).

## Model

LightGBM with a quantile objective on the median (`alpha` = `FANTASY_QUANTILE_ALPHA` = 0.5 in [common/constants.py](../common/constants.py)), evaluated with the pinball loss. A floor or ceiling model can be trained with `UnifiedModelTrainer("fantasy_points", model_path=..., quantile_alpha=0.25)` (or 0.75) and a separate `model_path`; the daily job only trains the median.

Training is described in [TRAINING_GUIDE.md](TRAINING_GUIDE.md).

## Features

Built by `build_features` in [common/feature_engineering.py](../common/feature_engineering.py), the same code for training and prediction. Every feature only uses earlier games.

- **Recent form**: the player's mean over the last 3, 7, 15 and 30 games played, raw, per 36 minutes and per possession.
- **Opponent**: the average TTFL of starters of the same position group (G, F, C) against tonight's opponent, over its last 10 and 20 games and over the current season.
- **Context**: home or away, rest days (days since the team's last game, capped at 7), games the player has played this season, position group, game type (regular season, play-in, playoffs, NBA Cup final).

## Data rules

- **Games not played.** Only rows with `minutes > 0` are kept, for training and prediction. Missed games have `""` minutes in BigQuery and `NaN` in local CSV files; `parse_minutes` turns both into 0.
- **Short appearances.** Per-36 stats need at least `MIN_MINUTES_PER36` (5) minutes, and per-possession stats need at least one possession; otherwise the value is left empty and the rolling means skip it.
- **Position group.** It comes from the player's listed position in the players table (`POSITION_GROUPS`: G-F is G, F-C is F, C-F is C...). The box score slot (2 G, 2 F, 1 C for starters, `""` for the bench) is used only for players with no listing; bench players with no listing are dropped.
- **Game id.** `gameId` is padded to 10 digits (local CSV files read it as a number). Its 3rd digit is the game type (2 regular season, 4 playoffs, 5 play-in, 6 NBA Cup final) and its 4th-5th digits the season (26 for 2026-27). The season is only used to group, not as a feature, since a new season would be a value the model has never seen.

## Prediction

`UnifiedPredictor` in [src/predictors/unified_predictor.py](../src/predictors/unified_predictor.py):

1. Loads the model and its encoder.
2. Takes tonight's games and the players on each roster, minus those whose play probability is below `PREDICTION_EXCLUDE_THRESHOLD` (0.10): only Out players are left out.
3. Adds one row per player for tonight's game to their history, runs `build_features` and keeps tonight's rows. Players with no game played get no prediction.
4. Writes two rows per player to the predictions table: `Measure` 2 (predicted TTFL) and 4 (volatility: standard deviation of their TTFL over their last 20 games). Re-running a date replaces its rows, so a player who became Out since the last run loses their prediction.

The `status` column holds the player's status in the injury report at the time of the run: Available, Probable, Questionable or Doubtful. It is null for predictions made before it was added. **Doubtful players get a prediction but almost never play (6% this season), so a ranking must leave them out** and keep the rows without a status:

```sql
WHERE Measure = 2 AND IFNULL(status, '') != 'Doubtful'
```

```bash
python main.py -p get_predictions_fantasy_points -d 2026-12-08 -m ml_dev/models/ -sm local
```

A model trained before v0.7 is refused, with a message to retrain it.

## Injury report names

`compute_availability` finds the players of the injury report by name, since the report has no player id. The two sources write names differently (`Doncic,Luka` and `Dončić`, `ShannonJr,Terrence` and `Shannon Jr`), so both go through `player_name_key` in [src/availability/injury_normalizer.py](../src/availability/injury_normalizer.py). The team separates players with the same name.

A player who is not found counts as Available and gets a prediction, even when they are Out. After a run, look for `not matched` in the `compute_availability` log: it lists these players with their status, Out and Doubtful first. If the report uses another name for a player, add them to `INJURY_REPORT_ALIASES` in [common/constants.py](../common/constants.py), by `person_id`.

## Backtest

[scripts/backtest_fantasy.py](../scripts/backtest_fantasy.py) replays the pipeline locally. It trains on the games before a start date, predicts each game day after it with the data available that morning, and compares with the actual TTFL of the players who played. It never writes to BigQuery or GCS.

```bash
python scripts/backtest_fantasy.py export          # read-only export of the BigQuery tables to databases/
python scripts/backtest_fantasy.py run --label new
python scripts/backtest_fantasy.py run --label old --code-root /path/to/other/checkout
python scripts/backtest_fantasy.py compare --labels old new
```

`run` options: `--start` and `--end` (days to predict), `--retrain-every N` (game days between retrains), `--train-from` (first training date), `--tune` (tune the first training; later retrains reuse the params). Past seasons work too: their schedule and rosters are rebuilt from the box scores. Outputs go to `ml_dev/backtests/` (not committed); add the results below.

### Results

Data exported on 2026-12-07 (box scores since 2024-25), default hyperparameters, retrain every 7 game days. "Old" is `dev` before the fixes (C060, `01443d1`), "new" is C061–C074. Bias is actual − predicted.

| Period | Version | MAE | Bias | Within ±10 | Spearman per night | Top-10 overlap per night |
|---|---|---:|---:|---:|---:|---:|
| 2025-26 regular season, 164 nights | old | 11.37 | −7.64 | 47.5 % | 0.597 | 0.417 |
| | new | **8.46** | +0.94 | 67.7 % | 0.631 | 0.425 |
| | new, listed position groups (C077) | 8.47 | +0.90 | 67.6 % | 0.631 | 0.425 |
| | new, tuned | 8.45 | +0.98 | 67.8 % | 0.633 | 0.429 |
| 2026-27 until 2026-12-06, 43 nights | old | 12.18 | −9.18 | 42.5 % | 0.590 | 0.437 |
| | new | **8.25** | +0.39 | 68.7 % | 0.634 | 0.453 |
| | new, bench slot `""` as in BigQuery | 9.40 | −2.89 | 58.4 % | 0.592 | 0.447 |
| | new, listed position groups (C077) | 8.27 | +0.30 | 68.5 % | 0.634 | 0.458 |
| | new, tuned | 8.26 | +0.37 | 68.8 % | 0.633 | 0.453 |
| | new, trained on 2026-27 only | 8.31 | +0.31 | 68.5 % | 0.631 | 0.451 |

25,812 and 7,025 player-games.

- **Old vs new.** The new code is better in every confidence tier.
- **Bench slot.** The "new" rows read the bench slot as `NaN`, like the local CSV files. BigQuery returns `""`, which made bench players a position group of their own and added their games to the opponent averages: 1.1 MAE worse. With the listed position groups (C077), the result is the same for `""` and `NaN`. Since C079 the backtest reads `""`.
- **Tuning.** At most 0.02 MAE better, for about 10 minutes per training, so the daily job does not tune. It picked `max_depth` 5, `num_leaves` 31, `learning_rate` 0.01, `colsample_bytree` 0.5 on both seasons, the other params at their default values. It also picked a `subsample` value, which had no effect: LightGBM ignores it without `subsample_freq`, so it was removed (C087).
- **Tuning, second check (2026-12-29).** The params of the Monday tuning run (`n_estimators` 600, `learning_rate` 0.01, `max_depth` 6, `num_leaves` 40, `colsample_bytree` 0.5) against the defaults, retrained every 7 game days, on the players still in the players table. Same accuracy, so the Monday tuning was stopped (C111):

  | MAE | Defaults | Tuned |
  |---|---:|---:|
  | 2026-27, 66 nights, all players | 8.23 | 8.23 |
  | 2026-27, top 15 of each night | 11.32 | 11.29 |
  | 2025-26, 208 nights, all players | 8.55 | 8.54 |
  | 2025-26, top 15 of each night | 10.85 | 10.85 |

  In 2026-27, both are about 4 points too low for players who average 40 or more over their last 20 games.
- **History.** Training on all seasons is slightly better than on the current season only, so the trainer keeps the full history.

The notebook [ml_dev/notebooks/fantasy_points_eda.ipynb](../ml_dev/notebooks/fantasy_points_eda.ipynb) has the data exploration.
