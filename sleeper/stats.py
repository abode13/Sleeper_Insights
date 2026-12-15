"""League statistics built on top of LeagueData."""

import pandas as pd

from sleeper import schedule, statcols
from sleeper.model import LeagueData

# Lineup slot -> positions that may fill it
SLOT_ELIGIBILITY = {
    "FLEX": {"RB", "WR", "TE"},
    "WRRB_FLEX": {"WR", "RB"},
    "REC_FLEX": {"WR", "TE"},
    "SUPER_FLEX": {"QB", "RB", "WR", "TE"},
    "IDP_FLEX": {"DL", "LB", "DB", "DE", "DT", "CB", "S"},
    "DL": {"DL", "DE", "DT"},
    "DB": {"DB", "CB", "S"},
}
NON_STARTING_SLOTS = {"BN", "IR", "TAXI"}


# ---------------------------------------------------------------- standings

def standings(data: LeagueData) -> pd.DataFrame:
    tw = data.team_weeks
    tw = tw[tw.final & tw.regular]
    division_of = dict(zip(data.teams.roster_id, data.teams.division))
    rows = []
    for t in data.teams.itertuples():
        g = tw[tw.roster_id == t.roster_id]
        w, l, ties = (g.result == "W").sum(), (g.result == "L").sum(), (g.result == "T").sum()
        mw = int(g.beat_median.sum())
        ml = len(g) - mw
        in_div = g[g.opp_roster_id.map(division_of) == t.division] if t.division else g.iloc[:0]
        rows.append({
            "roster_id": t.roster_id,
            "avatar": t.avatar,
            "team": t.team,
            "owner": t.owner,
            "division": t.division,
            "W": int(w), "L": int(l), "T": int(ties),
            "Div W": int((in_div.result == "W").sum()), "Div L": int((in_div.result == "L").sum()),
            "Med W": mw, "Med L": ml,
            "PF": g.points.sum(),
            "PA": g.opp_points.sum(),
            "Avg PF": g.points.mean() if len(g) else 0.0,
            "Avg PA": g.opp_points.mean() if len(g) else 0.0,
            "Med PF": g.points.median() if len(g) else 0.0,
            "Med PA": g.opp_points.median() if len(g) else 0.0,
        })
    df = pd.DataFrame(rows)
    if data.median_game:
        df["Tot W"], df["Tot L"] = df.W + df["Med W"], df.L + df["Med L"]
    else:
        df["Tot W"], df["Tot L"] = df.W, df.L
    df = df.merge(all_play(data), on="roster_id", how="left")
    df["Luck"] = df.W - df["Exp W"]
    # Sleeper's tiebreakers: record, then points for, then points against (higher wins)
    df["_record"] = df["Tot W"] + 0.5 * df["T"]
    df = df.sort_values(["_record", "PF", "PA"], ascending=False).drop(columns="_record")
    df = df.reset_index(drop=True)
    df.insert(0, "Rank", range(1, len(df) + 1))
    return df


def playoff_picture(data: LeagueData, table: pd.DataFrame) -> tuple[pd.DataFrame, list]:
    """Seeds if the season ended today, following Sleeper's rules.

    With divisions, every division leader qualifies and takes the top seeds; the remaining
    spots go to the best other teams. `table` must be sorted like `standings()`.

    Returns (seeded table incl. non-qualifiers, first-round pairings as (seed, seed|None)).
    """
    n = min(data.playoff_teams, len(table))
    df = table.copy()
    if data.divisions and df.division.notna().any():
        leaders = df.groupby("division", sort=False).head(1)
        leaders = leaders.head(n)  # more divisions than spots: best leaders only
        others = df.drop(leaders.index)
        seeded = pd.concat([leaders, others.head(n - len(leaders))])
        df["Status"] = "Out"
        df.loc[others.head(n - len(leaders)).index, "Status"] = "Wildcard"
        df.loc[leaders.index, "Status"] = "Division leader"
    else:
        seeded = df.head(n)
        df["Status"] = "Out"
        df.loc[seeded.index, "Status"] = "In"
    df["Seed"] = float("nan")
    df.loc[seeded.index, "Seed"] = range(1, len(seeded) + 1)

    # Bracket: pad to the next power of two; top seeds fill the gaps with byes
    size = 1
    while size < n:
        size *= 2
    byes = size - n
    df.loc[df.Seed.notna() & (df.Seed <= byes), "Status"] += " · bye"
    pairs = [(s, None) for s in range(1, byes + 1)]
    rest = list(range(byes + 1, n + 1))
    while len(rest) >= 2:
        pairs.append((rest.pop(0), rest.pop()))

    # Games behind the last playoff spot (for teams outside)
    if n:
        cut = df.loc[df.Seed == n].iloc[0]
        cut_w, cut_l = cut["Tot W"], cut["Tot L"]
        df["GB"] = ((cut_w - df["Tot W"]) + (df["Tot L"] - cut_l)) / 2
        df.loc[df.Seed.notna(), "GB"] = float("nan")
    seeded_first = pd.concat([df[df.Seed.notna()].sort_values("Seed"), df[df.Seed.isna()]])
    return seeded_first.reset_index(drop=True), pairs


