import pandas as pd

from nba_api.stats.endpoints import scheduleleaguev2
from nba_api.stats.library.parameters import LeagueID
from common.singleton_meta import SingletonMeta
from common.io_utils import ScheduleFileName, save_database
from common.constants import nba_api_timeout
from common.utils import build_proxy_url, call_nba_api_with_retry


class ScheduleData(metaclass=SingletonMeta):
    """Collect the schedule of a season."""

    def __init__(self, 
                 current_season: str, save_mode: str,
                proxy_user: str | None = None, 
                proxy_pass: str | None = None) -> None: 
        """Args:
            current_season (str): Season, e.g. "2026-27".
            save_mode (str): 'local' or 'bq'.
            proxy_user (str, optional): Proxy user name.
            proxy_pass (str, optional): Proxy password.
        """
        self.current_season: str = current_season
        self.SAVE_MODE: str = save_mode
        self.proxy: str | None = build_proxy_url(proxy_user, proxy_pass) if proxy_user and proxy_pass else None
        print(f"[PROXY] schedule → {'enabled' if self.proxy else 'disabled (no creds)'}")

    
    def get_schedule_from_api(self) -> pd.DataFrame:
        """Fetch the season's schedule from the NBA API.

        Returns:
            pd.DataFrame: The schedule.
        """
        # Use the ScheduleLeagueV2 endpoint – wrapped with transient-error retry
        scheduleleaguev2_df: pd.DataFrame = call_nba_api_with_retry(
            lambda: scheduleleaguev2.ScheduleLeagueV2(
                league_id=LeagueID.nba,
                season=self.current_season,
                proxy=self.proxy,
                timeout=nba_api_timeout,
            ).get_data_frames()[0],
            max_retries=5,  # the whole run stops if the schedule fails
        )
        return scheduleleaguev2_df
    
    @staticmethod
    def transform_data( df: pd.DataFrame) -> pd.DataFrame:
        """Keep the useful schedule columns and parse the dates.

        Args:
            df (pd.DataFrame): Output of get_schedule_from_api.

        Returns:
            pd.DataFrame: The schedule.
        """
        # First, only keep relevant columns
        relevant_columns = [
            "seasonYear",
            "gameDate",
            "gameId",
            "gameStatus",
            "gameStatusText",
            "gameDateTimeUTC",
            "gameLabel",
            "gameSubLabel",
            "seriesGameNumber",
            "seriesText",
            "postponedStatus",
            "gameSubtype",
            "isNeutral",
            "arenaName",
            "arenaState", 
            "arenaCity",
            "homeTeam_teamId",
            "homeTeam_teamTricode",
            "awayTeam_teamId",
            "awayTeam_teamTricode",
            "nationalBroadcasters_0_broadcasterDisplay"
        ]

        # Filter the DataFrame with columns defined above 
        df_filtered: pd.DataFrame = df[relevant_columns].copy() 

        # Transform date columns to datetime
        df_filtered["gameDate"] = pd.to_datetime(df_filtered["gameDate"])
        df_filtered["gameDateTimeUTC"] = pd.to_datetime(df_filtered["gameDateTimeUTC"])
        
        return df_filtered

    def run(self):
        """Collect and save the schedule."""
        # Get the schedule data from the NBA API 
        schedule_df: pd.DataFrame = self.get_schedule_from_api()

        # Transform the data
        schedule_df_filtered: pd.DataFrame = self.transform_data(schedule_df)
        # Save the schedule data 
        save_database(df=schedule_df_filtered,
                    table_name=ScheduleFileName,
                    mode=self.SAVE_MODE,
                    write_disposition="WRITE_TRUNCATE", 
                    autodetect_schema=True 
                    )