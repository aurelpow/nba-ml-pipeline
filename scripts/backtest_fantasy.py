"""Backtest the fantasy_points model on past game days, locally.

Trains on data strictly before a cutoff date, then predicts every game day from
the cutoff to the latest box score date, rebuilding the features each day from
the data before that day only (same as the daily pipeline), and scores the
players who played (minutes > 0) against their actual TTFL points.

Local only: reads CSVs from --data-dir, writes model artifacts and results under
--out-dir. Training metrics are not saved at all, and nothing is ever written to
BigQuery or GCS (the training metrics writer is replaced by a guard that refuses
any non-local mode).

Usage (from the repository root):

    # 1. One-time, read-only export of the raw tables (BigQuery -> CSV)
    python scripts/backtest_fantasy.py export

    # 2. Run one code version. --code-root selects the checkout whose code is
    #    imported (default: this one), e.g. a temporary worktree of `dev`.
    python scripts/backtest_fantasy.py run --label new
    python scripts/backtest_fantasy.py run --label old --code-root /tmp/dev-worktree

    # 3. Compare the versions: prints the table and saves it as CSV
    python scripts/backtest_fantasy.py compare --labels old new

    # Training window and retraining: train only on games from --train-from on,
    # and retrain every N predicted game days (production retrains daily)
    python scripts/backtest_fantasy.py run --label new_2y --train-from 2024-10-01 --retrain-every 7
"""

import argparse
import logging
import os
import sys
import time
from typing import Callable, Dict, List, Optional

import numpy as np
import pandas as pd

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RAW_TABLES: List[str] = [
    "nba_boxscore_basic",
    "nba_boxscore_advanced",
    "nba_players_df",
    "nba_schedule_df",
    "nba_player_availability",
]

# Same tier boundaries and confidence formula as production (common/constants.py)
TIER_GREEN, TIER_BLUE = 0.60, 0.30
MAX_VOLATILITY, SAMPLE_SIZE_CAP, DEFAULT_PLAY_PROBABILITY = 25.0, 20, 0.97

logger = logging.getLogger("backtest_fantasy")


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


def read_table(data_dir: str, name: str) -> pd.DataFrame:
    """Read an exported table with the values BigQuery returns: gameId is a
    zero-padded string (older local CSVs stored it as an 8-digit integer) and
    the boxscore slot of bench players is "" (read_csv would give NaN)."""
    path = os.path.join(data_dir, f"{name}.csv")
    if not os.path.exists(path):
        return pd.DataFrame()
    df = pd.read_csv(path, low_memory=False, dtype={"gameId": str})
    if "gameId" in df.columns:
        df["gameId"] = df["gameId"].str.zfill(10)
    if name == "nba_boxscore_basic" and "position" in df.columns:
        df["position"] = df["position"].fillna("")
    return df


def export_tables(data_dir: str, project: str, dataset: str) -> None:
    """Read-only export of the raw tables to CSV (BigQuery list_rows, no writes)."""
    from google.cloud import bigquery

    client = bigquery.Client(project=project)
    os.makedirs(data_dir, exist_ok=True)
    for name in RAW_TABLES:
        df = client.list_rows(f"{project}.{dataset}.{name}").to_dataframe()
        path = os.path.join(data_dir, f"{name}.csv")
        df.to_csv(path, index=False)
        logger.info(f"Exported {len(df):,} rows to {path}")


def schedule_from_boxscores(box: pd.DataFrame) -> pd.DataFrame:
    """Rebuild the schedule from the box scores. nba_schedule_df only holds the
    current season (WRITE_TRUNCATE), so past seasons need this."""
    sched = box[["gameId", "game_date", "home_team_id", "visitor_team_id"]].dropna()
    sched = sched.drop_duplicates("gameId").rename(
        columns={
            "game_date": "gameDate",
            "home_team_id": "homeTeam_teamId",
            "visitor_team_id": "awayTeam_teamId",
        }
    )
    sched[["homeTeam_teamId", "awayTeam_teamId"]] = sched[
        ["homeTeam_teamId", "awayTeam_teamId"]
    ].astype(int)
    return sched.reset_index(drop=True)