def all_play(data: LeagueData) -> pd.DataFrame:
    """Record if every team played every other team each week; expected H2H wins."""
    tw = data.team_weeks
    tw = tw[tw.final & tw.regular]
    rows = []
    for week, g in tw.groupby("week"):
        n = len(g) - 1
        for r in g.itertuples():
            beat = (g.points < r.points).sum() + 0.5 * ((g.points == r.points).sum() - 1)
            rows.append({"roster_id": r.roster_id, "ap_w": beat, "ap_l": n - beat,
                         "exp_w": beat / n if n else 0})
    if not rows:
        return pd.DataFrame(columns=["roster_id", "AP W", "AP L", "AP %", "Exp W"])
    ap = pd.DataFrame(rows).groupby("roster_id").sum().reset_index()
    ap["AP %"] = ap.ap_w / (ap.ap_w + ap.ap_l)
    return ap.rename(columns={"ap_w": "AP W", "ap_l": "AP L", "exp_w": "Exp W"})


# ---------------------------------------------------------------- lineups

def starting_slots(data: LeagueData) -> list[str]:
    slots = [s for s in data.roster_positions if s not in NON_STARTING_SLOTS]
    # Fill the most restrictive slots first so greedy picks stay close to optimal
    return sorted(slots, key=lambda s: len(SLOT_ELIGIBILITY.get(s, {s})))


def optimal_lineup(candidates: list[tuple[str, list[str], float]], slots: list[str]):
    """Greedy best lineup. candidates: (player_id, eligible positions, value).

    Returns (total, chosen player ids).
    """
    pool = sorted(candidates, key=lambda c: c[2], reverse=True)
    used, total = set(), 0.0
    for slot in slots:
        allowed = SLOT_ELIGIBILITY.get(slot, {slot})
        for pid, positions, value in pool:
            if pid not in used and allowed.intersection(positions):
                used.add(pid)
                total += value
                break
    return total, used


def lineup_efficiency(data: LeagueData) -> pd.DataFrame:
    """Actual vs. optimal points per team-week (based on that week's actual player points)."""
    slots = starting_slots(data)
    rows = []
    for (week, rid), g in data.player_weeks.groupby(["week", "roster_id"]):
        cands = [(p, data.player(p)["fantasy_positions"], pts)
                 for p, pts in zip(g.player_id, g.points)]
        best, _ = optimal_lineup(cands, slots)
        actual = g.loc[g.is_starter, "points"].sum()
        rows.append({
            "week": week, "roster_id": rid, "actual": actual, "optimal": best,
            "left_on_bench": best - actual, "bench_points": g.loc[~g.is_starter, "points"].sum(),
        })
    df = pd.DataFrame(rows, columns=["week", "roster_id", "actual", "optimal",
                                     "left_on_bench", "bench_points"])
    df["efficiency"] = df.actual / df.optimal.where(df.optimal > 0)
    return df


# ---------------------------------------------------------------- players

def player_values(data: LeagueData) -> pd.Series:
    """Average points per game this season, in league scoring.

    Uses every NFL game the player actually played (Sleeper's weekly stats). Fallback
    when those stats are unavailable: weeks on a league roster, with 0-point weeks
    treated as missed games.
    """
    if data.has_nfl_stats:
        ps = data.player_stats
        ps = ps[ps.played & (ps.week < data.current_week)]
        return ps.groupby("player_id").points.mean()
    pw = data.player_weeks
    pw = pw[(pw.week < data.current_week) & (pw.points != 0)]
    return pw.groupby("player_id").points.mean()


def games_played(data: LeagueData) -> pd.Series:
    """NFL games played per player this season (empty without Sleeper's weekly stats)."""
    ps = data.player_stats
    if not data.has_nfl_stats:
        return pd.Series(dtype=int)
    return ps[ps.played & (ps.week < data.current_week)].groupby("player_id").size()


