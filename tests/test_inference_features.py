"""Prediction-time features must describe tonight's game, built with the
training code path (build_inference_features / UnifiedPredictor.transform_data)."""

import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd
from sklearn.preprocessing import OneHotEncoder

from common.feature_engineering import (
    merge_data,
    preprocess_data,
    build_inference_features,
)
from common.singleton_meta import SingletonMeta
from common.io_utils import (
    BoxscoreFileName,
    AdvancedBoxscoreFileName,
    PlayersFileName,
    ScheduleFileName,
    AvailabilityFileName,
)

DATE = "2026-11-10"  # prediction day D
T1, T2, T3 = 1610612747, 1610612744, 1610612738

# p1 (guard, team T1) plays D-3 @T2, D-2 vs T3 (away), D-1 vs T2 (home)
GAMES = [
    # gameId, date, home, visitor, points
    ("0022600101", "2026-11-07", T2, T1, 10),
    ("0022600102", "2026-11-08", T3, T1, 20),
    ("0022600103", "2026-11-09", T1, T2, 30),
]
# Tonight: p1 plays at T3 (away)
TONIGHT_GAME = "0022600110"


def _box() -> pd.DataFrame:
    rows = []
    for gid, date, home, visitor, pts in GAMES:
        rows.append(
            {
                "gameId": gid,
                "personId": 1,
                "teamId": T1,
                "game_date": date,
                "home_team_id": home,
                "visitor_team_id": visitor,
                "minutes": "30:00",
                "position": "G",
                "points": pts,
                "reboundsTotal": 5,
                "assists": 4,
                "steals": 1,
                "blocks": 0,
                "turnovers": 2,
                "fieldGoalsMade": 8,
                "fieldGoalsAttempted": 16,
                "threePointersMade": 2,
                "threePointersAttempted": 6,
                "freeThrowsMade": 2,
                "freeThrowsAttempted": 2,
                "possessions": 60,
            }
        )
    return pd.DataFrame(rows)


def _adv() -> pd.DataFrame:
    box = _box()
    return pd.DataFrame(
        {
            "gameId": box["gameId"],
            "personId": box["personId"],
            "teamId": box["teamId"],
            "game_date": box["game_date"],
            "usagePercentage": 0.25,
            "trueShootingPercentage": 0.55,
            "offensiveRating": 110.0,
            "effectiveFieldGoalPercentage": 0.5,
            "assistToTurnover": 2.0,
        }
    )


def _players() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "person_id": [1],
            "player_slug": ["player-one"],
            "team_id": [T1],
            "position": ["G"],
        }
    )


def _schedule() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "gameId": [TONIGHT_GAME],
            "gameDate": [DATE],
            "homeTeam_teamId": [T3],
            "awayTeam_teamId": [T1],
        }
    )


def _future_games() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "person_id": [1],
            "team_id": [T1],
            "gameId": [TONIGHT_GAME],
            "gameDate": [pd.Timestamp(DATE).date()],
            "opponent": [T3],
            "is_home": [False],
            "position_group": ["G"],
            "player_slug": ["player-one"],
        }
    )


class TestBuildInferenceFeatures(unittest.TestCase):
    key_stats = {
        "points": "raw stats",
        "avg_points_opp_position_last_10": "engineering stats",
        "avg_points_opp_position_all": "engineering stats",
    }

    def _tonight(self) -> pd.Series:
        history = preprocess_data(merge_data(_box(), _adv(), _players()))
        features = build_inference_features(
            history, _future_games(), "points", self.key_stats, [3]
        )
        self.assertEqual(len(features), 1)
        return features.iloc[0]

    def test_rolling(self):
        row = self._tonight()
        # Last 3 games up to and including D-1, not D-4..D-2
        self.assertAlmostEqual(row["points_rolling_3"], 20.0)
        self.assertAlmostEqual(row["points_per36_rolling_3"], (12 + 24 + 36) / 3)

    def test_opponent(self):
        row = self._tonight()
        # Guards vs T3 (tonight) scored 20; vs T2 (last game) 10 then 30
        self.assertAlmostEqual(row["avg_points_opp_position_last_10_per36"], 20.0)
        self.assertAlmostEqual(row["avg_points_opp_position_all_per36"], 20.0)

    def test_season_reset(self):
        # Last season (2025-26) guards scored 40 vs T3: last_10 crosses seasons,
        # the "all" average restarts with the real season
        last_season = _box().iloc[[1]].assign(
            gameId="0022500900", game_date="2026-03-01", points=40
        )
        box = pd.concat([last_season, _box()], ignore_index=True)
        adv = pd.concat(
            [_adv().iloc[[1]].assign(gameId="0022500900", game_date="2026-03-01"), _adv()],
            ignore_index=True,
        )
        history = preprocess_data(merge_data(box, adv, _players()))
        row = build_inference_features(
            history, _future_games(), "points", self.key_stats, [3]
        ).iloc[0]
        self.assertAlmostEqual(row["avg_points_opp_position_last_10_per36"], 30.0)
        self.assertAlmostEqual(row["avg_points_opp_position_all_per36"], 20.0)
        self.assertEqual(row["season"], 2026)
        self.assertEqual(row["games_into_season"], 3)

    def test_game_context(self):
        row = self._tonight()
        self.assertEqual(row["opponent"], T3)
        self.assertFalse(row["is_home"])  # last game was at home
        self.assertEqual(row["rest_days"], 1)  # team played on D-1


