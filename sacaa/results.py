"""Load competition results from data/results/*.csv.

Every file identifies an event by competition + season. An event used in
performances, awards or links must be in events.csv or in the Ekta snapshot. Team
names go through data/teams.csv (names and aliases) and Ekta's names, if a
snapshot is loaded; an unknown name stops the build so a typo can't quietly
create a new team.

- events.csv        one row per event: where/when it was, status, its videos, and
                    no_placings / no_awards ('yes' if it gave none, so a blank isn't a gap),
                    and one source each for its teams, line-up, placings and awards
                    (teams_source, lineup_source, placings_source, awards_source)
- performances.csv  one row per team that competed: its placement (two rows with the
                    same placement = a tie), or a blank placement if it didn't place;
                    and its show_order, its slot in the running order (1 = first on
                    stage), blank if not known; and its title, the set's name or theme
                    if it had one (optional)
- awards.csv        one row per award winner: category, people (';'-separated), team, song
- links.csv         extra videos and pages: alternates, parts, livestreams, event pages
- set_items.csv     the teams' sets, with data/songs.csv: see sacaa/sets.py. A performance's
                    set column picks one when its team had more than one that season

An award or a team's link belongs to that team's performance, so the team needs a
row in performances.csv for the event first.

An event has two video columns in events.csv: livestream, the whole show (live or
recorded), and playlist, a playlist of the teams' sets. A performance's video_url holds
one video, its main one, and its timestamp is where its set starts in the event's
livestream. Every other video goes in links.csv. A video is listed once per performance
(or event), and an alternate needs the main video (an event's: its livestream) it's an
alternate of. A video in parts has no main video: every part is a links.csv row
(Part 1, Part 2, ...) and the video_url (or livestream) is blank.

Every file has a `secondary_source` column (a compilation the row was taken from)
and, except links.csv, a `source` column (the primary source); a link's URL is its
own source. See build.cite for the format.

Every row has an id (see sacaa/ids.py). A performance, award or link in the database
has its row's id as its own.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter

from . import ids
from .build import (
    EVENT_LINKS,
    EVENT_PART_RECORDED,
    Ctx,
    UnknownTeam,
    cite,
    cite_event_link,
    csv_season,
    read_csv,
    school_for,
    squash,
)
from .sets import link_awards, load_sets, load_songs

ORDINALS = {1: "1st", 2: "2nd", 3: "3rd"}
STATUSES = ("held", "cancelled")
FORMATS = ("in-person", "virtual", "hybrid")    # Ekta's competitionType: inPerson, virtual, hybrid
LINK_KINDS = ("alternate", "part", "video", "livestream", "event page")

# A URL in a field ends at whitespace, ';' or ',' (YouTube links never contain them), or at
# the '[' of a citation's columns ("https://youtu.be/abc[placement]").
URL = re.compile(r"https?://[^\s;,\[\]]+")
YOUTUBE_ID = re.compile(r"(?:youtu\.be/|youtube\.com/(?:watch\?(?:[^#]*&)?v=|shorts/|embed/|live/))([\w-]{11})")
YOUTUBE = re.compile(r"(youtu\.be/|youtube\.com/)")
YOUTUBE_PLAYLIST = re.compile(r"youtube\.com/playlist\?")
# A time in a video: 1:02:15 or 2:15.
TIMESTAMP = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")
# A timestamp, maybe in one part of a livestream in parts: "1:02:15", "Part 2 1:02:15".
PART_TIMESTAMP = re.compile(r"^(?:(.*\S)\s+)?((?:\d+:)?\d{1,2}:\d{2})$")


def at_time(url: str | None, timestamp: str | None) -> str | None:
    """A YouTube link that starts at the timestamp (1:02:15), when there is one; any other link as it is.
    The same as web.at_time, which can't import this: the public site ships sacaa/web.py on its own."""
    m = TIMESTAMP.match(timestamp or "")
    if not url or not m or not YOUTUBE.search(url):
        return url
    seconds = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    url = re.sub(r"([?&])t=[^&#]*&?", r"\1", url).rstrip("?&")     # a start time it already has
    return f"{url}{'&' if '?' in url else '?'}t={seconds}"


