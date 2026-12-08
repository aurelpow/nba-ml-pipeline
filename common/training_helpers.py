"""Helper functions for training pipelines - implements read/transform/persist pattern."""

import logging
import os
import pandas as pd
import numpy as np
from typing import Dict, List, Tuple, Any, Optional

from common.io_utils import BoxscoreFileName, AdvancedBoxscoreFileName, PlayersFileName, MetricsFileName, load_data, save_database
from common.feature_engineering import (
    merge_data, preprocess_data, build_features, encode_categorical_features,
    get_feature_cols
)
from common.model_utils import (
    fixed_time_split, tune_hyperparameters, train_model,
    evaluate_model, save_model_artifact, load_model_artifact
)

# Params that define the model (objective / quantile) rather than being tuned:
# always taken from the current DEFAULT_PARAMS, never from a previous artifact.
FIXED_PARAM_KEYS: Tuple[str, ...] = ('objective', 'alpha')

# params_source values whose best_params came from a tuning run (directly, or
# reused from one). Only those are reused: an untuned run stores the defaults
# it used, which must not shadow later edits to DEFAULT_PARAMS.
TUNED_PARAM_SOURCES: Tuple[str, ...] = ('tuned', 'previous_artifact')

logger = logging.getLogger(__name__)


def read_training_data(save_mode: str = "local") -> Dict[str, pd.DataFrame]:
    """
    Read all required data for training.
    
    Args:
        save_mode: Data source mode ('local' or 'bq')
        
    Returns:
        Dictionary with boxscore, advanced, and players dataframes
    """
    logger.info("Loading training data...")
    box = load_data(BoxscoreFileName, mode=save_mode)
    adv = load_data(AdvancedBoxscoreFileName, mode=save_mode)
    players = load_data(PlayersFileName, mode=save_mode)
    
    return {
        BoxscoreFileName: box,
        AdvancedBoxscoreFileName: adv,
        PlayersFileName: players
    }


def transform_data(
    data_map: Dict[str, pd.DataFrame],
    target_variable: str,
    key_stats: Dict[str, str],
    categorical_cols: List[str],
    rolling_windows: List[int],
    target_computer_fn=None
) -> Tuple[pd.DataFrame, List[str], List[str], Any]:
    """
    Transform raw data into ML-ready features.
    
    Args:
        data_map: Dictionary with raw dataframes
        target_variable: Name of target column ('points' or 'fantasy_points')
        key_stats: Dictionary of statistics to use as features
        categorical_cols: List of categorical columns
        rolling_windows: List of rolling window sizes
        target_computer_fn: Optional function to compute custom target
        
    Returns:
        Tuple of (transformed_df, feature_columns, encoded_columns, encoder)
    """
    logger.info("Transforming data...")
    
    # 1. Merge & Preprocess
    logger.info("Merging and preprocessing data...")
    df = merge_data(
        data_map[BoxscoreFileName],
        data_map[AdvancedBoxscoreFileName],
        data_map[PlayersFileName]
    )
    df = preprocess_data(df)
    
    # 2. Compute target if custom function provided
    if target_computer_fn:
        logger.info(f"Computing {target_variable}...")
        df = target_computer_fn(df)
    
    # 3. Feature Engineering (same code path as inference, see build_features)
    logger.info("Engineering features...")
    df = build_features(df, target_variable, key_stats, rolling_windows)
    
    # 4. Encode Categoricals
    logger.info("Encoding categorical features...")
    df, encoded_cols, encoder = encode_categorical_features(df, categorical_cols)
    
    # 5. Define Feature Columns
    feature_cols = get_feature_cols(key_stats, rolling_periods=rolling_windows)
    
    # Add rest_days if available (fantasy models use it)
    if 'rest_days' in df.columns and 'rest_days' not in feature_cols:
        feature_cols.append('rest_days')
    
    feature_cols.extend(encoded_cols)
    logger.info(f"Total features: {len(feature_cols)}")
    
    return df, feature_cols, encoded_cols, encoder 


