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
    "already hurt when he was picked up counts for nobody.\n\n"
    "A drafted player who misses the **start of the season** counts for the team that "
    "drafted him if he opened the season on his NFL team's active roster, so the injury "
    "came late and was a surprise. A player who opened on injured reserve or PUP was known "
    "to be hurt at the draft and does not count.\n\n"
    "**Points lost** compares the best possible lineup if those players had been healthy "
    "(each at his season average) with the best lineup without them. A bench player or a "
    "**waiver pickup** at replacement level steps in, so a hurt backup costs nothing and a "
    "hurt star costs the gap to whoever replaces him."
)
with st.expander("How points lost are calculated"):
    st.markdown(
        "For every team and week:\n"
        "1. Take the players who count as out for this team that week.\n"
        "2. Take the rest of that week's roster, but only the players who **actually played** "
        "(nobody on bye, hurt or inactive), plus waiver pickups at replacement level.\n"
        "3. Value every player at his **season average of real points per game played** in "
        "this league's scoring. No projections are used, and not the points of that one "
        "week. The game a player got hurt in (his last game before each absence) is left out "
        "of his average, because he often left it early. If he has only one other game, "
        "that game counts twice and the hurt game once, so one game is not his whole "
        "average.\n"
        "4. Build the best lineup from step 2 **plus** the injured players, and the best "
        "lineup from step 2 alone. The difference is the points lost.\n\n"
        "So the loss is the gap between the injured player and whoever takes his lineup "
        "spot: a bench player, or a waiver pickup if the bench is empty at that position. "
        "A player counts as out from the first game he misses hurt until he plays again "
        "(byes excluded)."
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

DRAFT_HELP = ("Draft capital lost: pick value × games missed. A pick is worth 100 for the first "
              "overall and halves every 3 rounds (round 4 = 50, round 7 = 25, round 13 = 6); in "
              "an auction it is the share of the highest price. Undrafted players cost 0.")

# -- Season overview --------------------------------------------------------------------
st.subheader("Season overview")
st.dataframe(
    summary[["team", "injuries", "games", "still_out", "pts_lost", "worst_week", "draft_cost"]],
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
        "draft_cost": st.column_config.NumberColumn("Draft cost", format="%.0f", help=DRAFT_HELP),
    },
)

# -- Draft cost curve -------------------------------------------------------------------
picks = sorted(data.draft.items(), key=lambda kv: kv[1]["pick_no"])
if picks and not any(d["price"] is not None for _, d in picks):
    with st.expander("How draft cost is calculated"):
        st.markdown(
            "**Draft cost = pick value × games missed.** The pick value falls smoothly with "
            "every single pick, not in steps per round: the first overall pick is worth 100 "
            "and the value halves every 3 rounds. Undrafted players are worth 0."
        )
        first_of_round = [d for _, d in picks if round(d["pick"] % 1 * 100) == 1]
        curve = go.Figure(go.Scatter(
            x=[d["pick_no"] for _, d in picks], y=[d["value"] for _, d in picks],
            customdata=[[f"{d['pick']:.2f}", data.player(pid)["name"]] for pid, d in picks],
            mode="lines", line=dict(color=theme.HIGHLIGHT, width=2),
            hovertemplate="Pick %{customdata[0]} · %{customdata[1]}<br>value %{y:.0f}"
                          "<extra></extra>",
        ))
        curve.update_layout(
            height=280, showlegend=False, hovermode="x",
            xaxis=dict(title="Draft round", tickvals=[d["pick_no"] for d in first_of_round],
                       ticktext=[str(d["round"]) for d in first_of_round]),
            yaxis=dict(title="Pick value", range=[0, 105]),
        )
        st.plotly_chart(curve, width="stretch")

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


# Teams in the order of the overview, each team's costliest injuries first
team_order = {team: i for i, team in enumerate(summary.team)}
table = rows.assign(_team=rows.team.map(team_order)).sort_values(
    ["_team", "pts_lost", "games"], ascending=[True, False, False]).assign(
    missed=lambda d: [f"W{a}" if a == b else f"W{a}–W{b}"
                      for a, b in zip(d.first_missed, d.last_missed)],
    status=lambda d: [status(s) for s in d.itertuples()],
    hurt=lambda d: [f"W{int(w)}" if pd.notna(w) else "Preseason" for w in d.hurt_week],
)
drafted = "price" if rows.price.notna().any() else "pick"  # auction leagues show the price
st.dataframe(
    table[(["team"] if rid is None else [])
          + ["name", "pos", "nfl_team", drafted, "injury", "hurt", "missed", "games", "status",
             "avg", "pts_lost", "draft_cost"]],
    hide_index=True, width="stretch",
    column_config={
        "team": "Team", "name": "Player", "pos": "Pos", "nfl_team": "NFL",
        "pick": st.column_config.NumberColumn(
            "Pick", format="%.2f",
            help="Where he went in this league's draft: round.pick (3.07 = round 3, pick 7). "
                 "Empty = not drafted (waiver pickup)."),
        "price": st.column_config.NumberColumn(
            "Price", format="$%d", help="Auction price in this league's draft. Empty = not "
                                        "drafted (waiver pickup)."),
        "injury": "Injury",
        "hurt": st.column_config.TextColumn(
            "Hurt", help="The last game he played before the absence; the team that had him "
                         "then is charged. Preseason = out before his first game; charged "
                         "to the team that drafted him"),
        "missed": st.column_config.TextColumn(
            "Missed", help="First to last week he was out"),
        "games": st.column_config.NumberColumn(
            "Games", help="Games missed from the first one he missed hurt until he played "
                          "again (byes excluded), in weeks this team had a matchup"),
        "status": st.column_config.TextColumn(
            "Status", help="\"Off roster\" = dropped or traded that week; the injury still "
                           "counts for this team"),
        "avg": st.column_config.NumberColumn("Avg pts", format="%.1f",
                                             help="Season average per game played, without "
                                                  "the games he got hurt in"),
        "pts_lost": st.column_config.NumberColumn(
            "Pts lost", format="%.1f",
            help="Lineup points lost if only this player had been missing. With several "
                 "players out at once the team total can differ from the sum."),
        "draft_cost": st.column_config.NumberColumn("Draft cost", format="%.0f", help=DRAFT_HELP),
    },
)
st.caption(
    "Injury history: nflverse (weekly rosters and injury reports). A player's value is his "
    "season average, so someone hurt in the first weeks is valued on very few games. Rosters "
    "are known per week, not per day: a player added on Tuesday and hurt in practice the same "
    "week looks like he was picked up hurt and is not counted."
)
