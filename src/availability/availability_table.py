"""Availability table: one row per player and game date, with the status,
the injury, play_probability and is_available. Players not in the injury
report are Available (0.97). The predictor uses it to skip players unlikely
to play and in the confidence score.
"""

import logging
import datetime
import pandas as pd
from nba_api.stats.static import teams

from common.singleton_meta import SingletonMeta
from common.io_utils import (
    InjuryReportFileName,
    AvailabilityFileName,
    PlayersFileName,
    load_data,
    save_database,
)
from common.constants import (
    AVAILABILITY_PLAY_PROBABILITY,
    AVAILABILITY_DEFAULT_THRESHOLD,
    INJURY_REPORT_ALIASES,
)
from src.availability.injury_normalizer import normalize_report, player_name_key

logger = logging.getLogger(__name__)

# Report team names end with the nickname, without spaces: "LAClippers",
# "PortlandTrailBlazers", "Philadelphia76ers".
_TEAM_NICKNAMES: dict[str, str] = {
    team["nickname"].replace(" ", ""): team["abbreviation"]
    for team in teams.get_teams()
}


def report_team_abbreviation(team: str) -> str | None:
    """Abbreviation of a team name from the injury report, e.g. "LAC" for
    "LAClippers". None if the name is unknown.
    """
    for nickname, abbreviation in _TEAM_NICKNAMES.items():
        if team.endswith(nickname):
            return abbreviation
    return None


