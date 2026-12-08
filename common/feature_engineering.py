import logging
import pandas as pd
import numpy as np
from typing import List, Dict, Tuple, Any
from numpy.typing import NDArray
from sklearn.preprocessing import OneHotEncoder
from common.utils import parse_minutes
from common.constants import MIN_MINUTES_PER36, POSITION_GROUPS
from common.raw_columns import game_date_col, game_id_col, season_col

logger = logging.getLogger(__name__)


def position_group(listed: pd.Series, fallback: pd.Series) -> pd.Series:
    """
    Position group (G / F / C) from the player's listed position.

    Args:
        listed (pd.Series): Listed position from the players table (e.g. "G-F").
        fallback (pd.Series): Value used where the listed position is missing
            or unknown.

    Returns:
        pd.Series: Position group per row.
    """
    return listed.map(POSITION_GROUPS).fillna(fallback)

# Keys of the opponent-position averages: shared by their groupby and the
# merge back, so the two can't drift apart.
OPP_POSITION_KEYS: list[str] = ["position_group", "opponent", game_date_col, season_col]


def merge_data(
    box: pd.DataFrame, adv: pd.DataFrame, players: pd.DataFrame
) -> pd.DataFrame:
    """
    Merge boxscore, advanced stats, and players data.

    Args:
        box (pd.DataFrame): Basic boxscore data.
        adv (pd.DataFrame): Advanced boxscore data.
        players (pd.DataFrame): Players data.

    Returns:
        pd.DataFrame: Merged DataFrame.
    """
    # Merge boxscore df + players
    df_merged = box.merge(
        players[["person_id", "position"]].rename(  # type: ignore
            columns={"position": "position_player"}
        ),
        left_on="personId",
        right_on="person_id",
        how="left",
    ).drop("person_id", axis=1)

    # Merge advanced stats with boxscore + players
    ## a) Define merge keys for box + adv
    merge_keys = ["gameId", "personId", "teamId"]

    ## b) Identify new columns from advanced stats
    adv_new_cols = [
        col for col in adv.columns if col not in box.columns or col in merge_keys
    ]

    ## c) Perform the merge
    df = df_merged.merge(
        adv[adv_new_cols], left_on=merge_keys, right_on=merge_keys, how="left"
    )

    return df


def preprocess_data(df: pd.DataFrame) -> pd.DataFrame:
    """
    Preprocess the data: parse minutes, handle positions, dates, season, home/away.

    Args:
        df (pd.DataFrame): Merged DataFrame.

    Returns:
        pd.DataFrame: Preprocessed DataFrame.
    """
    # Transform minutes from string to float
    if "minutes" in df.columns:
        df["minutes"] = df["minutes"].apply(parse_minutes)

    # Boxscore slot of bench players: "" in BigQuery, NaN from local CSV -> 'BENCH'
    if "position" in df.columns:
        df["position"] = df["position"].replace("", np.nan).fillna("BENCH")

    # Position group from the listed position (players table), like at
    # prediction time; the boxscore slot only for players with no listing
    if "position" in df.columns and "position_player" in df.columns:
        df["position_group"] = position_group(df["position_player"], df["position"])

        # Bench players with no listed position have no group: drop them
        df = df[df["position_group"] != "BENCH"]  # type: ignore

    # Remove rows where the player did not play (DNP / inactive).
    # parse_minutes maps "", "0:00", None and NaN to 0.0 (never NaN), so the
    # filter must be on > 0: a DNP is not a 0-point performance and would drag
    # the target and every rolling feature down.
    if "minutes" in df.columns:
        df = df[df["minutes"] > 0]  # type: ignore

    # Change column date type to datetime
    if "game_date" in df.columns:
        df["game_date"] = pd.to_datetime(df["game_date"])

    # Add game-id derived columns (season)
    df = add_game_id_columns(df)

    # Feature engineering
    if (
        "teamId" in df.columns
        and "home_team_id" in df.columns
        and "visitor_team_id" in df.columns
    ):
        df["is_home"] = df["teamId"] == df["home_team_id"]
        df["opponent"] = np.where(
            df["is_home"], df["visitor_team_id"], df["home_team_id"]
        )

    return df


