import os
import pathlib
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
from google.api_core.exceptions import BadRequest, NotFound
from google.cloud import bigquery

from common import io_utils
from common.config import DevWriteError
from common.io_utils import (
    TABLE_KIND_OUTPUT,
    TABLE_KIND_RAW,
    TABLE_KINDS,
    BoxscoreFileName,
    EvaluationFileName,
    MetricsFileName,
    PredictionsFileName,
    load_data,
    resolve_read_table_id,
    resolve_write_table_id,
    save_database,
    save_predictions,
)
from common.model_utils import _check_model_bucket, save_model_artifact
from tests.test_config import env

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
DEV = {"ENV": "dev", "BQ_OUTPUT_DATASET": "nba_dataset_dev"}

OUTPUT_TABLES = {
    "nba_predictions_df",
    "model_training_metrics_df",
    "nba_model_evaluation",
    "nba_model_evaluation_detail",
    "nba_discord_cards",
}


class TestTableKinds(unittest.TestCase):
    def test_all_tables_classified(self):
        names = {
            value
            for attr, value in vars(io_utils).items()
            if attr.endswith("FileName") and isinstance(value, str)
        }
        self.assertEqual(names, set(TABLE_KINDS))
        outputs = {n for n, k in TABLE_KINDS.items() if k == TABLE_KIND_OUTPUT}
        self.assertEqual(outputs, OUTPUT_TABLES)

    def test_unknown_table(self):
        with env(), self.assertRaises(ValueError):
            resolve_read_table_id("not_a_table")


class TestResolution(unittest.TestCase):
    def test_prod(self):
        with env():
            for name in TABLE_KINDS:
                expected = f"ml-nba-project.nba_dataset.{name}"
                self.assertEqual(resolve_read_table_id(name), expected)
                self.assertEqual(resolve_write_table_id(name), expected)

    def test_dev(self):
        with env(**DEV):
            for name, kind in TABLE_KINDS.items():
                read_id = resolve_read_table_id(name)
                if kind == TABLE_KIND_RAW:
                    self.assertEqual(read_id, f"ml-nba-project.nba_dataset.{name}")
                    with self.assertRaises(DevWriteError):
                        resolve_write_table_id(name)
                else:
                    dev_id = f"ml-nba-project.nba_dataset_dev.{name}"
                    self.assertEqual(read_id, dev_id)
                    self.assertEqual(resolve_write_table_id(name), dev_id)

    def test_dev_raw_override(self):
        with env(**DEV, ALLOW_DEV_RAW_WRITES="true"):
            self.assertEqual(
                resolve_write_table_id(BoxscoreFileName),
                f"ml-nba-project.nba_dataset_dev.{BoxscoreFileName}",
            )
            # Reads still come from the source dataset.
            self.assertEqual(
                resolve_read_table_id(BoxscoreFileName),
                f"ml-nba-project.nba_dataset.{BoxscoreFileName}",
            )

    def test_dev_output_is_source(self):
        """ENV=dev with the default output dataset must never write to prod."""
        with env(ENV="dev", ALLOW_DEV_RAW_WRITES="true"):
            for name in (MetricsFileName, BoxscoreFileName):
                with self.assertRaises(DevWriteError):
                    resolve_write_table_id(name)


def _df() -> pd.DataFrame:
    return pd.DataFrame(
        {"gameId": ["0022600001"], "personId": [1], "Measure": [2], "Predictions": [30.0]}
    )