def match_report_to_players(
    report: pd.DataFrame, players: pd.DataFrame
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Find the player of each injury report row, by name.

    The team is only used when a name is shared by several players, or listed
    for several teams. A row that still has several candidates is not matched.

    Args:
        report: Output of normalize_report, with player_name_key.
        players: One row per player and name, with player_name_key.

    Returns:
        Tuple of (matched rows with the player columns, unmatched report rows
        with an unmatched_reason).
    """
    report = report.reset_index(drop=True)
    candidates = report.reset_index(names="report_row").merge(
        players, on="player_name_key", how="inner"
    )
    by_name = candidates.groupby("player_name_key")
    shared = (by_name["person_id"].transform("nunique") > 1) | (
        by_name["team"].transform("nunique") > 1
    )
    same_team = (
        candidates["team"].fillna("").map(report_team_abbreviation)
        == candidates["team_abbreviation"]
    )
    candidates = candidates[~shared | same_team]
    n_players = candidates.groupby("report_row")["person_id"].transform("nunique")
    matched = candidates[n_players == 1]

    unmatched = report[~report.index.isin(matched["report_row"])].copy()
    known_name = unmatched["player_name_key"].isin(players["player_name_key"])
    unmatched["unmatched_reason"] = known_name.map(
        {True: "ambiguous name", False: "not in the players table"}
    )
    return matched.drop(columns="report_row"), unmatched


def add_aliases(players: pd.DataFrame) -> pd.DataFrame:
    """Add a row for each player of INJURY_REPORT_ALIASES, with their name in the
    injury report. The name of the players table still matches.

    Args:
        players: One row per player, with player_name_key.

    Returns:
        One row per player and name.
    """
    report_names = players["person_id"].map(INJURY_REPORT_ALIASES).dropna()
    aliases = players.loc[report_names.index].assign(
        player_name_key=report_names.map(player_name_key)
    )
    return pd.concat([players, aliases], ignore_index=True).drop_duplicates(
        ["person_id", "player_name_key"]
    )


def log_unmatched(unmatched: pd.DataFrame) -> None:
    """Log the report rows without a player. They count as Available, so the Out
    and Doubtful ones are listed apart: they may get a prediction by mistake.

    Args:
        unmatched: Second output of match_report_to_players.
    """
    unavailable = unmatched["status"].isin(["Out", "Doubtful"])
    for label, rows in (
        ("Out/Doubtful", unmatched[unavailable]),
        ("other", unmatched[~unavailable]),
    ):
        if rows.empty:
            continue
        names = [
            f"{r.player_name} ({r.status}, {r.unmatched_reason})"
            for r in rows.itertuples()
        ]
        logger.warning(
            "%d %s player(s) of the injury report not matched: %s",
            len(names),
            label,
            ", ".join(names),
        )


class AvailabilityTableBuilder(metaclass=SingletonMeta):
    """Build the availability table from the stored injury report and the
    players.

    Args:
        save_mode (str): "local" or "bq".
        report_date (str): YYYY-MM-DD, today (UTC) by default.
        availability_threshold (float): Minimum play_probability for
            is_available.
    """

    def __init__(
        self,
        save_mode: str = "local",
        report_date: str | None = None,
        availability_threshold: float | None = None,
    ) -> None:
        self.save_mode = save_mode
        if report_date:
            self.report_date = datetime.datetime.strptime(
                report_date, "%Y-%m-%d"
            ).date()
        else:
            self.report_date = datetime.datetime.utcnow().date()

        self.threshold = (
            availability_threshold
            if availability_threshold is not None
            else AVAILABILITY_DEFAULT_THRESHOLD
        )

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def run(self) -> pd.DataFrame:
        """Load, build and save the table.

        Returns:
            The availability table.
        """
        logger.info(f"Building availability table for {self.report_date} …")

        injury_df = load_data(InjuryReportFileName, mode=self.save_mode)
        players_df = load_data(PlayersFileName, mode=self.save_mode)

        availability_df = self._build(injury_df, players_df)

        if availability_df.empty:
            logger.warning("Availability table is empty — nothing to save.")
            return availability_df

        save_database(
            availability_df,
            AvailabilityFileName,
            mode=self.save_mode,
            write_disposition="WRITE_TRUNCATE",
        )
        logger.info(
            f"Availability table saved ({len(availability_df)} rows) "
            f"via mode={self.save_mode}"
        )
        return availability_df

    # ------------------------------------------------------------------
    # Core build logic
    # ------------------------------------------------------------------

    def _build(
        self,
        injury_df: pd.DataFrame,
        players_df: pd.DataFrame,
    ) -> pd.DataFrame:
        """Join the report with the players; players not in the report are Available."""
        if players_df.empty:
            logger.error(
                "Players DataFrame is empty — cannot build availability table."
            )
            return pd.DataFrame()

        # ---- 1. Normalise the raw injury report ----
        if injury_df.empty:
            logger.warning(
                "Injury report is empty — treating all players as Available."
            )
            normalized_injury = pd.DataFrame()
        else:
            normalized_injury = normalize_report(injury_df)

        # ---- 2. Prepare players lookup ----
        # Standardise column names from nba_players_df (lowercase from get_nba_players)
        players_lookup = (
            players_df[
                [
                    "person_id",
                    "player_slug",
                    "team_id",
                    "team_abbreviation",
                    "player_last_name",
                    "player_first_name",
                ]
            ]
            .drop_duplicates(subset=["person_id"])
            .copy()
        )

        # Same "Lastname,Firstname" key as the report
        players_lookup["player_name_key"] = (
            players_lookup["player_last_name"].fillna("")
            + ","
            + players_lookup["player_first_name"].fillna("")
        ).map(player_name_key)

        # ---- 3. Merge injury records onto players ----
        if not normalized_injury.empty:
            normalized_injury["player_name_key"] = normalized_injury[
                "player_name"
            ].map(player_name_key)
            injured_merged, unmatched = match_report_to_players(
                normalized_injury, add_aliases(players_lookup)
            )
            log_unmatched(unmatched)
        else:
            injured_merged = pd.DataFrame()

        # ---- 4. Build the "all players" baseline — every player is Available ----
        default_prob = AVAILABILITY_PLAY_PROBABILITY["Available"]
        all_players_base = players_lookup.copy()
        all_players_base["report_date"] = self.report_date.strftime("%m/%d/%Y")
        all_players_base["matchup"] = ""
        all_players_base["team"] = all_players_base["team_abbreviation"]
        # Use human-readable "First Last" name for healthy baseline rows so
        # formatting is consistent with injured rows (which carry the raw PDF name).
        # player_name_key is kept only as an internal join key.
        if {"player_first_name", "player_last_name"}.issubset(all_players_base.columns):
            all_players_base["player_name"] = (
                all_players_base["player_first_name"].fillna("").astype(str).str.strip()
                + " "
                + all_players_base["player_last_name"]
                .fillna("")
                .astype(str)
                .str.strip()
            ).str.strip()
        else:
            all_players_base["player_name"] = all_players_base["player_name_key"]
        all_players_base["raw_status"] = "Available"
        all_players_base["status"] = "Available"
        all_players_base["reason"] = ""
        all_players_base["play_probability"] = default_prob

        # ---- 5. Override baseline with injury records ----
        if not injured_merged.empty:
            # Players that appear in the injury report
            injured_person_ids = set(injured_merged["person_id"].unique())

            # Keep baseline only for players NOT in the injury report
            clean_players = all_players_base[
                ~all_players_base["person_id"].isin(injured_person_ids)
            ]

            combined = pd.concat(
                [injured_merged, clean_players],
                ignore_index=True,
            )
        else:
            combined = all_players_base

        # ---- 6. Final column selection + is_available flag ----
        combined["game_date"] = pd.to_datetime(self.report_date)
        combined["is_available"] = combined["play_probability"] >= self.threshold

        output_cols = [
            "game_date",
            "matchup",
            "team",
            "team_id",
            "person_id",
            "player_slug",
            "player_name",
            "raw_status",
            "status",
            "reason",
            "play_probability",
            "is_available",
        ]

        # Keep only columns that exist
        output_cols = [c for c in output_cols if c in combined.columns]
        result = combined[output_cols].reset_index(drop=True)

        logger.info(
            f"Availability summary — "
            f"Available: {result['is_available'].sum()} | "
            f"Unavailable: {(~result['is_available']).sum()} | "
            f"Total: {len(result)}"
        )
        return result
