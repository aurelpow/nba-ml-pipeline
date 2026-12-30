import json
import unittest

import pandas as pd

from src.cards.card_data import (
    build_bilan_card,
    build_predictions_card,
    french_date,
)

DATE = "2026-12-29"
YESTERDAY = "2026-12-28"
NOW = pd.Timestamp("2026-12-29 20:45", tz="Europe/Madrid")

# Two games: MIA-CHA at 21:00 and DEN-LAL at 04:00 the next day (Madrid)
EARLY, LATE = "0022600401", "0022600402"
MIA, CHA, DEN, LAL = 1, 2, 3, 4


def schedule(date=DATE, early="2026-12-29 20:00", late="2026-12-30 03:00"):
    rows = [(EARLY, early, MIA, "MIA", CHA, "CHA"), (LATE, late, DEN, "DEN", LAL, "LAL")]
    return pd.DataFrame(
        [
            {
                "gameId": game,
                "gameDate": pd.Timestamp(date),
                "gameDateTimeUTC": pd.Timestamp(utc, tz="UTC"),
                "postponedStatus": "N",
                "homeTeam_teamId": home,
                "homeTeam_teamTricode": home_name,
                "awayTeam_teamId": away,
                "awayTeam_teamTricode": away_name,
            }
            for game, utc, home, home_name, away, away_name in rows
        ]
    )


def player(pid, first, last, team):
    return {
        "person_id": pid,
        "player_first_name": first,
        "player_last_name": last,
        "player_slug": f"{first}-{last}".lower().replace(" ", "-"),
        "team_id": team,
    }


def prediction(pid, team, pred, status="Available", volatility=10.0, date=DATE):
    game = EARLY if team in (MIA, CHA) else LATE
    row = {
        "gameId": game,
        "gameDate": date,
        "teamId": team,
        "personId": pid,
        "player_slug": f"player-{pid}",
        "status": status,
    }
    return [
        {**row, "Measure": 1, "Predictions": 99.0},
        {**row, "Measure": 2, "Predictions": pred},
        {**row, "Measure": 4, "Predictions": volatility},
    ]


def score(pid, ttfl, date, game="0022600300", minutes="30:00"):
    """Box score row worth ttfl points of TTFL."""
    zeros = [
        "reboundsTotal", "assists", "steals", "blocks", "turnovers",
        "fieldGoalsMade", "fieldGoalsAttempted", "threePointersMade",
        "threePointersAttempted", "freeThrowsMade", "freeThrowsAttempted",
    ]
    return {
        "gameId": game,
        "personId": pid,
        "playerSlug": f"player-{pid}",
        "game_date": date,
        "minutes": minutes,
        "points": ttfl,
        **dict.fromkeys(zeros, 0),
    }


def availability(rows, date=DATE):
    return pd.DataFrame(
        [
            {"game_date": pd.Timestamp(date), "person_id": p, "team_id": t, "status": s}
            for p, t, s in rows
        ],
        columns=["game_date", "person_id", "team_id", "status"],
    )


def flat(rows):
    return pd.DataFrame([row for group in rows for row in group])


class TestFrenchDate(unittest.TestCase):
    def test_format(self):
        self.assertEqual(french_date("2026-12-27"), "Dimanche 27 décembre")
        self.assertEqual(french_date("2027-01-01"), "Vendredi 1er janvier")


