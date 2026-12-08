# Unified Training - Quick Reference

## Command Syntax

```bash
python main.py --process train \
               --target {points|fantasy_points} \
               --model_path <path> \
               --save_mode {local|bq} \
               --tune_params {true|false}
```

## Parameters

| Parameter | Options | Default | Description |
|-----------|---------|---------|-------------|
| `--target` | `points`, `fantasy_points` | `points` | What to predict |
| `--save_mode` | `local`, `bq` | `bq` | Where to save model |
| `--tune_params` | `true`, `false` | `false` | Enable hyperparameter tuning |
| `--model_path` | any path | required | Model save location |

## Examples

### 1. Train Fantasy Points (Fast - No Tuning)
```bash
python main.py --process train \
               --target fantasy_points \
               --model_path ml_dev/models/fantasy_model.pkl \
               --save_mode local \
               --tune_params false
```

### 2. Train Fantasy Points (Optimized - With Tuning)
```bash
python main.py --process train \
               --target fantasy_points \
               --model_path ml_dev/models/fantasy_model.pkl \
               --save_mode local \
               --tune_params true
```

### 3. Train Points Prediction (Fast)
```bash
python main.py --process train \
               --target points \
               --model_path ml_dev/models/points_model.pkl \
               --save_mode local \
               --tune_params false
```

### 4. Train Points Prediction (With Tuning)
```bash
python main.py --process train \
               --target points \
               --model_path ml_dev/models/points_model.pkl \
               --save_mode local \
               --tune_params true
```

### 5. Save to Google Cloud Storage
```bash
python main.py --process train \
               --target fantasy_points \
               --model_path gs://my-bucket/models/fantasy_model.pkl \
               --save_mode bq \
               --tune_params false
```

## Default Hyperparameters

### Points
```python
{
    'n_estimators': 200,
    'learning_rate': 0.1,
    'max_depth': 7,
    'num_leaves': 31,
    'subsample': 0.8,
    'colsample_bytree': 0.8
}
```

### Fantasy Points
```python
{
    'objective': 'quantile',
    'alpha': 0.5,               # median, FANTASY_QUANTILE_ALPHA in common/constants.py
    'n_estimators': 800,
    'learning_rate': 0.02,
    'max_depth': 7,
    'num_leaves': 50,
    'subsample': 0.7,
    'colsample_bytree': 0.6,
    'reg_alpha': 0.5,
    'reg_lambda': 1.0,
    'min_child_samples': 40,
}
```

With `tune_params=false`, the trainer reuses the params stored in the previous
artifact at the same model path if they came from a tuning run, and uses these
defaults otherwise (no artifact, or an artifact trained on the defaults), so an
edit here applies on the next untuned run. `objective` / `alpha` always come from
the defaults. Tuning is optional: in the backtest it did not beat these defaults; see
[fantasy_points_model.md](fantasy_points_model.md#reusing-tuned-hyperparameters).

## Train/Test Split and Refit

The last `TEST_SPLIT_GAME_DATES` (30) game dates are the test set, used only for the
metrics. The served model is then refit on train + test with the same params
(`refit_on_full_data`, `full_samples` in the metrics).

## Training Time Estimates

| Configuration | Approximate Time |
|--------------|-----------------|
| `tune_params=false` | 2-5 minutes |
| `tune_params=true` (20 iterations) | 30-60 minutes |

## Output

Training produces:
- Trained model (`.pkl` file)
- Model metadata (features, metrics, hyperparameters)
- Console logs with performance metrics

Example output:
```
Fixed split: last 30 game dates are the test set (from 2026-03-05)
🎯 Tuning hyperparameters (20 iterations, 3-fold TimeSeriesCV)...
📊 Evaluating model performance...
  Test  → R²=0.6266, RMSE=9.1163, MAE=6.2671
  Train → R²=0.7461, RMSE=7.5748
Refitting final model on train + test (61234 samples)...
✅ Model saved successfully
```
