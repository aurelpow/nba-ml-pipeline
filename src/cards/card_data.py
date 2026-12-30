"""Content of the TTFLab cards, as the JSON that card_template.html reads.

The builders take the tables as DataFrames and return None when there is
nothing to show. The texts are in French, like the cards.
"""

import datetime
import logging
from zoneinfo import ZoneInfo

import pandas as pd

from common.constants import (
    BILAN_MAX_MISSED,
    BILAN_RANKING_SIZE,
    CARD_HANDLE,
    CARD_IRREGULAR_FROM,
    CARD_MAX_DOUBTFUL,
    CARD_MAX_OUT,
    CARD_OUT_MIN_AVERAGE,
    CARD_RANKING_SIZE,
    CARD_SHORT_NAMES,
    CARD_VOLATILITY_GAMES,
    MEASURE_FANTASY_VOLATILITY,
    MEASURE_PREDICTED_FANTASY_POINTS,
)
from common.raw_columns import (
    aud_modification_date_col,
    fantasy_points_col,
    game_date_col,
    game_date_col_alt,
    game_id_col,
    measure_col,
    minutes_col,
    person_id_col,
    person_id_col_alt,
    player_first_name_col,
    player_last_name_col,
    player_slug_col,
    predictions_col,
    report_time_col,
    status_col,
    team_id_col,
    team_id_col_alt,
)
from common.utils import extract_season, parse_minutes
from src.targets.fantasy_points import compute_fantasy_points

logger = logging.getLogger(__name__)

CARD_TIME_ZONE = ZoneInfo("Europe/Madrid")

_DAYS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
_MONTHS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]


# ----------------------------------------------------------------------
# French texts
# ----------------------------------------------------------------------


def _day_month(date: datetime.date) -> str:
    day = "1er" if date.day == 1 else str(date.day)
    return f"{day} {_MONTHS[date.month - 1]}"


def french_date(date: str) -> str:
    """'2026-12-27' -> 'Dimanche 27 décembre'."""
    parsed = datetime.date.fromisoformat(date)
    return f"{_DAYS[parsed.weekday()]} {_day_month(parsed)}"


def _count(n: int, singular: str, plural: str) -> str:
    return f"{n} {singular if n == 1 else plural}"


def _injury_note(injury_report: pd.DataFrame, date: str) -> str:
    """Line about the time of the injury report, in Madrid time. The day is added
    if the report is not from the day of the card.
    """
    # Reports saved before report_time only have the time we collected them
    for column in (report_time_col, aud_modification_date_col):
        if column not in injury_report.columns:
            continue
        time = pd.to_datetime(injury_report[column], utc=True).max()
        if pd.isna(time):
            continue
        local = time.tz_convert(CARD_TIME_ZONE)
        clock = f"{local.hour} h" + (f" {local.minute:02d}" if local.minute else "")
        day = "" if local.date().isoformat() == date else f"le {_day_month(local)} "
        return f"Blessures relevées {day}à {clock} : vérifie avant de pick."
    return "Vérifie les blessures avant de pick."


# ----------------------------------------------------------------------
# Tables
# ----------------------------------------------------------------------


def _game_ids(ids: pd.Series) -> pd.Series:
    """Game ids on 10 digits: local CSV files lose the leading zeros."""
    return ids.astype(str).str.zfill(10)


def _iso_dates(dates: pd.Series) -> pd.Series:
    return pd.to_datetime(dates).dt.strftime("%Y-%m-%d")


def _team_games(schedule: pd.DataFrame, date: str) -> pd.DataFrame:
    """Games of a date, one row per team, without the postponed ones.

    Args:
        schedule: Schedule table.
        date: YYYY-MM-DD.

    Returns:
        gameId, teamId, team, opp, home and starts_at (UTC).
    """
    games = schedule[
        (_iso_dates(schedule[game_date_col_alt]) == date)
        & (schedule["postponedStatus"] != "Y")
    ]
    sides = []
    for side, other in (("homeTeam", "awayTeam"), ("awayTeam", "homeTeam")):
        sides.append(
            pd.DataFrame(
                {
                    game_id_col: _game_ids(games[game_id_col]),
                    team_id_col_alt: games[f"{side}_teamId"],
                    "team": games[f"{side}_teamTricode"],
                    "opp": games[f"{other}_teamTricode"],
                    "home": side == "homeTeam",
                    "starts_at": pd.to_datetime(games["gameDateTimeUTC"], utc=True),
                }
            )
        )
    return pd.concat(sides, ignore_index=True)


