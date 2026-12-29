"""Unit tests for the basic and advanced box score collectors."""

import unittest
from unittest.mock import patch

import pandas as pd

from common.singleton_meta import SingletonMeta
from common.utils import boxscore_schedule
from src.data_collectors import get_nba_advanced_boxscore, get_nba_boxscore_basic

COLLECTORS = (
    (get_nba_boxscore_basic, "BoxscoreGames"),
    (get_nba_advanced_boxscore, "AdvancedBoxscoreGames"),
)


def _schedule(*game_ids: str | int) -> pd.DataFrame:
    """Schedule of finished games."""
    return pd.DataFrame(
        {
            "gameId": game_ids,
            "gameDate": "2026-12-11",
            "gameStatus": 3,
            "gameStatusText": "Final",
            "homeTeam_teamId": 1,
            "homeTeam_teamTricode": "BOS",
            "awayTeam_teamId": 2,
            "awayTeam_teamTricode": "SAS",
        }
    )


class TestBoxscoreCollectors(unittest.TestCase):
    def _collector(self, module, name, save_mode="bq"):
        SingletonMeta._instances.pop(getattr(module, name), None)
        self.addCleanup(SingletonMeta._instances.pop, getattr(module, name), None)
        return getattr(module, name)("2026-27", save_mode=save_mode)

    def test_game_types(self):
        """Regular season, playoffs and Cup final are kept, preseason is not."""
        # The last id is a number, as in a local CSV file
        games = boxscore_schedule(
            _schedule("0012600001", "0022600001", "0042600001", 62600001)
        )
        self.assertEqual(
            games["game_id"].tolist(), ["0022600001", "0042600001", "0062600001"]
        )
        self.assertEqual(games["is_regular_season"].tolist(), [True, False, False])
        self.assertEqual(games["is_playoffs"].tolist(), [False, True, False])
        self.assertEqual(games["is_cup_final"].tolist(), [False, False, True])

    def test_nothing_new(self):
        """No new game, or a failed fetch: the saved box scores are not rewritten."""
        saved = pd.DataFrame({"gameId": ["0022600001"], "personId": [1]})
        for module, name in COLLECTORS:
            for mode in ("bq", "local"):
                for game_id in ("0022600001", "0022600002"):
                    with (
                        self.subTest(name, mode=mode, game_id=game_id),
                        patch.object(module, "load_data", side_effect=[_schedule(game_id), saved]),
                        patch.object(module.time, "sleep"),
                        patch.object(module, "save_database") as save,
                    ):
                        collector = self._collector(module, name, mode)
                        with patch.object(collector, "fetch_boxscore", return_value=pd.DataFrame()):
                            collector.run()
                        self.assertTrue(save.call_args.kwargs["df"].empty)


if __name__ == "__main__":
    unittest.main()