def rosters_for_day(
    day_box: pd.DataFrame, players: pd.DataFrame, positions: pd.Series
) -> pd.DataFrame:
    """Rosters for one past night: the players who played that night, on the
    team they played for. nba_players_df is a snapshot of today's rosters, so
    traded or departed players would otherwise be predicted for the wrong game
    or not at all. Only these players are scored, and their features still use
    earlier games only.

    Args:
        day_box: That night's box score rows of players who played.
        players: nba_players_df (roster positions).
        positions: Fallback position per personId, from earlier box scores.

    Returns:
        pd.DataFrame: person_id, player_slug, team_id, position.
    """
    roster = day_box[["personId", "playerSlug", "teamId"]].drop_duplicates("personId")
    roster = roster.rename(
        columns={"personId": "person_id", "playerSlug": "player_slug", "teamId": "team_id"}
    )
    roster_pos = players.drop_duplicates("person_id").set_index("person_id")["position"]
    roster["position"] = roster["person_id"].map(roster_pos)
    roster["position"] = roster["position"].fillna(roster["person_id"].map(positions))
    return roster.dropna(subset=["position"]).reset_index(drop=True)


# ---------------------------------------------------------------------------
# Run one code version
# ---------------------------------------------------------------------------


def _use_code_root(code_root: str) -> None:
    """Import common/ and src/ from code_root (must happen before any import)."""
    code_root = os.path.abspath(code_root)
    for mod in [m for m in sys.modules if m.split(".")[0] in ("common", "src")]:
        del sys.modules[mod]
    sys.path.insert(0, code_root)
    logger.info(f"Using code from {code_root}")


def _local_only_writer(*args, **kwargs) -> None:
    """Replaces save_database during the backtest: never write, refuse bq."""
    mode = kwargs.get("mode", args[2] if len(args) > 2 else "bq")
    if mode != "local":
        raise RuntimeError(f"Backtest refuses to write with mode={mode!r}")


def confidence_tier(confidence: pd.Series) -> pd.Series:
    return pd.Series(
        np.where(
            confidence >= TIER_GREEN,
            "Green",
            np.where(confidence >= TIER_BLUE, "Blue", "Orange"),
        ),
        index=confidence.index,
    )


