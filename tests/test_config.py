import os
import unittest
from unittest.mock import patch

from common.config import get_config, raw_writes_allowed

CONFIG_VARS = (
    "ENV",
    "GCP_PROJECT_ID",
    "BQ_SOURCE_DATASET",
    "BQ_OUTPUT_DATASET",
    "MODEL_BUCKET",
    "ALLOW_DEV_RAW_WRITES",
)


def env(**values: str):
    """Patch os.environ with only the given config vars set."""
    base = {k: v for k, v in os.environ.items() if k not in CONFIG_VARS}
    return patch.dict(os.environ, {**base, **values}, clear=True)


class TestGetConfig(unittest.TestCase):
    def test_defaults(self):
        with env():
            config = get_config()
        self.assertEqual(config.env, "prod")
        self.assertFalse(config.is_dev)
        self.assertEqual(config.project_id, "ml-nba-project")
        self.assertEqual(config.source_dataset, "nba_dataset")
        self.assertEqual(config.output_dataset, "nba_dataset")
        self.assertIsNone(config.model_bucket)
        self.assertFalse(config.allow_dev_raw_writes)

    def test_overrides(self):
        with env(
            ENV=" DEV ",
            GCP_PROJECT_ID="other-project",
            BQ_SOURCE_DATASET="raw_ds",
            BQ_OUTPUT_DATASET="out_ds",
            MODEL_BUCKET="dev-bucket",
            ALLOW_DEV_RAW_WRITES="True",
        ):
            config = get_config()
        self.assertTrue(config.is_dev)
        self.assertEqual(config.project_id, "other-project")
        self.assertEqual(config.source_dataset, "raw_ds")
        self.assertEqual(config.output_dataset, "out_ds")
        self.assertEqual(config.model_bucket, "dev-bucket")
        self.assertTrue(config.allow_dev_raw_writes)

    def test_empty_values_use_defaults(self):
        with env(ENV="", BQ_OUTPUT_DATASET=" "):
            config = get_config()
        self.assertEqual(config.env, "prod")
        self.assertEqual(config.output_dataset, "nba_dataset")

    def test_invalid_env(self):
        with env(ENV="staging"), self.assertRaises(ValueError):
            get_config()


class TestRawWritesAllowed(unittest.TestCase):
    def test_prod(self):
        with env():
            self.assertTrue(raw_writes_allowed("bq"))
            self.assertTrue(raw_writes_allowed("local"))

    def test_dev(self):
        with env(ENV="dev", BQ_OUTPUT_DATASET="nba_dataset_dev"):
            self.assertFalse(raw_writes_allowed("bq"))
            self.assertTrue(raw_writes_allowed("local"))
        with env(ENV="dev", ALLOW_DEV_RAW_WRITES="true"):
            self.assertTrue(raw_writes_allowed("bq"))


if __name__ == "__main__":
    unittest.main()
