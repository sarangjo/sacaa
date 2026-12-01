"""Load competition results from data/results/*.csv.

Every file identifies an event by competition + season. An event used in
performances, awards or links must be in events.csv or in the Ekta snapshot. Team
names go through data/teams.csv (names and aliases) and Ekta's names, if a
snapshot is loaded; an unknown name stops the build so a typo can't quietly
create a new team.

- events.csv        one row per event: where/when it was, status, full-show video
- performances.csv  one row per team that competed: its placement (two rows with the
                    same placement = a tie), or a blank placement if it didn't place
- awards.csv        one row per award winner: category, people (';'-separated), team, song
- links.csv         extra videos and pages: alternates, parts, livestreams, event pages

An award or a team's link belongs to that team's performance, so the team needs a
row in performances.csv for the event first.

Every file has a `secondary_source` column (a compilation the row was taken from)
and, except links.csv, a `source` column (the primary source); a link's URL is its
own source. See build.cite for the format.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter

from .build import Ctx, cite, csv_season, read_csv, squash

ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}
STATUSES = ("held", "cancelled")
FORMATS = ("in-person", "virtual", "hybrid")    # Ekta's competitionType: inPerson, virtual, hybrid


def ordinal(n: int) -> str:
    if n in ORDINALS:
        return ORDINALS[n]
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def parse_date(ctx: Ctx, value: str, start_year: int, name: str, where: str) -> str | None:
    """Dates are written YYYY-MM-DD. A date outside its season (July 1 to June 30)
    is probably a typo, so it gets a warning."""
    if not value:
        return None
    try:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            raise ValueError
        d = dt.date.fromisoformat(value)
    except ValueError:
        raise SystemExit(f"{where}: date {value!r} should be written YYYY-MM-DD, e.g. 2016-11-19") from None
    if not dt.date(start_year, 7, 1) <= d <= dt.date(start_year + 1, 6, 30):
        ctx.issue(where, "warning", "date_outside_season",
                  f"{name}: date {value} is outside the {start_year}-{(start_year + 1) % 100:02d} season "
                  "(July 1 to June 30).")
    return value


def rows(name: str):
    for n, row in enumerate(read_csv(f"results/{name}"), start=2):
        yield f"data/results/{name} line {n}", row


def load_results(ctx: Ctx, after_events=None):
    """after_events runs once events.csv is loaded and before the other files, so
    events from elsewhere (Ekta) can be added first and results can use them."""
    load_events(ctx)
    if after_events:
        after_events()
    load_performances(ctx)
    load_awards(ctx)
    load_links(ctx)
    for event_id, name in ctx.db.execute(
            "SELECT id, name FROM event e WHERE status = 'held' AND data_ref LIKE 'data/results/%'"
            " AND NOT EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)"):
        ref = ctx.db.execute("SELECT data_ref FROM event WHERE id = ?", (event_id,)).fetchone()[0]
        ctx.issue(ref, "info", "no_results", f"{name}: no teams or awards recorded.")


# ---------------------------------------------------------------- events


def load_events(ctx: Ctx) -> dict:
    """Returns {(competition, season): (event_id, competition circuits)}."""
    events = {}
    for where, row in rows("events.csv"):
        comp, comp_id, circuits = ctx.competition(row["competition"], where)
        season, start_year = csv_season(row["season"], where)
        if season is None:
            raise SystemExit(f"{where}: season is blank")
        k = (comp, season)
        if k in events:
            raise SystemExit(f"{where}: {comp} {season} is listed twice")
        status = row["status"] or "held"
        if status not in STATUSES:
            raise SystemExit(f"{where}: status must be one of {', '.join(STATUSES)}")
        fmt = row.get("format") or None
        if fmt is not None and fmt not in FORMATS:
            raise SystemExit(f"{where}: format must be one of {', '.join(FORMATS)}, or blank if unknown")
        if fmt == "virtual" and row["location"]:
            ctx.issue(where, "warning", "virtual_with_location",
                      f"{row['competition']} {season}: format is virtual but a location is given.")
        name = f"{comp} {season}"
        date = parse_date(ctx, row["date"], start_year, name, where)
        event_id = ctx.db.execute(
            "INSERT INTO event (name, competition_id, season, date,"
            " location, format, status, video_url, notes, data_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, comp_id, season, date, row["location"] or None,
             fmt, status, row["video_url"] or None, row["notes"] or None, where),
        ).lastrowid
        cite(ctx, "event", event_id, row, where)
        events[k] = (event_id, circuits)
    return events


def event_for(ctx: Ctx, row: dict, where: str) -> tuple[int, tuple[int, ...]]:
    """The event a results row refers to, from events.csv or Ekta -> (event id, competition circuits)."""
    season, _ = csv_season(row["season"], where)
    if season is None:
        raise SystemExit(f"{where}: season is blank")
    comp, comp_id, _ = ctx.competition(row["competition"], where)
    found = ctx.db.execute("SELECT id FROM event WHERE competition_id = ? AND season = ?",
                           (comp_id, season)).fetchone()
    if found is None:
        raise SystemExit(f"{where}: {comp} {season} isn't in data/results/events.csv or Ekta; "
                         "add the event to events.csv first")
    # Circuits are read now: linking to Ekta may have added some to the competition.
    return found[0], ctx.competition_by_name[comp][1]


def team_for(ctx: Ctx, name: str, circuits, where: str) -> int:
    ctx.lookup_circuits = list(circuits)
    team_id = ctx.resolve_team(name)
    if team_id is None:
        raise SystemExit(f"{where}: unknown team {name!r}; add it to data/teams.csv, "
                         "or add this spelling to an existing team's aliases")
    ctx.remember_alias(name, team_id)
    return team_id


def performance_for(ctx: Ctx, event_id: int, team_id: int, what: str, where: str) -> int:
    """The team's performance at the event, which performances.csv must list."""
    found = ctx.db.execute("SELECT id FROM performance WHERE event_id = ? AND team_id = ?",
                           (event_id, team_id)).fetchone()
    if found is None:
        event = ctx.db.execute("SELECT name FROM event WHERE id = ?", (event_id,)).fetchone()[0]
        raise SystemExit(f"{where}: {ctx.team_names[team_id]} isn't in data/results/performances.csv for "
                         f"{event}; add it there first (placement blank if it didn't place), then the {what}")
    return found[0]