# Third digit of a (10-digit) NBA gameId -> game type
GAME_TYPE_CODES: Dict[str, str] = {"2": "regular", "4": "playoffs", "5": "playin"}


def add_game_id_columns(df: pd.DataFrame) -> pd.DataFrame:
    """
    Add the columns derived from gameId, e.g. 0022600187:
      - game_type: digit 3 -> "regular" (2), "playoffs" (4), "playin" (5),
        anything else "other". Categorical model feature.
      - season: 2000 + digits 4-5 (2026 for the 2026-27 season). Used for
        grouping only, never one-hot encoded (a new season would be unseen).

    Ids are zero-padded to 10 digits first: BigQuery stores "0022600187", while
    local CSVs load it as the integer 22600187.

    Shared by preprocess_data (history) and the inference "tonight" rows, so
    both get the exact same value for the same gameId.

    Args:
        df (pd.DataFrame): DataFrame with a gameId column.

    Returns:
        pd.DataFrame: DataFrame with the derived columns added.
    """
    if game_id_col in df.columns:
        gid = df[game_id_col].astype(str).str.split(".").str[0].str.zfill(10)
        df["game_type"] = gid.str[2].map(GAME_TYPE_CODES).fillna("other")
        df[season_col] = gid.str[3:5].astype(int) + 2000
    return df


def add_games_into_season(df: pd.DataFrame) -> pd.DataFrame:
    """
    Add `games_into_season`: number of games the player played earlier in the
    same season (0 for the first one). Rows are history only (DNPs are already
    dropped), plus at inference a tonight row, which counts all earlier games.

    Args:
        df (pd.DataFrame): DataFrame with personId, season and game_date.

    Returns:
        pd.DataFrame: DataFrame with a games_into_season column.
    """
    if not {"personId", "season", "game_date"}.issubset(df.columns):
        return df
    df = df.sort_values(["personId", "game_date"])
    df["games_into_season"] = df.groupby(["personId", "season"]).cumcount()
    return df


def add_rest_days(df: pd.DataFrame) -> pd.DataFrame:
    """
    Add `rest_days`: days since the team's previous game (3 for a team's first
    game, capped at 7).

    Computed on distinct (teamId, game_date) pairs, so every player of a team
    gets the same value for a game. Diffing player rows directly gave 0 to all
    rows of a game except the first.

    Args:
        df (pd.DataFrame): DataFrame with teamId and game_date columns.

    Returns:
        pd.DataFrame: DataFrame with a rest_days column.
    """
    if "teamId" not in df.columns or "game_date" not in df.columns:
        return df

    games = (
        df[["teamId", "game_date"]]
        .drop_duplicates()
        .sort_values(["teamId", "game_date"])
    )
    games["rest_days"] = (
        games.groupby("teamId")["game_date"].diff().dt.days.fillna(3).clip(upper=7)
    )

    return df.drop(columns=["rest_days"], errors="ignore").merge(
        games, on=["teamId", "game_date"], how="left"
    )