def _player_names(players: pd.DataFrame) -> pd.DataFrame:
    """Full and short names, indexed by person_id. The short name is the last
    name, with an initial if several players share it.
    """
    df = players.drop_duplicates(person_id_col).set_index(person_id_col)
    first = df[player_first_name_col].fillna("").str.strip()
    last = df[player_last_name_col].fillna("").str.strip()
    shared = last.duplicated(keep=False) & (first != "")
    short = last.where(~shared, first.str[:1] + ". " + last)
    short = short.where(~short.index.isin(CARD_SHORT_NAMES), short.index.map(CARD_SHORT_NAMES))
    return pd.DataFrame({"name": (first + " " + last).str.strip(), "short": short})


def _add_names(df: pd.DataFrame, names: pd.DataFrame, slug_col: str) -> pd.DataFrame:
    """Add name and short. A player who left the league is named after the slug."""
    df = df.join(names, on=person_id_col_alt)
    from_slug = df[slug_col].fillna("").str.replace("-", " ").str.title()
    return df.assign(
        name=df["name"].fillna(from_slug), short=df["short"].fillna(from_slug)
    )


def _fantasy_predictions(
    predictions: pd.DataFrame, team_games: pd.DataFrame, names: pd.DataFrame
) -> pd.DataFrame:
    """Fantasy predictions of the given games, highest first.

    Args:
        predictions: Predictions table.
        team_games: Output of _team_games.
        names: Output of _player_names.

    Returns:
        One row per player: pred, volatility, status, team, opp, home, names.
    """
    df = predictions.assign(**{game_id_col: _game_ids(predictions[game_id_col])})
    df = df[df[game_id_col].isin(team_games[game_id_col])]
    keys = [game_id_col, person_id_col_alt]
    df = df.drop_duplicates([*keys, measure_col], keep="last")
    if status_col not in df.columns:
        df = df.assign(**{status_col: None})

    volatility = df.loc[
        df[measure_col] == MEASURE_FANTASY_VOLATILITY, [*keys, predictions_col]
    ].rename(columns={predictions_col: "volatility"})
    ranked = (
        df[df[measure_col] == MEASURE_PREDICTED_FANTASY_POINTS]
        .dropna(subset=[predictions_col])
        .rename(columns={predictions_col: "pred"})
        .merge(volatility, on=keys, how="left")
        .merge(team_games, on=[game_id_col, team_id_col_alt], how="inner")
        .sort_values(["pred", person_id_col_alt], ascending=[False, True])
    )
    # Predictions made before the status column have none
    ranked[status_col] = ranked[status_col].astype(object).fillna("Available")
    return _add_names(ranked, names, player_slug_col)


def _played(box: pd.DataFrame) -> pd.DataFrame:
    """Box scores of the games played (minutes > 0), with the TTFL score."""
    played = box[box[minutes_col].map(parse_minutes) > 0].copy()
    played[game_id_col] = _game_ids(played[game_id_col])
    return compute_fantasy_points(played)


# ----------------------------------------------------------------------
# Predictions card
# ----------------------------------------------------------------------


def _out_players(
    availability: pd.DataFrame, played: pd.DataFrame, team_games: pd.DataFrame
) -> list[int]:
    """Out players of these games worth naming: at least CARD_OUT_MIN_AVERAGE
    TTFL per game this season, best average first.
    """
    out_ids = availability.loc[
        (availability[status_col] == "Out")
        & availability[team_id_col].isin(team_games[team_id_col_alt]),
        person_id_col,
    ]
    season = extract_season(team_games[game_id_col].iloc[0])
    this_season = played[
        played[person_id_col_alt].isin(out_ids)
        & (played[game_id_col].map(extract_season) == season)
    ]
    averages = this_season.groupby(person_id_col_alt)[fantasy_points_col].mean()
    averages = averages[averages >= CARD_OUT_MIN_AVERAGE].sort_values(ascending=False)
    return averages.index[:CARD_MAX_OUT].tolist()


