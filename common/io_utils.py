"""Read and write tables: local CSV files or BigQuery."""

import os
import re
import uuid
import pandas as pd
from google.cloud import bigquery
from typing import Iterable
from google.api_core.exceptions import NotFound, BadRequest
from common.config import DevWriteError, PipelineConfig, get_config
from common.raw_columns import (
    game_id_col,
    game_id_col_alt,
    measure_col,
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
# Content of the cards posted on Discord, one row per post
DiscordCardsFileName: str = "nba_discord_cards"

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
    DiscordCardsFileName: TABLE_KIND_OUTPUT,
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
    """BigQuery id to read a table from: raw tables from the source dataset,
    outputs from the output dataset.
    """
    config = config or get_config()
    dataset = (
        config.source_dataset
        if table_kind(table_name) == TABLE_KIND_RAW
        else config.output_dataset
    )
    return f"{config.project_id}.{dataset}.{table_name}"


def resolve_write_table_id(table_name: str, config: PipelineConfig | None = None) -> str:
    """BigQuery id to write a table to. In dev, raw tables are refused unless
    ALLOW_DEV_RAW_WRITES=true (they then go to the output dataset).

    Raises:
        DevWriteError: If a dev run would write to the source dataset.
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
    """Lines describing where each table is read from and written to."""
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
    """Add the environment column to output tables."""
    if TABLE_KINDS.get(table_name) == TABLE_KIND_OUTPUT:
        df[environment_col] = get_config().env


def _load_job_config(
    table_name: str, write_disposition: str, autodetect: bool
) -> bigquery.LoadJobConfig:
    """Load job config; appends to output tables may add nullable columns."""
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
    """Delete the rows of an evaluation date, before writing it again."""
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


def _run_load(
    client: bigquery.Client,
    df: pd.DataFrame,
    table_id: str,
    job_config: bigquery.LoadJobConfig,
) -> None:
    """Load a DataFrame into a table, and print the errors if it fails."""
    job = client.load_table_from_dataframe(df, table_id, job_config=job_config)
    try:
        job.result()
    except BadRequest as e:
        print(f"❌ BigQuery load failed: {e}")
        for err in getattr(job, "errors", []) or []:
            print(f" - {err.get('message')}")
        raise


def _replace_predictions(
    client: bigquery.Client, table_name: str, df: pd.DataFrame
) -> int:
    """Replace the rows of the games and measures in df with df.

    df is loaded into a staging table, then one transaction deletes the old rows
    and inserts the new ones. If a step fails, BigQuery rolls the transaction
    back and the table keeps its old rows.

    Args:
        client (bigquery.Client): Client.
        table_name (str): Predictions table, without project and dataset.
        df (pd.DataFrame): New predictions, not empty.

    Returns:
        int: Number of rows deleted.
    """
    table_id = resolve_write_table_id(table_name)
    try:
        target = client.get_table(table_id)
    except NotFound:
        # First predictions: the load creates the table
        _run_load(client, df, table_id, _load_job_config(table_name, "WRITE_APPEND", True))
        return 0

    # Unique name: two runs at the same time must not share it
    staging_id = f"{table_id}_staging_{uuid.uuid4().hex[:8]}"
    schema = [field for field in target.schema if field.name in df.columns]
    try:
        _run_load(
            client, df, staging_id,
            bigquery.LoadJobConfig(write_disposition="WRITE_EMPTY", schema=schema),
        )

        # Columns the table does not have yet are added first
        known = {field.name for field in target.schema}
        new_fields = [
            field for field in client.get_table(staging_id).schema if field.name not in known
        ]
        if new_fields:
            target.schema = [*target.schema, *new_fields]
            client.update_table(target, ["schema"])

        columns = ", ".join(f"`{col}`" for col in df.columns)
        client.query(f"""
        BEGIN TRANSACTION;
        DELETE FROM `{table_id}` AS target
        WHERE EXISTS (
            SELECT 1 FROM `{staging_id}` AS staging
            WHERE target.{game_id_col} = staging.{game_id_col}
              AND target.{measure_col} = staging.{measure_col}
        );
        INSERT INTO `{table_id}` ({columns})
        SELECT {columns} FROM `{staging_id}`;
        COMMIT TRANSACTION;
        """).result()
    finally:
        client.delete_table(staging_id, not_found_ok=True)

    return target.num_rows + len(df) - client.get_table(table_id).num_rows


def _game_measure_keys(df: pd.DataFrame) -> pd.Series:
    """gameId and Measure of each row as one string. gameId is padded, since
    local CSV files read "0022600430" as a number.
    """
    game_ids = df[game_id_col].astype(str).str.zfill(10)
    return game_ids + "_" + df[measure_col].astype(str)


def save_database(
    df: pd.DataFrame,
    table_name: str,
    mode: str = "bq",
    write_disposition: str = "WRITE_TRUNCATE",
    autodetect_schema: bool = True,
    skip_dedup: bool = False,
) -> None:
    """Save a DataFrame to a local CSV file or to BigQuery.

    With WRITE_APPEND, the rows of the same gameId are deleted first, unless
    skip_dedup is True (when the caller deletes its own rows). Otherwise the
    table is replaced.

    Args:
        df (pd.DataFrame): Data to save.
        table_name (str): Table name, without project and dataset.
        mode (str): 'local' or 'bq'.
        write_disposition (str): 'WRITE_TRUNCATE' or 'WRITE_APPEND'.
        autodetect_schema (bool): Let BigQuery detect the schema.
        skip_dedup (bool): Do not delete the rows of the same gameId.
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

    _run_load(client, df, table_id, load_config)

    print(
        f"✅ Saved {len(df):,} row(s) to {table_id} "
        f"({'APPEND after delete-by-key' if has_game_id else load_config.write_disposition})"
    )


def save_predictions(df: pd.DataFrame, table_name: str, mode: str = "bq") -> None:
    """Save predictions, replacing every row of the same games and measures.

    Replacing whole games removes the players predicted by an earlier run and
    left out of this one (now Out). Points (Measures 1 and 3) and fantasy points
    (2 and 4) are saved by separate runs, which keep each other's rows. Empty
    predictions change nothing, and neither does a write that fails.

    Args:
        df (pd.DataFrame): Predictions.
        table_name (str): Table name, e.g. 'nba_predictions_df'.
        mode (str): 'local' or 'bq'.

    Raises:
        ValueError: If mode is unknown, or gameId or Measure is missing.
    """
    if df is None or df.empty:
        print("⚠️ Predictions DataFrame empty; nothing to save.")
        return
    if mode not in ("local", "bq"):
        raise ValueError("Invalid mode: choose 'local' or 'bq'")
    if not {game_id_col, measure_col}.issubset(df.columns):
        raise ValueError(f"Predictions need the columns {game_id_col} and {measure_col}")

    # Add audit timestamp
    df["aud_modification_date"] = pd.Timestamp.now(tz="Europe/Madrid")
    _add_environment_column(df, table_name)

    if mode == "local":
        path = f"databases/{table_name}.csv"
        final_df, deleted = df, 0
        if os.path.exists(path):
            existing_df = pd.read_csv(path, low_memory=False)
            replaced = _game_measure_keys(existing_df).isin(_game_measure_keys(df))
            final_df = pd.concat([existing_df[~replaced], df], ignore_index=True)
            deleted = int(replaced.sum())

        # Write next to the file, then swap: a failed write keeps the old one
        tmp_path = f"databases/{table_name}.tmp.csv"
        final_df.to_csv(tmp_path, index=False)
        os.replace(tmp_path, path)
        destination = path
    else:
        # Resolve (and guard) before touching BigQuery.
        destination = resolve_write_table_id(table_name)
        deleted = _replace_predictions(bigquery.Client(), table_name, df)

    print(
        f"✅ Saved {len(df):,} prediction row(s) to {destination}, replacing "
        f"{deleted:,} row(s) of the same {df[game_id_col].nunique()} game(s) and measures"
    )


def load_data(FileName: str, mode: str, strict: bool = False) -> pd.DataFrame:
    """Load a table from a local CSV file or from BigQuery.

    Args:
        FileName (str): Table name.
        mode (str): 'local' or 'bq'.
        strict (bool): Raise when the table exists but cannot be read. By default,
            the error is printed and the table comes back empty.

    Returns:
        pd.DataFrame: The table, empty if it does not exist.
    """
    if mode == "local":
        path: str = f"{databases_path}{FileName}.csv"
        if os.path.exists(path):
            try:
                df: pd.DataFrame = pd.read_csv(path, low_memory=False)
                return df
            except Exception as e:
                if strict:
                    raise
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
            if strict and not isinstance(e, NotFound):
                raise
            print(f"❌ Could not load existing data from BigQuery: {e}")
            return pd.DataFrame()
    return pd.DataFrame()


def _parse_gcs_uri(uri: str) -> tuple[str, str]:
    m = re.match(r"^gs://([^/]+)/(.+)$", uri)
    if not m:
        raise ValueError(f"Invalid GCS URI: {uri}")
    return m.group(1), m.group(2)
