# NBA player predictions

![GitHub Release](https://img.shields.io/github/v/release/aurelpow/nba-ml-pipeline?color=blue&logo=github)

This pipeline collects NBA data every day, trains LightGBM models and predicts each player's points and TTFL fantasy points for tonight's games. It runs as a Cloud Run job on Google Cloud with BigQuery, and can also run locally on CSV files.

I built it because I like basketball and data.

## What it does

The daily job ([scripts/run_all.sh](scripts/run_all.sh), 09:00 Europe/Madrid):

1. Collects the schedule and yesterday's box scores from the NBA API ([nba_api](https://github.com/swar/nba_api)).
2. Compares yesterday's predictions with the actual results, and sends a Discord alert when the error is too high. Posts the results of our top 10 on Discord.
3. Stops if there are no games today.
4. Collects players, teams, advanced box scores and the injury report, and turns the injury report into a play probability for each player.
5. Retrains the models on all past games.
6. Predicts tonight's games, and posts the top 15 on Discord ([docs/DISCORD_CARDS.md](docs/DISCORD_CARDS.md)).

Two targets:

- `points`: LightGBM regression.
- `fantasy_points`: the [TTFL](https://fantasy.trashtalk.co/) score (points + rebounds + assists + steals + blocks + made shots − turnovers − missed shots), predicted with a LightGBM quantile model on the median. See [docs/fantasy_points_model.md](docs/fantasy_points_model.md).

Features: the player's averages over their last games (raw, per 36 minutes and per possession), what the opponent allows to the player's position, rest days, home or away, and game type. Training and prediction build them with the same code ([common/feature_engineering.py](common/feature_engineering.py)).

## Setup

Python 3.11 and [uv](https://docs.astral.sh/uv/):

```bash
uv sync
source .venv/bin/activate
pytest -q
```

Add a dependency with `uv add <package>` and commit both `pyproject.toml` and `uv.lock`.

## Running locally

Every step is a `main.py` process. With `-sm local`, tables are CSV files in `databases/`.

```bash
# Collect data
python main.py -p get_nba_schedule -s 2026-27 -sm local
python main.py -p get_nba_boxscore_basic -s 2026-27 -sm local

# Train (writes ml_dev/models/fantasy_points_model.pkl)
python main.py -p train -t fantasy_points -m ml_dev/models/ -sm local

# Predict a day, then score it once the games are played
python main.py -p get_predictions_fantasy_points -d 2026-12-08 -m ml_dev/models/ -sm local
python main.py -p post_evaluation -d 2026-12-08 -sm local
```

| Option | Meaning |
|---|---|
| `-p` | process, e.g. `train`, `get_predictions_stats_points`, `post_evaluation` (full list in [main.py](main.py)) |
| `-t` | target(s) to train: `points`, `fantasy_points` |
| `-s` | season, e.g. `2026-27` |
| `-d` | date, `YYYY-MM-DD` |
| `-m` | model directory, local or `gs://...` |
| `-sm` | `local` (CSV) or `bq` (BigQuery, the default) |
| `--tune_params` | `true` to tune the hyperparameters (slower, optional) |

## Running the full pipeline with Docker

```bash
docker build -t nba-pipeline .
docker run --rm -e SEASON=2026-27 -e SAVE_MODE=local -e TARGETS=fantasy_points nba-pipeline
```

Environment variables read by `run_all.sh`:

| Variable | Default | Meaning |
|---|---|---|
| `SEASON` | required | e.g. `2026-27` |
| `DATE` | today | prediction date |
| `EVAL_DATE` | yesterday | date to evaluate |
| `SAVE_MODE` | `local` | `local` or `bq` |
| `MODEL_PATH` | `ml_dev/models` | model directory, local or `gs://...` |
| `TARGETS` | `points` | e.g. `points fantasy_points` |
| `TUNE_PARAMS` | `false` | hyperparameter tuning |
| `NBA_PROXY_USER`, `NBA_PROXY_PASS` | | proxy for the NBA API (it blocks most cloud IPs) |
| `DISCORD_WEBHOOK_URL` | | evaluation alerts |
| `DISCORD_CARDS_WEBHOOK_URL` | | cards for the community, another channel |
| `ENV` | `prod` | `dev` skips the collectors and writes its outputs to `BQ_OUTPUT_DATASET` |

## Cloud

Two Cloud Run jobs: `nba-training-prod`, built from `master` and run daily by Cloud Scheduler, and `nba-training-develop`, built from `dev` and `feature/*`. A local Jenkins runs the tests, builds the image and updates the job. The infrastructure is in Terraform.

- [docs/DEPLOYMENT_GUIDE.md](docs/DEPLOYMENT_GUIDE.md): environments, configuration, deploying and running the jobs
- [docs/JENKINS_SETUP.md](docs/JENKINS_SETUP.md): CI/CD
- [infra/README.md](infra/README.md): Terraform

## Project layout

| Path | Content |
|---|---|
| [main.py](main.py) | command line entry point |
| [common/](common/) | configuration, feature engineering, I/O (CSV and BigQuery), training helpers |
| [src/data_collectors/](src/data_collectors/) | NBA API and injury report collectors |
| [src/availability/](src/availability/) | injury report → play probability |
| [src/training/](src/training/) | trainer, one class for all targets |
| [src/predictors/](src/predictors/) | predictor, one class for all targets |
| [src/evaluators/](src/evaluators/) | daily evaluation and Discord alerts |
| [src/cards/](src/cards/) | images posted on Discord |
| [scripts/](scripts/) | daily pipeline, deploy scripts, fantasy backtest |
| [ml_dev/notebooks/](ml_dev/notebooks/) | exploration notebooks |
| [tests/](tests/) | unit tests |

Training details: [docs/TRAINING_GUIDE.md](docs/TRAINING_GUIDE.md).

## Author and license

Aurelien Pow ([@aurelpow](https://github.com/aurelpow)). All rights reserved, see [LICENSE](LICENSE). The code is public as a portfolio; copying, modifying or redistributing it needs written consent.