def run_version(args: argparse.Namespace) -> None:
    _use_code_root(args.code_root)
    from unittest.mock import patch

    from common.io_utils import (
        AdvancedBoxscoreFileName,
        AvailabilityFileName,
        BoxscoreFileName,
        PlayersFileName,
        ScheduleFileName,
    )
    from common.model_utils import load_model_artifact
    from common.singleton_meta import SingletonMeta
    from common.utils import parse_minutes
    from src.predictors.unified_predictor import UnifiedPredictor
    from src.targets.fantasy_points import compute_fantasy_points
    from src.training.train import UnifiedModelTrainer

    start = pd.Timestamp(args.start)
    tables = {name: read_table(args.data_dir, name) for name in RAW_TABLES}
    box, adv = tables["nba_boxscore_basic"], tables["nba_boxscore_advanced"]
    box_dates = pd.to_datetime(box["game_date"])
    adv_dates = pd.to_datetime(adv["game_date"])

    train_from: Optional[pd.Timestamp] = (
        pd.Timestamp(args.train_from) if args.train_from else None
    )
    model_dir = os.path.join(args.out_dir, "models", args.label)
    os.makedirs(model_dir, exist_ok=True)
    artifact_file = os.path.join(model_dir, "fantasy_points_model.pkl")
    if os.path.exists(artifact_file):
        os.remove(artifact_file)  # never reuse params from an earlier backtest

    def train(cutoff: pd.Timestamp, tune: bool) -> tuple:
        """Train on games before cutoff (and from train_from on, if set)."""
        box_mask, adv_mask = box_dates < cutoff, adv_dates < cutoff
        if train_from is not None:
            box_mask &= box_dates >= train_from
            adv_mask &= adv_dates >= train_from
        train_map = {
            BoxscoreFileName: box[box_mask].copy(),
            AdvancedBoxscoreFileName: adv[adv_mask].copy(),
            PlayersFileName: tables["nba_players_df"].copy(),
        }
        t0 = time.time()
        with patch(
            "common.training_helpers.load_data",
            side_effect=lambda name, mode: train_map[name].copy(),
        ), patch(
            "common.training_helpers.save_database", side_effect=_local_only_writer
        ):
            UnifiedModelTrainer(
                target="fantasy_points", model_path=model_dir, save_mode="local"
            ).run(tune_params=tune)
        logger.info(
            f"[{args.label}] trained on {int(box_mask.sum()):,} rows before "
            f"{cutoff.date()} in {time.time() - t0:.0f}s"
        )
        artifact = load_model_artifact(artifact_file, "fantasy_points", mode="local")
        return artifact["model"], artifact.get("encoder")

    # 1. Train on data strictly before the start date. Later retrains reuse the
    #    first run's params (tune_params=False), like the daily job.
    model, encoder = train(start, args.tune)

    # 2. Predict each game day, features rebuilt from data before that day
    days = sorted(d for d in box_dates.dt.normalize().unique() if d >= start)
    if args.end:
        days = [d for d in days if d <= pd.Timestamp(args.end)]

    schedule = schedule_from_boxscores(box)
    played = box[box["minutes"].apply(parse_minutes) > 0]
    played_dates = pd.to_datetime(played["game_date"]).dt.normalize()

    scored: List[pd.DataFrame] = []
    for i, day in enumerate(days):
        if args.retrain_every and i and i % args.retrain_every == 0:
            model, encoder = train(day, tune=False)
        t0 = time.time()
        day_str = day.strftime("%Y-%m-%d")
        SingletonMeta._instances.pop(UnifiedPredictor, None)
        predictor = UnifiedPredictor(
            target="fantasy_points",
            save_mode="local",
            date=day_str,
            model_path=model_dir,
        )
        # Fallback roster position: the player's most common starting position
        earlier = played[(played_dates < day) & played["position"].notna()]
        positions = earlier.groupby("personId")["position"].agg(
            lambda x: x.mode().iloc[0]
        )
        data_map = {
            BoxscoreFileName: box.copy(),  # the predictor keeps dates < day
            AdvancedBoxscoreFileName: adv.copy(),
            PlayersFileName: rosters_for_day(
                played[played_dates == day], tables["nba_players_df"], positions
            ),
            ScheduleFileName: schedule.copy(),
            # Availability is a snapshot of today: not usable for past days
            AvailabilityFileName: pd.DataFrame(),
        }
        try:
            preds, games_played = predictor.transform_data(data_map, model, encoder)
        except ValueError as e:
            logger.warning(f"[{args.label}] {day_str}: skipped ({e})")
            continue
        if preds.empty:
            continue

        pred = preds[preds["Measure"] == 2][["gameId", "personId", "Predictions"]]
        vol = preds[preds["Measure"] == 4][["gameId", "personId", "Predictions"]]
        df = pred.rename(columns={"Predictions": "predicted"}).merge(
            vol.rename(columns={"Predictions": "volatility"}),
            on=["gameId", "personId"],
            how="left",
        )
        # Production clips negative predictions in persist()
        df["predicted"] = df["predicted"].clip(lower=0)
        df = df.merge(games_played, on="personId", how="left")
        df["games_played"] = df["games_played"].fillna(0)
        stability = 1 - df["volatility"].fillna(MAX_VOLATILITY).clip(
            upper=MAX_VOLATILITY
        ) / MAX_VOLATILITY
        sample_conf = df["games_played"].clip(upper=SAMPLE_SIZE_CAP) / SAMPLE_SIZE_CAP
        df["confidence"] = (DEFAULT_PLAY_PROBABILITY * stability * sample_conf).round(2)
        df["tier"] = confidence_tier(df["confidence"])

        # Actual TTFL for the players who played that day
        actual = box[box_dates.dt.normalize() == day].copy()
        actual = actual[actual["minutes"].apply(parse_minutes) > 0]
        actual = compute_fantasy_points(actual)[["gameId", "personId", "fantasy_points"]]
        df["gameId"] = df["gameId"].astype(str)
        df = df.merge(
            actual.rename(columns={"fantasy_points": "actual"}),
            on=["gameId", "personId"],
            how="inner",
        )
        df["game_date"] = day_str
        scored.append(df)
        logger.info(
            f"[{args.label}] {day_str}: {len(df)} scored player-games "
            f"({time.time() - t0:.0f}s)"
        )

    out = pd.concat(scored, ignore_index=True)
    path = os.path.join(args.out_dir, f"predictions_{args.label}.csv")
    out.to_csv(path, index=False)
    logger.info(f"[{args.label}] saved {len(out):,} scored rows to {path}")


# ---------------------------------------------------------------------------
# Compare versions
# ---------------------------------------------------------------------------


