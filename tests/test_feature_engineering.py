import unittest
import pandas as pd
import numpy as np
from common.feature_engineering import (
    merge_data,
    preprocess_data,
    create_historical_features,
    normalize_features,
    compute_rolling_stats,
    encode_categorical_features,
    get_feature_cols,
    get_volatility,
    count_games_played,
    add_game_id_columns,
    add_games_into_season,
)
from common.constants import TARGET_CONFIGS, MIN_MINUTES_PER36


class TestFeatureEngineering(unittest.TestCase):
    def setUp(self):
        # Create sample dataframes
        self.box = pd.DataFrame(
            {
                "gameId": ["0022300001", "0022300002", "0022300003"],
                "personId": ["p1", "p1", "p2"],
                "teamId": ["t1", "t1", "t2"],
                "points": [10, 20, 15],
                "minutes": ["20:00", "30:00", "25:00"],
                "game_date": ["2023-01-01", "2023-01-02", "2023-01-01"],
                "home_team_id": ["t1", "t2", "t2"],
                "visitor_team_id": ["t2", "t1", "t1"],
                "possessions": [100, 100, 100],
                "position": ["G", "G", "F"],
            }
        )

        self.adv = pd.DataFrame(
            {
                "gameId": ["0022300001", "0022300002", "0022300003"],
                "personId": ["p1", "p1", "p2"],
                "teamId": ["t1", "t1", "t2"],
                "offensive_rating": [100, 110, 105],
            }
        )

        self.players = pd.DataFrame({"person_id": ["p1", "p2"], "position": ["G", "F"]})

        self.key_stats = {"points": "Points (raw)", "assists": "Assists (engineering)"}

    def test_merge_data(self):
        df = merge_data(self.box, self.adv, self.players)
        self.assertIn("offensive_rating", df.columns)
        self.assertIn("position_player", df.columns)
        self.assertEqual(len(df), 3)

    def test_preprocess_data(self):
        df = merge_data(self.box, self.adv, self.players)
        df = preprocess_data(df)

        self.assertTrue(pd.api.types.is_float_dtype(df["minutes"]))
        self.assertTrue(pd.api.types.is_datetime64_any_dtype(df["game_date"]))
        self.assertIn("position_group", df.columns)
        self.assertIn("season", df.columns)
        self.assertIn("is_home", df.columns)
        self.assertIn("opponent", df.columns)

    def test_game_id_columns(self):
        # BigQuery string ids and local-CSV integer ids give the same values
        df = add_game_id_columns(
            pd.DataFrame(
                {
                    "gameId": [
                        "0022600187",
                        22600187,
                        "0042500101",
                        "0052500101",
                        22500001.0,
                        "0012600001",
                        "0062600001",
                    ]
                }
            )
        )
        self.assertEqual(
            df["game_type"].tolist(),
            ["regular", "regular", "playoffs", "playin", "regular", "other", "cup"],
        )
        self.assertEqual(df["season"].tolist(), [2026, 2026, 2025, 2025, 2025, 2026, 2026])

        # season is for grouping only; game_type is the categorical feature
        for target in ("points", "fantasy_points"):
            cats = TARGET_CONFIGS[target]["categorical_cols"]
            self.assertIn("game_type", cats)
            self.assertNotIn("season", cats)

    def test_games_into_season(self):
        df = pd.DataFrame(
            {
                "personId": [1, 1, 1, 1, 2],
                "gameId": ["0022500001", "0022500002", "0022600001", "0022600002", "0022600001"],
                "game_date": pd.to_datetime(
                    ["2026-03-01", "2026-03-03", "2026-10-25", "2026-10-27", "2026-10-25"]
                ),
            }
        )
        df = add_games_into_season(add_game_id_columns(df)).sort_index()
        self.assertEqual(df["games_into_season"].tolist(), [0, 1, 0, 1, 0])

    def test_missed_games(self):
        # BigQuery stores missed games as empty strings, local CSV as NaN, and
        # some rows as "0:00": all are DNPs and must be dropped, at training and
        # at prediction time (both go through preprocess_data)
        for missed in ["", np.nan, None, "0:00"]:
            box = self.box.assign(minutes=["34:12", missed, "0:00"])
            df = preprocess_data(merge_data(box, self.adv, self.players))
            self.assertTrue(pd.api.types.is_float_dtype(df["minutes"]))
            self.assertEqual(df["minutes"].tolist(), [34.2])
            self.assertEqual(df["gameId"].tolist(), ["0022300001"])

        # Volatility only sees played games, not a 0 for the missed one
        df = pd.DataFrame(
            {
                "personId": ["p1"] * 6,
                "game_date": pd.date_range("2023-01-01", periods=6),
                "minutes": ["30:00", "32:00", "", "28:00", "35:00", "30:00"],
                "fantasy_points": [50, 60, 0, 70, 80, 90],
            }
        )
        volatility = get_volatility(preprocess_data(df), "fantasy_points")
        expected = pd.Series([50, 60, 70, 80, 90]).std()
        self.assertAlmostEqual(volatility["fantasy_volatility"].iloc[0], expected)

        # Games played skips "" and "0:00"; p3 never played, so has no row
        box = pd.DataFrame(
            {
                "gameId": ["g1", "g2", "g3", "g4", "g1", "g1"],
                "personId": ["p1", "p1", "p1", "p1", "p2", "p3"],
                "minutes": ["30:00", "28:00", "", "0:00", "25:00", ""],
            }
        )
        games_played = count_games_played(box)
        self.assertEqual(
            dict(zip(games_played["personId"], games_played["games_played"])),
            {"p1": 2, "p2": 1},
        )

    def test_position_group(self):
        # The group comes from the listed position (players table), not the
        # boxscore slot; the slot is only used for players with no listing.
        # Bench slots are "" in BigQuery and NaN from local CSV.
        n = 6
        box = pd.DataFrame(
            {
                "gameId": [f"00223000{i:02d}" for i in range(n)],
                "personId": ["p1", "p2", "p3", "p4", "p5", "p6"],
                "teamId": ["t1"] * n,
                "points": [10] * n,
                "minutes": ["20:00"] * n,
                "game_date": ["2023-01-01"] * n,
                "home_team_id": ["t1"] * n,
                "visitor_team_id": ["t2"] * n,
                "possessions": [100] * n,
                "position": ["F", "", np.nan, "C", "", np.nan],
            }
        )
        adv = box[["gameId", "personId", "teamId"]].assign(offensive_rating=100)
        players = pd.DataFrame(
            {"person_id": ["p1", "p2", "p3"], "position": ["G", "C-F", "F-G"]}
        )
        df = preprocess_data(merge_data(box, adv, players))

        # p1 starts in the F slot but is a guard; p2/p3 come off the bench;
        # p4 has no listing and keeps his slot; p5/p6 (bench, no listing) are dropped
        self.assertEqual(df["personId"].tolist(), ["p1", "p2", "p3", "p4"])
        self.assertEqual(df["position_group"].tolist(), ["G", "C", "F", "C"])
        self.assertEqual(df["position"].tolist(), ["F", "BENCH", "BENCH", "C"])

    def test_create_historical_features(self):
        df = merge_data(self.box, self.adv, self.players)
        df = preprocess_data(df)
        # Ensure we have enough data for historical features or handle NaNs
        df = create_historical_features(df)

        self.assertIn("avg_points_opp_position_last_10", df.columns)
        self.assertIn("avg_points_opp_position_last_20", df.columns)
        self.assertIn("avg_points_opp_position_all", df.columns)

    def test_historical_features_season_join(self):
        # last_10 spans seasons; "all" restarts with each season. Each row only
        # sees earlier dates, and the join keeps one row per input row.
        df = pd.DataFrame(
            {
                "position": ["G", "G", "G"],
                "position_group": ["G", "G", "G"],
                "opponent": [100, 100, 100],
                "game_date": pd.to_datetime(
                    ["2025-03-01", "2025-04-01", "2025-10-22"]
                ),
                "season": [2024, 2024, 2025],
                "points": [10, 30, 100],
            }
        )
        final_df = create_historical_features(df)
        self.assertEqual(len(final_df), len(df))
        self.assertEqual(
            final_df["avg_points_opp_position_last_10"].tolist(), [0.0, 10.0, 20.0]
        )
        self.assertEqual(
            final_df["avg_points_opp_position_all"].tolist(), [0.0, 10.0, 0.0]
        )

    def test_normalize_features(self):
        df = merge_data(self.box, self.adv, self.players)
        df = preprocess_data(df)
        df = normalize_features(df, self.key_stats)

        self.assertIn("points_per36", df.columns)
        self.assertIn("points_per_poss", df.columns)

        # Check calculation: 10 points in 20 mins -> 18 per 36
        row1 = df.iloc[0]
        self.assertAlmostEqual(row1["points_per36"], 10 / 20 * 36)

    def test_short_appearances(self):
        df = pd.DataFrame(
            {
                "personId": ["p1"] * 4,
                "game_date": pd.date_range("2023-01-01", periods=4),
                "minutes": [30.0, 1.0, 4.99, 5.0],
                "possessions": [60, 2, 0, 10],
                "points": [15, 2, 3, 5],
            }
        )
        df = normalize_features(df, {"points": "raw stats"})
        self.assertEqual(MIN_MINUTES_PER36, 5)
        # 2 points in 1 minute is not 72 per 36
        self.assertAlmostEqual(df["points_per36"].iloc[0], 18.0)
        self.assertTrue(df["points_per36"].iloc[1:3].isna().all())
        self.assertAlmostEqual(df["points_per36"].iloc[3], 36.0)
        # 0 possessions gives NaN, not inf
        self.assertTrue(np.isnan(df["points_per_poss"].iloc[2]))
        self.assertFalse(np.isinf(df["points_per_poss"]).any())

        # Rolling means skip the NaN games
        df = compute_rolling_stats(df, {"points": "raw stats"}, windows=[3])
        self.assertAlmostEqual(df["points_per36_rolling_3"].iloc[3], 18.0)

    def test_compute_rolling_stats(self):
        df = merge_data(self.box, self.adv, self.players)
        df = preprocess_data(df)
        df = normalize_features(df, self.key_stats)
        df = compute_rolling_stats(df, self.key_stats, windows=[2])

        self.assertIn("points_per36_rolling_2", df.columns)
        self.assertIn("points_per_poss_rolling_2", df.columns)

    def test_encode_categorical_features(self):
        df = pd.DataFrame({"pos": ["A", "B", "A"]})
        # encode_categorical_features now returns (df, feature_names, encoder)
        df, encoded_cols, encoder = encode_categorical_features(df, ["pos"])

        self.assertIn("pos_A", df.columns)
        self.assertIn("pos_B", df.columns)
        self.assertIn("pos_A", encoded_cols)
        # encoder should be reusable at inference time
        self.assertIsNotNone(encoder)

    def test_get_feature_cols(self):
        cols = get_feature_cols(self.key_stats, rolling_periods=[5])
        self.assertIn("points_per36_rolling_5", cols)
        self.assertIn("points_per_poss_rolling_5", cols)
        self.assertIn("assists_per36", cols)
        self.assertIn("assists_per_poss", cols)


if __name__ == "__main__":
    unittest.main()