def create_historical_features(
    df: pd.DataFrame, target_col: str = "points"
) -> pd.DataFrame:
    """
    Create historical performance features based on position group opponent and game date (time aware).

    Args:
        df (pd.DataFrame): The input DataFrame already prepared with basic features.
        target_col (str): The target column to compute historical averages for (e.g., 'points' or 'fantasy_points').

    Returns:
        pd.DataFrame: The DataFrame with historical features added.
    """
    # Filter out bench players and copy to avoid SettingWithCopyWarning
    df_hist = df[df["position"] != "BENCH"].copy()

    # Compute historical mean points per (position_group, opponent, game_date)
    # Use dynamic target column name for the aggregation
    avg_col_name = f"avg_{target_col}_opp_position"

    # Include the real season (from gameId[3:5]) for the season-specific "all" mean
    df_avg = (
        df_hist.groupby(OPP_POSITION_KEYS, as_index=False)
        .agg(avg_target=(target_col, "mean"))
    )

    # sort chronologically per group (oldest -> newest)
    df_avg = df_avg.sort_values(
        ["position_group", "opponent", "game_date"], ascending=[True, True, True]
    ).reset_index(drop=True)  # type: ignore

    # Compute rolling averages shifted by 1 to avoid data leakage

    # For last 10 and 20, we keep the cross-season logic (group by position and opponent only)
    grp_cross_season = df_avg.groupby(["position_group", "opponent"])["avg_target"]

    # For 'all', we want it to be season-specific as requested
    grp_season = df_avg.groupby(["position_group", "opponent", "season"])["avg_target"]

    col_10 = f"{avg_col_name}_last_10"
    col_20 = f"{avg_col_name}_last_20"
    col_all = f"{avg_col_name}_all"

    df_avg[col_10] = grp_cross_season.apply(
        lambda x: x.shift(1).rolling(10, min_periods=1).mean()
    ).reset_index(level=[0, 1], drop=True)
    df_avg[col_20] = grp_cross_season.apply(
        lambda x: x.shift(1).rolling(20, min_periods=1).mean()
    ).reset_index(level=[0, 1], drop=True)

    # Use the season-specific group for the expanding mean
    # Note: reset_index(level=[0,1,2], drop=True) because grouping has 3 keys
    df_avg[col_all] = grp_season.apply(
        lambda x: x.shift(1).expanding().mean()
    ).reset_index(level=[0, 1, 2], drop=True)

    # Merge back on the groupby keys so each row only sees past info
    final_df = df.merge(
        df_avg[OPP_POSITION_KEYS + [col_10, col_20, col_all]],
        on=OPP_POSITION_KEYS,
        how="left",
    )

    # Fill NaN for first occurrences
    final_df[[col_10, col_20, col_all]] = final_df[[col_10, col_20, col_all]].fillna(0)

    return final_df


def normalize_features(df: pd.DataFrame, key_stats: Dict[str, str]) -> pd.DataFrame:
    """
    Normalizing by playing time and pace gives features comparable across starters and bench.

    Args:
        df (pd.DataFrame): input DataFrame
        key_stats (Dict[str, str]): dictionary of stats to normalize

    Returns:
        pd.DataFrame: The DataFrame with normalized features added.
    """

    raw_stats = {k for k, v in key_stats.items() if "raw" in v.lower()}
    eng_stats = {k for k, v in key_stats.items() if "engineering" in v.lower()}

    # Per-36 only for appearances of at least MIN_MINUTES_PER36 minutes, and
    # per-possession only when possessions > 0. Otherwise NaN (never inf): the
    # rolling means skip NaN and the model input fills what is left with 0.
    minutes = df["minutes"].where(df["minutes"] >= MIN_MINUTES_PER36)
    if "possessions" in df.columns:
        possessions = df["possessions"].where(df["possessions"] > 0)
    else:
        possessions = pd.Series(np.nan, index=df.index)

    for stat in raw_stats:
        if stat in df.columns:
            df[f"{stat}_per36"]    = df[stat] / minutes * 36
            df[f"{stat}_per_poss"] = df[stat] / possessions

    # Engineering stats: expose raw value under both names — no minutes distortion
    for stat in eng_stats:
        if stat in df.columns:
            df[f"{stat}_per36"]    = df[stat]
            df[f"{stat}_per_poss"] = df[stat]

    return df


def compute_rolling_stats(
    df: pd.DataFrame, key_stats: Dict[str, str], windows: List[int] = [5, 10, 20]
) -> pd.DataFrame:
    """
    Compute rolling averages for key stats over specified windows.

    Args:
        df (pd.DataFrame): input DataFrame
        key_stats (Dict[str, str]): dictionary of stats to compute rolling averages for
        windows (List[int]): list of window sizes (in number of games)

    Returns:
        pd.DataFrame: The DataFrame with rolling average features added.
    """
    # Sort by personId and game_date to ensure correct rolling calculations
    df = df.sort_values(by=["personId", "game_date"], ascending=[True, True]).copy()

    # Exclude Engineered stats
    raw_stats = {k: v for k, v in key_stats.items() if "engineering" not in v.lower()}

    new_features = {}

    for period in raw_stats:
        for rolling_period in windows:
            per36 = f"{period}_per36"
            per_poss = f"{period}_per_poss"

            if per36 in df.columns:
                new_features[f"{per36}_rolling_{rolling_period}"] = df.groupby(
                    "personId"
                )[per36].transform(
                    lambda x: x.shift(1).rolling(rolling_period, min_periods=1).mean()
                )
            if per_poss in df.columns:
                new_features[f"{per_poss}_rolling_{rolling_period}"] = df.groupby(
                    "personId"
                )[per_poss].transform(
                    lambda x: x.shift(1).rolling(rolling_period, min_periods=1).mean()
                )

            # Also compute raw rolling stats (CRITICAL for volume stats like minutes)
            if period in df.columns:
                new_features[f"{period}_rolling_{rolling_period}"] = df.groupby(
                    "personId"
                )[period].transform(
                    lambda x: x.shift(1).rolling(rolling_period, min_periods=1).mean()
                )

    if new_features:
        df = pd.concat([df, pd.DataFrame(new_features, index=df.index)], axis=1)

    return df


