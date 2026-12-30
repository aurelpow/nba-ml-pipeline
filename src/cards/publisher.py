"""Build, render and post a card. A card must never fail the pipeline."""

import json
import logging
import os
import pathlib
import tempfile

import pandas as pd

from common.io_utils import (
    AvailabilityFileName,
    BoxscoreFileName,
    DiscordCardsFileName,
    InjuryReportFileName,
    PlayersFileName,
    PredictionsFileName,
    ScheduleFileName,
    load_data,
    save_database,
)
from common.raw_columns import aud_modification_date_col, game_date_col
from src.cards.card_data import (
    CARD_TIME_ZONE,
    build_bilan_card,
    build_predictions_card,
    french_date,
)
from src.cards.render_card import render_card
from src.cards.send_discord import send_card

logger = logging.getLogger(__name__)

PREDICTIONS_CARD = "predictions"
BILAN_CARD = "bilan"

# Without a webhook, the image is saved here instead of being posted
PREVIEW_FOLDER = pathlib.Path("databases/cards")

_BILAN_TABLES = {
    "predictions": PredictionsFileName,
    "schedule": ScheduleFileName,
    "players": PlayersFileName,
    "boxscore": BoxscoreFileName,
}
_TABLES = {
    BILAN_CARD: _BILAN_TABLES,
    PREDICTIONS_CARD: {
        **_BILAN_TABLES,
        "availability": AvailabilityFileName,
        "injury_report": InjuryReportFileName,
    },
}


def has_changed(old: dict, new: dict) -> bool:
    """Whether a card is worth posting again.

    A predictions card is, if the players of the top 15 or their status changed,
    or if a new player is named Out or Doubtful. A prediction that moves a little
    is not enough.

    Args:
        old: Content of the last card posted for the same day.
        new: Content of the new card.
    """
    if new["type"] != "pred":
        return old != new

    def ranked(card: dict) -> set:
        return {(p["name"], p["status"]) for p in card["players"]}

    def injured(card: dict) -> set:
        return {("Out", name) for name in card["out"]} | {
            ("Doubtful", p["short"]) for p in card["doubtful"]
        }

    return ranked(old) != ranked(new) or bool(injured(new) - injured(old))


def _message(content: dict, date: str, update: bool) -> tuple[str, str]:
    """Text of the Discord message, and description of the image."""
    title = f"**{content['title']}** · {french_date(date)}"
    if update:
        title += " (mise à jour)"
    lines = []
    for rank, player in enumerate(content["players"], start=1):
        pred = str(player["pred"]).replace(".", ",")
        line = f"{rank}. {player['name']} {pred}"
        if content["type"] == "bilan":
            actual = "absent" if player["actual"] is None else player["actual"]
            line += f" (réel : {actual})"
        lines.append(line)
    return title, f"{content['title']}, {content['sub']}. " + " · ".join(lines)


class CardPublisher:
    """Post the predictions card or the bilan card of a day on Discord.

    Args:
        card_type: PREDICTIONS_CARD or BILAN_CARD.
        date: Day of the games, YYYY-MM-DD.
        save_mode: 'local' or 'bq'.
        webhook_url: DISCORD_CARDS_WEBHOOK_URL by default.
    """

    def __init__(
        self, card_type: str, date: str, save_mode: str = "bq", webhook_url: str | None = None
    ) -> None:
        if card_type not in _TABLES:
            raise ValueError(f"Unknown card: {card_type}. Cards: {list(_TABLES)}")
        self.card_type = card_type
        self.date = date
        self.save_mode = save_mode
        self._webhook_url = (webhook_url or os.getenv("DISCORD_CARDS_WEBHOOK_URL", "")).strip()

    def _build(self) -> dict | None:
        tables = {
            key: load_data(name, mode=self.save_mode, strict=True)
            for key, name in _TABLES[self.card_type].items()
        }
        if self.card_type == BILAN_CARD:
            return build_bilan_card(tables, self.date)
        return build_predictions_card(tables, self.date, pd.Timestamp.now(tz=CARD_TIME_ZONE))

    def _last_posted(self, posted: pd.DataFrame) -> dict | None:
        """Content of the last card of this type and day, None if there is none."""
        if posted.empty:
            return None
        same = posted[
            (posted["card_type"] == self.card_type)
            & (posted[game_date_col].astype(str) == self.date)
        ]
        if same.empty:
            return None
        times = pd.to_datetime(same[aud_modification_date_col], utc=True, format="mixed")
        return json.loads(same.loc[times.idxmax(), "content"])

    def _record(self, content: dict, posted: pd.DataFrame) -> None:
        """Save the content of a posted card, to compare the next one with it."""
        row = pd.DataFrame(
            [
                {
                    "card_type": self.card_type,
                    game_date_col: self.date,
                    "content": json.dumps(content, ensure_ascii=False),
                }
            ]
        )
        if self.save_mode == "local" and not posted.empty:
            # Local writes replace the file; only the other cards are worth keeping
            other = (posted["card_type"] != self.card_type) | (
                posted[game_date_col].astype(str) != self.date
            )
            row = pd.concat([posted.loc[other, row.columns], row], ignore_index=True)
        save_database(
            row,
            DiscordCardsFileName,
            mode=self.save_mode,
            write_disposition="WRITE_APPEND",
            skip_dedup=True,
        )

    def _publish(self) -> bool:
        content = self._build()
        if content is None:
            logger.info("No %s card for %s", self.card_type, self.date)
            return False

        file_name = f"ttflab_{self.card_type}_{self.date}.png"
        if not self._webhook_url:
            PREVIEW_FOLDER.mkdir(parents=True, exist_ok=True)
            render_card(content, PREVIEW_FOLDER / file_name)
            logger.warning(
                "DISCORD_CARDS_WEBHOOK_URL not set: card saved to %s, not posted",
                PREVIEW_FOLDER / file_name,
            )
            return False

        # An unreadable history must not look empty: the card would be posted twice
        posted = load_data(DiscordCardsFileName, mode=self.save_mode, strict=True)
        last = self._last_posted(posted)
        if last is not None and not has_changed(last, content):
            logger.info("The %s card of %s has not changed", self.card_type, self.date)
            return False

        with tempfile.TemporaryDirectory() as folder:
            png = pathlib.Path(folder) / file_name
            render_card(content, png)
            message, alt = _message(content, self.date, update=last is not None)
            if not send_card(png, message, alt, self._webhook_url):
                return False
        self._record(content, posted)
        return True

    def run(self) -> bool:
        """Post the card, unless it was already posted and has not changed.

        Returns:
            bool: Whether a card was posted. Errors are logged, never raised.
        """
        try:
            return self._publish()
        except Exception:
            logger.exception("The %s card of %s failed", self.card_type, self.date)
            return False