# ---------------------------------------------------------------- performances, awards, links


def load_performances(ctx: Ctx):
    placed = []
    for where, row in rows("performances.csv"):
        event_id, circuits = event_for(ctx, row, where)
        placement = None
        if row["placement"]:
            if not row["placement"].isdigit() or int(row["placement"]) < 1:
                raise SystemExit(f"{where}: placement should be a whole number (1, 2, 3, ...), "
                                 "or blank for a team that competed but didn't place")
            placement = int(row["placement"])
        team_id = team_for(ctx, row["team"], circuits, where)
        if ctx.db.execute("SELECT 1 FROM performance WHERE event_id = ? AND team_id = ?",
                          (event_id, team_id)).fetchone():
            raise SystemExit(f"{where}: {ctx.team_names[team_id]} is already listed at this event")
        perf_id = ctx.db.execute(
            "INSERT INTO performance (event_id, team_id, placement, video_url, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, team_id, placement, row["video_url"] or None, row["notes"] or None, where),
        ).lastrowid
        cite(ctx, "performance", perf_id, row, where)
        if placement is not None:
            placed.append((perf_id, event_id, placement))
    # Labels: two teams sharing a placement is a tie.
    ties = Counter((e, p) for _, e, p in placed)
    for perf_id, event_id, p in placed:
        ctx.db.execute("UPDATE performance SET placement_label = ? WHERE id = ?",
                       (ordinal(p) + (" (tie)" if ties[(event_id, p)] > 1 else ""), perf_id))


def load_awards(ctx: Ctx):
    for where, row in rows("awards.csv"):
        event_id, circuits = event_for(ctx, row, where)
        category = row["category"]
        if category not in ctx.category_ids:
            raise SystemExit(f"{where}: unknown award category {category!r} (see data/award_categories.csv)")
        people = [squash(p) for p in row["people"].split(";") if p.strip()]
        if not row["team"]:
            raise SystemExit(f"{where}: team is blank; an award goes to a team's performance")
        team_id = team_for(ctx, row["team"], circuits, where)
        # whole_team: the award went to the whole team, even if its category usually goes to a person.
        whole_team = (row.get("whole_team") or "").strip().lower()
        if whole_team not in ("", "yes"):
            raise SystemExit(f"{where}: whole_team should be 'yes' or blank")
        whole_team = whole_team == "yes"
        if whole_team and people:
            raise SystemExit(f"{where}: a whole_team award has no people")
        if row.get("video_url"):
            raise SystemExit(f"{where}: awards.csv has no video_url column; a team's video goes on its "
                             "performances.csv row (more videos in links.csv)")
        perf_id = performance_for(ctx, event_id, team_id, "award", where)
        award_id = ctx.db.execute(
            "INSERT INTO award (performance_id, category_id, label, whole_team, song_title, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (perf_id, ctx.category_ids[category], row["award_as_printed"] or category,
             int(whole_team), row["song"] or None, row["notes"] or None, where),
        ).lastrowid
        cite(ctx, "award", award_id, row, where)
        for name in people:
            ctx.db.execute("INSERT OR IGNORE INTO award_person (award_id, person_id) VALUES (?, ?)",
                           (award_id, ctx.person(name)))
        if ctx.category_kind[category] == "individual" and not people and not whole_team:
            ctx.issue(where, "info", "award_missing_person",
                      f"{row['award_as_printed'] or category}: no winner name recorded.")


def load_links(ctx: Ctx):
    for where, row in rows("links.csv"):
        event_id, circuits = event_for(ctx, row, where)
        if not row["url"]:
            raise SystemExit(f"{where}: url is blank")
        if not row["kind"]:
            raise SystemExit(f"{where}: kind is blank (e.g. video, alternate, part, livestream, event page)")
        if row["kind"].casefold() == "source":
            raise SystemExit(f"{where}: a source isn't a link; cite it in the source or secondary_source "
                             "column of the row it backs (events.csv for the whole event)")
        team_id = team_for(ctx, row["team"], circuits, where) if row["team"] else None
        perf_id = performance_for(ctx, event_id, team_id, "link", where) if team_id else None
        link_id = ctx.db.execute(
            "INSERT INTO link (event_id, team_id, performance_id, kind, url, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (event_id, team_id, perf_id, row["kind"], row["url"], row["notes"] or None, where)).lastrowid
        cite(ctx, "link", link_id, row, where)