class TestPredictionsCard(unittest.TestCase):
    def setUp(self):
        self.tables = {
            "predictions": flat([
                prediction(203507, MIA, 47.74, volatility=12.0),
                prediction(11, CHA, 20.0, "Probable"),
                prediction(12, DEN, 34.6, "Questionable", volatility=None),
                prediction(13, LAL, 44.0, "Doubtful"),
            ]),
            "schedule": schedule(),
            "players": pd.DataFrame([
                player(203507, "Giannis", "Antetokounmpo", MIA),
                player(11, "Brandon", "Miller", CHA),
                player(12, "Jamal", "Murray", DEN),
                player(13, "Luka", "Dončić", LAL),
                player(14, "Keegan", "Murray", LAL),
            ]),
            "boxscore": pd.DataFrame([score(203507, 30, YESTERDAY)]),
            "availability": availability([]),
            "injury_report": pd.DataFrame(
                {"report_time": [pd.Timestamp("2026-12-29 19:30", tz="UTC")]}
            ),
        }

    def build(self, now=NOW):
        return build_predictions_card(self.tables, DATE, now)

    def names(self, card):
        return [p["short"] for p in card["players"]]

    def test_content(self):
        card = self.build()
        json.dumps(card, allow_nan=False)
        self.assertEqual(card["type"], "pred")
        self.assertEqual(card["sub"], "Mardi 29 décembre · 2 matchs")
        self.assertIn("Blessures relevées à 20 h 30 :", card["note"])
        self.assertEqual(self.names(card), ["Giannis", "J. Murray", "Miller"])
        self.assertEqual(
            card["players"][0],
            {
                "name": "Giannis Antetokounmpo", "short": "Giannis", "team": "MIA",
                "opp": "CHA", "home": True, "pred": 47.7, "last5": [30],
                "volatility": 0.4, "status": "Available",
            },
        )
        miller = card["players"][2]
        self.assertEqual((miller["opp"], miller["home"]), ("MIA", False))
        self.assertEqual(miller["status"], "Probable")
        self.assertIsNone(card["players"][1]["volatility"])

    def test_doubtful_and_out(self):
        """Doubtful: listed apart with the prediction. Out: not predicted, named only
        with an average of 30 this season."""
        self.tables["availability"] = availability(
            [(14, LAL, "Out"), (12, DEN, "Out"), (99, 5, "Out")]
        )
        self.tables["boxscore"] = pd.DataFrame([
            score(14, 40, YESTERDAY),
            score(12, 50, "2026-03-01", game="0022500900"),  # last season
            score(12, 10, YESTERDAY),
            score(99, 60, YESTERDAY),  # does not play tonight
        ])
        card = self.build()
        self.assertEqual(self.names(card), ["Giannis", "Miller"])
        self.assertEqual(card["doubtful"], [{"short": "Dončić", "pred": 44.0}])
        self.assertEqual(card["out"], ["K. Murray"])

        # The availability table of another day says nothing about tonight
        self.tables["availability"] = availability([(12, DEN, "Out")], date=YESTERDAY)
        self.assertIn("J. Murray", self.names(self.build()))

    def test_status_since_the_predictions(self):
        """The latest status of the day replaces the one saved with the prediction."""
        latest = [(203507, MIA, "Doubtful"), (12, DEN, "Available"), (13, LAL, "Questionable")]
        self.tables["availability"] = availability(latest)
        card = self.build()
        self.assertEqual(
            [(p["short"], p["status"]) for p in card["players"]],
            [("Dončić", "Questionable"), ("J. Murray", "Available"), ("Miller", "Probable")],
        )
        self.assertEqual(card["doubtful"], [{"short": "Giannis", "pred": 47.7}])

        # The one of another day does not
        self.tables["availability"] = availability(latest, date=YESTERDAY)
        self.assertEqual(self.names(self.build()), ["Giannis", "J. Murray", "Miller"])

    def test_limits(self):
        ids = range(100, 140)
        self.tables["players"] = pd.DataFrame(
            [player(i, "Al", f"Name{i}", DEN) for i in ids]
        )
        self.tables["predictions"] = flat(
            prediction(i, DEN, i / 10, "Doubtful" if i >= 134 else "Available")
            for i in range(100, 140)
        )
        self.tables["availability"] = availability([(i, DEN, "Out") for i in range(100, 110)])
        self.tables["boxscore"] = pd.DataFrame([score(i, i, YESTERDAY) for i in ids])
        card = self.build()
        self.assertEqual(self.names(card), [f"Name{i}" for i in range(133, 118, -1)])
        self.assertEqual(
            [d["short"] for d in card["doubtful"]], [f"Name{i}" for i in range(139, 135, -1)]
        )
        self.assertEqual(card["out"], [f"Name{i}" for i in range(109, 103, -1)])

    def test_last5(self):
        """Last 5 games played, most recent first, before the day of the card."""
        days = [f"2026-12-{day}" for day in range(20, 27)]
        self.tables["boxscore"] = pd.DataFrame(
            [score(203507, 20 + i, day) for i, day in enumerate(days)]
            + [score(203507, 0, "2026-12-27", minutes=""), score(203507, 77, DATE)]
        )
        self.assertEqual(self.build()["players"][0]["last5"], [26, 25, 24, 23, 22])

    def test_irregular(self):
        """The volatility is compared with the average of the last 20 games."""
        self.tables["predictions"] = flat([
            prediction(203507, MIA, 49.9, volatility=15.0),
            prediction(12, DEN, 28.0, volatility=15.0),
            prediction(14, LAL, 20.0, volatility=None),
            prediction(11, CHA, 10.0, volatility=5.0),  # no game played
        ])
        days = [d.date().isoformat() for d in pd.date_range("2026-12-01", periods=22)]
        self.tables["boxscore"] = pd.DataFrame(
            [score(203507, 0 if i < 2 else 55, day) for i, day in enumerate(days)]
            + [score(12, 30, day) for day in days]
            + [score(14, 30, YESTERDAY)]
        )
        card = self.build()
        volatility = [p["volatility"] for p in card["players"]]
        self.assertAlmostEqual(volatility[0], 15 / 55)
        self.assertEqual(volatility[1:], [0.5, None, None])
        self.assertEqual(card["irregular_from"], 0.4)

        # 39.98% is under the threshold, 40% is not
        for spread, irregular in ((19.99, False), (20.0, True)):
            self.tables["predictions"] = flat([prediction(12, DEN, 28.0, volatility=spread)])
            self.tables["boxscore"] = pd.DataFrame([score(12, 50, YESTERDAY)])
            card = self.build()
            self.assertEqual(
                card["players"][0]["volatility"] >= card["irregular_from"], irregular
            )

    def test_started_games(self):
        """The players of a game that has started are left out everywhere."""
        self.tables["availability"] = availability([(11, CHA, "Out")])
        self.tables["boxscore"] = pd.DataFrame([score(11, 40, YESTERDAY)])
        card = self.build(now=pd.Timestamp("2026-12-29 23:15", tz="Europe/Madrid"))
        self.assertEqual(self.names(card), ["J. Murray"])
        self.assertEqual(card["out"], [])
        self.assertEqual(
            card["sub"], "Mardi 29 décembre · 1 match à venir, 1 déjà commencé"
        )

    def test_empty_night(self):
        self.assertIsNone(self.build(now=pd.Timestamp("2026-12-30 05:00", tz="UTC")))
        self.assertIsNone(build_predictions_card(self.tables, "2026-12-24", NOW))
        predictions = self.tables["predictions"]
        self.tables["predictions"] = predictions[predictions["status"] == "Doubtful"]
        self.assertIsNone(self.build())

    def test_postponed_game(self):
        self.tables["schedule"].loc[0, "postponedStatus"] = "Y"
        card = self.build()
        self.assertEqual(self.names(card), ["J. Murray"])
        self.assertIn("· 1 match", card["sub"])

    def test_injury_time(self):
        cases = {
            ("report_time", "2026-12-29 11:00"): "Blessures relevées à 12 h :",
            ("report_time", "2026-12-28 22:15"): "relevées le 28 décembre à 23 h 15 :",
            # Reports saved before the report_time column
            ("aud_modification_date", "2026-12-29 20:17"): "relevées à 21 h 17 :",
        }
        for (column, utc), expected in cases.items():
            self.tables["injury_report"] = pd.DataFrame(
                {column: [pd.Timestamp(utc, tz="UTC")]}
            )
            self.assertIn(expected, self.build()["note"])
        self.tables["injury_report"] = pd.DataFrame()
        self.assertIn("Vérifie les blessures", self.build()["note"])

    def test_old_and_local_tables(self):
        """Predictions without status, and game ids read from a CSV file."""
        self.tables["predictions"] = self.tables["predictions"].drop(columns="status")
        for table in ("predictions", "schedule", "boxscore"):
            self.tables[table]["gameId"] = self.tables[table]["gameId"].astype(int)
        card = self.build()
        self.assertEqual(len(card["players"]), 4)
        self.assertEqual({p["status"] for p in card["players"]}, {"Available"})

    def test_player_not_in_players_table(self):
        self.tables["players"] = self.tables["players"].iloc[1:]
        self.assertEqual(self.build()["players"][0]["name"], "Player 203507")


