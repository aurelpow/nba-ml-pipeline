"""Test unified training module with both targets."""

import unittest
import os
import tempfile
import pandas as pd
import numpy as np
from unittest.mock import patch
from src.training.train import UnifiedModelTrainer, DEFAULT_PARAMS
from common.model_utils import load_model_artifact, train_model, fixed_time_split
from common.constants import TEST_SPLIT_GAME_DATES, TARGET_CONFIGS
from common.training_helpers import train_and_evaluate, resolve_default_params
import joblib
from common.io_utils import BoxscoreFileName, AdvancedBoxscoreFileName, PlayersFileName


def _make_mock_data():
    """Return (box, adv, players) DataFrames sufficient for the full training pipeline."""
    n = 40  # enough rows for a meaningful train/test split
    box = pd.DataFrame(
        {
            "gameId": [f"00223000{i:02d}" for i in range(n)],
            "personId": [f"p{i % 4 + 1}" for i in range(n)],
            "teamId": ["t1"] * (n // 2) + ["t2"] * (n // 2),
            "points": np.random.randint(5, 35, n),
            "reboundsTotal": np.random.randint(1, 12, n),
            "rebounds": np.random.randint(1, 12, n),
            "assists": np.random.randint(0, 10, n),
            "steals": np.random.randint(0, 4, n),
            "blocks": np.random.randint(0, 4, n),
            "turnovers": np.random.randint(0, 6, n),
            "threePointersMade": np.random.randint(0, 6, n),
            "fieldGoalsMade": np.random.randint(3, 15, n),
            "fieldGoalsAttempted": np.random.randint(8, 22, n),
            "threePointersAttempted": np.random.randint(1, 10, n),
            "freeThrowsMade": np.random.randint(0, 6, n),
            "freeThrowsAttempted": np.random.randint(0, 8, n),
            "minutes": ["28:00"] * n,
            "position": ["G"] * n,
            "game_date": pd.date_range(start="2023-01-01", periods=n).astype(str),
            "home_team_id": ["t1"] * n,
            "visitor_team_id": ["t2"] * n,
            "possessions": [100] * n,
        }
    )
    adv = pd.DataFrame(
        {
            "gameId": [f"00223000{i:02d}" for i in range(n)],
            "personId": [f"p{i % 4 + 1}" for i in range(n)],
            "teamId": ["t1"] * (n // 2) + ["t2"] * (n // 2),
            "offensiveRating": [105.0] * n,
            "usagePercentage": [0.25] * n,
            "trueShootingPercentage": [0.55] * n,
            "effectiveFieldGoalPercentage": [0.50] * n,
            "assistToTurnover": [2.0] * n,
        }
    )
    players = pd.DataFrame(
        {
            "person_id": ["p1", "p2", "p3", "p4"],
            "position": ["G", "G", "F", "C"],
        }
    )
    return box, adv, players


class TestRefit(unittest.TestCase):
    """The served model is refit on train + test after evaluation."""

    def test_refit(self):
        rng = np.random.default_rng(0)
        X = pd.DataFrame(rng.normal(size=(120, 3)), columns=["a", "b", "c"])
        y = pd.Series(X["a"] * 3 + rng.normal(size=120))
        X_train, X_test, y_train, y_test = X[:90], X[90:], y[:90], y[90:]
        params = {"n_estimators": 10, "num_leaves": 4}

        with patch(
            "common.training_helpers.train_model", wraps=train_model
        ) as mock_train:
            model, metrics = train_and_evaluate(
                X_train, y_train, X_test, y_test,
                tune_params=False, default_params=params,
            )

        # First fit on train only (metrics), then on all 120 rows (served model)
        fitted_sizes = [len(c.args[0]) for c in mock_train.call_args_list]
        self.assertEqual(fitted_sizes, [90, 120])
        self.assertEqual(metrics["test_samples"], 30)
        self.assertEqual(metrics["train_samples"], 90)
        self.assertTrue(metrics["refit_on_full_data"])
        self.assertEqual(metrics["full_samples"], 120)

        with patch(
            "common.training_helpers.train_model", wraps=train_model
        ) as mock_train:
            _, metrics = train_and_evaluate(
                X_train, y_train, X_test, y_test,
                tune_params=False, default_params=params, refit_full=False,
            )
        self.assertEqual(mock_train.call_count, 1)
        self.assertFalse(metrics["refit_on_full_data"])


class TestFixedSplit(unittest.TestCase):
    """The last TEST_SPLIT_GAME_DATES game dates are the test set."""

    def test_fixed_split(self):
        dates = pd.date_range("2025-10-21", periods=100)
        df = pd.DataFrame({"game_date": np.repeat(dates, 3)})

        info = fixed_time_split(df)
        self.assertEqual(TEST_SPLIT_GAME_DATES, 30)
        self.assertEqual(info["split_date"], dates[-30])
        self.assertEqual(info["best_split_date"], dates[-30])
        self.assertAlmostEqual(info["best_test_size"], 0.30)
        self.assertIsNone(info["best_r2"])

        # Short history: at least one date stays in train
        info = fixed_time_split(df[df["game_date"] < dates[10]])
        self.assertEqual(info["split_date"], dates[1])


class TestUnifiedTraining(unittest.TestCase):
    """Test unified training for both points and fantasy_points targets."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        # persist_model writes metrics CSV to databases/ — redirect cwd to temp dir
        self.databases_dir = os.path.join(self.temp_dir.name, "databases")
        os.makedirs(self.databases_dir, exist_ok=True)
        self._orig_dir = os.getcwd()
        os.chdir(self.temp_dir.name)

    def tearDown(self):
        os.chdir(self._orig_dir)
        self.temp_dir.cleanup()

    def _run_trainer(self, target: str):
        box, adv, players = _make_mock_data()
        model_path = os.path.join(self.temp_dir.name, f"{target}_model.pkl")
        trainer = UnifiedModelTrainer(
            target=target, model_path=model_path, save_mode="local"
        )

        def side_effect(filename, mode):
            if filename == BoxscoreFileName:
                return box
            elif filename == AdvancedBoxscoreFileName:
                return adv
            elif filename == PlayersFileName:
                return players
            return pd.DataFrame()

        with patch("common.training_helpers.load_data", side_effect=side_effect):
            trainer.run(tune_params=False)

        return trainer, model_path

    def test_points_target_training(self):
        """Test training with points target."""
        trainer, model_path = self._run_trainer("points")
        self.assertTrue(os.path.exists(model_path))
        self.assertTrue(len(trainer.feature_cols) > 0)

    def test_metrics_pinball_dtype(self):
        """Null pinball metrics are sent as float, so BigQuery types them FLOAT."""
        with patch("common.training_helpers.save_database") as mock_save:
            self._run_trainer("points")
        metrics_df = mock_save.call_args.kwargs["df"]
        for col in ("test_pinball", "train_pinball"):
            self.assertEqual(metrics_df[col].dtype, "float64")
            self.assertTrue(metrics_df[col].isna().all())

    def test_fantasy_target_training(self):
        """Test training with fantasy_points target."""
        trainer, model_path = self._run_trainer("fantasy_points")
        self.assertTrue(os.path.exists(model_path))
        self.assertTrue(len(trainer.feature_cols) > 0)

        # The fitted encoder is saved with the model, so inference encodes
        # categoricals exactly like training
        # save_model_artifact treats model_path as a directory
        artifact = load_model_artifact(
            os.path.join(model_path, "fantasy_points_model.pkl"),
            "fantasy_points",
            mode="local",
        )
        self.assertIsNotNone(artifact["encoder"])
        self.assertIs(type(artifact["encoder"]), type(trainer.encoder))

    def test_metrics_columns(self):
        """Legacy dashboard columns are still written, from the fixed split."""
        self._run_trainer("fantasy_points")
        metrics = pd.read_csv("databases/model_training_metrics_df.csv")
        for col in ["best_test_size", "best_split_date", "best_r2", "best_rmse",
                    "split_date", "refit_on_full_data", "full_samples"]:
            self.assertIn(col, metrics.columns)
        row = metrics.iloc[-1]
        self.assertEqual(row["best_split_date"], row["split_date"])
        self.assertAlmostEqual(row["best_r2"], row["test_r2"])
        self.assertAlmostEqual(row["best_rmse"], row["test_rmse"])
        self.assertEqual(row["full_samples"], row["train_samples"] + row["test_samples"])

    def test_quantile_alpha(self):
        """Fantasy model predicts the median by default; alpha is configurable."""
        self.assertEqual(DEFAULT_PARAMS["fantasy_points"]["objective"], "quantile")
        self.assertEqual(DEFAULT_PARAMS["fantasy_points"]["alpha"], 0.5)

        trainer, model_path = self._run_trainer("fantasy_points")
        artifact = load_model_artifact(
            os.path.join(model_path, "fantasy_points_model.pkl"),
            "fantasy_points",
            mode="local",
        )
        params = artifact["model"].get_params()
        self.assertEqual((params["objective"], params["alpha"]), ("quantile", 0.5))
        self.assertIsNotNone(artifact["metrics"]["test_pinball"])

        floor = UnifiedModelTrainer("fantasy_points", "unused", quantile_alpha=0.25)
        self.assertEqual(floor.default_params["alpha"], 0.25)
        self.assertEqual(DEFAULT_PARAMS["fantasy_points"]["alpha"], 0.5)
        with self.assertRaises(ValueError):
            UnifiedModelTrainer("points", "unused", quantile_alpha=0.25)

    def test_target_config(self):
        """The trainer reads its settings from TARGET_CONFIGS, like the predictor."""
        for target, config in TARGET_CONFIGS.items():
            trainer = UnifiedModelTrainer(target, "unused")
            self.assertEqual(trainer.rolling_windows, config["rolling_windows"])
            self.assertEqual(trainer.key_stats, config["key_stats"])
            self.assertEqual(trainer.target_variable, config["target_variable"])
            self.assertEqual(trainer.target_computer_fn is None, config["target_computer_fn"] is None)
            self.assertNotIn("subsample", DEFAULT_PARAMS[target])
        with self.assertRaises(ValueError):
            UnifiedModelTrainer("rebounds", "unused")

    def test_reuse_params(self):
        """Without tuning, only tuned params of the previous artifact are reused."""
        defaults = DEFAULT_PARAMS["fantasy_points"]
        prev_dir = os.path.join(self.temp_dir.name, "previous")
        os.makedirs(prev_dir)

        # No previous artifact: defaults
        params, source = resolve_default_params(
            prev_dir, "fantasy_points", "local", defaults
        )
        self.assertEqual((params, source), (defaults, "default"))

        # Tuned params (tuned directly, or reused from a tuned run) are reused,
        # with objective/alpha from the current defaults. In the second case
        # they are only in metrics, like older artifacts.
        stored = {"n_estimators": 123, "num_leaves": 7, "objective": "quantile", "alpha": 0.75}
        for artifact in (
            {"model": object(), "target": "fantasy_points", "best_params": stored,
             "metrics": {"params_source": "tuned"}},
            {"model": object(), "metrics": {"best_params": stored, "params_source": "previous_artifact"}},
        ):
            joblib.dump(artifact, os.path.join(prev_dir, "fantasy_points_model.pkl"))
            params, source = resolve_default_params(
                prev_dir, "fantasy_points", "local", defaults
            )
            self.assertEqual(source, "previous_artifact")
            self.assertEqual(params["n_estimators"], 123)
            self.assertEqual(params["num_leaves"], 7)
            self.assertEqual(params["alpha"], 0.5)

        # Params an untuned run stored (or of unknown origin) are not reused
        for metrics in ({"params_source": "default"}, {}):
            artifact = {"model": object(), "target": "fantasy_points",
                        "best_params": stored, "metrics": metrics}
            joblib.dump(artifact, os.path.join(prev_dir, "fantasy_points_model.pkl"))
            params, source = resolve_default_params(
                prev_dir, "fantasy_points", "local", defaults
            )
            self.assertEqual((params, source), (defaults, "default"))

        # Untuned runs: an edit to DEFAULT_PARAMS applies on the next run
        trainer, model_path = self._run_trainer("fantasy_points")
        artifact_file = os.path.join(model_path, "fantasy_points_model.pkl")
        first = joblib.load(artifact_file)
        self.assertEqual(first["best_params"], defaults)
        self.assertEqual(first["metrics"]["params_source"], "default")

        with patch.dict(DEFAULT_PARAMS["fantasy_points"], {"n_estimators": 60}):
            self._run_trainer("fantasy_points")
        second = joblib.load(artifact_file)
        self.assertEqual(second["metrics"]["params_source"], "default")
        self.assertEqual(second["model"].get_params()["n_estimators"], 60)

        # A tuned artifact is reused by the following untuned runs
        second["best_params"] = {**defaults, "n_estimators": 50}
        second["metrics"]["params_source"] = "tuned"
        joblib.dump(second, artifact_file)
        for _ in range(2):
            self._run_trainer("fantasy_points")
            reused = joblib.load(artifact_file)
            self.assertEqual(reused["metrics"]["params_source"], "previous_artifact")
            self.assertEqual(reused["model"].get_params()["n_estimators"], 50)

    def test_invalid_target_raises_error(self):
        """Test that invalid target raises ValueError."""
        with self.assertRaises(ValueError):
            UnifiedModelTrainer(
                target="invalid_target",
                model_path="dummy.pkl",
                save_mode="local",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