def event_videos(row: dict, where: str) -> tuple[str | None, str | None]:
    """events.csv's livestream (the whole show) and playlist (the teams' sets), each one link."""
    if "video_url" in row:
        raise SystemExit(f"{where}: events.csv has no video_url column now; put the whole show (a "
                         "livestream or a recording) in livestream, and a playlist of the teams' sets in playlist")
    livestream = one_url(row.get("livestream") or "", "livestream", where, OTHER_EVENT_VIDEOS)
    playlist = one_url(row.get("playlist") or "", "playlist", where,
                       "a playlist of the teams' sets; add any others to data/results/links.csv with the team left blank")
    if livestream and YOUTUBE_PLAYLIST.search(livestream):
        raise SystemExit(f"{where}: livestream is a YouTube playlist; put it in playlist")
    if playlist and YOUTUBE_ID.search(playlist) and "list=" not in playlist:
        raise SystemExit(f"{where}: playlist is a single YouTube video; put it in livestream if it's the whole "
                         "show, or on the team's row in performances.csv if it's one set")
    return livestream, playlist


def one_url(value: str, column: str, where: str, others: str) -> str | None:
    """A column that holds a single link (or nothing). `others` says where any more go."""
    value = value.strip()
    if not value:
        return None
    urls = URL.findall(value)
    if len(urls) > 1:
        raise SystemExit(f"{where}: {column} holds {len(urls)} links; it takes one, {others}")
    if urls != [value]:
        raise SystemExit(f"{where}: {column} should be a single link (https://...)")
    return value


def video_key(url: str) -> str:
    """The same video written two ways (youtu.be/x, youtube.com/watch?v=x&t=5) gets one key."""
    m = YOUTUBE_ID.search(url)
    return f"youtube:{m.group(1)}" if m else url.rstrip("/")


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
    """(data_ref, row) for each row of a results file: "data/results/awards.csv id 41"."""
    data = read_csv(f"results/{name}")
    yield from zip(ids.refs(f"results/{name}", data), data)


def load_results(ctx: Ctx, after_events=None):
    """after_events runs once events.csv is loaded and before the other files, so
    events from elsewhere (Ekta) can be added first and results can use them."""
    load_events(ctx)
    if after_events:
        after_events()
    chosen = load_performances(ctx)
    load_awards(ctx)
    load_links(ctx)
    resolve_part_timestamps(ctx)
    load_sets(ctx, load_songs(ctx), chosen)
    link_awards(ctx)
    check_event_links(ctx)


def check_event_links(ctx: Ctx):
    """An event link for a part of the results that isn't recorded yet: a to-do."""
    column = {covers: column for column, covers in EVENT_LINKS.items()}
    what = {"teams": "teams", "lineup": "show orders", "placings": "placings", "awards": "awards"}
    for event_id, name, covers, where in ctx.db.execute(
            "SELECT e.id, e.name, ci.covers, ci.data_ref FROM citation ci JOIN event e ON e.id = ci.entity_id"
            " WHERE ci.entity = 'event' AND ci.covers IS NOT NULL ORDER BY ci.id").fetchall():
        if not ctx.db.execute(f"SELECT 1 FROM event e WHERE e.id = ? AND EXISTS ({EVENT_PART_RECORDED[covers]})",
                              (event_id,)).fetchone():
            ctx.issue(where, "info", "event_link_without_results",
                      f"{name}: {column[covers]} is given, but no {what[covers]} are recorded yet; "
                      "add them from it.")


# ---------------------------------------------------------------- events


