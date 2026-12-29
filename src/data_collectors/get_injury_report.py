"""Collect the official NBA injury report (PDF) of a date.

Saved columns: report_date (MM/DD/YYYY), matchup ("MIL@BOS"), team
("MilwaukeeBucks"), player_name ("Lastname,Firstname"), status, reason,
report_time (when the NBA published the report, UTC).
"""

import re
import datetime
import logging
import requests
import pdfplumber
import pandas as pd
from io import BytesIO
from zoneinfo import ZoneInfo

from common.singleton_meta import SingletonMeta
from common.io_utils import InjuryReportFileName, save_database
from common.raw_columns import report_time_col

logger = logging.getLogger(__name__)

# Hours tried in order from earliest to latest.  The loop stops as soon as a
# URL stops returning HTTP 200, so we always pick the freshest published file.
_HOURS_TO_TRY = [
    "02_00AM",
    "04_00AM",
    "06_00AM",
    "08_00AM",
    "10_00AM",
    "11_00AM",
    "12_00PM",
    "01_00PM",
    "02_00PM",
    "03_00PM",
    "04_00PM",
    "05_00PM",
    "06_00PM",
    "08_00PM",
]

_PDF_BASE_URL = (
    "https://ak-static.cms.nba.com/referee/injury/Injury-Report_{date}_{hour}.pdf"
)

# The time in the file name is New York time
_REPORT_TIME_ZONE = ZoneInfo("America/New_York")


def report_time_from_url(pdf_url: str) -> pd.Timestamp:
    """Publication time of a report, from its file name.

    Args:
        pdf_url: e.g. ".../Injury-Report_2026-12-29_06_00AM.pdf".

    Returns:
        pd.Timestamp: UTC time, e.g. 2026-12-29 11:00 for the example above.
    """
    stamp = pdf_url.rsplit("Injury-Report_", 1)[1].removesuffix(".pdf")
    local_time = datetime.datetime.strptime(stamp, "%Y-%m-%d_%I_%M%p")
    return pd.Timestamp(local_time, tz=_REPORT_TIME_ZONE).tz_convert("UTC")