def player_season_stats(data: LeagueData, keys: list[str], per_game: bool) -> pd.DataFrame:
    """NFL stat lines per player over the completed weeks (games actually played)."""
    ps = data.player_stats
    ps = ps[ps.played & (ps.week < data.current_week)]
    g = ps.groupby("player_id")
    out = pd.DataFrame(index=g.size().index)
    games = g.size()
    for k in keys:
        if k in statcols.SEASON_MAX:
            out[k] = g[k].max()
        elif per_game or k in statcols.ALWAYS_PER_GAME:
            out[k] = g[k].sum() / games
        else:
            out[k] = g[k].sum()
    return out


def player_weekly_detail(data: LeagueData, pid: str) -> pd.DataFrame:
    """One player's weeks: league points, whether he played, fantasy team, NFL stats."""
    pos = data.player(pid)["pos"]
    keys = statcols.BY_POSITION.get(pos, statcols.MIXED)
    weeks = range(1, data.current_week if data.current_week < 99 else 19)
    df = pd.DataFrame({"week": list(weeks)})
    pw = data.player_weeks[data.player_weeks.player_id == pid].set_index("week")
    df["fantasy_team"] = df.week.map(pw.roster_id).map(data.names)
    df["started"] = df.week.map(pw.is_starter)
    if data.has_nfl_stats:
        ps = data.player_stats[data.player_stats.player_id == pid].set_index("week")
        # Plus every other stat this league scores that the player actually recorded
        extra = [k for k in data.scoring if k not in keys and k in ps and ps[k].any()]
        keys = keys + sorted(extra, key=lambda k: (k not in statcols.SCORED_LABELS,
                                                   list(statcols.SCORED_LABELS).index(k)
                                                   if k in statcols.SCORED_LABELS else 0, k))
        df["played"] = df.week.map(ps.played).fillna(False).astype(bool)
        df["points"] = df.week.map(ps.points)
        for k in keys:
            df[k] = df.week.map(ps[k])
        df.loc[~df.played, ["points"] + keys] = float("nan")
    else:
        df["played"] = df.week.map(pw.points).fillna(0) != 0
        df["points"] = df.week.map(pw.points)
    # NFL opponent and result (uses the player's current NFL team)
    team = data.player(pid)["team"]
    games = schedule.team_games(data.season)
    bye = data.byes.get(team)
    df["opponent"] = [games.get((team, w), {}).get("opponent", "") for w in df.week]
    df["result"] = [games.get((team, w), {}).get("result", "") for w in df.week]
    df.loc[df.week == bye, "opponent"] = "Bye"
    did_not_play = ~df.played & (df.week != bye)
    df.loc[did_not_play, "result"] = ("DNP · " + df.loc[did_not_play, "result"]).str.rstrip(" ·")
    return df


def player_summary(data: LeagueData, include_free_agents: bool = False) -> pd.DataFrame:
    """One row per player: everyone on a roster now or earlier this season, plus (optionally)
    every other NFL player who has played this season."""
    pw = data.player_weeks[data.player_weeks.week < data.current_week]
    started = pw[pw.is_starter]
    owner_now = {pid: rid for rid, pids in data.current_rosters.items() for pid in pids}
    ids = set(pw.player_id) | set(owner_now)
    ps = data.player_stats
    if data.has_nfl_stats:
        ps = ps[ps.played & (ps.week < data.current_week)]
        if include_free_agents:
            ids |= {p for p in ps.player_id.unique()
                    if data.player(p)["pos"] in statcols.BY_POSITION}

    df = pd.DataFrame({"player_id": sorted(ids)})
    info = df.player_id.map(data.player)
    df["name"] = info.map(lambda i: i["name"])
    df["pos"] = info.map(lambda i: i["pos"])
    df["nfl_team"] = info.map(lambda i: i["team"])
    df["roster_total"] = df.player_id.map(pw.groupby("player_id").points.sum()).fillna(0)
    if data.has_nfl_stats:
        # Whole season from NFL stats: every game played, not just weeks on a league roster
        df["total"] = df.player_id.map(ps.groupby("player_id").points.sum()).fillna(0)
        df["games"] = df.player_id.map(ps.groupby("player_id").size()).fillna(0).astype(int)
    else:
        df["total"] = df.roster_total
        nonzero = pw[pw.points != 0].groupby("player_id").size()
        df["games"] = df.player_id.map(nonzero).fillna(0).astype(int)
    df["avg"] = df.total / df.games.where(df.games > 0)
    df["started"] = df.player_id.map(started.groupby("player_id").size()).fillna(0).astype(int)
    df["started_pts"] = df.player_id.map(started.groupby("player_id").points.sum()).fillna(0)
    # Fantasy team that has the player now; everyone else is a free agent
    df["roster_id"] = df.player_id.map(owner_now)
    df["fantasy_team"] = df.roster_id.map(data.names).fillna("Free agent")
    return df.sort_values(["avg", "total"], ascending=False, na_position="last").reset_index(
        drop=True)