def flag(row: dict, column: str, where: str) -> bool:
    """A yes-or-blank column: whole_team, no_placings, no_awards."""
    value = (row.get(column) or "").strip().lower()
    if value not in ("", "yes"):
        raise SystemExit(f"{where}: {column} should be 'yes' or blank")
    return value == "yes"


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
        venue, address = (row.get("venue") or "").strip() or None, (row.get("address") or "").strip() or None
        if fmt == "virtual" and (venue or address):
            ctx.issue(where, "warning", "virtual_with_location",
                      f"{row['competition']} {season}: format is virtual but a venue or address is given.")
        name = f"{comp} {season}"
        date = parse_date(ctx, row["date"], start_year, name, where)
        # school and host: only for a season that isn't at the competition's usual place.
        school_text, host = (row.get("school") or "").strip(), (row.get("host") or "").strip() or None
        school_id = school_for(ctx, school_text, where)
        comp_school_id, comp_host = ctx.db.execute(
            "SELECT school_id, host FROM competition WHERE id = ?", (comp_id,)).fetchone()
        same = [what for what, same in (("school", school_id and school_id == comp_school_id),
                                        ("host", host and comp_host and host.casefold() == comp_host.casefold()))
                if same]
        if same:
            ctx.issue(where, "info", "event_same_as_competition",
                      f"{name}: the {' and '.join(same)} given here {'are' if len(same) > 1 else 'is'} the "
                      "competition's own already; leave it blank in events.csv (it's only for a season "
                      "held somewhere else, or by someone else).")
        livestream, playlist = event_videos(row, where)
        no_placings, no_awards = (flag(row, column, where) for column in ("no_placings", "no_awards"))
        if status == "cancelled" and (no_placings or no_awards):
            raise SystemExit(f"{where}: {name} was cancelled, so it has no results anyway; "
                             "leave no_placings and no_awards blank")
        event_id = ctx.db.execute(
            "INSERT INTO event (name, competition_id, season, date, venue, address, school_id, host,"
            " format, status, no_placings, no_awards, livestream, playlist, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, comp_id, season, date, venue, address, school_id, host,
             fmt, status, int(no_placings), int(no_awards), livestream, playlist, row["notes"] or None, where),
        ).lastrowid
        cite(ctx, "event", event_id, row, where)
        for column, covers in EVENT_LINKS.items():
            if not (text := (row.get(column) or "").strip()):
                continue
            if status == "cancelled":
                part = "line-up" if covers == "lineup" else covers
                raise SystemExit(f"{where}: {name} was cancelled, so it has no {part}; leave {column} blank")
            for gave_none, part in ((no_placings, "placings"), (no_awards, "awards")):
                if gave_none and covers == part:
                    raise SystemExit(f"{where}: {name} gave no {part} (no_{part} in data/results/events.csv), "
                                     f"so leave {column} blank")
            cite_event_link(ctx, event_id, column, text, where)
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
        raise UnknownTeam(where, name)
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


def performance_timestamp(ctx: Ctx, event_id: int, value: str,
                          where: str) -> tuple[str | None, str | None, str | None]:
    """A set's timestamp in its event's livestream: the time, the part of the livestream it's in
    (for a livestream in parts: "Part 2 1:02:15"), and the link that starts there. A part's link
    isn't known until links.csv is read, so it's None then; resolve_part_timestamps fills it in."""
    value = value.strip()
    if not value:
        return None, None, None
    m = PART_TIMESTAMP.match(value)
    if not m or not TIMESTAMP.match(m.group(2)):
        raise SystemExit(f"{where}: timestamp {value!r} should be a time in the event's livestream, "
                         "like 1:02:15 or 12:05 (or, for a livestream in parts, the part and the time: "
                         "Part 2 1:02:15)")
    part, time = m.groups()
    name, livestream = ctx.db.execute("SELECT name, livestream FROM event WHERE id = ?", (event_id,)).fetchone()
    if livestream:
        if part:
            raise SystemExit(f"{where}: timestamp {value} names a part of {name}'s livestream, but it's one "
                             f"video (the livestream column of data/results/events.csv); write just the time, {time}")
        return time, None, at_time(livestream, time)
    if not part:
        raise SystemExit(f"{where}: timestamp {value} is a time in {name}'s livestream, and it has none; "
                         "add it to the livestream column of data/results/events.csv, or, if the livestream "
                         "is in parts (part rows in data/results/links.csv), name the part: Part 2 " + time)
    return time, part, None


def resolve_part_timestamps(ctx: Ctx):
    """Point each set timed in a part of a livestream ("Part 2 1:02:15") at that part: one of its
    event's part rows in links.csv (team blank) with that name in notes."""
    for perf_id, event_id, part, time, where, name in ctx.db.execute(
            "SELECT p.id, p.event_id, p.livestream_part, p.timestamp, p.data_ref, e.name FROM performance p"
            " JOIN event e ON e.id = p.event_id WHERE p.livestream_part IS NOT NULL").fetchall():
        parts = ctx.db.execute(
            "SELECT notes, url FROM link WHERE event_id = ? AND team_id IS NULL AND kind = 'part' ORDER BY id",
            (event_id,)).fetchall()
        named = [(notes, url) for notes, url in parts if (notes or "").strip().casefold() == part.casefold()]
        if not named:
            listed = [notes for notes, _ in parts if notes]
            raise SystemExit(
                f"{where}: timestamp {part} {time} is in a part of {name}'s livestream called {part!r}, and it has "
                + (f"no part called that (its parts: {', '.join(listed)})" if listed else
                   "no parts; list each one in data/results/links.csv (team blank, kind part, "
                   "Part 1, Part 2, ... in notes)"))
        if len(named) > 1:
            raise SystemExit(f"{where}: {name}'s livestream has {len(named)} parts called {part!r} in "
                             "data/results/links.csv; give each part its own name in notes")
        notes, url = named[0]
        ctx.db.execute("UPDATE performance SET livestream_part = ?, livestream_url = ? WHERE id = ?",
                       (notes.strip(), at_time(url, time), perf_id))