class TestBilanCard(unittest.TestCase):
    """12 players of DEN and LAL, predicted 49 to 38, plus one of MIA."""

    IDS = range(1, 13)

    def setUp(self):
        self.tables = {
            "predictions": flat(
                [prediction(i, DEN if i % 2 else LAL, 50 - i) for i in self.IDS]
                + [prediction(50, MIA, 5.0)]
            ),
            "schedule": schedule(),
            "players": pd.DataFrame(
                [player(i, "Al", f"Name{i}", DEN) for i in [*self.IDS, 50, 60]]
            ),
            "boxscore": self.box({i: 30 + i for i in self.IDS} | {50: 1}),
        }

    def box(self, scores):
        return pd.DataFrame(
            score(i, max(ttfl, 0), DATE, EARLY if i in (50, 60) else LATE,
                  minutes="" if ttfl < 0 else "30:00")
            for i, ttfl in scores.items()
        )

    def build(self):
        return build_bilan_card(self.tables, DATE)

    def test_content(self):
        card = self.build()
        json.dumps(card, allow_nan=False)
        self.assertEqual(card["type"], "bilan")
        self.assertEqual(card["sub"], "Mardi 29 décembre · 2 matchs")
        self.assertEqual(
            card["players"][2],
            {"name": "Al Name3", "team": "DEN", "opp": "LAL", "home": True,
             "pred": 47.0, "actual": 33, "top10": True},
        )
        # Real top 10: players 12 to 3. Ours: players 1 to 10.
        self.assertEqual([p["top10"] for p in card["players"]], [False] * 2 + [True] * 8)
        self.assertEqual(card["kpis"][0][0], "8/10 ★")
        self.assertEqual(card["kpis"][1][0], "36 pts")
        # All the predicted players who played, not only our top 10
        self.assertEqual(card["kpis"][2], ["7,7 pts", "d’erreur en moyenne sur 13 joueurs"])
        self.assertEqual(
            card["missed"][:2],
            [{"short": "Name12", "actual": 42, "pred": 38.0},
             {"short": "Name11", "actual": 41, "pred": 39.0}],
        )

    def test_absent(self):
        """A pick without minutes, or not in the box score, is absent and a miss."""
        scores = {i: 30 + i for i in self.IDS} | {1: -1, 50: 1}
        self.tables["boxscore"] = self.box(scores)
        card = self.build()
        self.assertIsNone(card["players"][0]["actual"])
        self.assertFalse(card["players"][0]["top10"])
        self.assertEqual(card["kpis"][2], ["6,8 pts", "d’erreur en moyenne sur 12 joueurs"])
        self.assertIn("hors joueur absent", card["note"])

        # Nobody we predicted has played
        self.tables["boxscore"] = self.box({i: -1 for i in self.IDS} | {60: 20, 61: 20})
        self.tables["boxscore"].loc[lambda box: box["personId"] == 61, "gameId"] = LATE
        kpis = self.build()["kpis"]
        self.assertEqual([value for value, _ in kpis], ["0/10 ★", "–", "–"])

    def test_doubtful_and_not_predicted(self):
        """Never in our top 10, but they can be in the missed ones."""
        predictions = self.tables["predictions"]
        predictions.loc[predictions["personId"] == 1, "status"] = "Doubtful"
        self.tables["boxscore"] = self.box(
            {i: 30 for i in self.IDS} | {1: 60, 50: 1, 60: 70}
        )
        card = self.build()
        self.assertEqual(card["players"][0]["name"], "Al Name2")
        self.assertEqual(
            card["missed"][:2],
            [{"short": "Name60", "actual": 70, "pred": None},
             {"short": "Name1", "actual": 60, "pred": 49.0}],
        )

    def test_tie(self):
        """Players level with the 10th score are all in the real top 10."""
        self.tables["boxscore"] = self.box({i: 30 for i in self.IDS} | {50: 1})
        self.assertEqual(self.build()["kpis"][0][0], "10/10 ★")

    def test_nothing_to_show(self):
        self.assertIsNone(build_bilan_card(self.tables, "2026-12-24"))
        # The box score of a game is not collected yet
        self.tables["boxscore"] = self.box({i: 30 for i in self.IDS})
        with self.assertLogs("src.cards.card_data", "WARNING") as logs:
            self.assertIsNone(self.build())
        self.assertIn(EARLY, logs.output[0])


if __name__ == "__main__":
    unittest.main()
