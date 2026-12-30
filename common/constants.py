"""Settings of the pipeline: targets, features, thresholds, tiers."""

# Nba api timeout
nba_api_timeout: int = 60  # increased from 20 – proxy adds latency
# Number of retries for nba api requests
max_retries: int = 3
# Delay between retries in seconds
retry_delay: int = 10

# When the NBA API fails, the run continues with the saved schedule up to this age
MAX_SCHEDULE_AGE_DAYS: int = 2

# Season types aggregated by the one-shot historic TTFL max collector
HISTORIC_TTFL_SEASON_TYPES: list[str] = ["Regular Season", "Playoffs"]

# key statistics for points ML models
key_stats_points: dict[str, str] = {
    "usagePercentage": "raw stats",
    "trueShootingPercentage": "raw stats",
    "effectiveFieldGoalPercentage": "raw stats",
    "offensiveRating": "raw stats",
    "freeThrowsMade": "raw stats",
    "threePointersMade": "raw stats",
    "fieldGoalsMade": "raw stats",
    "avg_points_opp_position_last_10": "engineering stats",
    "avg_points_opp_position_last_20": "engineering stats",
    "avg_points_opp_position_all": "engineering stats",
}

# Categorical features for points ML models
# game_type: regular / playoffs / playin (from gameId). The real `season` is not
# a categorical feature: one-hot encoding it would make a new season all zeros.
categorical_cols_points: list[str] = ["is_home", "game_type"]

# target variable for points ML models
target_variable_points: str = "points"

# key statistics for fantasy ML models
key_stats_fantasy: dict[str, str] = {
    "points": "raw stats",
    "fieldGoalsMade": "raw stats",
    "fieldGoalsAttempted": "raw stats",
    "possessions": "raw stats",
    "reboundsTotal": "raw stats",
    "assists": "raw stats",
    "threePointersMade": "raw stats",
    "threePointersAttempted": "raw stats",
    "usagePercentage": "raw stats",
    "freeThrowsMade": "raw stats",
    "freeThrowsAttempted": "raw stats",
    "trueShootingPercentage": "raw stats",
    "offensiveRating": "raw stats",
    "effectiveFieldGoalPercentage": "raw stats",
    "turnovers": "raw stats",
    "assistToTurnover": "raw stats",
    "steals": "raw stats",
    "blocks": "raw stats",
    "avg_fantasy_points_opp_position_last_10": "engineering stats",
    "avg_fantasy_points_opp_position_last_20": "engineering stats",
    "avg_fantasy_points_opp_position_all": "engineering stats",
}


# Categorical features for fantasy ML models
categorical_cols_fantasy: list[str] = ["is_home", "game_type", "position_group"]

# target variable for fantasy ML models
target_variable_fantasy: str = "fantasy_points"
# Quantile predicted by the fantasy model (LightGBM quantile objective, pinball
# loss). 0.5 = median: an unbiased central prediction. 0.75 built in an upward
# bias of about +5 TTFL points. Floor / ceiling models can be trained with 0.25 /
# 0.75 via UnifiedModelTrainer(quantile_alpha=...), saved to another model_path.
FANTASY_QUANTILE_ALPHA: float = 0.5
# Rolling windows for fantasy ML models
rolling_windows_fantasy: list[int] = [3, 7, 15, 30]
rolling_windows_points: list[int] = [5, 10, 20]

# Per-36 stats are only computed for appearances of at least this many minutes
# (2 points in 1 minute would be 72 per 36). Shorter ones get NaN, which the
# rolling means skip.
MIN_MINUTES_PER36: float = 5

# Listed position (players table) -> position group, at training and at
# prediction time. The boxscore slot is a lineup position (2 G, 2 F, 1 C), not
# the player's, and is unknown before the game, so it is only a fallback for
# players missing from the players table.
POSITION_GROUPS: dict[str, str] = {
    "G": "G", "G-F": "G",
    "F": "F", "F-G": "F", "F-C": "F",
    "C": "C", "C-F": "C",
}

# Fixed time split for training metrics: the last N game dates are the test set.
# Fixed (not chosen by test score) so daily runs are comparable and the offline
# metrics are not optimistic. The served model is refit on all dates afterwards.
TEST_SPLIT_GAME_DATES: int = 30

# Measure types for predictions output (narrow format)
MEASURE_PREDICTED_POINTS: int = 1
MEASURE_PREDICTED_FANTASY_POINTS: int = 2
MEASURE_POINTS_VOLATILITY: int = 3
MEASURE_FANTASY_VOLATILITY: int = 4

# ---------------------------------------------------------------------------
# Availability subsystem constants
# ---------------------------------------------------------------------------