class InjuryReportCollector(metaclass=SingletonMeta):
    """Download the official injury report PDF of a date, parse it and save it.

    Args:
        report_date (str | None): YYYY-MM-DD, today (UTC) by default.
        save_mode (str): "local" or "bq".
    """

    def __init__(
        self,
        save_mode: str = "local",
        report_date: str | None = None,
    ) -> None:
        self.save_mode = save_mode
        if report_date:
            self.report_date = datetime.datetime.strptime(
                report_date, "%Y-%m-%d"
            ).date()
        else:
            self.report_date = datetime.datetime.utcnow().date()

    # ------------------------------------------------------------------
    # PDF resolution
    # ------------------------------------------------------------------

    def _resolve_pdf_url(self) -> str:
        """URL of the day's latest report: the last hour whose PDF exists. The NBA
        updates the report during the day.
        """
        date_str = self.report_date.strftime("%Y-%m-%d")
        last_valid: str | None = None

        for hour in _HOURS_TO_TRY:
            url = _PDF_BASE_URL.format(date=date_str, hour=hour)
            try:
                resp = requests.head(url, timeout=10)
                if resp.status_code == 200:
                    last_valid = url
                else:
                    break  # stop at the first hour that has no file yet
            except requests.RequestException as exc:
                logger.debug(f"HEAD request failed for {url}: {exc}")
                break

        if last_valid is None:
            raise FileNotFoundError(
                f"No injury report PDF found for {date_str}. "
                "The report may not yet have been published."
            )
        return last_valid

    # ------------------------------------------------------------------
    # PDF parsing
    # ------------------------------------------------------------------

    def _parse_pdf(self, pdf_url: str) -> pd.DataFrame:
        """Download the PDF and parse it into records.

        The text is flat: date, time, matchup, team, player, status and reason can
        share a line, team names have no spaces ("MilwaukeeBucks"), reasons often
        span several lines, and teams that have not filed show "NOTYETSUBMITTED".
        Page headers and footers are removed first.
        """
        response = requests.get(pdf_url, timeout=30)
        response.raise_for_status()
        pdf_content = BytesIO(response.content)

        today_str = self.report_date.strftime("%m/%d/%Y")

        # ------------------------------------------------------------------
        # Compiled patterns
        # ------------------------------------------------------------------

        # Full date+time+matchup line, e.g.:
        #   "03/30/2025 03:30(ET) LAC@CLE LAClippers BaldwinJr.,Patrick Out ..."
        date_matchup_pat = re.compile(
            r"^(\d{2}/\d{2}/\d{4})\s+\d{1,2}:\d{2}\(ET\)\s+([A-Z]{2,4}@[A-Z]{2,4})"
        )

        # Time-only+matchup line (same day, new game), e.g.:
        #   "06:00(ET) POR@NYK PortlandTrailBlazers Ayton,Deandre Out ..."
        time_matchup_pat = re.compile(r"^\d{1,2}:\d{2}\(ET\)\s+([A-Z]{2,4}@[A-Z]{2,4})")

        # Bare matchup line — no date or time prefix, appears after page breaks
        # when pdfplumber merges the time token into the previous page's last line.
        # e.g. "PHX@CHA PhoenixSuns Coffey,Amir Out ..."
        #      "MIN@PHI MinnesotaTimberwolves NOTYETSUBMITTED"
        bare_matchup_pat = re.compile(r"^([A-Z]{2,4}@[A-Z]{2,4})(?:\s|$)")

        # CamelCase team name token: alphabetic, length > 5, mixed case.
        # Examples: "LAClippers", "ClevelandCavaliers", "PortlandTrailBlazers",
        #           "OKCThunder", "MilwaukeeBucks"
        # NOTE: we also require the NEXT token to be a player or NOTYETSUBMITTED
        # so that single-word reason continuations ("Management", "Tendinopathy")
        # are not misidentified as team names.

        # Player token: "Lastname,Firstname" or "LastnameJr.,Firstname" etc.
        player_pat = re.compile(r"^[^,\s]+,[^\s]+$")

        # Lines to strip entirely
        skip_pat = re.compile(r"^(Injury Report:|GameDate\s+GameTime|Page\d+of\d+$)")

        # ------------------------------------------------------------------
        # Helpers
        # ------------------------------------------------------------------

        def _is_player(token: str) -> bool:
            return bool(player_pat.match(token))

        def _looks_like_team_token(token: str) -> bool:
            """True for a team name token, e.g. 'Philadelphia76ers'."""
            return (
                bool(re.match(r"^[A-Za-z0-9]+$", token))
                and len(token) > 5
                and any(c.isupper() for c in token)
                and any(c.islower() for c in token)
            )

        def _is_team_line_start(parts: list[str]) -> bool:
            """True if a line starts with a team: a team token followed by a player or
            NOTYETSUBMITTED. The check on the next token keeps one-word reasons
            ("Management") from being read as teams.
            """
            if len(parts) < 2:
                return False
            if not _looks_like_team_token(parts[0]):
                return False
            return _is_player(parts[1]) or parts[1] == "NOTYETSUBMITTED"

        def _consume_matchup_line(parts: list[str], matchup: str) -> None:
            """After the matchup, read the team and the player, status and reason that
            may follow on the same line.
            """
            nonlocal current_matchup, current_team, current_record
            current_matchup = matchup

            # Find position of the matchup token and advance past it
            # (parts may still contain the time/date tokens at index 0,1 …)
            for i, p in enumerate(parts):
                if p == matchup:
                    remaining = parts[i + 1 :]
                    break
            else:
                remaining = []

            # Optional team name immediately after matchup token
            if remaining and _looks_like_team_token(remaining[0]):
                current_team = remaining[0]
                remaining = remaining[1:]

            # Optional "NOTYETSUBMITTED" — no player data
            if remaining and remaining[0] == "NOTYETSUBMITTED":
                return

            # Optional player record on the same line
            if remaining and _is_player(remaining[0]):
                current_record = _make_record(remaining)
                if current_record:
                    records.append(current_record)

        def _make_record(parts: list[str]) -> dict | None:
            if len(parts) < 2:
                return None
            return {
                "report_date": date_part,
                "matchup": current_matchup or "",
                "team": current_team or "",
                "player_name": parts[0],
                "status": parts[1],
                "reason": " ".join(parts[2:]) if len(parts) > 2 else "",
            }

        # ------------------------------------------------------------------
        # Main parse loop
        # ------------------------------------------------------------------

        records: list[dict] = []
        current_matchup: str | None = None
        current_team: str | None = None
        current_record: dict | None = None
        date_part: str = today_str

        with pdfplumber.open(pdf_content) as pdf:
            for page in pdf.pages:
                raw_text = page.extract_text()
                if not raw_text:
                    continue

                for line in raw_text.split("\n"):
                    line = line.strip()
                    if not line:
                        continue

                    # 1. Strip header / footer lines unconditionally
                    if skip_pat.match(line):
                        continue

                    parts = line.split()

                    # 2. Date + matchup line
                    #    "MM/DD/YYYY HH:MM(ET) LAC@CLE ..."
                    m = date_matchup_pat.match(line)
                    if m:
                        date_part = m.group(1)
                        matchup_token = m.group(2)
                        # Skip records for dates other than today
                        if date_part != today_str:
                            # Still parse — multi-day reports include next-day
                            # games; we keep them but tag with their own date.
                            pass
                        _consume_matchup_line(parts, matchup_token)
                        continue

                    # 3. Time-only + matchup line (same date, new game)
                    #    "06:00(ET) POR@NYK PortlandTrailBlazers ..."
                    m = time_matchup_pat.match(line)
                    if m:
                        matchup_token = m.group(1)
                        _consume_matchup_line(parts, matchup_token)
                        continue

                    # 3b. Bare matchup line — no date/time prefix (page-break artifact)
                    #     "PHX@CHA PhoenixSuns Coffey,Amir Out ..."
                    #     "MIN@PHI MinnesotaTimberwolves NOTYETSUBMITTED"
                    m = bare_matchup_pat.match(line)
                    if m:
                        matchup_token = m.group(1)
                        _consume_matchup_line(parts, matchup_token)
                        continue

                    # We need an active matchup context from here on
                    if current_matchup is None:
                        continue

                    # 4. Team name line (possibly followed by player or NOTYETSUBMITTED)
                    #    "ClevelandCavaliers Bates,Emoni Out GLeague-Two-Way"
                    #    "CharlotteHornets NOTYETSUBMITTED"
                    if _is_team_line_start(parts):
                        current_team = parts[0]
                        remaining = parts[1:]

                        if not remaining or remaining[0] == "NOTYETSUBMITTED":
                            current_record = None
                            continue

                        if _is_player(remaining[0]):
                            current_record = _make_record(remaining)
                            if current_record:
                                records.append(current_record)
                        # else: unexpected token after team name — treat as
                        # continuation of previous reason (should not happen)
                        continue

                    # 5. Player line: "Lastname,Firstname Status [Reason...]"
                    if _is_player(parts[0]):
                        current_record = _make_record(parts)
                        if current_record:
                            records.append(current_record)
                        continue

                    # 6. Continuation: append to most-recent player's reason
                    if records:
                        records[-1]["reason"] = (
                            records[-1]["reason"] + " " + line
                        ).strip()
                        # Keep current_record in sync
                        if current_record is not None:
                            current_record["reason"] = records[-1]["reason"]

        return (
            pd.DataFrame(records)
            if records
            else pd.DataFrame(
                columns=[
                    "report_date",
                    "matchup",
                    "team",
                    "player_name",
                    "status",
                    "reason",
                ]
            )
        )

    def run(self) -> pd.DataFrame:
        """Download, parse and save the report. Returns it as a DataFrame."""
        logger.info(f"Fetching injury report for {self.report_date} …")
        pdf_url = self._resolve_pdf_url()
        logger.info(f"Latest PDF URL: {pdf_url}")

        df = self._parse_pdf(pdf_url)
        if df.empty:
            logger.warning("No injury records parsed — nothing to save.")
            return df

        df[report_time_col] = report_time_from_url(pdf_url)
        save_database(
            df,
            InjuryReportFileName,
            mode=self.save_mode,
            write_disposition="WRITE_TRUNCATE",
        )
        logger.info(f"Injury report saved ({len(df)} rows) via mode={self.save_mode}")
        return df