def encode_categorical_features(
    df: pd.DataFrame, 
    categorical_cols: List[str],
    encoder: OneHotEncoder | None = None
) -> Tuple[pd.DataFrame, List[str], OneHotEncoder]:
    """
    Encode categorical features using one-hot encoding.

    Args:
        df (pd.DataFrame): input DataFrame
        categorical_cols (List[str]): list of categorical columns to encode
        encoder (OneHotEncoder, optional): Pre-fitted OneHotEncoder. If None, a new one will be fitted.

    Returns:
        Tuple[pd.DataFrame, List[str], OneHotEncoder]:
            - DataFrame with one-hot encoded categorical features added
            - List of new feature names
            - Fitted encoder
    """
    if encoder is None:
        # encode categorical features
        encoder = OneHotEncoder(sparse_output=False, handle_unknown="ignore")
        encoded_categorical: NDArray[Any] = encoder.fit_transform(df[categorical_cols])  # type: ignore
    else:
        encoded_categorical: NDArray[Any] = encoder.transform(df[categorical_cols])  # type: ignore

    feature_names: Any = encoder.get_feature_names_out(categorical_cols).tolist()

    # Drop original categorical columns
    df = df.drop(categorical_cols, axis=1)

    # Concatenate encoded columns to original dataframe
    final_df: pd.DataFrame = pd.concat(
        [df, pd.DataFrame(encoded_categorical, columns=feature_names, index=df.index)],
        axis=1,
    )

    return final_df, feature_names, encoder


def get_feature_cols(
    key_stats: Dict[str, str], rolling_periods: List[int] = [5, 10, 20]
) -> List[str]:
    """
    Generate the list of feature columns based on key stats and rolling periods.

    Args:
        key_stats (Dict[str, str]): dictionary of stats
        rolling_periods (List[int]): list of rolling window sizes

    Returns:
        List[str]: List of feature column names
    """
    feature_cols = []

    # Separate raw stats (get rolling) vs engineering stats (get per36/per_poss only)
    raw_stats = [k for k, v in key_stats.items() if "raw" in v.lower()]
    raw_stats_no_poss = [k for k in raw_stats if k != "possessions"]
    engineering_stats = [k for k, v in key_stats.items() if "engineering" in v.lower()]

    # 1) Add rolling features GROUPED BY WINDOW (matching notebook)
    for window in rolling_periods:
        # First add all _per36_rolling_X for this window
        for stat in raw_stats_no_poss:
            feature_cols.append(f"{stat}_per36_rolling_{window}")

        # Then add all _per_poss_rolling_X for this window
        for stat in raw_stats_no_poss:
            feature_cols.append(f"{stat}_per_poss_rolling_{window}")

        # Then add all raw rolling stats (e.g. minutes_rolling_5)
        for stat in raw_stats:
            feature_cols.append(f"{stat}_rolling_{window}")
        # possessions_per36 rolling — only when possessions is in key_stats
        # (points model does not include it, fantasy model does)
        if "possessions" in raw_stats:
            feature_cols.append(f"possessions_per36_rolling_{window}")

    # 2) Add historical averages (engineering stats) - per36 first, then per_poss
    for stat in engineering_stats:
        feature_cols.append(f"{stat}_per36")

    for stat in engineering_stats:
        feature_cols.append(f"{stat}_per_poss")

    # Add rest_days and the player's game count within the season
    feature_cols.append("rest_days")
    feature_cols.append("games_into_season")

    return feature_cols