# Maps raw PDF status strings (upper-cased) to one of the five canonical levels.
# Keys are matched first by exact equality, then as regex sub-patterns, in the
# order defined here.  The first match wins.
AVAILABILITY_STATUS_MAP: dict[str, str] = {
    # --- Out variants ---
    "OUT": "Out",
    "DNP": "Out",
    "DND": "Out",
    "NWT": "Out",  # Not With Team
    "INACTIVE": "Out",
    "SUSPENDED": "Out",
    r"OUT\b": "Out",  # fallback regex
    r"DO NOT PLAY": "Out",
    # --- Doubtful variants ---
    "DOUBTFUL": "Doubtful",
    r"DOUBTFUL\b": "Doubtful",
    # --- Questionable / Game-Time Decision variants ---
    "QUESTIONABLE": "Questionable",
    "GTD": "Questionable",  # Game-Time Decision
    "GAME TIME DECISION": "Questionable",
    r"QUESTIONABLE\b": "Questionable",
    # --- Probable variants ---
    "PROBABLE": "Probable",
    r"PROBABLE\b": "Probable",
    # --- Available / no restriction ---
    "AVAILABLE": "Available",
    "ACTIVE": "Available",
    r"AVAILABLE\b": "Available",
}

# Prior play-probability assigned to each canonical status.
# These are empirical calibrations; adjust as you collect outcome data.
AVAILABILITY_PLAY_PROBABILITY: dict[str, float] = {
    "Out": 0.02,
    "Doubtful": 0.15,
    "Questionable": 0.50,
    "Probable": 0.85,
    "Available": 0.97,
}

# Players the injury report lists under another name than the players table:
# person_id -> "Lastname,Firstname" in the report.
INJURY_REPORT_ALIASES: dict[int, str] = {
    1642905: "Yang,Hansen",  # Yang Hansen: last name "Hansen" in the players table
    1643416: "CenacJr.,Christopher",  # "Chris" in the players table
}

# Minimum play_probability for is_available=True in the downstream table.
AVAILABILITY_DEFAULT_THRESHOLD: float = 0.50

# Players with play_probability strictly below this threshold are excluded from
# predictions entirely. Set to just above "Out" (0.02) so that only Out players
# are excluded; Doubtful (0.15) and above receive a prediction row.
PREDICTION_EXCLUDE_THRESHOLD: float = 0.10

# Confidence score parameters.
# stability   = 1 - min(volatility / CONFIDENCE_MAX_VOLATILITY, 1.0)
# sample_conf = min(games_played / CONFIDENCE_SAMPLE_SIZE_CAP, 1.0)
# confidence  = play_probability * stability * sample_conf
CONFIDENCE_MAX_VOLATILITY: float = 25.0  # std dev cap; beyond this → stability = 0
CONFIDENCE_SAMPLE_SIZE_CAP: int = 20  # games to reach full sample confidence

# ---------------------------------------------------------------------------
# Post-game evaluation constants
# ---------------------------------------------------------------------------

# Confidence tier boundaries (lower bound inclusive)
CONFIDENCE_TIER_GREEN: float = 0.60
CONFIDENCE_TIER_BLUE: float = 0.30
# Orange = anything below CONFIDENCE_TIER_BLUE

# MAE thresholds that trigger a Discord alert per tier
EVAL_MAE_THRESHOLDS: dict[str, float] = {
    "Green": 8.0,
    "Blue": 12.0,
    "Orange": 18.0,
}

# Target configuration - centralized settings for each target variable
# To add a new target, simply add a new entry to this dictionary
TARGET_CONFIGS: dict[str, dict] = {
    "points": {
        "key_stats": key_stats_points,
        "categorical_cols": categorical_cols_points,
        "target_variable": target_variable_points,
        "rolling_windows": rolling_windows_points,
        "measure_prediction": MEASURE_PREDICTED_POINTS,
        "measure_volatility": MEASURE_POINTS_VOLATILITY,
        "target_computer_fn": None,  # No computation needed, already in data
    },
    "fantasy_points": {
        "key_stats": key_stats_fantasy,
        "categorical_cols": categorical_cols_fantasy,
        "target_variable": target_variable_fantasy,
        "rolling_windows": rolling_windows_fantasy,
        "measure_prediction": MEASURE_PREDICTED_FANTASY_POINTS,
        "measure_volatility": MEASURE_FANTASY_VOLATILITY,
        "target_computer_fn": "compute_fantasy_points",  # String reference to avoid circular import
    },
}

# ---------------------------------------------------------------------------
# Discord cards
# ---------------------------------------------------------------------------

CARD_HANDLE: str = "@aureldata"
# Predictions card: the first 10 players get a row, the others a short line
CARD_RANKING_SIZE: int = 15
# A player is "Irrégulier" when their volatility (Measure 4) is at least this share
# of their average score. In points alone, it flagged the best players for their big
# nights, and did not tell who risks a bad one.
CARD_IRREGULAR_FROM: float = 0.40
# Games in that average: the same as in get_volatility
CARD_VOLATILITY_GAMES: int = 20
# Out players named on the card: season average of at least this TTFL
CARD_OUT_MIN_AVERAGE: float = 30
CARD_MAX_OUT: int = 6
CARD_MAX_DOUBTFUL: int = 4
# Bilan card
BILAN_RANKING_SIZE: int = 10
BILAN_MAX_MISSED: int = 3
# Players known by another name than their last name: person_id -> short name
CARD_SHORT_NAMES: dict[int, str] = {
    203507: "Giannis",
}