def _relative_volatility(volatility: float, average: float | None) -> float | None:
    """Volatility as a share of the average score: 0.27 for a spread of 15 points
    around an average of 55. None if one of them is unknown.
    """
    if pd.isna(volatility) or average is None or average <= 0:
        return None
    # Not rounded: 39.98% must stay under the 40% threshold
    return float(volatility / average)


def build_predictions_card(
    tables: dict[str, pd.DataFrame], date: str, now: pd.Timestamp
) -> dict | None:
    """Content of the predictions card: the best predictions of the games that
    have not started. Doubtful players are listed apart, never ranked.

    Args:
        tables: predictions, schedule, players, boxscore, availability and
            injury_report.
        date: Day of the games, YYYY-MM-DD.
        now: Current time, with a time zone.

    Returns:
        The content, or None if no game or no prediction is left.
    """
    all_games = _team_games(tables["schedule"], date)
    games = all_games[all_games["starts_at"] > now]
    if games.empty:
        logger.info("No game left to start on %s", date)
        return None

    # The table only holds the last day computed
    availability = tables["availability"]
    if not availability.empty:
        availability = availability[_iso_dates(availability[game_date_col]) == date]

    names = _player_names(tables["players"])
    predictions = _fantasy_predictions(tables["predictions"], games, names)
    if not availability.empty:
        # The status may have changed since the predictions were made
        latest = availability.drop_duplicates(person_id_col, keep="last")
        latest = latest.set_index(person_id_col)[status_col]
        predictions[status_col] = (
            predictions[person_id_col_alt].map(latest).fillna(predictions[status_col])
        )
    doubtful = predictions[predictions[status_col] == "Doubtful"].head(CARD_MAX_DOUBTFUL)
    ranking = predictions[~predictions[status_col].isin(["Out", "Doubtful"])]
    ranking = ranking.head(CARD_RANKING_SIZE)
    if ranking.empty:
        logger.warning("No prediction for the games of %s", date)
        return None

    box = tables["boxscore"]
    played = _played(box[_iso_dates(box[game_date_col]) < date])
    recent = played.sort_values(game_date_col, ascending=False).groupby(person_id_col_alt)
    last5 = recent[fantasy_points_col].apply(lambda scores: [int(s) for s in scores[:5]])

    averages = recent[fantasy_points_col].apply(
        lambda scores: scores[:CARD_VOLATILITY_GAMES].mean()
    )

    out: list[str] = []
    if not availability.empty:
        out_ids = _out_players(availability, played, games)
        out = names["short"].reindex(out_ids).dropna().tolist()

    n_games = games[game_id_col].nunique()
    n_started = all_games[game_id_col].nunique() - n_games
    if n_started:
        count = f"{_count(n_games, 'match', 'matchs')} à venir, " + _count(
            n_started, "déjà commencé", "déjà commencés"
        )
    else:
        count = _count(n_games, "match", "matchs")

    return {
        "type": "pred",
        "title": "Prédictions TTFL",
        "sub": f"{french_date(date)} · {count}",
        "handle": CARD_HANDLE,
        "note": "Irrégulier : plus de risque d’une mauvaise soirée.\n"
        + _injury_note(tables["injury_report"], date),
        "players": [
            {
                "name": row["name"],
                "short": row["short"],
                "team": row["team"],
                "opp": row["opp"],
                "home": bool(row["home"]),
                "pred": round(float(row["pred"]), 1),
                "last5": last5.get(row[person_id_col_alt], []),
                "volatility": _relative_volatility(
                    row["volatility"], averages.get(row[person_id_col_alt])
                ),
                "status": row[status_col],
            }
            for _, row in ranking.iterrows()
        ],
        "out": out,
        "doubtful": [
            {"short": row["short"], "pred": round(float(row["pred"]), 1)}
            for _, row in doubtful.iterrows()
        ],
        "irregular_from": CARD_IRREGULAR_FROM,
    }


