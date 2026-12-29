"""Unit tests for the schedule collector."""

import json
import unittest
from unittest.mock import patch

import pandas as pd

from common.singleton_meta import SingletonMeta
from src.data_collectors.get_nba_schedule import ScheduleData

MODULE = "src.data_collectors.get_nba_schedule"


def _saved(season: str = "2026-27", hours_old: float = 24) -> pd.DataFrame:
    """Schedule table, saved some hours ago."""
    saved_at = pd.Timestamp.now(tz="Europe/Madrid") - pd.Timedelta(hours=hours_old)
    return pd.DataFrame(
        {
            "seasonYear": [season],
            "gameId": ["0022600001"],
            "aud_modification_date": [saved_at],
        }
    )


class TestScheduleFallback(unittest.TestCase):
    """When the NBA API fails, the run continues with a recent saved schedule."""

    def setUp(self):
        SingletonMeta._instances.pop(ScheduleData, None)
        self.addCleanup(SingletonMeta._instances.pop, ScheduleData, None)

    def _run(self, saved: pd.DataFrame):
        """Run the collector with a failing API; return the save_database mock."""
        empty_body = json.JSONDecodeError("Expecting value", "", 0)
        with (
            patch.object(ScheduleData, "get_schedule_from_api", side_effect=empty_body),
            patch(f"{MODULE}.load_data", return_value=saved),
            patch(f"{MODULE}.save_database") as save,
        ):
            ScheduleData("2026-27", save_mode="bq").run()
        return save

    def test_recent_schedule(self):
        """Yesterday's schedule is kept as it is, with a warning."""
        from_csv = _saved().astype({"aud_modification_date": str})
        for name, saved in (("bq", _saved()), ("csv", from_csv)):
            with self.subTest(name), self.assertLogs(MODULE, "WARNING") as logs:
                self._run(saved).assert_not_called()
            self.assertIn("JSONDecodeError", logs.output[0])

    def test_no_usable_schedule(self):
        """Nothing saved, another season or an old copy: the run stops."""
        for name, saved in (
            ("empty", pd.DataFrame()),
            ("last season", _saved(season="2025-26")),
            ("old", _saved(hours_old=49)),
        ):
            with self.subTest(name), self.assertRaises(json.JSONDecodeError):
                self._run(saved)


if __name__ == "__main__":
    unittest.main()
