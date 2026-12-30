import json
import pathlib
import tempfile
import unittest

from src.cards.render_card import card_html, render_card

LONG_NAMES = [
    ("Shai Gilgeous-Alexander", "Gilgeous-Alexander"),
    ("Nickeil Alexander-Walker", "Alexander-Walker"),
    ("Kentavious Caldwell-Pope", "Caldwell-Pope"),
]


def predictions_card(n_players=15, n_out=6, n_doubtful=4):
    """The fullest predictions card: long names, two badges on every row."""
    names = [LONG_NAMES[i % 3] for i in range(15)]
    return {
        "type": "pred",
        "title": "Prédictions TTFL",
        "sub": "Mercredi 30 décembre · 12 matchs à venir, 3 déjà commencés",
        "handle": "@aureldata",
        "note": "Irrégulier : plus de risque d’une mauvaise soirée.\nBlessures relevées à 21 h 15.",
        "players": [
            {"name": name, "short": short, "team": "OKC", "opp": "PHX", "home": False,
             "pred": 50.5, "last5": [60, 50, 40, 30, 20], "volatility": 0.5,
             "status": "Questionable"}
            for name, short in names[:n_players]
        ],
        "out": [short for _, short in names[:n_out]],
        "doubtful": [{"short": short, "pred": 44.0} for _, short in names[:n_doubtful]],
        "irregular_from": 0.4,
    }


def bilan_card():
    return {
        "type": "bilan",
        "title": "Le bilan de la nuit",
        "sub": "Mercredi 30 décembre · 12 matchs",
        "handle": "@aureldata",
        "kpis": [["10/10 ★", "de nos picks dans le vrai top 10"],
                 ["40 pts", "de moyenne pour nos picks"],
                 ["10,5 pts", "d’erreur en moyenne sur 202 joueurs"]],
        "players": [
            {"name": LONG_NAMES[i % 3][0], "team": "OKC", "opp": "PHX", "home": True,
             "pred": 40.1, "actual": None if i < 2 else 60, "top10": i >= 2}
            for i in range(10)
        ],
        "missed": [{"short": short, "actual": 60, "pred": None} for _, short in LONG_NAMES],
        "note": "★ : dans le vrai top 10 de la nuit. Moyenne hors joueur absent.\n"
                "Écart en vert : mieux que prédit. En rouge : moins bien.",
    }


def browser_installed() -> bool:
    from playwright.sync_api import Error, sync_playwright

    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch().close()
        return True
    except Error:
        return False


class TestCardHtml(unittest.TestCase):
    def test_content(self):
        """The content is in the page as JSON, and cannot close the script tag."""
        card = {"title": "</script><b>Dončić"}
        html = card_html(card)
        self.assertNotIn("/*DATA*/", html)
        self.assertNotIn("</script><b>", html)
        data = html.split('type="application/json">')[1].split("</script>")[0]
        self.assertEqual(json.loads(data), card)

    def test_nan(self):
        with self.assertRaises(ValueError):
            card_html({"pred": float("nan")})


@unittest.skipUnless(browser_installed(), "needs: playwright install --only-shell chromium")
class TestRenderCard(unittest.TestCase):
    def test_everything_fits(self):
        small = predictions_card(n_players=1, n_out=0, n_doubtful=0)
        small["players"][0].update(volatility=None, last5=[30])
        cards = {"full": predictions_card(), "small": small, "bilan": bilan_card()}
        with tempfile.TemporaryDirectory() as folder:
            for name, card in cards.items():
                with self.subTest(name):
                    out = pathlib.Path(folder) / f"{name}.png"
                    self.assertEqual(render_card(card, out), [])
                    png = out.read_bytes()
                    self.assertEqual(png[:4], b"\x89PNG")
                    size = [int.from_bytes(png[i:i + 4], "big") for i in (16, 20)]
                    self.assertEqual(size, [2160, 2700])

    def test_status_words(self):
        """The statuses keep the words of the injury report."""
        from playwright.sync_api import sync_playwright

        card = predictions_card(n_out=1, n_doubtful=1)
        card["players"][1]["status"] = "Probable"
        card["players"][2]["status"] = "Available"
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.set_content(card_html(card))
            badges = page.locator(".row").evaluate_all(
                "rows => rows.map(r => [...r.querySelectorAll('.inj,.prb')]"
                ".map(b => b.textContent).join())"
            )
            injuries = page.locator(".st").inner_text()
            browser.close()
        self.assertEqual(badges[:4], ["Questionable", "Probable", "", "Questionable"])
        for text in ("Out : ", "Doubtful : ", "(Questionable)"):
            self.assertIn(text, injuries)

    def test_bilan_marks(self):
        """The colour is the sign of the gap, the star is the real top 10."""
        from playwright.sync_api import sync_playwright

        card = bilan_card()
        results = [(43, True), (30, False), (60, False), (39, True), (None, False)]
        for player, (actual, top10) in zip(card["players"], results):
            player.update(actual=actual, top10=top10)
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            page = browser.new_page()
            page.set_content(card_html(card))
            marks = page.locator(".row").evaluate_all(
                "rows => rows.map(r => [r.lastChild.className, !!r.querySelector('.star')])"
            )
            text = page.locator("#card").inner_text()
            stars = page.locator(".kp .star, footer .star").count()
            browser.close()
        self.assertEqual(
            marks[:5],
            [["num hit", True], ["num miss", False], ["num hit", False],
             ["num miss", True], ["num", False]],
        )
        # Drawn, because the image has no font with this character
        self.assertNotIn("★", text)
        self.assertEqual(stars, 2)


if __name__ == "__main__":
    unittest.main()