# ----------------------------------------------------------------------
# Bilan card
# ----------------------------------------------------------------------


def build_bilan_card(tables: dict[str, pd.DataFrame], date: str) -> dict | None:
    """Content of the bilan card: our top 10 of a night against the real scores.

    The predictions table keeps the last predictions of each game. Doubtful
    players are not in our top 10, but can be in the missed ones.

    Args:
        tables: predictions, schedule, players and boxscore.
        date: Day of the games, YYYY-MM-DD.

    Returns:
        The content, or None without games, predictions, or all the box scores.
    """
    games = _team_games(tables["schedule"], date)
    names = _player_names(tables["players"])
    predictions = _fantasy_predictions(tables["predictions"], games, names)
    picks = predictions[~predictions[status_col].isin(["Out", "Doubtful"])]
    picks = picks.head(BILAN_RANKING_SIZE)
    if picks.empty:
        logger.info("No game or no prediction on %s", date)
        return None

    box = tables["boxscore"]
    actuals = _played(box[_iso_dates(box[game_date_col]) == date])
    missing = set(games[game_id_col]) - set(actuals[game_id_col])
    if missing:
        # Their players would all look absent
        logger.warning(
            "No bilan for %s: no box score for %s", date, ", ".join(sorted(missing))
        )
        return None

    actuals = actuals.sort_values(
        [fantasy_points_col, person_id_col_alt], ascending=[False, True]
    ).drop_duplicates(person_id_col_alt)
    scores = actuals.set_index(person_id_col_alt)[fantasy_points_col]
    # Equal scores share their rank, so a tie for 10th place counts
    real_top = set(scores[scores.rank(method="min", ascending=False) <= BILAN_RANKING_SIZE].index)

    players = []
    for _, row in picks.iterrows():
        pid = row[person_id_col_alt]
        players.append(
            {
                "name": row["name"],
                "team": row["team"],
                "opp": row["opp"],
                "home": bool(row["home"]),
                "pred": round(float(row["pred"]), 1),
                "actual": int(scores[pid]) if pid in scores.index else None,
                "top10": pid in real_top,
            }
        )

    others = actuals[~actuals[person_id_col_alt].isin(picks[person_id_col_alt])]
    others = _add_names(others.head(BILAN_MAX_MISSED), names, "playerSlug")
    pred_by_player = predictions.set_index(person_id_col_alt)["pred"]
    missed = []
    for _, row in others.iterrows():
        pred = pred_by_player.get(row[person_id_col_alt])
        missed.append(
            {
                "short": row["short"],
                "actual": int(row[fantasy_points_col]),
                "pred": None if pred is None else round(float(pred), 1),
            }
        )

    n_picks = len(players)
    played = [p["actual"] for p in players if p["actual"] is not None]
    n_absent = n_picks - len(played)
    # Over all the predicted players who played, like the MAE of post_evaluation
    errors = (scores - pred_by_player).abs().dropna()
    kpis = [
        [
            f"{sum(p['top10'] for p in players)}/{n_picks} ★",
            f"de nos picks dans le vrai top {BILAN_RANKING_SIZE}",
        ],
        [
            f"{sum(played) / len(played):.0f} pts" if played else "–",
            "de moyenne pour nos picks",
        ],
        [
            f"{errors.mean():.1f} pts".replace(".", ",") if len(errors) else "–",
            f"d’erreur en moyenne sur {_count(len(errors), 'joueur', 'joueurs')}",
        ],
    ]

    note = "★ : dans le vrai top 10 de la nuit."
    if n_absent:
        note += " Moyenne hors joueur absent."
    note += "\nÉcart en vert : mieux que prédit. En rouge : moins bien."
    return {
        "type": "bilan",
        "title": "Le bilan de la nuit",
        "sub": f"{french_date(date)} · "
        + _count(games[game_id_col].nunique(), "match", "matchs"),
        "handle": CARD_HANDLE,
        "kpis": kpis,
        "players": players,
        "missed": missed,
        "note": note,
    }