def _per_night(df: pd.DataFrame, fn: Callable[[pd.DataFrame], float]) -> float:
    values = [fn(g) for _, g in df.groupby("game_date")]
    values = [v for v in values if v is not None and not np.isnan(v)]
    return float(np.mean(values)) if values else np.nan


def _spearman(g: pd.DataFrame) -> float:
    if len(g) < 5:
        return np.nan
    return g["predicted"].rank().corr(g["actual"].rank())


def _top10_overlap(g: pd.DataFrame) -> float:
    if len(g) < 10:
        return np.nan
    top_pred = set(g.nlargest(10, "predicted").index)
    top_actual = set(g.nlargest(10, "actual").index)
    return len(top_pred & top_actual) / 10


def summarize(df: pd.DataFrame) -> Dict[str, float]:
    err = df["actual"] - df["predicted"]
    return {
        "n": len(df),
        "nights": df["game_date"].nunique(),
        "mae": err.abs().mean(),
        "rmse": float(np.sqrt((err**2).mean())),
        "bias": err.mean(),  # actual - predicted
        "median_error": err.median(),  # ~0 for a well-calibrated median model
        "within_10": (err.abs() <= 10).mean(),
        "spearman_night": _per_night(df, _spearman),
        "top10_overlap_night": _per_night(df, _top10_overlap),
    }


def compare(args: argparse.Namespace) -> None:
    frames = {
        label: pd.read_csv(os.path.join(args.out_dir, f"predictions_{label}.csv"))
        for label in args.labels
    }
    keys = ["game_date", "gameId", "personId"]

    # Score the player-games every version predicted, so the rows are the same
    common = None
    for df in frames.values():
        k = df[keys].drop_duplicates()
        common = k if common is None else common.merge(k, on=keys)

    rows = []
    for label, df in frames.items():
        logger.info(f"[{label}] predicted {len(df):,} played player-games")
        df = df.merge(common, on=keys)
        rows.append({"version": label, "tier": "All", **summarize(df)})
        for tier in ("Green", "Blue", "Orange"):
            part = df[df["tier"] == tier]
            if len(part):
                rows.append({"version": label, "tier": tier, **summarize(part)})

    table = pd.DataFrame(rows).sort_values(["tier", "version"], kind="stable")
    start, end = common["game_date"].min(), common["game_date"].max()
    path = os.path.join(args.out_dir, f"fantasy_backtest_{start}_{end}.csv")
    table.round(4).to_csv(path, index=False)

    with pd.option_context("display.width", 200, "display.max_columns", 20):
        print(table.round(3).to_string(index=False))
    print(f"\nSaved to {path}")


# ---------------------------------------------------------------------------


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--data-dir", default=os.path.join(REPO_ROOT, "databases"))
    parser.add_argument(
        "--out-dir", default=os.path.join(REPO_ROOT, "ml_dev", "backtests")
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_export = sub.add_parser("export", help="read-only export of the raw tables")
    p_export.add_argument("--project", default=None, help="default: GCP_PROJECT_ID")
    p_export.add_argument(
        "--dataset", default=None, help="default: BQ_SOURCE_DATASET (raw tables)"
    )

    p_run = sub.add_parser("run", help="train + predict + score one code version")
    p_run.add_argument("--label", required=True)
    p_run.add_argument("--code-root", default=REPO_ROOT)
    p_run.add_argument("--start", default="2026-10-23", help="first predicted day")
    p_run.add_argument("--end", default=None, help="last predicted day (default: latest)")
    p_run.add_argument("--tune", action="store_true", help="tune hyperparameters")
    p_run.add_argument(
        "--train-from", default=None, help="first training day (default: all history)"
    )
    p_run.add_argument(
        "--retrain-every",
        type=int,
        default=0,
        help="retrain every N predicted game days (default 0: train once)",
    )

    p_cmp = sub.add_parser("compare", help="compare versions")
    p_cmp.add_argument("--labels", nargs="+", default=["old", "new"])

    args = parser.parse_args()
    os.makedirs(args.out_dir, exist_ok=True)
    if args.command == "export":
        sys.path.insert(0, REPO_ROOT)
        from common.config import get_config

        config = get_config()
        export_tables(
            args.data_dir,
            args.project or config.project_id,
            args.dataset or config.source_dataset,
        )
    elif args.command == "run":
        run_version(args)
    else:
        compare(args)


if __name__ == "__main__":
    main()