# ---------------------------------------------------------------- bye luck

REPLACEMENT_TOP_N = 5  # waiver value = median of the N best available free agents
REPLACEMENT_QUANTILE = 0.25  # fallback: this quantile of rostered players
UNAVAILABLE = {"IR", "Out", "PUP", "Sus", "DNR", "NA", "COV"}


def replacement_values(data: LeagueData, values: pd.Series | None = None) -> dict[str, float]:
    """Value of a realistic waiver-wire pickup per position (points per game).

    With Sleeper's weekly stats: the median of the best few healthy free agents who have
    played at least half the weeks so far (median, so one hot streak doesn't set it). Without them (fallback): the bottom quarter of
    currently rostered players, since free agents have no data then.
    """
    if values is None:
        values = player_values(data)
    rostered = {p for pids in data.current_rosters.values() for p in pids}
    by_pos: dict[str, list[float]] = {}
    for p in rostered:
        v = values.get(p)
        if v is not None and v > 0:
            by_pos.setdefault(data.player(p)["pos"], []).append(float(v))
    fallback = {pos: float(pd.Series(v).quantile(REPLACEMENT_QUANTILE))
                for pos, v in sorted(by_pos.items())}
    if not data.has_nfl_stats:
        return fallback

    gp = games_played(data)
    weeks_done = int(data.player_stats.week[data.player_stats.week < data.current_week].nunique())
    min_games = max(1, (weeks_done + 1) // 2)
    free_agents: dict[str, list[float]] = {}
    for p, v in values.items():
        info = data.player(p)
        if (p in rostered or not info.get("team") or gp.get(p, 0) < min_games
                or info.get("injury_status") in UNAVAILABLE):
            continue
        free_agents.setdefault(info["pos"], []).append(float(v))
    result = {}
    for pos in fallback:
        best = sorted(free_agents.get(pos, []), reverse=True)[:REPLACEMENT_TOP_N]
        result[pos] = float(pd.Series(best).median()) if best else fallback[pos]
    return result


def bye_luck(data: LeagueData) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Bye-week impact per team-week, for played and remaining regular-season weeks.

    Impact = best lineup with all players − best lineup without the players on bye,
    using each player's season average as their value. Both lineups may also use a
    waiver pickup at replacement level, so a team with no backup only loses the gap
    between its starter and the best waiver option.

    Returns (per team-week table, per player detail of who was on bye).
    """
    values = player_values(data)
    slots = starting_slots(data)
    repl = replacement_values(data, values)
    # Enough virtual waiver players per position to fill every slot if needed
    waiver = [(f"waiver:{pos}:{i}", [pos], v) for pos, v in repl.items()
              for i in range(len(slots))]

    def roster(week, rid):
        if week < data.current_week:
            return data.week_rosters.get((week, rid), [])
        return data.current_rosters.get(rid, [])

    cache = {}

    def impact(week, rid):
        key = (week, rid)
        if key not in cache:
            pids = roster(week, rid)
            on_bye = [p for p in pids if data.byes.get(data.player(p)["team"]) == week]
            cands = [(p, data.player(p)["fantasy_positions"], float(values.get(p, 0.0)))
                     for p in pids] + waiver
            full, starters = optimal_lineup(cands, slots)
            without, _ = optimal_lineup([c for c in cands if c[0] not in on_bye], slots)
            bye_starters = [p for p in on_bye if p in starters]
            cache[key] = {
                "count": len(on_bye),
                "value": sum(float(values.get(p, 0.0)) for p in on_bye),
                "impact": full - without,
                "players": on_bye,
                # For the breakdown: starters lost, and the loss if only waivers could fill in
                "starters": len(bye_starters),
                "starter_value": sum(float(values.get(p, 0.0)) for p in bye_starters),
                "no_bench": sum(max(float(values.get(p, 0.0))
                                    - repl.get(data.player(p)["pos"], 0.0), 0.0)
                                for p in bye_starters),
            }
        return cache[key]

    rows, detail = [], []
    for s in data.schedule.itertuples():
        if s.opp_roster_id is None or pd.isna(s.opp_roster_id):
            continue
        opp = int(s.opp_roster_id)
        own, other = impact(s.week, s.roster_id), impact(s.week, opp)
        rows.append({
            "week": s.week,
            "roster_id": s.roster_id,
            "opp_roster_id": opp,
            "played": s.week < data.current_week,
            "own_count": own["count"], "own_value": own["value"], "own_impact": own["impact"],
            "opp_count": other["count"], "opp_value": other["value"],
            "opp_impact": other["impact"],
            "net": other["impact"] - own["impact"],
            "own_starters": own["starters"], "own_starter_value": own["starter_value"],
            "own_no_bench": own["no_bench"],
        })
    for (week, rid), v in cache.items():
        for p in v["players"]:
            info = data.player(p)
            detail.append({"week": week, "roster_id": rid, "player_id": p, "name": info["name"],
                           "pos": info["pos"], "nfl_team": info["team"],
                           "avg": float(values.get(p, 0.0))})

    weekly = pd.DataFrame(rows, columns=[
        "week", "roster_id", "opp_roster_id", "played", "own_count", "own_value", "own_impact",
        "opp_count", "opp_value", "opp_impact", "net",
        "own_starters", "own_starter_value", "own_no_bench"])
    weekly["team"] = weekly.roster_id.map(data.names)
    weekly["opponent"] = weekly.opp_roster_id.map(data.names)
    detail = pd.DataFrame(detail, columns=["week", "roster_id", "player_id", "name", "pos",
                                           "nfl_team", "avg"])
    return weekly, detail


def bye_luck_summary(weekly: pd.DataFrame) -> pd.DataFrame:
    """Per team totals, split into played and remaining weeks."""
    cols = ["own_count", "own_value", "own_impact", "opp_count", "opp_value", "opp_impact", "net"]
    parts = []
    for played, label in ((True, "played"), (False, "remaining")):
        g = weekly[weekly.played == played].groupby(["roster_id", "team"])[cols].sum()
        parts.append(g.add_prefix(f"{label}_"))
    return pd.concat(parts, axis=1).fillna(0).reset_index()

def bye_breakdown(weekly: pd.DataFrame) -> pd.DataFrame:
    """Why each team loses what it does to its own byes (whole regular season).

    loss without bench = starters on bye replaced by waiver players only;
    bench saved = how much the team's own backups cut that down.
    """
    g = weekly.groupby(["roster_id", "team"]).agg(
        starters=("own_starters", "sum"),
        worst_week=("own_starters", "max"),
        starter_value=("own_starter_value", "sum"),
        no_bench=("own_no_bench", "sum"),
        lost=("own_impact", "sum"),
    ).reset_index()
    g["bench_saved"] = g.no_bench - g.lost
    return g.sort_values("lost", ascending=False).reset_index(drop=True)


# ---------------------------------------------------------------- injury luck

STINT_COLUMNS = ["roster_id", "team", "player_id", "name", "pos", "nfl_team", "injury",
                 "hurt_week", "first_missed", "last_missed", "games", "ongoing", "left_week",
                 "avg", "pts_lost", "pick", "pick_no", "price", "draft_value", "draft_cost"]
INJURY_WEEK_COLUMNS = ["week", "roster_id", "team", "regular", "out_count", "out_value",
                       "impact"]


def injury_luck(data: LeagueData, avail: pd.DataFrame,
                regular_only: bool = False) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Injuries per fantasy team: stints, games missed and lineup points lost.

    `avail` is `injuries.availability(season)`. A stint runs from the first game a player
    misses hurt until he plays again or is a healthy scratch; every game in between counts
    as missed (byes excluded), whatever list he is on by then. It is charged to the team
    that had him in the last game he played before it, and stays with that team even if he
    is dropped. So a player picked up already hurt is charged to nobody. A player who is
    out before his first game of the season (`hurt_week` empty) is charged to the team
    that drafted him only if the injury came late, see `preseason_owner`.

    Points lost per team-week = best lineup if the charged players had been healthy − best
    lineup without them. Everyone is valued at his season average of actual points per
    game played (no projections), leaving out the games he got hurt in (the last game
    before each absence): he often left those early, which would understate him, most of
    all after an early season-ending injury. They are only left out if at least two other
    games remain; with one other game, that game counts twice instead. Both lineups draw from the roster players who
    actually played that week plus replacement-level waiver pickups (as in `bye_luck`).

    Without nflverse data for a player, every missed game counts as an injury.

    Returns (one row per stint, one row per team-week).
    """
    last_week = min(data.current_week, 19) - 1
    if regular_only:
        last_week = min(last_week, data.last_regular_week)
    empty = (pd.DataFrame(columns=STINT_COLUMNS), pd.DataFrame(columns=INJURY_WEEK_COLUMNS))
    if not data.has_nfl_stats or last_week < 1:
        return empty

    owner = {(week, p): rid for (week, rid), pids in data.week_rosters.items()
             if week <= last_week for p in pids}
    roster_weeks = sorted({week for week, _ in owner})
    if not roster_weeks:
        return empty
    ps = data.player_stats[data.player_stats.played]
    played = set(zip(ps.week, ps.player_id))
    games = schedule.team_games(data.season)
    rostered = sorted({p for _, p in owner})
    avail = avail[avail.player_id.isin(rostered)]
    nfl = {(r.player_id, r.week): r for r in avail.itertuples()}
    known = set(avail.player_id)
    nfl_weeks = int(avail.week.max()) if len(avail) else 0

    def state(pid, week):
        if (week, pid) in played:
            return "played"
        info = data.player(pid)
        if info["pos"] == "DEF":
            return "other"
        row = nfl.get((pid, week))
        team = row.team if row is not None else info["team"]
        if not team:
            return "other"
        no_game = (team, week) not in games if games else data.byes.get(team) == week
        if no_game:
            return "bye"
        if pid not in known or week > nfl_weeks:
            return "hurt"  # no injury data: a missed game is the best guess
        if row is not None and row.hurt:
            return "hurt"
        # Active and not on the injury report: a healthy scratch, so he is back
        return "healthy" if row is not None and row.status == "ACT" else "other"

    def preseason_owner(pid, first_missed):
        """Team charged when he is out before his first game of the season: the team that
        drafted him and still had him in week 1, but only if he opened the season on his
        NFL team's active roster. Then the injury came late and was a surprise; a player
        who opens on IR or PUP was known to be hurt at the draft."""
        row = nfl.get((pid, 1))
        rid = data.draft.get(pid, {}).get("roster_id")
        if first_missed != 1 or row is None or row.status == "RES" or rid is None:
            return None
        return rid if owner.get((1, pid)) == rid else None

    # -- stints ------------------------------------------------------------------------
    stints = []  # dicts: pid, rid, hurt_week, weeks (missed, with a fantasy matchup), ongoing
    hurt_games = set()  # (player_id, week) of the last game before every absence
    for pid in rostered:
        run, last_played = None, None
        for week in list(range(1, last_week + 1)) + [None]:
            s = state(pid, week) if week else "end"
            if s == "hurt" or (s == "other" and run):
                # Once he is out hurt, every game counts until he is back: the status in
                # between is not always an injury one (e.g. IR, then another reserve list)
                run = run or {"pid": pid, "hurt_week": last_played, "weeks": []}
                run["weeks"].append(week)
            elif s in ("played", "healthy", "end"):  # byes neither count nor end it
                if run:
                    if run["hurt_week"]:
                        hurt_games.add((pid, run["hurt_week"]))
                    rid = (owner.get((run["hurt_week"], pid)) if run["hurt_week"]
                           else preseason_owner(pid, run["weeks"][0]))
                    weeks = [w for w in run["weeks"] if (w, rid) in data.week_rosters]
                    if rid is not None and weeks:
                        stints.append({**run, "rid": rid, "weeks": weeks,
                                       "ongoing": s == "end"})
                run = None
                if s == "played":
                    last_played = week

    # -- lineup points lost ------------------------------------------------------------
    values = player_values(data).copy()
    if hurt_games:
        # Average without the games he got hurt in, if at least two other games remain.
        # With one other game, that game counts twice and the hurt games once, so a single
        # game does not become the whole average. With none, the plain average stays.
        done = ps[ps.week < data.current_week]
        hurt = pd.MultiIndex.from_arrays([done.player_id, done.week]).isin(list(hurt_games))
        other = done[~hurt].groupby("player_id").points.agg(["sum", "size"])
        for pid, h in done[hurt].groupby("player_id").points.agg(["sum", "size"]).iterrows():
            n = int(other["size"].get(pid, 0))
            if n >= 2:
                values[pid] = other["sum"][pid] / n
            elif n == 1:
                values[pid] = (2 * other["sum"][pid] + h["sum"]) / (2 + h["size"])
    slots = starting_slots(data)
    repl = replacement_values(data, values)
    waiver = [(f"waiver:{pos}:{i}", [pos], v) for pos, v in repl.items()
              for i in range(len(slots))]
    out_by: dict[tuple, list[str]] = {}
    for s in stints:
        for week in s["weeks"]:
            out_by.setdefault((week, s["rid"]), []).append(s["pid"])

    def cand(pid):
        return pid, data.player(pid)["fantasy_positions"], float(values.get(pid, 0.0))

    lost = {}  # (week, rid, pid) -> points lost if only this player were missing
    week_rows = []
    for (week, rid), pids in sorted(data.week_rosters.items()):
        if week > last_week:
            continue
        out = out_by.get((week, rid), [])
        impact = 0.0
        if out:
            healthy = [cand(p) for p in pids if (week, p) in played and p not in out] + waiver
            full, _ = optimal_lineup(healthy + [cand(p) for p in out], slots)
            impact = full - optimal_lineup(healthy, slots)[0]
            for p in out:
                rest = [cand(q) for q in out if q != p]
                lost[(week, rid, p)] = full - optimal_lineup(healthy + rest, slots)[0]
        week_rows.append({
            "week": week, "roster_id": rid, "team": data.team_name(rid),
            "regular": week <= data.last_regular_week, "out_count": len(out),
            "out_value": sum(float(values.get(p, 0.0)) for p in out), "impact": impact,
        })

    stint_rows = []
    for s in stints:
        pid, rid, weeks = s["pid"], s["rid"], s["weeks"]
        info = data.player(pid)
        labels = [nfl[(pid, w)].label for w in weeks
                  if (pid, w) in nfl and isinstance(nfl[(pid, w)].label, str)]
        left = [w for w in roster_weeks
                if w > (s["hurt_week"] or 0) and owner.get((w, pid)) != rid]
        if not left and data.current_week < 99 and pid not in data.current_rosters.get(rid, []):
            left = [data.current_week]
        stint_rows.append({
            "roster_id": rid, "team": data.team_name(rid), "player_id": pid,
            "name": info["name"], "pos": info["pos"], "nfl_team": info["team"],
            # Body part from the injury report if there was one, else IR / PUP
            "injury": next((x for x in labels if x not in ("IR", "PUP", "NFI")),
                           labels[0] if labels else None),
            "hurt_week": s["hurt_week"], "first_missed": weeks[0], "last_missed": weeks[-1],
            "games": len(weeks), "ongoing": s["ongoing"],
            "left_week": left[0] if left else None,
            "avg": float(values.get(pid, 0.0)),
            "pts_lost": sum(lost.get((w, rid, pid), 0.0) for w in weeks),
            # League draft: round.pick (3.07), overall pick, auction price; empty = undrafted
            **{k: data.draft.get(pid, {}).get(k) for k in ("pick", "pick_no", "price")},
            # Draft capital lost: the pick's value (0-100, undrafted = 0) per game missed
            "draft_value": data.draft.get(pid, {}).get("value", 0.0),
            "draft_cost": data.draft.get(pid, {}).get("value", 0.0) * len(weeks),
        })
    stint_df = pd.DataFrame(stint_rows, columns=STINT_COLUMNS)
    for col in ("pick", "pick_no", "price"):
        stint_df[col] = pd.to_numeric(stint_df[col])
    return stint_df, pd.DataFrame(week_rows, columns=INJURY_WEEK_COLUMNS)


def injury_summary(stints: pd.DataFrame, weekly: pd.DataFrame) -> pd.DataFrame:
    """Per team: injuries, games missed, players still out, lineup points lost and draft
    capital lost (pick value x games missed)."""
    df = weekly.groupby(["roster_id", "team"]).agg(
        pts_lost=("impact", "sum"), worst_week=("impact", "max")).reset_index()
    g = stints.groupby("roster_id")
    df["injuries"] = df.roster_id.map(g.size()).fillna(0).astype(int)
    df["games"] = df.roster_id.map(g.games.sum()).fillna(0).astype(int)
    df["still_out"] = df.roster_id.map(g.ongoing.sum()).fillna(0).astype(int)
    df["draft_cost"] = df.roster_id.map(g.draft_cost.sum()).fillna(0.0).astype(float)
    return df.sort_values(["pts_lost", "games"], ascending=False).reset_index(drop=True)


# ---------------------------------------------------------------- divisions

def division_team_weeks(data: LeagueData) -> pd.DataFrame:
    """Completed regular-season team-weeks with each side's division (div, opp_div)."""
    tw = data.team_weeks
    if tw.empty:
        return tw.assign(div=None, opp_div=None)
    tw = tw[tw.final & tw.regular].copy()
    division_of = dict(zip(data.teams.roster_id, data.teams.division))
    tw["div"] = tw.roster_id.map(division_of)
    tw["opp_div"] = tw.opp_roster_id.map(division_of)
    return tw


def division_summary(data: LeagueData, table: pd.DataFrame,
                     team_proj: pd.DataFrame | None = None) -> pd.DataFrame:
    """One row per division, ranked by all-play % (team strength without schedule luck).

    `table` is `standings(data)`. Scoring stats are per team-week, so divisions of
    different sizes compare fairly. `team_proj` is `projections.team_projections(data)`.
    """
    tw = division_team_weeks(data)
    if tw.empty or not data.divisions:
        return pd.DataFrame()
    tw["top"] = tw.points == tw.groupby("week").points.transform("max")
    tw["bottom"] = tw.points == tw.groupby("week").points.transform("min")
    seeds, _ = playoff_picture(data, table)
    eff = lineup_efficiency(data)
    eff = eff[eff.week.isin(tw.week.unique())]
    proj = team_proj if team_proj is not None else pd.DataFrame(columns=["roster_id", "diff"])

    rows = []
    for d, info in sorted(data.divisions.items()):
        teams = table[table.division == d]
        if teams.empty:
            continue
        rids = set(teams.roster_id)
        g = tw[tw["div"] == d]
        cross = g[g.opp_div.notna() & (g.opp_div != d)]
        w, l, t = (int((g.result == r).sum()) for r in ("W", "L", "T"))
        cw, cl, ct = (int((cross.result == r).sum()) for r in ("W", "L", "T"))
        ap_w, ap_l = teams["AP W"].sum(), teams["AP L"].sum()
        med_w = int(g.beat_median.sum())
        div_proj = proj[proj.roster_id.isin(rids)]
        div_eff = eff[eff.roster_id.isin(rids)]
        rows.append({
            "division": d,
            "avatar": info["avatar"],
            "Division": info["name"],
            "Teams": len(teams),
            "W": w, "L": l, "T": t,
            "Non-div W": cw, "Non-div L": cl, "Non-div T": ct,
            "Non-div %": (cw + 0.5 * ct) / len(cross) if len(cross) else None,
            "AP W": ap_w, "AP L": ap_l,
            "AP %": ap_w / (ap_w + ap_l) if ap_w + ap_l else None,
            "Med W": med_w, "Med L": len(g) - med_w,
            "Med %": g.beat_median.mean() if len(g) else None,
            "Avg PF": g.points.mean(),
            "Med PF": g.points.median(),
            "Avg PA": g.opp_points.mean(),
            "Med PA": g.opp_points.median(),
            "PF / team": teams.PF.mean(),
            "Std": g.points.std(),
            "Best": g.points.max(),
            "Worst": g.points.min(),
            "Top weeks": int(g.top.sum()),
            "Bottom weeks": int(g.bottom.sum()),
            "Avg rank": teams.Rank.mean(),
            "Best rank": int(teams.Rank.min()),
            "Playoff": int((seeds.division == d).mul(seeds.Seed.notna()).sum()),
            "Luck": teams.Luck.mean(),
            "Efficiency": div_eff.efficiency.mean() if len(div_eff) else None,
            "vs Proj": div_proj["diff"].mean() if len(div_proj) else None,
        })
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df = df.sort_values(["AP %", "Avg PF"], ascending=False).reset_index(drop=True)
    df.insert(0, "Rank", range(1, len(df) + 1))
    return df


def division_matchups(data: LeagueData) -> pd.DataFrame:
    """Head-to-head results between divisions (completed regular-season games).

    One row per (division, opponent division) incl. intra-division games:
    W, L, T, games, PF, PA (from `div`'s point of view).
    """
    tw = division_team_weeks(data)
    cols = ["div", "opp_div", "W", "L", "T", "games", "PF", "PA"]
    tw = tw[tw["div"].notna() & tw.opp_div.notna()] if not tw.empty else tw
    if tw.empty:
        return pd.DataFrame(columns=cols)
    g = tw.groupby(["div", "opp_div"])
    df = pd.DataFrame({
        "W": g.result.apply(lambda r: (r == "W").sum()),
        "L": g.result.apply(lambda r: (r == "L").sum()),
        "T": g.result.apply(lambda r: (r == "T").sum()),
        "games": g.size(),
        "PF": g.points.sum(),
        "PA": g.opp_points.sum(),
    }).reset_index()
    return df[cols]
