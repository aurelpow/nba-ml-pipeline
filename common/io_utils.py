"""
This module contains the common variables and functions used in the NBA Stats Data Pipeline to store and load data.
"""

import os
import re
import pandas as pd
from google.cloud import bigquery
from typing import Iterable
from google.api_core.exceptions import NotFound, BadRequest
from common.config import DevWriteError, PipelineConfig, get_config
from common.raw_columns import (
    game_id_col,
    game_id_col_alt
)

# Define the names of the files to be used in the databases folder.
AdvancedBoxscoreFileName: str = "nba_boxscore_advanced"
BoxscoreFileName: str = "nba_boxscore_basic"
PlayersFileName: str = "nba_players_df"
TeamsFileName: str = "nba_teams_df"
FutureGamesFileName: str = "nba_future_games_df"
PredictionsFileName: str = "nba_predictions_df"
ScheduleFileName: str = "nba_schedule_df"
MetricsFileName: str = "model_training_metrics_df"
# Availability subsystem
InjuryReportFileName: str = "nba_injury_report"  # raw parsed PDF rows
AvailabilityFileName: str = "nba_player_availability"  # enriched downstream table
# Actual scores (partitioned by game_date)
ActualScoresFileName: str = "nba_actual_scores"
# Post-game evaluation output tables
EvaluationFileName: str = "nba_model_evaluation"
EvaluationDetailFileName: str = "nba_model_evaluation_detail"
# One-shot table: career-high TTFL score per player in past seasons
HistoricTtflMaxFileName: str = "nba_historic_ttfl_max"

# Define the path to the databases folder.
databases_path: str = "databases/"

# Every BigQuery table is either RAW (collected from the NBA API, read from the
# source dataset) or OUTPUT (produced by the models, written to the output
# dataset). Dev reads prod raw data and writes its outputs to its own dataset.
TABLE_KIND_RAW: str = "raw"
TABLE_KIND_OUTPUT: str = "output"
TABLE_KINDS: dict[str, str] = {
    BoxscoreFileName: TABLE_KIND_RAW,
    AdvancedBoxscoreFileName: TABLE_KIND_RAW,
    PlayersFileName: TABLE_KIND_RAW,
    TeamsFileName: TABLE_KIND_RAW,
    ScheduleFileName: TABLE_KIND_RAW,
    FutureGamesFileName: TABLE_KIND_RAW,
    InjuryReportFileName: TABLE_KIND_RAW,
    AvailabilityFileName: TABLE_KIND_RAW,
    ActualScoresFileName: TABLE_KIND_RAW,
    HistoricTtflMaxFileName: TABLE_KIND_RAW,
    PredictionsFileName: TABLE_KIND_OUTPUT,
    MetricsFileName: TABLE_KIND_OUTPUT,
    EvaluationFileName: TABLE_KIND_OUTPUT,
    EvaluationDetailFileName: TABLE_KIND_OUTPUT,
}

# Nullable column recording which environment wrote an output row.
environment_col: str = "environment"


def table_kind(table_name: str) -> str:
    """Return TABLE_KIND_RAW or TABLE_KIND_OUTPUT for a table name.

    Raises:
        ValueError: If the table is not classified in TABLE_KINDS.
    """
    try:
        return TABLE_KINDS[table_name]
    except KeyError:
        raise ValueError(
            f"Table {table_name!r} is not classified in TABLE_KINDS (common/io_utils.py)."
        ) from None


def resolve_read_table_id(table_name: str, config: PipelineConfig | None = None) -> str:
    """Fully-qualified BigQuery id to read a table from.

    Raw tables come from the source dataset, outputs from the output dataset.
    """
    config = config or get_config()
    dataset = (
        config.source_dataset
        if table_kind(table_name) == TABLE_KIND_RAW
        else config.output_dataset
    )
    return f"{config.project_id}.{dataset}.{table_name}"


def resolve_write_table_id(table_name: str, config: PipelineConfig | None = None) -> str:
    """Fully-qualified BigQuery id to write a table to, with the dev write guard.

    In dev, raw tables are refused unless ALLOW_DEV_RAW_WRITES=true (they then go
    to the output dataset), and no write may ever target the source dataset.

    Raises:
        DevWriteError: If a dev run would write to the source (prod) dataset.
    """
    config = config or get_config()
    kind = table_kind(table_name)
    if not config.is_dev:
        dataset = config.source_dataset if kind == TABLE_KIND_RAW else config.output_dataset
        return f"{config.project_id}.{dataset}.{table_name}"

    if kind == TABLE_KIND_RAW and not config.allow_dev_raw_writes:
        raise DevWriteError(
            f"ENV=dev: refusing to write raw table {table_name!r}. Dev reads raw tables "
            f"from {config.source_dataset!r}; set ALLOW_DEV_RAW_WRITES=true to write "
            f"them to {config.output_dataset!r} instead."
        )
    if config.output_dataset == config.source_dataset:
        raise DevWriteError(
            f"ENV=dev: refusing to write {table_name!r} to the source dataset "
            f"{config.source_dataset!r}. Set BQ_OUTPUT_DATASET to the dev dataset."
        )
    return f"{config.project_id}.{config.output_dataset}.{table_name}"