def build_features(
    df: pd.DataFrame,
    target_col: str,
    key_stats: Dict[str, str],
    rolling_windows: List[int],
) -> pd.DataFrame:
    """
    Feature steps shared by training and inference, run after preprocess_data
    and the target computation.

    At inference the input also holds one "tonight" row per player-game (NaN
    stats and target, see append_tonight_rows). Every feature here is computed
    from earlier rows only (shift(1)), so a tonight row gets the last N games up
    to and including the most recent one, tonight's opponent and tonight's rest.

    Args:
        df (pd.DataFrame): Preprocessed DataFrame with the target column.
        target_col (str): Target column for the opponent/position averages.
        key_stats (Dict[str, str]): Stats to normalize and roll.
        rolling_windows (List[int]): Rolling window sizes (in games).

    Returns:
        pd.DataFrame: DataFrame with all model features added.
    """
    df = add_rest_days(df)
    df = add_games_into_season(df)
    df = create_historical_features(df, target_col=target_col)
    df = normalize_features(df, key_stats)
    df = compute_rolling_stats(df, key_stats, windows=rolling_windows)
    return df


TONIGHT_FLAG: str = "is_tonight"


def make_tonight_rows(
    future_games: pd.DataFrame, history: pd.DataFrame
) -> pd.DataFrame:
    """
    Turn the scheduled player-games into rows shaped like the history, with no
    stats, so the shared feature code can build tonight's features.

    Only players with at least one played game in the history get a row (a
    player with no history cannot be predicted).

    Args:
        future_games (pd.DataFrame): Output of get_future_games_players.
        history (pd.DataFrame): Preprocessed history (strictly before tonight).

    Returns:
        pd.DataFrame: One row per player-game, flagged with TONIGHT_FLAG.
    """
    rows = pd.DataFrame(
        {
            "personId": future_games["person_id"].values,
            "teamId": future_games["team_id"].values,
            "gameId": future_games["gameId"].values,
            "gameDate": future_games["gameDate"].values,
            "game_date": pd.to_datetime(future_games["gameDate"]).values,
            "opponent": future_games["opponent"].values,
            "is_home": future_games["is_home"].astype(bool).values,
            "position_group": future_games["position_group"].values,
            "player_slug": future_games["player_slug"].values,
        }
    )
    # Any non-BENCH value keeps the row in the opponent/position aggregation
    rows["position"] = rows["position_group"]
    rows = add_game_id_columns(rows)

    # Align id dtypes with the history so groupby/merge keys match
    for col in ("personId", "teamId", "opponent"):
        if col in history.columns:
            try:
                rows[col] = rows[col].astype(history[col].dtype)
            except (ValueError, TypeError):
                pass

    rows = rows[rows["personId"].isin(history["personId"].unique())]
    rows[TONIGHT_FLAG] = True
    return rows.reset_index(drop=True)


def build_inference_features(
    history: pd.DataFrame,
    future_games: pd.DataFrame,
    target_col: str,
    key_stats: Dict[str, str],
    rolling_windows: List[int],
) -> pd.DataFrame:
    """
    Build tonight's feature rows with the same code path as training.

    Appends one tonight row per player-game to the history, runs build_features
    and keeps only the tonight rows. A player listed for two games on the same
    date (stale roster data) is handled in separate passes, so a tonight row
    never sees another tonight row in its rolling window.

    Args:
        history (pd.DataFrame): Preprocessed history with the target column.
        future_games (pd.DataFrame): Output of get_future_games_players.
        target_col (str): Target column name.
        key_stats (Dict[str, str]): Stats to normalize and roll.
        rolling_windows (List[int]): Rolling window sizes (in games).

    Returns:
        pd.DataFrame: Feature rows for tonight (not yet encoded).
    """
    tonight = make_tonight_rows(future_games, history)
    if tonight.empty:
        return tonight

    history = history.assign(**{TONIGHT_FLAG: False})
    rank = tonight.groupby("personId").cumcount()

    parts = []
    for k in sorted(rank.unique()):
        combined = pd.concat([history, tonight[rank == k]], ignore_index=True)
        features = build_features(combined, target_col, key_stats, rolling_windows)
        parts.append(features[features[TONIGHT_FLAG].astype(bool)])

    return pd.concat(parts, ignore_index=True)


