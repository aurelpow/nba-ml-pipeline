"""Turn injury report statuses into a play probability, and player names into a
join key.

Out 0.02, Doubtful 0.15, Questionable 0.50, Probable 0.85, Available 0.97
(AVAILABILITY_PLAY_PROBABILITY). Unknown statuses count as Questionable.
"""

import re
import unicodedata
import pandas as pd
from common.constants import (
    AVAILABILITY_STATUS_MAP,
    AVAILABILITY_PLAY_PROBABILITY,
)


# Letters that NFKD does not split into a base letter and an accent
_LETTERS = str.maketrans(
    {"đ": "d", "ð": "d", "ł": "l", "ø": "o", "ı": "i",
     "ß": "ss", "æ": "ae", "œ": "oe", "þ": "th"}
)


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------


def player_name_key(name: str) -> str:
    """Join key of a "Lastname,Firstname" name. Used for the injury report and
    for the players table, which write the same name differently: "Doncic,Luka"
    and "Dončić,Luka", "PorterJr.,Kevin" and "Porter Jr.,Kevin".

    Only letters, digits and the last comma are kept, without accents and in
    lower case. The report sometimes writes "Udeh,Jr.,Ernest".

    Args:
        name: Name, last name first, with a comma in between.

    Returns:
        The key, e.g. "doncic,luka" or "porterjr,kevin".
    """
    text = unicodedata.normalize("NFKD", name).lower().translate(_LETTERS)
    last, _, first = text.rpartition(",")
    return ",".join("".join(filter(str.isalnum, part)) for part in (last, first))


def normalize_status(raw_status: str) -> str:
    """Map a status from the PDF to Out, Doubtful, Questionable, Probable or
    Available: exact match first, then the patterns of
    AVAILABILITY_STATUS_MAP. Unknown values give Questionable.

    Args:
        raw_status: Status from the PDF, e.g. "OUT" or "GTD".

    Returns:
        The status.
    """
    if not isinstance(raw_status, str) or not raw_status.strip():
        return "Questionable"

    cleaned = raw_status.strip().upper()

    # Direct key lookup first (fastest path)
    if cleaned in AVAILABILITY_STATUS_MAP:
        return AVAILABILITY_STATUS_MAP[cleaned]

    # Substring / pattern matching
    for pattern, canonical in AVAILABILITY_STATUS_MAP.items():
        if re.search(pattern, cleaned):
            return canonical

    return "Questionable"


def play_probability(canonical_status: str) -> float:
    """Probability that a player with this status plays the next game.

    Args:
        canonical_status: Output of normalize_status.

    Returns:
        float between 0 and 1.
    """
    return AVAILABILITY_PLAY_PROBABILITY.get(canonical_status, 0.50)


# ---------------------------------------------------------------------------
# DataFrame-level transform
# ---------------------------------------------------------------------------


def normalize_report(df: pd.DataFrame) -> pd.DataFrame:
    """Add the status and play probability to an injury report. The original
    status is kept in raw_status.

    Args:
        df: Output of InjuryReportCollector.

    Returns:
        The report with status, raw_status and play_probability.
    """
    if df.empty:
        return df.copy()

    out = df.copy()

    # Preserve original string
    out["raw_status"] = out["status"].astype(str)

    # Canonical status
    out["status"] = out["raw_status"].apply(normalize_status)

    # Play probability
    out["play_probability"] = out["status"].apply(play_probability)

    return out