def describe_table_routing(config: PipelineConfig | None = None) -> list[str]:
    """Human-readable lines describing where each table is read from and written to."""
    config = config or get_config()
    lines = [
        f"ENV={config.env} project={config.project_id} "
        f"source_dataset={config.source_dataset} output_dataset={config.output_dataset} "
        f"model_bucket={config.model_bucket or '-'} "
        f"allow_dev_raw_writes={str(config.allow_dev_raw_writes).lower()}"
    ]
    for name in sorted(TABLE_KINDS):
        try:
            write_id = resolve_write_table_id(name, config)
        except DevWriteError:
            write_id = "BLOCKED"
        lines.append(
            f"  [{TABLE_KINDS[name]:<6}] {name}: read={resolve_read_table_id(name, config)} "
            f"write={write_id}"
        )
    return lines


def _add_environment_column(df: pd.DataFrame, table_name: str) -> None:
    """Tag output rows with the environment that wrote them (raw tables untouched)."""
    if TABLE_KINDS.get(table_name) == TABLE_KIND_OUTPUT:
        df[environment_col] = get_config().env


def _load_job_config(
    table_name: str, write_disposition: str, autodetect: bool
) -> bigquery.LoadJobConfig:
    """LoadJobConfig; appends to output tables may add new nullable columns."""
    job_config = bigquery.LoadJobConfig(
        write_disposition=write_disposition, autodetect=autodetect
    )
    if (
        write_disposition == "WRITE_APPEND"
        and TABLE_KINDS.get(table_name) == TABLE_KIND_OUTPUT
    ):
        job_config.schema_update_options = [
            bigquery.SchemaUpdateOption.ALLOW_FIELD_ADDITION
        ]
    return job_config


def delete_rows_by_evaluation_date(table_name: str, evaluation_date: str) -> int:
    """Delete rows where evaluation_date matches, used for idempotent evaluation writes."""
    table_id = resolve_write_table_id(table_name)
    client = bigquery.Client()
    try:
        client.get_table(table_id)
    except NotFound:
        print(f"Table {table_id} not found, skipping deletion")
        return 0
    job = client.query(
        f"DELETE FROM `{table_id}` WHERE evaluation_date = @evaluation_date",
        job_config=bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter(
                    "evaluation_date", "STRING", evaluation_date
                )
            ]
        ),
    )
    job.result()
    deleted = getattr(job, "num_dml_affected_rows", 0) or 0
    print(f"🧹 Deleted {deleted} rows from {table_id} for {evaluation_date}")
    return deleted


def _delete_rows_by_game_id(
    client: bigquery.Client,
    table_id: str,
    game_ids: Iterable,
    id_column: str = game_id_col,
) -> int:
    game_ids = list({str(gid) for gid in game_ids if pd.notna(gid)})
    if not game_ids:
        return 0

    # Guard against SQL injection via column-name interpolation: only allow
    # the two canonical id column names declared in common/raw_columns.py.
    if id_column not in (game_id_col, game_id_col_alt):
        raise ValueError(
            f"Unsupported id_column for delete: {id_column!r}. "
            f"Expected one of {(game_id_col, game_id_col_alt)}."
        )

    # ✅ Check if table exists
    try:
        client.get_table(table_id)
    except NotFound:
        # Table doesn't exist, return 0
        print(f"Table {table_id} not found, skipping deletion")
        return 0

    query = f"""
    DELETE FROM `{table_id}`
    WHERE `{id_column}` IN UNNEST(@game_ids)
    """
    job = client.query(
        query,
        job_config=bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ArrayQueryParameter("game_ids", "STRING", game_ids)
            ]
        ),
    )
    job.result()
    return getattr(job, "num_dml_affected_rows", 0) or 0