@patch("common.io_utils.bigquery.Client")
class TestDevWriteGuard(unittest.TestCase):
    def test_raw_write(self, mock_client):
        with env(**DEV):
            with self.assertRaises(DevWriteError):
                save_database(_df(), BoxscoreFileName, mode="bq", write_disposition="WRITE_APPEND")
        mock_client.assert_not_called()

    def test_output_to_source(self, mock_client):
        with env(ENV="dev"):
            with self.assertRaises(DevWriteError):
                save_predictions(_df(), PredictionsFileName, mode="bq")
            with self.assertRaises(DevWriteError):
                io_utils.delete_rows_by_evaluation_date(EvaluationFileName, "2026-11-28")
        mock_client.assert_not_called()

    def test_output_to_dev(self, mock_client):
        with env(**DEV):
            save_database(pd.DataFrame({"mae": [1.0]}), MetricsFileName, mode="bq",
                          write_disposition="WRITE_APPEND")
        table_id = mock_client.return_value.load_table_from_dataframe.call_args.args[1]
        self.assertEqual(table_id, f"ml-nba-project.nba_dataset_dev.{MetricsFileName}")

    def test_load_data(self, mock_client):
        mock_client.return_value.list_rows.return_value.to_dataframe.return_value = _df()
        with env(**DEV):
            load_data(BoxscoreFileName, mode="bq")
            load_data(PredictionsFileName, mode="bq")
        read_ids = [c.args[0] for c in mock_client.return_value.list_rows.call_args_list]
        self.assertEqual(read_ids, [
            f"ml-nba-project.nba_dataset.{BoxscoreFileName}",
            f"ml-nba-project.nba_dataset_dev.{PredictionsFileName}",
        ])


@patch("common.io_utils.bigquery.Client")
class TestEnvironmentColumn(unittest.TestCase):
    def _load_call(self, mock_client):
        args = mock_client.return_value.load_table_from_dataframe.call_args
        return args.args[0], args.kwargs["job_config"]

    def test_output_append(self, mock_client):
        with env():
            save_database(pd.DataFrame({"mae": [1.0]}), MetricsFileName, mode="bq",
                          write_disposition="WRITE_APPEND")
        df, job_config = self._load_call(mock_client)
        self.assertEqual(df["environment"].tolist(), ["prod"])
        self.assertEqual(
            job_config.schema_update_options,
            [bigquery.SchemaUpdateOption.ALLOW_FIELD_ADDITION],
        )

    def test_predictions(self, mock_client):
        """Both the load that creates the table and a re-run write the column."""
        client = mock_client.return_value = FakeBigQuery()
        for _ in range(2):
            with env(**DEV):
                save_predictions(_df(), PredictionsFileName, mode="bq")
            saved = client.read(f"ml-nba-project.nba_dataset_dev.{PredictionsFileName}")
            self.assertEqual(saved["environment"].tolist(), ["dev"])

    def test_raw_table(self, mock_client):
        mock_client.return_value.query.return_value.num_dml_affected_rows = 0
        with env():
            save_database(_df(), BoxscoreFileName, mode="bq", write_disposition="WRITE_APPEND")
        df, job_config = self._load_call(mock_client)
        self.assertNotIn("environment", df.columns)
        self.assertFalse(job_config.schema_update_options)


class FakeBigQuery:
    """BigQuery client on an in-memory SQLite database, to run the real SQL of
    save_predictions. fail names the step that raises: "load" or "insert".
    """

    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:", isolation_level=None)
        self.fail = None

    def tables(self) -> list:
        return [r[0] for r in self.db.execute("SELECT name FROM sqlite_master")]

    def read(self, table_id: str) -> pd.DataFrame:
        return pd.read_sql(f"SELECT * FROM `{table_id}`", self.db)

    def get_table(self, table_id):
        if table_id not in self.tables():
            raise NotFound(table_id)
        df = self.read(table_id)
        kinds = {"gameId": "STRING", "gameDate": "STRING", "environment": "STRING",
                 "aud_modification_date": "TIMESTAMP"}
        schema = [bigquery.SchemaField(c, kinds.get(c, "FLOAT")) for c in df.columns]
        return SimpleNamespace(table_id=table_id, schema=schema, num_rows=len(df))

    def update_table(self, table, fields):
        known = self.read(table.table_id).columns
        for field in table.schema:
            if field.name not in known:
                self.db.execute(
                    f"ALTER TABLE `{table.table_id}` ADD COLUMN `{field.name}`"
                )

    def load_table_from_dataframe(self, df, table_id, job_config=None):
        if self.fail == "load":
            return MagicMock(result=MagicMock(side_effect=BadRequest("bad load")), errors=[])
        dates = df.select_dtypes("datetimetz").columns
        df = df.astype({c: str for c in dates})
        df.to_sql(table_id, self.db, index=False, if_exists="append")
        return MagicMock()

    def query(self, sql):
        def run():
            failing = self.fail == "insert"
            try:
                self.db.executescript(sql.replace("INSERT", "FAIL") if failing else sql)
            except sqlite3.Error as e:
                if self.db.in_transaction:  # BigQuery rolls back on its own
                    self.db.execute("ROLLBACK")
                raise BadRequest(str(e))
        return MagicMock(result=run)

    def delete_table(self, table_id, not_found_ok=False):
        self.db.execute(f"DROP TABLE IF EXISTS `{table_id}`")