def load_performances(ctx: Ctx) -> dict[int, tuple[str, str]]:
    """Returns each performance's set column, for sets.load_sets: id -> (set, data_ref)."""
    placed = []
    chosen = {}
    for where, row in rows("performances.csv"):
        event_id, circuits = event_for(ctx, row, where)
        placement = None
        if row["placement"]:
            if not row["placement"].isdigit() or int(row["placement"]) < 1:
                raise SystemExit(f"{where}: placement should be a whole number (1, 2, 3, ...), "
                                 "or blank for a team that competed but didn't place")
            placement = int(row["placement"])
            name, none = ctx.db.execute("SELECT name, no_placings FROM event WHERE id = ?", (event_id,)).fetchone()
            if none:
                raise SystemExit(f"{where}: {name} gave no placings (no_placings in data/results/events.csv), "
                                 "so leave placement blank; or clear no_placings if it did")
        show_order = None
        if value := (row.get("show_order") or "").strip():
            if not value.isdigit() or int(value) < 1:
                raise SystemExit(f"{where}: show_order should be a whole number (1 = first on stage), "
                                 "or blank if it isn't known")
            show_order = int(value)
        team_id = team_for(ctx, row["team"], circuits, where)
        if ctx.db.execute("SELECT 1 FROM performance WHERE event_id = ? AND team_id = ?",
                          (event_id, team_id)).fetchone():
            raise SystemExit(f"{where}: {ctx.team_names[team_id]} is already listed at this event")
        if show_order is not None and (other := ctx.db.execute(
                "SELECT t.name, p.data_ref FROM performance p JOIN team t ON t.id = p.team_id"
                " WHERE p.event_id = ? AND p.show_order = ?", (event_id, show_order)).fetchone()):
            raise SystemExit(f"{where}: show_order {show_order} is already {other[0]}'s slot at this event "
                             f"({other[1]}); two teams can't perform in the same slot")
        timestamp, part, livestream_url = performance_timestamp(ctx, event_id, row.get("timestamp") or "", where)
        perf_id = ctx.db.execute(
            "INSERT INTO performance (id, event_id, team_id, placement, show_order, title, video_url,"
            " timestamp, livestream_part, livestream_url, notes, data_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (int(row["id"]), event_id, team_id, placement, show_order, row.get("title") or None,
             one_url(row["video_url"], "video_url", where, OTHER_VIDEOS), timestamp, part, livestream_url,
             row["notes"] or None, where),
        ).lastrowid
        cite(ctx, "performance", perf_id, row, where)
        chosen[perf_id] = (squash(row.get("set") or ""), where)
        if placement is not None:
            placed.append((perf_id, event_id, placement))
    # A running order that's only partly recorded is worth finishing.
    for (name, ref, known, total) in ctx.db.execute(
            "SELECT e.name, e.data_ref, count(p.show_order), count(*) FROM performance p"
            " JOIN event e ON e.id = p.event_id GROUP BY e.id"
            " HAVING count(p.show_order) > 0 AND count(p.show_order) < count(*) ORDER BY e.name").fetchall():
        ctx.issue(ref, "info", "show_order_partial",
                  f"{name}: show order is recorded for {known} of its {total} teams.")
    # Labels: two teams sharing a placement is a tie.
    ties = Counter((e, p) for _, e, p in placed)
    for perf_id, event_id, p in placed:
        ctx.db.execute("UPDATE performance SET placement_label = ? WHERE id = ?",
                       (ordinal(p) + (" (tie)" if ties[(event_id, p)] > 1 else ""), perf_id))
    return chosen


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
        whole_team = flag(row, "whole_team", where)
        if whole_team and people:
            raise SystemExit(f"{where}: a whole_team award has no people")
        if whole_team and ctx.category_kind[category] == "team":
            raise SystemExit(f"{where}: {category} is a team award (data/award_categories.csv), so it already "
                             "goes to the whole team; leave whole_team blank")
        if row.get("video_url"):
            raise SystemExit(f"{where}: awards.csv has no video_url column; a team's video goes on its "
                             "performances.csv row (more videos in links.csv)")
        perf_id = performance_for(ctx, event_id, team_id, "award", where)
        name, none = ctx.db.execute("SELECT name, no_awards FROM event WHERE id = ?", (event_id,)).fetchone()
        if none:
            raise SystemExit(f"{where}: {name} gave no awards (no_awards in data/results/events.csv); "
                             "clear no_awards if it did")
        award_id = ctx.db.execute(
            "INSERT INTO award (id, performance_id, category_id, whole_team, song_title, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(row["id"]), perf_id, ctx.category_ids[category], int(whole_team), row["song"] or None, row["notes"] or None, where),
        ).lastrowid
        cite(ctx, "award", award_id, row, where)
        for name in people:
            ctx.db.execute("INSERT OR IGNORE INTO award_person (award_id, person_id) VALUES (?, ?)",
                           (award_id, ctx.person(name)))
        if ctx.category_kind[category] == "individual" and not people and not whole_team:
            ctx.issue(where, "info", "award_missing_person",
                      f"{category}: no winner name recorded.")