def _delete_predictions_by_composite_key(
    client: bigquery.Client, table_id: str, df: pd.DataFrame
) -> int:
    """
    Delete existing predictions matching gameId + personId + Measure combination.
    This prevents duplicates when re-running predictions for the same games.
    """
    if df.empty:
        return 0

    # Check if table exists
    try:
        client.get_table(table_id)
    except NotFound:
        print(f"Table {table_id} not found, skipping deletion")
        return 0

    # Build composite keys from new predictions
    required_cols = ["gameId", "personId", "Measure"]
    if not all(col in df.columns for col in required_cols):
        print(f"⚠️ Missing required columns for deletion: {required_cols}")
        return 0

    # Create a temporary table with the keys to delete
    # Match BigQuery schema: gameId=STRING, personId=INTEGER, Measure=INTEGER
    keys_df = df[required_cols].drop_duplicates()
    keys_df["gameId"] = keys_df["gameId"].astype(str)
    keys_df["personId"] = keys_df["personId"].astype("Int64")  # Nullable integer
    keys_df["Measure"] = keys_df["Measure"].astype("Int64")

    temp_table_id = f"{table_id}_delete_keys_temp"

    # Upload keys to temp table with explicit schema matching target table
    job_config = bigquery.LoadJobConfig(
        write_disposition="WRITE_TRUNCATE",
        schema=[
            bigquery.SchemaField("gameId", "STRING"),
            bigquery.SchemaField("personId", "INTEGER"),
            bigquery.SchemaField("Measure", "INTEGER"),
        ],
    )
    client.load_table_from_dataframe(
        keys_df, temp_table_id, job_config=job_config
    ).result()

    # Delete matching rows using JOIN
    query = f"""
    DELETE FROM `{table_id}` AS target
    WHERE EXISTS (
        SELECT 1 FROM `{temp_table_id}` AS keys
        WHERE target.gameId = keys.gameId
          AND target.personId = keys.personId
          AND target.Measure = keys.Measure
    )
    """
    job = client.query(query)
    job.result()

    # Clean up temp table
    client.delete_table(temp_table_id, not_found_ok=True)

    deleted_count = getattr(job, "num_dml_affected_rows", 0) or 0
    return deleted_count


def save_database(
    df: pd.DataFrame,
    table_name: str,
    mode: str = "bq",
    write_disposition: str = "WRITE_TRUNCATE",
    autodetect_schema: bool = True,
    skip_dedup: bool = False,
) -> None:
    """
    Save a DataFrame either locally or to BigQuery.
    - If df has gameId column and write_disposition=WRITE_APPEND and skip_dedup=False:
      delete matching rows before append (game-level idempotency for boxscore/predictions).
    - skip_dedup=True bypasses the game-id deletion; use when the caller handles its own
      idempotency (e.g. delete_rows_by_evaluation_date before writing evaluation tables).
    - Else: overwrite table (default WRITE_TRUNCATE)
    Args:
        - df (pd.DataFrame): DataFrame to save
        - table_name (str): Name of the table (without project/dataset prefix)
        - mode (str): 'local' or 'bq'
        - write_disposition (str): BigQuery write disposition ('WRITE_TRUNCATE' or 'WRITE_APPEND')
        - autodetect_schema (bool): Whether to autodetect schema for BigQuery
        - skip_dedup (bool): Whether to skip deduplication by gameId
    """
    if df is None or df.empty:
        print("⚠️ DataFrame empty; nothing to save.")
        return

    # Add aud_modification_date column (datetime)
    df["aud_modification_date"] = pd.Timestamp.now(tz="Europe/Madrid")
    _add_environment_column(df, table_name)

    if mode == "local":
        path = f"databases/{table_name}.csv"
        df.to_csv(path, index=False)
        print(f"✅ Saved locally to: {path}")
        return

    if mode != "bq":
        raise ValueError("Invalid mode: choose 'local' or 'bq'")

    # Resolve (and guard) before touching BigQuery.
    table_id = resolve_write_table_id(table_name)
    client = bigquery.Client()

    has_game_id = game_id_col in df.columns or game_id_col_alt in df.columns

    if has_game_id and write_disposition == "WRITE_APPEND" and not skip_dedup:
        id_col = game_id_col if game_id_col in df.columns else game_id_col_alt
        unique_ids = df[id_col].astype(str).dropna().unique().tolist()
        deleted = _delete_rows_by_game_id(
            client, table_id, unique_ids, id_column=id_col
        )
        print(
            f"🧹 Deleted {deleted} rows in {table_id} for {len(unique_ids)} {id_col}(s)."
        )

        load_config = _load_job_config(table_name, "WRITE_APPEND", autodetect_schema)
    else:
        load_config = _load_job_config(table_name, write_disposition, autodetect_schema)

    job = client.load_table_from_dataframe(df, table_id, job_config=load_config)
    try:
        job.result()
    except BadRequest as e:
        print(f"❌ BigQuery load failed: {e}")
        for err in getattr(job, "errors", []) or []:
            print(f" - {err.get('message')}")
        raise

    print(
        f"✅ Saved {len(df):,} row(s) to {table_id} "
        f"({'APPEND after delete-by-key' if has_game_id else load_config.write_disposition})"
    )


