"""Predictor for every target (points, fantasy_points)."""

import logging
import datetime
import pandas as pd
import numpy as np
from typing import Dict, Any

from common.singleton_meta import SingletonMeta
from common.io_utils import (
    BoxscoreFileName,
    AdvancedBoxscoreFileName,
    PlayersFileName,
    PredictionsFileName,
    ScheduleFileName,
    AvailabilityFileName,
    load_data,
    save_predictions,
)
from common.model_utils import load_model_artifact
from common.constants import (
    TARGET_CONFIGS,
    PREDICTION_EXCLUDE_THRESHOLD,
    CONFIDENCE_MAX_VOLATILITY,
    CONFIDENCE_SAMPLE_SIZE_CAP,
)
from common.feature_engineering import (
    merge_data,
    preprocess_data,
    add_game_id_columns,
    build_inference_features,
    encode_categorical_features,
    get_feature_cols,
    get_volatility,
    get_final_df,
    count_games_played,
    position_group,
)
from common.raw_columns import (
    person_id_col,
    person_id_col_alt,
    season_col,
    status_col,
)

logger = logging.getLogger(__name__)


def check_artifact_schema(model: Any, encoder: Any) -> None:
    """Refuse a model trained with the old "season" feature (before v0.7). Its
    features can no longer be built, so it would predict from wrong inputs.

    Args:
        model: Trained model, checked through feature_name_.
        encoder: Saved OneHotEncoder, or None.

    Raises:
        ValueError: If the encoder or the model uses a season column.
    """
    encoder_cols = [str(c) for c in getattr(encoder, "feature_names_in_", [])]
    model_cols = [str(c) for c in getattr(model, "feature_name_", [])]
    if season_col in encoder_cols or any(c.startswith(f"{season_col}_") for c in model_cols):
        raise ValueError(
            "This model artifact was trained with the legacy 'season' categorical "
            "feature and can't be served with the current features. Retrain it "
            "(python main.py -p train ...) before predicting."
        )


