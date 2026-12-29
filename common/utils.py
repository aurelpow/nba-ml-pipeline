"""Helpers: NBA API calls with retries and proxy, minutes parsing."""

import time
import json
import logging
import pandas as pd
import numpy as np
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from urllib.parse import quote

logger = logging.getLogger(__name__)

PROXY_HOST = "gate.decodo.com:10001"

# Transient HTTP status codes that warrant a retry
_RETRY_STATUS = frozenset([500, 502, 503, 504, 522, 524])


def build_proxy_url(proxy_user: str, proxy_pass: str) -> str | None:
    """Proxy URL from the credentials, None if one is missing."""
    if not proxy_user or not proxy_pass:
        return None
    return (
        f"http://{quote(proxy_user, safe='')}:{quote(proxy_pass, safe='')}@{PROXY_HOST}"
    )


def get_retry_session(proxy_url: str | None = None) -> requests.Session:
    """requests session with retries (3 attempts, 2-4-8 s backoff, on 5xx, 522
    and 524) and the optional proxy.
    """
    session = requests.Session()
    retry = Retry(
        total=3,
        backoff_factor=2,  # waits 2 s, 4 s, 8 s between retries
        status_forcelist=list(_RETRY_STATUS),
        allowed_methods=["GET"],
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    if proxy_url:
        session.proxies = {"http": proxy_url, "https": proxy_url}
    return session


def call_nba_api_with_retry(
    fn, *args, max_retries: int = 3, backoff: float = 2.0, **kwargs
):
    """Call fn, a function wrapping an nba_api endpoint, and retry on proxy errors
    and timeouts.

        df = call_nba_api_with_retry(
            lambda: SomeEndpoint(param=value, proxy=proxy_url, timeout=60).get_data_frames()[0]
        )
    """
    last_exc: Exception | None = None
    for attempt in range(1, max_retries + 1):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            last_exc = exc
            err_str = str(exc)
            # Only retry on transient network / proxy errors
            transient = any(
                kw in err_str
                for kw in (
                    "522",
                    "524",
                    "ProxyError",
                    "ReadTimeoutError",
                    "ConnectionError",
                    "RemoteDisconnected",
                    "Read timed out",
                )
            )
            # An empty or non-JSON body (the API sometimes answers a blocked
            # request this way) fails in json.loads with JSONDecodeError.
            transient = transient or isinstance(exc, json.JSONDecodeError)
            if not transient or attempt == max_retries:
                logger.error("[retry] Non-retryable or max retries reached: %s", exc)
                raise
            wait = backoff**attempt
            logger.warning(
                "[retry] Attempt %d/%d failed (%s). Retrying in %.0fs...",
                attempt,
                max_retries,
                exc.__class__.__name__,
                wait,
            )
            time.sleep(wait)
    if last_exc is not None:
        raise last_exc
    raise RuntimeError("Retry loop exited without returning or raising")


# Function to extract season from game_id
def extract_season(game_id):
    """Season of a game id, e.g. 2023 for the 2023-24 season.

    Args:
        game_id (str or int): Game id.

    Returns:
        int: Season.
    """
    try:
        if pd.isnull(game_id):
            return np.nan
        if len(str(game_id)) == 8:
            gid = str(game_id)[1:3]
            return int(gid) + 2000

        if game_id.startswith("00"):
            gid = game_id[3:5]
            return int(gid) + 2000
    except Exception:
        return np.nan


# Function to transform minutes from string to float
def parse_minutes(val):
    """Convert 'MM:SS' or 'H:MM:SS' to minutes. Empty or missing values give 0.

    Args:
        val (str or float): Minutes.

    Returns:
        float: Minutes.
    """
    if pd.isna(val) or val == "":
        return 0.0
    try:
        parts = str(val).split(":")
        if len(parts) == 2:  # MM:SS
            m, s = map(int, parts)
            return m + s / 60
        elif len(parts) == 3:  # H:MM:SS
            h, m, s = map(int, parts)
            return h * 60 + m + s / 60
        else:
            return float(val)  # already numeric
    except Exception:
        return 0.0  # fallback if unexpected format


def boxscore_schedule(schedule_df: pd.DataFrame) -> pd.DataFrame:
    """Games whose box scores are collected: regular season, playoffs and NBA Cup
    final. The first 3 digits of the gameId give the type.

    Args:
        schedule_df (pd.DataFrame): Schedule table.

    Returns:
        pd.DataFrame: One row per game, with the column names of the box scores.
    """
    game_id = schedule_df["gameId"].astype(str).str.zfill(10)
    games_df = schedule_df.assign(
        gameId=game_id,
        is_regular_season=game_id.str.startswith("002"),
        is_playoffs=game_id.str.startswith("004"),
        is_cup_final=game_id.str.startswith("006"),
    )
    flags = ["is_regular_season", "is_playoffs", "is_cup_final"]
    games_df = games_df[games_df[flags].any(axis=1)]

    columns = {
        "gameId": "game_id",
        "gameDate": "game_date",
        "homeTeam_teamId": "home_team_id",
        "homeTeam_teamTricode": "home_team_tricode",
        "awayTeam_teamId": "visitor_team_id",
        "awayTeam_teamTricode": "visitor_team_tricode",
        "gameStatus": "game_status",
        "gameStatusText": "game_status_text",
    }
    return games_df.rename(columns=columns)[[*columns.values(), *flags]]
