"""NFL injury history from nflverse: who was on injured reserve or the injury report, per week.

Sleeper's player database only has today's injury status, so past weeks come from two
nflverse files: the weekly rosters (roster status, incl. Sleeper ids) and the weekly
injury reports (game status and body part).
"""

import pandas as pd
import streamlit as st

from sleeper.schedule import TEAM_ALIASES

RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"
ROSTERS = RELEASES + "/weekly_rosters/roster_weekly_{season}.csv"
REPORTS = RELEASES + "/injuries/injuries_{season}.csv"

# Reserve list codes that mean "hurt" -> label. Other reserve codes (suspended, retired,
# did not report, ...) are not injuries.
INJURY_RESERVE = {"R01": "IR", "R48": "IR", "R04": "PUP", "R05": "NFI", "R27": "NFI"}
# Game statuses on the injury report. Only looked at for players who then did not play.
REPORT_STATUSES = {"Out", "Doubtful", "Questionable"}

COLUMNS = ["player_id", "week", "team", "status", "code", "report_status", "injury", "hurt",
           "label"]


@st.cache_data(ttl=21600, show_spinner="Loading NFL injury history…")
def availability(season: int) -> pd.DataFrame:
    """One row per NFL player and regular-season week he was on a roster.

    player_id (Sleeper), week, team (Sleeper abbreviation), status, code, report_status,
    injury (body part), hurt (on an injury reserve list or the injury report) and label
    (body part, else IR/PUP/NFI). Empty if nflverse is unavailable; callers must cope.
    """
    try:
        df = pd.read_csv(ROSTERS.format(season=season), low_memory=False, usecols=[
            "team", "status", "status_description_abbr", "gsis_id", "sleeper_id", "week",
            "game_type"])
    except Exception:
        return pd.DataFrame(columns=COLUMNS)
    df = df[(df.game_type == "REG") & df.sleeper_id.notna()].copy()
    df["player_id"] = df.sleeper_id.astype(int).astype(str)
    df["team"] = df.team.replace(TEAM_ALIASES)
    df = df.rename(columns={"status_description_abbr": "code"})
    df = df.drop_duplicates(["player_id", "week"], keep="last")

    try:
        rep = pd.read_csv(REPORTS.format(season=season), usecols=[
            "game_type", "week", "gsis_id", "report_primary_injury", "report_status"])
        rep = rep[rep.game_type == "REG"].drop(columns="game_type")
        rep = rep.rename(columns={"report_primary_injury": "injury"})
        df = df.merge(rep.drop_duplicates(["gsis_id", "week"]), on=["gsis_id", "week"],
                      how="left")
    except Exception:  # roster status alone still finds every IR stint
        df["report_status"] = None
        df["injury"] = None

    not_injury = df.injury.fillna("").str.startswith("Not injury related")
    df.loc[not_injury, "injury"] = None
    reserve = df.code.where(df.status == "RES").map(INJURY_RESERVE)
    df["hurt"] = reserve.notna() | (df.report_status.isin(REPORT_STATUSES) & ~not_injury)
    df["label"] = df.injury.fillna(reserve)
    return df[COLUMNS].reset_index(drop=True)