def split_train_test(
    df: pd.DataFrame,
    target_variable: str,
    feature_cols: List[str]
) -> Tuple[pd.DataFrame, pd.DataFrame, pd.Series, pd.Series, Dict[str, Any]]:
    """
    Perform the fixed time-based train/test split (last TEST_SPLIT_GAME_DATES
    game dates are the test set).

    Args:
        df: Transformed dataframe
        target_variable: Name of target column
        feature_cols: List of feature column names

    Returns:
        Tuple of (X_train, X_test, y_train, y_test, split_info)
    """
    logger.info("Performing train/test split...")
    split_info = fixed_time_split(df)
    split_date = split_info['split_date']

    train_df = df[df['game_date'] < split_date]
    test_df = df[df['game_date'] >= split_date]
    
    X_train = train_df[feature_cols].replace([np.inf, -np.inf], np.nan).fillna(0)
    y_train = train_df[target_variable]
    X_test = test_df[feature_cols].replace([np.inf, -np.inf], np.nan).fillna(0)
    y_test = test_df[target_variable]

    return X_train, X_test, y_train, y_test, split_info


def resolve_default_params(
    model_path: str,
    target_variable: str,
    save_mode: str,
    default_params: Dict[str, Any]
) -> Tuple[Dict[str, Any], str]:
    """
    Pick the hyperparameters for a run without tuning.

    Reuses the params stored in the previous model artifact at model_path
    only if they came from tuning (params_source in TUNED_PARAM_SOURCES), so
    tuning can run weekly instead of daily. An artifact trained on the
    defaults, or with no params_source (older artifacts), gives the current
    default_params, so edits to DEFAULT_PARAMS take effect on the next run.
    The fixed params (objective, alpha) always come from default_params, so
    changing them in code takes effect even when tuned params are reused.

    Args:
        model_path: Model path of the previous artifact (local dir or gs://)
        target_variable: Target name (artifact file is <target>_model.pkl)
        save_mode: 'local' or 'bq' (where to read the artifact from)
        default_params: DEFAULT_PARAMS for this target

    Returns:
        Tuple of (params, source) with source 'previous_artifact' or 'default'
    """
    # Same location save_model_artifact writes to (it always appends the file
    # name, even when model_path ends in .pkl)
    artifact_path = os.path.join(model_path, f"{target_variable}_model.pkl")
    try:
        artifact = load_model_artifact(artifact_path, target_variable, mode=save_mode)
    except Exception as e:  # no previous artifact, unreadable file, GCS NotFound...
        logger.info(f"No previous artifact to reuse params from ({e}); using defaults.")
        return dict(default_params), 'default'

    metrics = artifact.get('metrics') or {}
    previous = artifact.get('best_params') or metrics.get('best_params')
    if artifact.get('target') not in (None, target_variable) or not isinstance(previous, dict) or not previous:
        logger.info("Previous artifact has no usable best_params; using defaults.")
        return dict(default_params), 'default'
    if metrics.get('params_source') not in TUNED_PARAM_SOURCES:
        logger.info(
            f"Previous artifact params were not tuned "
            f"(params_source={metrics.get('params_source')}); using defaults."
        )
        return dict(default_params), 'default'

    params = {k: v for k, v in previous.items() if k not in FIXED_PARAM_KEYS}
    for key in FIXED_PARAM_KEYS:
        if key in default_params:
            params[key] = default_params[key]
    logger.info(f"Reusing tuned params from the previous artifact: {params}")
    return params, 'previous_artifact'