class UnifiedPredictor(metaclass=SingletonMeta):
    """Unified predictor for both points and fantasy points predictions."""

    def __init__(self, target: str, save_mode: str, date: str, model_path: str) -> None:
        """Args:
            target: 'points' or 'fantasy_points'.
            save_mode: 'local' or 'bq'.
            date: Prediction date, YYYY-MM-DD.
            model_path: Model directory or .pkl file.
        """
        # Validate target
        if target not in TARGET_CONFIGS:
            available_targets = list(TARGET_CONFIGS.keys())
            raise ValueError(
                f"Invalid target: {target}. Available targets: {available_targets}"
            )

        self.target = target
        self.save_mode = save_mode
        self.date = datetime.datetime.strptime(date, "%Y-%m-%d").date()
        self.model_path = model_path

        # Load target-specific configuration
        config = TARGET_CONFIGS[target]
        self.key_stats = config["key_stats"]
        self.categorical_cols = config["categorical_cols"]
        self.target_variable = config["target_variable"]
        self.rolling_windows = config["rolling_windows"]
        self.measure_prediction = config["measure_prediction"]
        self.measure_volatility = config["measure_volatility"]

        # Handle target computation function (lazy import to avoid circular dependencies)
        if config["target_computer_fn"]:
            if config["target_computer_fn"] == "compute_fantasy_points":
                from src.targets.fantasy_points import compute_fantasy_points

                self.target_computer_fn = compute_fantasy_points
            else:
                self.target_computer_fn = None
        else:
            self.target_computer_fn = None

        logger.info(f"Initialized UnifiedPredictor for target: {target}")

    def read_data(self) -> Dict[str, pd.DataFrame]:
        """Read the tables needed for the predictions.

        Returns:
            dict of DataFrames.
        """
        logger.info("Loading data for predictions...")
        box = load_data(BoxscoreFileName, mode=self.save_mode)
        adv = load_data(AdvancedBoxscoreFileName, mode=self.save_mode)
        players = load_data(PlayersFileName, mode=self.save_mode)
        schedule = load_data(ScheduleFileName, mode=self.save_mode)
        availability = load_data(AvailabilityFileName, mode=self.save_mode)

        return {
            BoxscoreFileName: box,
            AdvancedBoxscoreFileName: adv,
            PlayersFileName: players,
            ScheduleFileName: schedule,
            AvailabilityFileName: availability,
        }

    def get_future_games_players(self, data_map: dict) -> pd.DataFrame:
        """List the players of tonight's games, without the players unlikely to play
        (play probability below PREDICTION_EXCLUDE_THRESHOLD).

        Args:
            data_map: Output of read_data.

        Returns:
            pd.DataFrame: One row per player-game.
        """
        all_schedule_df = data_map[ScheduleFileName]
        players_df = data_map[PlayersFileName]
        availability_df = data_map.get(AvailabilityFileName, pd.DataFrame())

        # Filter schedule for the specific date
        all_schedule_df["gameDate"] = pd.to_datetime(
            all_schedule_df["gameDate"]
        ).dt.date
        specific_games_df = all_schedule_df[all_schedule_df["gameDate"] == self.date]

        # Handle case with no games
        if specific_games_df.empty:
            logger.warning(f"No games found for the selected date: {self.date}")
            raise ValueError(f"No games scheduled for {self.date}")

        # Build the set of excluded person_ids: only players whose play_probability
        # is below PREDICTION_EXCLUDE_THRESHOLD (i.e. "Out" only by default).
        excluded_ids: set = set()
        if not availability_df.empty and "play_probability" in availability_df.columns:
            excluded_ids = set(
                availability_df.loc[
                    availability_df["play_probability"] < PREDICTION_EXCLUDE_THRESHOLD,
                    "person_id",
                ]
                .dropna()
                .astype(int)
            )
            n_out = len(excluded_ids)
            logger.info(
                f"Availability filter: {n_out} player(s) with play_probability < "
                f"{PREDICTION_EXCLUDE_THRESHOLD} (Out) excluded from predictions."
            )

        # Prepare players data — exclude only Out players
        players_unique = players_df[
            ["person_id", "player_slug", "team_id", "position"]
        ].drop_duplicates()
        if excluded_ids:
            before = len(players_unique)
            players_unique = players_unique[
                ~players_unique["person_id"].isin(excluded_ids)
            ]
            logger.info(
                f"Filtered {before - len(players_unique)} Out player(s) from roster."
            )

        # Cross join players with specific games
        specific_games_df = pd.concat(
            [
                specific_games_df.merge(
                    players_unique, left_on="homeTeam_teamId", right_on="team_id"
                ),
                specific_games_df.merge(
                    players_unique, left_on="awayTeam_teamId", right_on="team_id"
                ),
            ],
            ignore_index=True,
        )

        # Add opponent team id column
        specific_games_df["opponent"] = np.where(
            specific_games_df["team_id"] == specific_games_df["homeTeam_teamId"],
            specific_games_df["awayTeam_teamId"],
            specific_games_df["homeTeam_teamId"],
        )

        # Position group from the listed position, as in training
        specific_games_df["position_group"] = position_group(
            specific_games_df["position"], specific_games_df["position"]
        )

        # Additional columns needed for feature engineering
        specific_games_df["is_home"] = (
            specific_games_df["team_id"] == specific_games_df["homeTeam_teamId"]
        )
        specific_games_df = add_game_id_columns(specific_games_df)
        specific_games_df["game_date"] = pd.to_datetime(specific_games_df["gameDate"])

        logger.info(
            f"Found {len(specific_games_df)} player-game combinations for {self.date}"
        )
        return specific_games_df

    def transform_data(
        self, data_map: dict, model: Any, encoder: Any = None
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Build tonight's features and predict.

        Args:
            data_map: Output of read_data.
            model: Trained model.
            encoder: Encoder saved with the model.

        Returns:
            Tuple of (predictions, games played per player).
        """
        logger.info("Transforming data for predictions...")

        # Load historical data
        box = data_map[BoxscoreFileName]
        adv = data_map[AdvancedBoxscoreFileName]

        # Filter historical data to be strictly before prediction date
        box = box[pd.to_datetime(box["game_date"]).dt.date < self.date]
        adv = adv[pd.to_datetime(adv["game_date"]).dt.date < self.date]

        # Count distinct games each player actually played (minutes > 0)
        games_played_df = count_games_played(box)

        # Merge & Preprocess Historical
        df_hist = merge_data(box, adv, data_map[PlayersFileName])
        df_hist = preprocess_data(df_hist)

        # Compute target if custom function provided (fantasy points)
        if self.target_computer_fn:
            logger.info(f"Computing {self.target_variable}...")
            df_hist = self.target_computer_fn(df_hist)

        # Volatility comes from played history only
        volatility_df = get_volatility(
            df_historical=df_hist, target_variable=self.target_variable
        )

        # Tonight's player-games
        future_games = self.get_future_games_players(data_map)

        # Build tonight's features with the training code path: one "tonight"
        # row per player-game is appended to the history, so rolling stats
        # include the most recent game and opponent / is_home / rest_days
        # describe tonight's game.
        features_df = build_inference_features(
            history=df_hist,
            future_games=future_games,
            target_col=self.target_variable,
            key_stats=self.key_stats,
            rolling_windows=self.rolling_windows,
        )

        if features_df.empty:
            logger.warning("No scheduled player has played a game yet: nothing to predict.")
            return pd.DataFrame(), games_played_df

        # Get feature columns
        features_list = get_feature_cols(
            key_stats=self.key_stats, rolling_periods=self.rolling_windows
        )

        # Artifacts trained before game_type one-hot encoded "season" and used
        # features grouped differently. They can't be served faithfully, so
        # refuse them instead of predicting from a mismatched feature space.
        check_artifact_schema(model, encoder)

        # Encode Categoricals with the training encoder (artifacts without one
        # fit a new encoder; columns are realigned to the model)
        encoded_df, encoded_feature_names, _ = encode_categorical_features(
            df=features_df, categorical_cols=self.categorical_cols, encoder=encoder
        )

        # Get final predictions DataFrame
        final_df = get_final_df(
            features_df=encoded_df,
            volatility_df=volatility_df,
            model=model,
            feature_names=features_list,
            encoded_feature_names=encoded_feature_names,
            measure_prediction=self.measure_prediction,
            measure_volatility=self.measure_volatility,
        )

        return final_df, games_played_df

    def persist(
        self,
        predictions_df: pd.DataFrame,
        availability_df: pd.DataFrame,
        games_played_df: pd.DataFrame,
    ) -> None:
        """Add a confidence score and the player's status, set negative predictions
        to 0, and save.

        confidence = play_probability × stability × sample, where
        stability = 1 − min(volatility / CONFIDENCE_MAX_VOLATILITY, 1) and
        sample = min(games_played / CONFIDENCE_SAMPLE_SIZE_CAP, 1).
        Volatility rows have no confidence.

        status is the one of the availability table at the time of the run
        (Available, Probable, Questionable or Doubtful), on every row of the
        player. It is null if the availability is unknown.

        Args:
            predictions_df: Output of transform_data.
            availability_df: Availability table, may be empty.
            games_played_df: personId and games_played.
        """
        logger.info(f"Persisting {self.target} predictions...")

        if predictions_df.empty:
            logger.warning("No predictions to persist: nothing was scheduled or playable.")
            return

        # ── 1. Clip negative predictions ────────────────────────────────────
        predictions_df["Predictions"] = predictions_df["Predictions"].clip(lower=0)

        # ── 2. Separate prediction rows from volatility rows ────────────────
        pred_mask = predictions_df["Measure"] == self.measure_prediction
        pred_rows = predictions_df[pred_mask].copy()
        vol_rows = predictions_df[~pred_mask].copy()

        # ── 3. Attach volatility to prediction rows (inner join on personId) ─
        vol_lookup = vol_rows[["personId", "Predictions"]].rename(
            columns={"Predictions": "_volatility"}
        )
        pred_rows = pred_rows.merge(vol_lookup, on="personId", how="left")

        # ── 4. Attach play_probability from availability table ───────────────
        if not availability_df.empty and "play_probability" in availability_df.columns:
            avail_lookup = (
                availability_df[["person_id", "play_probability"]]
                .drop_duplicates("person_id")
                .rename(columns={"person_id": "personId"})
            )
            pred_rows = pred_rows.merge(avail_lookup, on="personId", how="left")
        else:
            pred_rows["play_probability"] = np.nan

        # Missing availability → player is healthy, use default 0.97
        pred_rows["play_probability"] = pred_rows["play_probability"].fillna(0.97)

        # ── 5. Attach games_played ───────────────────────────────────────────
        pred_rows = pred_rows.merge(games_played_df, on="personId", how="left")
        pred_rows["games_played"] = pred_rows["games_played"].fillna(0)

        # ── 6. Compute confidence ────────────────────────────────────────────
        stability = 1.0 - (
            pred_rows["_volatility"]
            .fillna(CONFIDENCE_MAX_VOLATILITY)  # NaN → worst-case stability
            .clip(upper=CONFIDENCE_MAX_VOLATILITY)
            .div(CONFIDENCE_MAX_VOLATILITY)
        )
        sample_conf = (
            pred_rows["games_played"]
            .clip(upper=CONFIDENCE_SAMPLE_SIZE_CAP)
            .div(CONFIDENCE_SAMPLE_SIZE_CAP)
        )
        pred_rows["confidence"] = (
            pred_rows["play_probability"] * stability * sample_conf
        ).round(2)

        # ── 7. Drop helper columns, reassemble, save ─────────────────────────
        pred_rows = pred_rows.drop(
            columns=["_volatility", "play_probability", "games_played"]
        )
        vol_rows["confidence"] = np.nan

        output_df = pd.concat([pred_rows, vol_rows], ignore_index=True)

        # ── 8. Attach the status ─────────────────────────────────────────────
        output_df[status_col] = None
        if not availability_df.empty and status_col in availability_df.columns:
            status = availability_df.drop_duplicates(person_id_col).set_index(
                person_id_col
            )[status_col]
            output_df[status_col] = output_df[person_id_col_alt].map(status)
        # Text even when every value is null, so that BigQuery creates a STRING
        output_df[status_col] = output_df[status_col].astype("string")

        save_predictions(
            df=output_df, table_name=PredictionsFileName, mode=self.save_mode
        )
        logger.info("Predictions persisted successfully!")

    def run(self) ->None:
        """Read, predict and save."""
        try:
            logger.info(f"Starting prediction pipeline for {self.target}...")

            # 1. Load Model artifact (returns full dict: model, encoder, metadata)
            logger.info(f"Loading model artifact from: {self.model_path}...")
            artifact = load_model_artifact(
                model_path=self.model_path, target=self.target, mode=self.save_mode
            )
            model   = artifact["model"]
            encoder = artifact.get("encoder", None)

            # 2. Read Data
            data_map = self.read_data()

            # 3. Transform Data & Make Predictions
            # encoder is passed explicitly — no hidden instance state
            predictions_df, games_played_df = self.transform_data(
                data_map=data_map, model=model, encoder=encoder
            )

            # 4. Persist Results (includes confidence computation)
            self.persist(
                predictions_df=predictions_df,
                availability_df=data_map.get(AvailabilityFileName, pd.DataFrame()),
                games_played_df=games_played_df,
            )

            logger.info("Prediction pipeline completed successfully!")

        except Exception as e:
            logger.error(f"Prediction pipeline failed: {str(e)}")
            raise
