import json
import unittest

import pandas as pd

from src.cards.card_data import build_predictions_card, french_date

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
                prediction(203507, MIA, 47.74, volatility=14.0),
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
                "volatility": 14.0, "status": "Available",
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


if __name__ == "__main__":
    unittest.main()