def save_predictions(df: pd.DataFrame, table_name: str, mode: str = "bq") -> None:
    """
    Save predictions with intelligent append logic.
    Deletes existing predictions for the same gameId + personId + Measure combination
    before appending new predictions. Works in both local and BigQuery modes.

    Args:
        df (pd.DataFrame): Predictions DataFrame with columns: gameId, personId, Measure, Predictions, etc.
        table_name (str): Table name (e.g., 'nba_predictions_df')
        mode (str): 'local' or 'bq'
    """
    if df is None or df.empty:
        print("⚠️ Predictions DataFrame empty; nothing to save.")
        return

    # Add audit timestamp
    df["aud_modification_date"] = pd.Timestamp.now(tz="Europe/Madrid")
    _add_environment_column(df, table_name)

    if mode == "local":
        # Local mode: load existing, filter out duplicates, append new
        path = f"databases/{table_name}.csv"

        if os.path.exists(path):
            existing_df = pd.read_csv(path, low_memory=False)

            # Remove existing predictions for same gameId + personId + Measure
            if not existing_df.empty and all(
                col in existing_df.columns for col in ["gameId", "personId", "Measure"]
            ):
                # Create composite key for filtering
                new_keys = (
                    df[["gameId", "personId", "Measure"]]
                    .astype(str)
                    .agg("_".join, axis=1)
                )
                existing_keys = (
                    existing_df[["gameId", "personId", "Measure"]]
                    .astype(str)
                    .agg("_".join, axis=1)
                )

                # Keep only rows from existing that don't match new predictions
                mask = ~existing_keys.isin(new_keys)
                filtered_existing = existing_df[mask]

                deleted_count = len(existing_df) - len(filtered_existing)
                print(
                    f"🧹 Removed {deleted_count} existing predictions for {len(new_keys.unique())} game-player-measure combinations."
                )

                # Concatenate filtered existing with new
                final_df = pd.concat([filtered_existing, df], ignore_index=True)
            else:
                # No existing data or missing columns
                final_df = df
        else:
            # No existing file
            final_df = df

        final_df.to_csv(path, index=False)
        print(
            f"✅ Saved {len(df):,} new prediction(s) to {path} (Total: {len(final_df):,} rows)"
        )
        return

    if mode != "bq":
        raise ValueError("Invalid mode: choose 'local' or 'bq'")

    # BigQuery mode — resolve (and guard) before touching BigQuery.
    table_id = resolve_write_table_id(table_name)
    client = bigquery.Client()

    # Delete existing predictions for same composite keys
    deleted = _delete_predictions_by_composite_key(client, table_id, df)
    print(f"🧹 Deleted {deleted} existing predictions for {len(df)} new prediction(s).")

    # Append new predictions
    load_config = _load_job_config(table_name, "WRITE_APPEND", autodetect=True)

    job = client.load_table_from_dataframe(df, table_id, job_config=load_config)
    try:
        job.result()
    except BadRequest as e:
        print(f"❌ BigQuery load failed: {e}")
        for err in getattr(job, "errors", []) or []:
            print(f" - {err.get('message')}")
        raise

    print(
        f"✅ Saved {len(df):,} prediction(s) to {table_id} (APPEND after delete-by-composite-key)"
    )


def load_data(FileName: str, mode: str) -> pd.DataFrame:
    """
    Load data either locally or to BigQuery, depending on mode
    Args:
        FileName (str): The name of the file to load.
        mode (str): 'local' or 'bq' (default: 'bq')
        Returns:
            pd.DataFrame: The loaded DataFrame.
    """
    if mode == "local":
        path: str = f"{databases_path}{FileName}.csv"
        if os.path.exists(path):
            try:
                df: pd.DataFrame = pd.read_csv(path, low_memory=False)
                return df
            except Exception as e:
                print(f"Error loading local file {path}: {e}")
            return pd.DataFrame()
    elif mode == "bq":
        # Outside the try: a bad ENV or an unclassified table must fail loudly,
        # not come back as an empty DataFrame.
        table_id = resolve_read_table_id(FileName)
        try:
            client = bigquery.Client()
            df_existing = client.list_rows(table_id).to_dataframe()
            print(f"✅ Loaded {len(df_existing)} rows from {table_id}")
            return df_existing
        except Exception as e:
            print(f"❌ Could not load existing data from BigQuery: {e}")
            return pd.DataFrame()
    return pd.DataFrame()


def _parse_gcs_uri(uri: str) -> tuple[str, str]:
    m = re.match(r"^gs://([^/]+)/(.+)$", uri)
    if not m:
        raise ValueError(f"Invalid GCS URI: {uri}")
    return m.group(1), m.group(2)
