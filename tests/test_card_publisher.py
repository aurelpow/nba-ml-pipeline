import copy
import json
import logging
import os
import pathlib
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import pandas as pd
import requests

from src.cards.publisher import CardPublisher, has_changed
from src.cards.send_discord import send_card

SECRET = "s3cret-token"
URL = f"https://discord.com/api/webhooks/123/{SECRET}"
DATE = "2026-12-29"

CARD = {
    "type": "pred",
    "title": "Prédictions TTFL",
    "sub": "Mardi 29 décembre · 9 matchs",
    "players": [
        {"name": "Nikola Jokić", "pred": 42.8, "status": "Available"},
        {"name": "Stephen Curry", "pred": 32.7, "status": "Probable"},
    ],
    "out": ["Wembanyama"],
    "doubtful": [{"short": "Dončić", "pred": 44.0}],
}


class TestSendCard(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.png = pathlib.Path(folder.name) / "card.png"
        self.png.write_bytes(b"\x89PNG")

    @patch("src.cards.send_discord.requests.post")
    def test_sent(self, post):
        post.return_value = MagicMock(ok=True)
        self.assertTrue(send_card(self.png, "@everyone hello", "alt", URL))
        payload = json.loads(post.call_args.kwargs["data"]["payload_json"])
        self.assertEqual(payload["allowed_mentions"], {"parse": []})
        self.assertEqual(payload["attachments"][0]["description"], "alt")

    def test_failures_never_log_the_url(self):
        failures = [
            requests.ConnectionError(f"Max retries exceeded with url: {URL}"),
            RuntimeError(URL),
            [MagicMock(ok=False, status_code=404, text=URL, url=URL)],
        ]
        for failure in failures:
            with self.subTest(failure), self.assertLogs(level=logging.DEBUG) as logs:
                with patch("src.cards.send_discord.requests.post", side_effect=failure):
                    self.assertFalse(send_card(self.png, "", "", URL))
            self.assertNotIn(SECRET, "".join(logs.output))

        # A real call with a malformed URL
        with self.assertLogs(level=logging.DEBUG) as logs:
            self.assertFalse(send_card(self.png, "", "", f"no-scheme/{SECRET}"))
        self.assertNotIn(SECRET, "".join(logs.output))


class TestHasChanged(unittest.TestCase):
    def test_predictions(self):
        def changed(edit):
            new = copy.deepcopy(CARD)
            edit(new)
            return has_changed(CARD, new)

        self.assertFalse(changed(lambda c: None))
        self.assertFalse(changed(lambda c: c["players"].reverse()))
        self.assertFalse(changed(lambda c: c["players"][0].update(pred=42.1)))
        self.assertFalse(changed(lambda c: c.update(note="another time")))
        self.assertFalse(changed(lambda c: c["out"].clear()))  # the game started
        self.assertTrue(changed(lambda c: c["players"].pop()))
        self.assertTrue(changed(lambda c: c["players"][1].update(status="Questionable")))
        self.assertTrue(changed(lambda c: c["out"].append("Banchero")))
        self.assertTrue(changed(lambda c: c["doubtful"].append({"short": "Embiid"})))

    def test_bilan(self):
        bilan = {"type": "bilan", "players": [{"actual": 40}]}
        self.assertFalse(has_changed(bilan, copy.deepcopy(bilan)))
        self.assertTrue(has_changed(bilan, {"type": "bilan", "players": [{"actual": 41}]}))


class TestCardPublisher(unittest.TestCase):
    """Local mode, in an empty folder. Only the content, Chromium and Discord are mocked."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        os.mkdir("databases")
        self.build = self.mock("build_predictions_card", return_value=CARD)
        self.bilan = self.mock(
            "build_bilan_card", return_value={"type": "bilan", "title": "Bilan", "sub": "",
                                              "players": [{"name": "A", "pred": 1, "actual": None}]}
        )
        self.render = self.mock("render_card", return_value=[])
        self.send = self.mock("send_card", return_value=True)

    def mock(self, name, **kwargs):
        patcher = patch(f"src.cards.publisher.{name}", **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def publish(self, card_type="predictions", date=DATE, url=URL):
        return CardPublisher(card_type, date, save_mode="local", webhook_url=url).run()

    def test_posted_once(self):
        """Same card again: not posted. Another day, card or status: posted."""
        self.assertTrue(self.publish())
        message, alt = self.send.call_args.args[1:3]
        self.assertEqual(message, "**Prédictions TTFL** · Mardi 29 décembre")
        self.assertIn("1. Nikola Jokić 42,8 · 2. Stephen Curry 32,7", alt)
        self.assertFalse(self.publish())
        self.assertTrue(self.publish("bilan"))
        self.assertIn("réel : absent", self.send.call_args.args[2])
        self.assertTrue(self.publish(date="2026-12-30"))
        self.assertFalse(self.publish())
        self.assertFalse(self.publish("bilan"))
        self.assertEqual(self.send.call_count, 3)

        changed = copy.deepcopy(CARD)
        changed["players"][1]["status"] = "Questionable"
        self.build.return_value = changed
        self.assertTrue(self.publish())
        self.assertIn("(mise à jour)", self.send.call_args.args[1])
        self.assertFalse(self.publish())

    def test_failed_post_is_tried_again(self):
        self.send.return_value = False
        self.assertFalse(self.publish())
        self.send.return_value = True
        self.assertTrue(self.publish())

    def test_unreadable_history(self):
        """Not posted a second time, and the history is kept."""
        self.assertTrue(self.publish())
        history = pathlib.Path("databases/nba_discord_cards.csv")
        saved = history.read_bytes()
        with patch("common.io_utils.pd.read_csv", side_effect=OSError("disk")):
            with self.assertLogs("src.cards.publisher", "ERROR"):
                self.assertFalse(self.publish())
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(history.read_bytes(), saved)

    def test_unreadable_table(self):
        """Without the injuries, an Out player could be ranked."""
        pathlib.Path("databases/nba_player_availability.csv").write_text("status\nOut\n")
        with patch("common.io_utils.pd.read_csv", side_effect=OSError("disk")):
            with self.assertLogs("src.cards.publisher", "ERROR"):
                self.assertFalse(self.publish())
        self.send.assert_not_called()

    def test_empty_night(self):
        self.build.return_value = None
        self.assertFalse(self.publish())
        self.render.assert_not_called()

    def test_no_webhook(self):
        """The image is kept to look at, and nothing is posted or recorded."""
        with patch.dict(os.environ, {"DISCORD_CARDS_WEBHOOK_URL": ""}):
            self.assertFalse(self.publish(url=None))
        out = self.render.call_args.args[1]
        self.assertEqual(out.as_posix(), f"databases/cards/ttflab_predictions_{DATE}.png")
        self.send.assert_not_called()
        self.assertEqual(os.listdir("databases"), ["cards"])

    def test_errors_do_not_stop_the_pipeline(self):
        for step in (self.build, self.render, self.send):
            with self.subTest(step), self.assertLogs("src.cards.publisher", "ERROR") as logs:
                step.side_effect = RuntimeError("boom")
                self.assertFalse(self.publish())
                step.side_effect = None
            self.assertNotIn(SECRET, "".join(logs.output))

    def test_bigquery(self):
        """Compared with the last post, and saved as a new row."""
        old = {**CARD, "out": []}
        posted = pd.DataFrame({
            "card_type": ["predictions"] * 2,
            "game_date": [DATE] * 2,
            "content": [json.dumps(CARD), json.dumps(old)],
            "aud_modification_date": pd.to_datetime(["2026-12-29 21:00", "2026-12-29 18:00"], utc=True),
        })
        with patch("src.cards.publisher.load_data", return_value=posted), patch(
            "src.cards.publisher.save_database"
        ) as save:
            publisher = CardPublisher("predictions", DATE, webhook_url=URL)
            self.assertFalse(publisher.run())
            save.assert_not_called()

            self.build.return_value = {**CARD, "out": ["Wembanyama", "Banchero"]}
            self.assertTrue(publisher.run())
        self.assertEqual(len(save.call_args.args[0]), 1)
        self.assertEqual(save.call_args.kwargs["write_disposition"], "WRITE_APPEND")
        self.assertTrue(save.call_args.kwargs["skip_dedup"])


if __name__ == "__main__":
    unittest.main()