def train_and_evaluate(
    X_train: pd.DataFrame,
    y_train: pd.Series,
    X_test: pd.DataFrame,
    y_test: pd.Series,
    tune_params: bool = True,
    n_iter: int = 20,
    default_params: Optional[Dict[str, Any]] = None,
    refit_full: bool = True
) -> Tuple[Any, Dict[str, Any]]:
    """
    Train model with optional hyperparameter tuning.

    The train/test split is only used to compute the metrics. With
    refit_full=True (default) the returned model is then refit on train + test
    with the same params, so the served model has seen the most recent games.

    Args:
        X_train: Training features
        y_train: Training target
        X_test: Test features
        y_test: Test target
        tune_params: Whether to perform hyperparameter tuning
        n_iter: Number of tuning iterations
        default_params: Default hyperparameters if not tuning
        refit_full: Refit the returned model on train + test after evaluation

    Returns:
        Tuple of (trained_model, metrics_dict)
    """
    logger.info("Training model...")
    
    # Hyperparameter tuning or use defaults
    if tune_params:
        # Forward alpha from default_params so the tuner uses the correct
        # objective (quantile vs regression) and scoring (pinball vs RMSE).
        alpha = (default_params or {}).get('alpha', None)
        best_params = tune_hyperparameters(X_train, y_train, n_iter=n_iter, alpha=alpha)
        # Carry fixed params (objective, alpha) that are not part of the search space.
        # Using `default_params and key in default_params` lets Pylance narrow the type
        # to Dict[str, Any] inside the branch, avoiding the Optional subscript error.
        for key in FIXED_PARAM_KEYS:
            if default_params and key in default_params:
                best_params.setdefault(key, default_params[key])
    else:
        best_params = default_params
        logger.info("Using provided hyperparameters (tune_params=False)")

    # Guard: best_params must not be None before training.
    # This can only happen if tune_params=False and default_params was not provided.
    if best_params is None:
        raise ValueError(
            "No hyperparameters available: set tune_params=True or provide default_params."
        )

    # Train on the train split and evaluate on the held-out dates
    model = train_model(X_train, y_train, best_params)
    metrics = evaluate_model(model, X_test, y_test, X_train, y_train)
    metrics['best_params'] = best_params

    # Refit the served model on all the data (train + test) with the same params
    if refit_full and len(X_test) > 0:
        X_full = pd.concat([X_train, X_test])
        y_full = pd.concat([y_train, y_test])
        logger.info(f"Refitting final model on train + test ({len(X_full)} samples)...")
        model = train_model(X_full, y_full, best_params)
        metrics['refit_on_full_data'] = True
        metrics['full_samples'] = len(X_full)
    else:
        metrics['refit_on_full_data'] = False
        metrics['full_samples'] = len(X_train)

    return model, metrics


def persist_model(
    model: Any,
    metrics: Dict[str, Any],
    feature_cols: List[str],
    target_variable: str,
    key_stats: Dict[str, str],
    categorical_cols: List[str],
    model_path: str,
    save_mode: str = "local", 
    encoder: Any = None
) -> None:
    """
    Save trained model and metadata.
    
    Args:
        model: Trained model object
        metrics: Model performance metrics
        feature_cols: List of feature column names
        target_variable: Name of target column
        key_stats: Dictionary of statistics used
        categorical_cols: List of categorical columns
        model_path: Path to save model
        save_mode: Save mode ('local' or 'bq')
        encoder: Fitted encoder object (optional)
    """
    logger.info("Persisting model artifact...")
    save_model_artifact(
        model=model,
        metrics=metrics,
        feature_cols=feature_cols,
        target=target_variable,
        key_stats=key_stats,
        categorical_cols=categorical_cols,
        filepath=model_path,
        save_mode=save_mode,
        encoder=encoder,
        best_params=metrics.get('best_params')
    )
    logger.info("Model saved successfully!")
    
    # Save metrics to database
    logger.info("Saving training metrics to database...")
    
    # Add target variable to metrics
    metrics['target_variable'] = target_variable
    # Convert metrics to DataFrame
    metrics_df = pd.DataFrame([metrics])
    # Non-quantile targets have None pinball metrics. Cast them to float so the
    # columns stay FLOAT: a table created by an all-None write would type them
    # STRING and reject the next quantile target's floats.
    pinball_cols = [c for c in ("test_pinball", "train_pinball") if c in metrics_df]
    metrics_df[pinball_cols] = metrics_df[pinball_cols].astype("float64")

    save_database(
        df=metrics_df,
        table_name=MetricsFileName,
        mode=save_mode,
        write_disposition="WRITE_APPEND"
    )
    logger.info("Training metrics persisted successfully!")