def count_games_played(box: pd.DataFrame) -> pd.DataFrame:
    """
    Count distinct games each player actually played (minutes > 0).
    Args:
        box (pd.DataFrame): raw boxscore with minutes as "MM:SS" strings
    Returns:
        pd.DataFrame: DataFrame with personId and games_played columns
    """
    played: pd.DataFrame = box[box["minutes"].apply(parse_minutes) > 0]
    return (
        played.groupby("personId")["gameId"]
        .nunique()
        .reset_index()
        .rename(columns={"gameId": "games_played"})
    )


def get_volatility(df_historical: pd.DataFrame, target_variable: str) -> pd.DataFrame:
    """
    Calculate fantasy points volatility (std dev over last 20 games).
    Args:
        df_historical (pd.DataFrame): input DataFrame
        target_variable (str): target variable for volatility calculation
    Returns:
        pd.DataFrame: DataFrame with personId and fantasy_volatility columns
    """

    # Calculate volatility (std dev of fantasy points over last 10 games)
    # We need to do this on the full history before taking the tail
    # Missed games (minutes == 0) are not real scores, so they are left out
    df_played: pd.DataFrame = df_historical[df_historical["minutes"] > 0]
    df_hist_sorted: pd.DataFrame = df_played.sort_values(["personId", "game_date"])
    df_hist_sorted["fantasy_volatility"] = df_hist_sorted.groupby("personId")[
        target_variable
    ].transform(lambda x: x.rolling(20, min_periods=5).std())

    # Get latest volatility values
    volatility_df: pd.DataFrame = (
        df_hist_sorted.sort_values("game_date")
        .groupby("personId")
        .tail(1)[["personId", "fantasy_volatility"]]
    )  # type: ignore

    return volatility_df


def get_final_df(
    features_df: pd.DataFrame,
    volatility_df: pd.DataFrame,
    model: Any,
    feature_names: List[str],
    encoded_feature_names: List[str],
    measure_prediction: int,
    measure_volatility: int,
) -> pd.DataFrame:
    """
    Predict tonight's games and build the narrow-format predictions DataFrame.

    Args:
        features_df (pd.DataFrame): Encoded tonight rows from
            build_inference_features (one row per player-game).
        volatility_df (pd.DataFrame): DataFrame with personId, fantasy_volatility.
        model (Any): Trained model for prediction.
        feature_names (List[str]): Feature names (before encoding).
        encoded_feature_names (List[str]): One-hot encoded feature names.
        measure_prediction (int): Measure code for predictions.
        measure_volatility (int): Measure code for volatility.

    Returns:
        pd.DataFrame: Prediction and volatility rows (narrow format).
    """
    final_features: List[str] = feature_names + encoded_feature_names

    df = features_df.merge(volatility_df, on="personId", how="left")

    # Same cleaning as at training time (split_train_test)
    X_pred: pd.DataFrame = (
        df.reindex(columns=final_features)
        .replace([np.inf, -np.inf], np.nan)
        .fillna(0)
    )

    # Align with the model's expected feature order
    if hasattr(model, "feature_name_"):
        model_features = list(model.feature_name_)
        missing = set(model_features) - set(X_pred.columns)
        extra = set(X_pred.columns) - set(model_features)
        if missing:
            logger.warning(
                f"{len(missing)} model feature(s) missing at inference, filled with 0: "
                f"{sorted(missing)}"
            )
        if extra:
            logger.warning(
                f"{len(extra)} inference feature(s) unknown to the model, dropped: "
                f"{sorted(extra)}"
            )
        X_pred = X_pred.reindex(columns=model_features, fill_value=0)

    predictions: Any = model.predict(X_pred)

    base_df = pd.DataFrame(
        {
            "gameId": df["gameId"].values,
            "gameDate": df["gameDate"].values,
            "teamId": df["teamId"].values,
            "opponentId": df["opponent"].values,
            "personId": df["personId"].values,
            "player_slug": df["player_slug"].values,
        }
    )

    predictions_rows = base_df.copy()
    predictions_rows["Measure"] = measure_prediction
    predictions_rows["Predictions"] = np.round(predictions, 1)

    volatility_rows = base_df.copy()
    volatility_rows["Measure"] = measure_volatility
    volatility_rows["Predictions"] = np.round(df["fantasy_volatility"].values, 1)

    return pd.concat([predictions_rows, volatility_rows], ignore_index=True)