def _predictions(rows: list) -> pd.DataFrame:
    """Predictions from (gameId, personId, Measure, Predictions) rows."""
    df = pd.DataFrame(rows, columns=["gameId", "personId", "Measure", "Predictions"])
    return df.assign(gameDate="2026-12-27", confidence=0.5)


class TestSavePredictions(unittest.TestCase):
    """A re-run replaces the predictions of its games and measures."""

    TABLE = f"ml-nba-project.nba_dataset.{PredictionsFileName}"
    PATH = f"databases/{PredictionsFileName}.csv"
    GAME, OTHER_GAME = "0022600430", "0022600431"
    FIRST_RUN = [
        (GAME, 1, 2, 49.8), (GAME, 1, 4, 9.0), (GAME, 2, 2, 20.0), (GAME, 2, 4, 5.0),
        (GAME, 1, 1, 27.0), (GAME, 1, 3, 6.0),  # points, saved by another run
        (OTHER_GAME, 3, 2, 30.0), (OTHER_GAME, 3, 4, 7.0),
    ]

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        os.mkdir("databases")
        self.client = FakeBigQuery()
        self.enterContext(patch("common.io_utils.bigquery.Client", return_value=self.client))
        self.enterContext(env())

    def _save(self, mode: str, rows: list) -> None:
        save_predictions(_predictions(rows), PredictionsFileName, mode=mode)

    def _rows(self, mode: str) -> list:
        """Saved (gameId, personId, Measure, Predictions) rows."""
        df = pd.read_csv(self.PATH) if mode == "local" else self.client.read(self.TABLE)
        ids = df["gameId"].astype(str).str.zfill(10)
        return sorted(zip(ids, df["personId"], df["Measure"], df["Predictions"]))

    def test_rerun(self):
        """Player 1 becomes Out: his rows go, other games and measures stay."""
        for mode in ("local", "bq"):
            with self.subTest(mode):
                self._save(mode, self.FIRST_RUN)
                self.assertEqual(self._rows(mode), sorted(self.FIRST_RUN))
                rerun = [(self.GAME, 2, 2, 25.0), (self.GAME, 2, 4, 5.5)]
                self._save(mode, rerun)
                self.assertEqual(self._rows(mode), sorted(rerun + self.FIRST_RUN[4:]))
        self.assertEqual(self.client.tables(), [self.TABLE])  # no staging table left

    def test_empty(self):
        for mode in ("local", "bq"):
            with self.subTest(mode):
                self._save(mode, self.FIRST_RUN)
                self._save(mode, [])
                save_predictions(None, PredictionsFileName, mode=mode)
                self.assertEqual(self._rows(mode), sorted(self.FIRST_RUN))

    def test_failed_write(self):
        """A write that fails leaves the saved predictions as they were."""
        rerun = [(self.GAME, 2, 2, 25.0)]
        self._save("bq", self.FIRST_RUN)
        for step in ("load", "insert"):
            with self.subTest(step):
                self.client.fail = step
                with self.assertRaises(BadRequest):
                    self._save("bq", rerun)
                self.assertEqual(self._rows("bq"), sorted(self.FIRST_RUN))
                self.assertEqual(self.client.tables(), [self.TABLE])

        def broken_to_csv(df, path, **kwargs):
            pathlib.Path(path).write_text("gameId,pers")
            raise OSError("disk full")

        with self.subTest("local"):
            self._save("local", self.FIRST_RUN)
            with patch.object(pd.DataFrame, "to_csv", broken_to_csv):
                with self.assertRaises(OSError):
                    self._save("local", rerun)
            self.assertEqual(self._rows("local"), sorted(self.FIRST_RUN))

    def test_new_column(self):
        """A column the table does not have yet is added."""
        self._save("bq", self.FIRST_RUN)
        df = _predictions([(self.GAME, 2, 2, 25.0)]).assign(status="Doubtful")
        save_predictions(df, PredictionsFileName, mode="bq")
        saved = self.client.read(self.TABLE)
        self.assertEqual(saved["status"].dropna().tolist(), ["Doubtful"])

    def test_missing_key(self):
        """Without gameId or Measure, nothing can be replaced safely."""
        for mode in ("local", "bq"):
            with self.subTest(mode):
                self._save(mode, self.FIRST_RUN)
                df = _predictions([(self.GAME, 2, 2, 25.0)]).drop(columns="Measure")
                with self.assertRaises(ValueError):
                    save_predictions(df, PredictionsFileName, mode=mode)
                self.assertEqual(self._rows(mode), sorted(self.FIRST_RUN))


