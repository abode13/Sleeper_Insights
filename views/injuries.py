import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from sleeper import injuries, stats, theme

data = st.session_state["data"]
st.title("Injury luck")
st.markdown(
    "How hard did injuries hit each team? An injury counts for the team that **had the "
    "player when he got hurt** (in the last game he played), and keeps counting for every "
    "game he misses until he plays again, **even if the team drops him**. A player who was "
    "already hurt when he was picked up, or hurt before his first game of the season, counts "
    "for nobody.\n\n"
    "**Points lost** compares the best possible lineup if those players had been healthy "
    "(each at his season average) with the best lineup without them. A bench player or a "
    "**waiver pickup** at replacement level steps in, so a hurt backup costs nothing and a "
    "hurt star costs the gap to whoever replaces him."
)
if not data.has_nfl_stats:
    st.info("This page needs Sleeper's NFL player stats, which are unavailable right now.")
    st.stop()

avail = injuries.availability(data.season)
if avail.empty:
    st.caption("⚠️ NFL injury history (nflverse) couldn't be loaded. Every game a player "
               "missed is treated as an injury, including suspensions and healthy scratches.")

has_playoffs = data.current_week - 1 > data.last_regular_week
regular_only = has_playoffs and not st.toggle("Include playoff weeks", value=True)
stints, weekly = stats.injury_luck(data, avail, regular_only=regular_only)
if weekly.empty:
    st.info("No completed weeks yet.")
    st.stop()
summary = stats.injury_summary(stints, weekly)

# -- Season overview --------------------------------------------------------------------
st.subheader("Season overview")
st.dataframe(
    summary[["team", "injuries", "games", "still_out", "pts_lost", "worst_week"]],
    hide_index=True, width="stretch", height=35 * (len(summary) + 1) + 3,
    column_config={
        "team": "Team",
        "injuries": st.column_config.NumberColumn(
            "Injuries", help="Players who got hurt while on this team (one per absence)"),
        "games": st.column_config.NumberColumn(
            "Games missed", help="Games those players missed in weeks this team had a matchup"),
        "still_out": st.column_config.NumberColumn(
            "Still out", help="Of those injuries, how many had not returned by the last week"),
        "pts_lost": st.column_config.NumberColumn(
            "Pts lost", format="%.1f",
            help="Lineup points lost: best lineup with the injured players healthy − without"),
        "worst_week": st.column_config.NumberColumn(
            "Worst week", format="%.1f", help="Most points lost to injuries in a single week"),
    },
)

# -- Heatmap: team x week ---------------------------------------------------------------
st.subheader("Points lost by week")
grid = weekly.pivot_table(index="team", columns="week", values="impact", aggfunc="sum")
grid = grid.reindex(summary.team)
counts = weekly.pivot_table(index="team", columns="week", values="out_count",
                            aggfunc="sum").reindex(index=grid.index, columns=grid.columns)
steps = ["#f0efec"] + theme.SEQUENTIAL  # no loss = neutral, then light to dark
fig = go.Figure(go.Heatmap(
    z=grid.to_numpy(), x=[f"W{w}" for w in grid.columns], y=grid.index,
    customdata=counts.to_numpy(),
    colorscale=[[i / (len(steps) - 1), c] for i, c in enumerate(steps)],
    zmin=0, zmax=max(grid.max().max(), 1), xgap=2, ygap=2,
    colorbar=dict(title="Pts lost", thickness=12),
    hovertemplate="<b>%{y}</b><br>%{x}: %{z:.1f} pts lost, %{customdata:.0f} out"
                  "<extra></extra>",
))
if has_playoffs and not regular_only:
    regular_weeks = [w for w in grid.columns if w <= data.last_regular_week]
    fig.add_vline(x=len(regular_weeks) - 0.5, line=dict(color=theme.INK_2, width=2, dash="dot"))
    fig.add_annotation(x=len(regular_weeks) - 0.5, y=1.02, yref="paper", text="playoffs →",
                       showarrow=False, xanchor="left", font=dict(color=theme.MUTED, size=11))
fig.update_layout(height=max(320, 34 * len(grid) + 100), yaxis=dict(autorange="reversed"))
st.plotly_chart(fig, width="stretch")

# -- Injury list ------------------------------------------------------------------------
st.subheader("Who got hurt?")
names = data.names
rid = st.selectbox("Team", [None] + list(names), key="injury_team",
                   format_func=lambda r: "All teams" if r is None else names[r])
rows = stints if rid is None else stints[stints.roster_id == rid]
if rows.empty:
    st.caption("No injuries.")
    st.stop()


def status(s) -> str:
    text = "Still out" if s.ongoing else "Back"
    if pd.notna(s.left_week):
        text += f" · off roster W{int(s.left_week)}"
    return text


table = rows.sort_values(["pts_lost", "games"], ascending=False).assign(
    missed=lambda d: [f"W{a}" if a == b else f"W{a}–W{b}"
                      for a, b in zip(d.first_missed, d.last_missed)],
    status=lambda d: [status(s) for s in d.itertuples()],
    hurt=lambda d: "W" + d.hurt_week.astype(int).astype(str),
)
st.dataframe(
    table[(["team"] if rid is None else [])
          + ["name", "pos", "nfl_team", "injury", "hurt", "missed", "games", "status", "avg",
             "pts_lost"]],
    hide_index=True, width="stretch",
    column_config={
        "team": "Team", "name": "Player", "pos": "Pos", "nfl_team": "NFL",
        "injury": "Injury",
        "hurt": st.column_config.TextColumn(
            "Hurt", help="The last game he played before the absence; the team that had him "
                         "then is charged"),
        "missed": "Missed",
        "games": st.column_config.NumberColumn(
            "Games", help="Games missed hurt (byes, suspensions and healthy scratches excluded)"),
        "status": st.column_config.TextColumn(
            "Status", help="\"Off roster\" = dropped or traded that week; the injury still "
                           "counts for this team"),
        "avg": st.column_config.NumberColumn("Avg pts", format="%.1f",
                                             help="Season average per game played"),
        "pts_lost": st.column_config.NumberColumn(
            "Pts lost", format="%.1f",
            help="Lineup points lost if only this player had been missing. With several "
                 "players out at once the team total can differ from the sum."),
    },
)
st.caption(
    "Injury history: nflverse (weekly rosters and injury reports). A player's value is his "
    "season average, so someone hurt in the first weeks is valued on very few games. Rosters "
    "are known per week, not per day: a player added on Tuesday and hurt in practice the same "
    "week looks like he was picked up hurt and is not counted."
)
