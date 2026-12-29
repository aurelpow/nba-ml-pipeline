# Training

One trainer for every target: `UnifiedModelTrainer` in [src/training/train.py](../src/training/train.py).

```bash
python main.py -p train -t fantasy_points -m ml_dev/models/ -sm local
python main.py -p train -t points fantasy_points -m gs://<bucket>/models -sm bq --tune_params true
```

| Option | Values | Default |
|---|---|---|
| `-t` | `points`, `fantasy_points` (one or more) | `points` |
| `-m` | model directory, local or `gs://...` | required |
| `-sm` | `local` (CSV in `databases/`) or `bq` | `bq` |
| `--tune_params` | `true`, `false` | `false` |

The model is saved as `<model directory>/<target>_model.pkl`, with its encoder, feature list, params and metrics. The metrics are also appended to `model_training_metrics_df`.

## Steps

1. Load the box scores, advanced box scores and players.
2. Drop the games a player did not play, and build the features (`build_features` in [common/feature_engineering.py](../common/feature_engineering.py), also used for prediction).
3. Split by date: the last `TEST_SPLIT_GAME_DATES` (30) game dates are the test set.
4. Pick the hyperparameters (below), train on the train set and compute the test metrics (R², RMSE, MAE, and pinball loss for `fantasy_points`).
5. Refit on train + test with the same params, so the saved model has seen the latest games.

## Hyperparameters

The defaults are `DEFAULT_PARAMS` in [src/training/train.py](../src/training/train.py). `points` uses a regression objective; `fantasy_points` a quantile objective on the median.

- `--tune_params true` runs `RandomizedSearchCV` (20 iterations, 3-fold `TimeSeriesSplit`). It takes about 10 minutes for `fantasy_points`.
- `--tune_params false` reuses the params of the previous model at the same path if they came from tuning, and uses the defaults otherwise. So an edit to `DEFAULT_PARAMS` applies on the next untuned run, unless a tuned model is in place. `objective` and `alpha` always come from the defaults.

Tuning is optional. In the backtest it did not beat the defaults (see [fantasy_points_model.md](fantasy_points_model.md#results)), so no scheduled run uses it. To drop tuned params that are in place, see [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md#environments).