class TestModelBucketGuard(unittest.TestCase):
    def test_dev(self):
        with env(**DEV, MODEL_BUCKET="models-dev"):
            _check_model_bucket("models-dev")
            with self.assertRaises(DevWriteError):
                _check_model_bucket("models-prod")

    def test_dev_missing_bucket(self):
        """An unset or blank MODEL_BUCKET in dev blocks the upload."""
        for extra in ({}, {"MODEL_BUCKET": ""}, {"MODEL_BUCKET": "  "}):
            with env(**DEV, **extra), \
                    patch("common.model_utils.storage.Client") as mock_storage:
                with self.assertRaises(DevWriteError):
                    save_model_artifact(
                        model=None, metrics={}, feature_cols=[], target="points",
                        key_stats={}, categorical_cols=[], save_mode="bq",
                        filepath="gs://ml-nba-project_cloudbuild/models_trained/prod",
                    )
            mock_storage.assert_not_called()

    def test_prod(self):
        with env(MODEL_BUCKET="models-prod"):
            _check_model_bucket("legacy-bucket")
        with env():
            _check_model_bucket("legacy-bucket")


class TestStrictLoad(unittest.TestCase):
    @patch("common.io_utils.bigquery.Client")
    def test_bigquery(self, mock_client):
        """A missing table is empty. Another error is raised, only if strict."""
        list_rows = mock_client.return_value.list_rows
        list_rows.side_effect = NotFound("no table")
        self.assertTrue(load_data(PredictionsFileName, mode="bq", strict=True).empty)
        list_rows.side_effect = ConnectionError("network")
        self.assertTrue(load_data(PredictionsFileName, mode="bq").empty)
        with self.assertRaises(ConnectionError):
            load_data(PredictionsFileName, mode="bq", strict=True)


class TestNoHardcodedDataset(unittest.TestCase):
    def test_sources(self):
        allowed = {REPO_ROOT / "common" / "config.py"}
        offenders = []
        for folder in ("common", "src"):
            for path in (REPO_ROOT / folder).rglob("*.py"):
                if path in allowed:
                    continue
                text = path.read_text(encoding="utf-8")
                for needle in ("nba_dataset", "ml-nba-project"):
                    if needle in text:
                        offenders.append(f"{path.relative_to(REPO_ROOT)}: {needle}")
        self.assertEqual(offenders, [])


if __name__ == "__main__":
    unittest.main()