OTHER_VIDEOS = ("the main video; add each of the others to data/results/links.csv for this team as an "
                "alternate (a video in parts lists every part there and leaves video_url blank)")
OTHER_EVENT_VIDEOS = ("the whole show; add any others to data/results/links.csv with the team left blank "
                      "(another day's livestream as a livestream, another recording as an alternate)")


def load_links(ctx: Ctx):
    seen: dict[tuple[str, int], dict[str, str]] = {}    # (performance|event, id) -> {video_key: where listed}
    main: dict[tuple[str, int], str | None] = {}         # where its main video is, if it has one
    for where, row in rows("links.csv"):
        event_id, circuits = event_for(ctx, row, where)
        if not row["url"]:
            raise SystemExit(f"{where}: url is blank")
        if not row["kind"]:
            raise SystemExit(f"{where}: kind is blank ({', '.join(LINK_KINDS)})")
        if row["kind"].casefold() == "source":
            raise SystemExit(f"{where}: a source isn't a link; cite it in the source or secondary_source "
                             "column of the row it backs (events.csv for the whole event)")
        if row["kind"] not in LINK_KINDS:
            raise SystemExit(f"{where}: kind must be one of {', '.join(LINK_KINDS)}")
        url = one_url(row["url"], "url", where, "so give each link its own row")
        team_id = team_for(ctx, row["team"], circuits, where) if row["team"] else None
        perf_id = performance_for(ctx, event_id, team_id, "link", where) if team_id else None

        # A video is listed once per performance (or event), main video included. An event's main
        # video is its livestream; its playlist counts as listed too.
        owner = ("performance", perf_id) if perf_id else ("event", event_id)
        column = "video_url" if perf_id else "livestream"
        if owner not in seen:
            main_url, playlist, data_ref = ctx.db.execute(
                f"SELECT {column}, {'NULL' if perf_id else 'playlist'}, data_ref FROM {owner[0]} WHERE id = ?",
                (owner[1],)).fetchone()
            main[owner] = f"the {column} in {data_ref or 'Ekta'}" if main_url else None
            seen[owner] = {video_key(main_url): main[owner]} if main_url else {}
            if playlist:
                seen[owner][video_key(playlist)] = f"the playlist in {data_ref}"
        whose = f"{ctx.team_names[team_id]} at this event" if team_id else "this event"
        if (k := video_key(url)) in seen[owner]:
            raise SystemExit(f"{where}: this video is already listed for {whose} ({seen[owner][k]}); "
                             "list it once")
        main_file = "data/results/performances.csv" if team_id else "data/results/events.csv"
        if row["kind"] == "alternate" and not main[owner]:
            raise SystemExit(f"{where}: an alternate needs a main video, and {whose} has none; put the main "
                             f"video in {column} in {main_file}")
        if row["kind"] == "part" and main[owner]:
            raise SystemExit(f"{where}: a video in parts has no main video, but {whose} has one ({main[owner]}); "
                             f"list every part here (Part 1, Part 2, ...) and leave {column} blank in {main_file}")
        if row["kind"] == "livestream" and not team_id and not main[owner]:
            raise SystemExit(f"{where}: this event has no livestream yet; put it in the livestream column of "
                             f"{main_file} (a link here is for another one, like a second day's)")
        seen[owner][k] = where

        link_id = ctx.db.execute(
            "INSERT INTO link (id, event_id, team_id, performance_id, kind, url, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (int(row["id"]), event_id, team_id, perf_id, row["kind"], url, row["notes"] or None, where)).lastrowid
        cite(ctx, "link", link_id, row, where)