class _RecordingModel:
    """Stub model that records what it is asked to predict."""

    def __init__(self) -> None:
        self.X = None

    def predict(self, X: pd.DataFrame) -> np.ndarray:
        self.X = X.copy()
        return np.zeros(len(X))


class TestPredictorTonightFeatures(unittest.TestCase):
    def setUp(self):
        from src.predictors.unified_predictor import UnifiedPredictor

        SingletonMeta._instances.pop(UnifiedPredictor, None)
        self.predictor = UnifiedPredictor(
            target="fantasy_points",
            save_mode="local",
            date=DATE,
            model_path="/fake/path",
        )

    def tearDown(self):
        from src.predictors.unified_predictor import UnifiedPredictor

        SingletonMeta._instances.pop(UnifiedPredictor, None)

    def test_transform(self):
        # Training encoder: knows both home values
        train_cats = pd.DataFrame(
            {
                "is_home": [True, False, True],
                "game_type": ["regular", "regular", "playoffs"],
                "position_group": ["G", "F", "C"],
            }
        )
        encoder = OneHotEncoder(sparse_output=False, handle_unknown="ignore")
        encoder.fit(train_cats[self.predictor.categorical_cols])

        data_map = {
            BoxscoreFileName: _box(),
            AdvancedBoxscoreFileName: _adv(),
            PlayersFileName: _players(),
            ScheduleFileName: _schedule(),
            AvailabilityFileName: pd.DataFrame(),
        }
        model = _RecordingModel()
        predictions, _ = self.predictor.transform_data(data_map, model, encoder)

        X = model.X.iloc[0]
        fantasy = _box().assign(
            fp=lambda d: d["points"] + 5 + 4 + 1 + 0 + 8 + 2 + 2 - 2 - 8 - 4 - 0
        )["fp"]
        self.assertAlmostEqual(X["points_rolling_3"], 20.0)
        self.assertEqual(X["is_home_False"], 1.0)
        self.assertEqual(X["is_home_True"], 0.0)
        self.assertEqual(X["rest_days"], 1)
        self.assertEqual(X["games_into_season"], 3)
        self.assertEqual(X["game_type_regular"], 1.0)
        self.assertAlmostEqual(
            X["avg_fantasy_points_opp_position_last_10_per36"], fantasy.iloc[1]
        )

        # Output format unchanged: one prediction + one volatility row
        self.assertEqual(
            list(predictions.columns),
            [
                "gameId",
                "gameDate",
                "teamId",
                "opponentId",
                "personId",
                "player_slug",
                "Measure",
                "Predictions",
            ],
        )
        self.assertEqual(len(predictions), 2)
        self.assertEqual(predictions["opponentId"].iloc[0], T3)

    def test_position_group(self):
        # Same listed-position mapping as training (common.constants.POSITION_GROUPS)
        players = pd.concat(
            [_players()] * 3, ignore_index=True
        ).assign(person_id=[1, 2, 3], position=["G-F", "F-C", "C-F"])
        data_map = {
            ScheduleFileName: _schedule(),
            PlayersFileName: players,
            AvailabilityFileName: pd.DataFrame(),
        }
        games = self.predictor.get_future_games_players(data_map)
        self.assertEqual(
            games.sort_values("person_id")["position_group"].tolist(), ["G", "F", "C"]
        )

    def test_legacy_season_artifact(self):
        # Pre-game_type artifacts one-hot encoded "season": refuse them, either
        # through the encoder's input names or the model's feature names.
        train_cats = pd.DataFrame(
            {
                "is_home": [True, False, True],
                "season": [2002, 2002, 2004],
                "position_group": ["G", "F", "C"],
            }
        )
        encoder = OneHotEncoder(sparse_output=False, handle_unknown="ignore")
        encoder.fit(train_cats)

        data_map = {
            BoxscoreFileName: _box(),
            AdvancedBoxscoreFileName: _adv(),
            PlayersFileName: _players(),
            ScheduleFileName: _schedule(),
            AvailabilityFileName: pd.DataFrame(),
        }
        with self.assertRaisesRegex(ValueError, "Retrain"):
            self.predictor.transform_data(data_map, _RecordingModel(), encoder)

        legacy_model = _RecordingModel()
        legacy_model.feature_name_ = ["is_home_True", "season_2002"]
        with self.assertRaisesRegex(ValueError, "Retrain"):
            self.predictor.transform_data(data_map, legacy_model, None)

    def test_persist_empty_predictions(self):
        with patch("src.predictors.unified_predictor.save_predictions") as mock_save:
            self.predictor.persist(
                predictions_df=pd.DataFrame(),
                availability_df=pd.DataFrame(),
                games_played_df=pd.DataFrame(columns=["personId", "games_played"]),
            )
        mock_save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
