import pathlib
import unittest
from unittest.mock import patch

import pandas as pd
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
        mock_client.return_value.query.return_value.num_dml_affected_rows = 0
        with env(**DEV):
            save_predictions(_df(), PredictionsFileName, mode="bq")
        df, job_config = self._load_call(mock_client)
        self.assertEqual(df["environment"].tolist(), ["dev"])
        self.assertEqual(job_config.write_disposition, "WRITE_APPEND")
        self.assertEqual(
            job_config.schema_update_options,
            [bigquery.SchemaUpdateOption.ALLOW_FIELD_ADDITION],
        )

    def test_raw_table(self, mock_client):
        mock_client.return_value.query.return_value.num_dml_affected_rows = 0
        with env():
            save_database(_df(), BoxscoreFileName, mode="bq", write_disposition="WRITE_APPEND")
        df, job_config = self._load_call(mock_client)
        self.assertNotIn("environment", df.columns)
        self.assertFalse(job_config.schema_update_options)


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
