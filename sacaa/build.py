"""Build sacaa.db from the CSVs in data/ (and the Ekta export in data/ekta/, if present).

The database is rebuilt from scratch on every run, so fixes belong in
data/*.csv, never in the .db file itself.

    uv run python -m sacaa.build
"""

from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import difflib
import re
import sqlite3
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import ids

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DEFAULT_DB = ROOT / "sacaa.db"
DEFAULT_REPORTS = ROOT / "reports"   # info.md (what's there) and issues.md (what to fix)
# Issue kinds that are for information, not to fix: shown in info.md rather than issues.md.
INFO_KINDS = ("ekta_matched_by_school",)

SEASON_RE = re.compile(r"^(\d{4})\s*[-–]\s*(\d{4}|\d{2})\s*(?:\((.*)\))?$")
YEAR_RE = re.compile(r"^(\d{4})\s*(?:\((.*)\))?$")
TEAM_SPLIT_RE = re.compile(r"\s+(?:&|and)\s+")


# ---------------------------------------------------------------- helpers


def squash(s: str) -> str:
    return " ".join(s.replace("\xa0", " ").split())


def key(s: str) -> str:
    """Matching key for names: case/punctuation/whitespace-insensitive."""
    return " ".join(re.sub(r"[^\w&+]+", " ", s.casefold()).split())


def clean_url(url: str | None) -> str | None:
    if not url:
        return None
    url = url.strip()
    parsed = urllib.parse.urlparse(url)
    if parsed.netloc.endswith("google.com") and parsed.path == "/url":
        q = urllib.parse.parse_qs(parsed.query).get("q")
        if q:
            return q[0]
    return url


def lines(text: str | None) -> list[str]:
    if not text:
        return []
    return [squash(line) for line in str(text).splitlines() if squash(line)]


# ---------------------------------------------------------------- import context


class UnknownTeam(SystemExit):
    """A results row names a team that isn't in its competition's circuit(s). The editor
    catches it to offer to create the team."""

    def __init__(self, where: str, name: str):
        super().__init__(f"{where}: unknown team {name!r}; add it to data/teams.csv, "
                         "or add this spelling to an existing team's aliases")
        self.where, self.name = where, name


@dataclass
class Ctx:
    db: sqlite3.Connection
    team_by_key: dict[tuple[int, str], int] = field(default_factory=dict)   # (circuit, name key)
    lookup_circuits: list[int] = field(default_factory=list)  # circuits of the sheet being imported
    team_names: dict[int, str] = field(default_factory=dict)
    curated_team_ids: set[int] = field(default_factory=set)
    circuit_by_name: dict[str, int] = field(default_factory=dict)
    category_ids: dict[str, int] = field(default_factory=dict)
    category_kind: dict[str, str] = field(default_factory=dict)
    person_by_key: dict[str, int] = field(default_factory=dict)
    manager_by_key: dict[str, int] = field(default_factory=dict)        # abbreviation or name
    manager_names: dict[int, str] = field(default_factory=dict)
    manager_terms: dict[tuple[int, int], list] = field(default_factory=dict)  # (manager, circuit)
    designation_ids: dict[tuple[int, str], int] = field(default_factory=dict)
    competition_by_name: dict[str, tuple[int, tuple[int, ...]]
                              ] = field(default_factory=dict)  # -> (id, circuits)
    competition_keys: dict[str, str] = field(
        default_factory=dict)   # name/alias key -> competition name
    competition_aliases: dict[int, list[str]] = field(default_factory=dict)
    source_by_key: dict[str, int] = field(default_factory=dict)     # casefolded key -> source id
    school_by_key: dict[str, int] = field(default_factory=dict)     # short name key -> school id
    source_by_url: dict[str, int] = field(default_factory=dict)
    circuit_by_ekta: dict[str, int] = field(default_factory=dict)
    fact_columns: dict[str, list[str]] = field(
        default_factory=dict)   # entity -> columns a citation can name
    # ('team'|'competition', id) -> org id / 'none'
    ekta_override: dict[tuple[str, int], str] = field(default_factory=dict)
    assigned: dict[tuple[int, int], tuple[int, str]] = field(
        default_factory=dict)  # (event, manager) -> (designation, ref)
    # Filled in by sacaa.ekta when an Ekta snapshot is present.
    team_by_org: dict[str, int] = field(default_factory=dict)
    comp_by_org: dict[str, int] = field(default_factory=dict)
    event_by_oiid: dict[str, int] = field(default_factory=dict)
    ekta_affiliation: dict[int, str] = field(
        default_factory=dict)   # team -> Ekta's affiliation text
    # team -> its data/teams.csv line
    team_ref: dict[int, str] = field(default_factory=dict)

    def competition(self, name: str, where: str) -> tuple[str, int, tuple[int, ...]]:
        """Look up a competition by its name or an alias -> (name, id, circuits)."""
        canonical = self.competition_keys.get(key(name))
        if canonical is None:
            raise SystemExit(f"{where}: unknown competition {name!r} "
                             "(see the name and aliases columns of data/competitions.csv)")
        return (canonical, *self.competition_by_name[canonical])

    def issue(self, ref, severity, kind, message, raw=None):
        self.db.execute(
            "INSERT INTO import_issue (data_ref, severity, kind, message, raw) VALUES (?, ?, ?, ?, ?)",
            (ref, severity, kind, message, None if raw is None else str(raw)),
        )

    # ---- teams

    def resolve_team(self, raw: str) -> int | None:
        for circuit_id in self.lookup_circuits:
            if (team_id := self.team_by_key.get((circuit_id, key(raw)))) is not None:
                return team_id
        return None

    def remember_alias(self, raw: str, team_id: int):
        self.db.execute(
            "INSERT OR IGNORE INTO team_alias (alias, team_id) VALUES (?, ?)", (squash(
                raw), team_id)
        )

    def team(self, raw: str, circuit_id: int, ref: str) -> int:
        """Resolve a team name, creating (and flagging) the team if it isn't known."""
        raw = squash(raw)
        team_id = self.resolve_team(raw)
        if team_id is None:
            team_id = self.db.execute(
                "INSERT INTO team (name, circuit_id) VALUES (?, ?)", (raw, circuit_id)
            ).lastrowid
            self.team_by_key[(circuit_id, key(raw))] = team_id
            self.team_names[team_id] = raw
            self.issue(ref, "warning", "unknown_team",
                       f"Team name {raw!r} is not in data/teams.csv or Ekta; created it as a new team.", raw)
        self.remember_alias(raw, team_id)
        return team_id

    def split_known_teams(self, text: str) -> list[str] | None:
        """'A & B' -> ['A', 'B'] if every part is a known team (a tie); else None."""
        if self.resolve_team(text) is not None:
            return [text]
        parts = TEAM_SPLIT_RE.split(text)
        if len(parts) > 1 and all(self.resolve_team(p) is not None for p in parts):
            return parts
        return None

    # ---- people

    def person(self, name: str) -> int:
        k = key(name)
        if k not in self.person_by_key:
            self.person_by_key[k] = self.db.execute(
                "INSERT INTO person (name) VALUES (?)", (name,)
            ).lastrowid
        return self.person_by_key[k]


# ---------------------------------------------------------------- seeding


def read_csv(name: str) -> list[dict[str, str]]:
    with open(DATA / name, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    for n, row in enumerate(rows, start=2):
        if None in row:   # DictReader puts extra fields under the key None
            raise SystemExit(f"data/{name} line {n}: more fields than the header has columns "
                             "(a stray comma, or a column that was removed?)")
    return [{k: (v or "").strip() for k, v in row.items()} for row in rows]


def seed(ctx: Ctx):
    db = ctx.db
    for row in read_csv("circuits.csv"):
        ctx.circuit_by_name[row["name"]] = db.execute(
            "INSERT INTO circuit (name, slug, ekta_circuit) VALUES (?, ?, ?)",
            (row["name"], row["slug"], row["ekta_circuit"] or None),
        ).lastrowid
        if row["ekta_circuit"]:
            ctx.circuit_by_ekta[row["ekta_circuit"]] = ctx.circuit_by_name[row["name"]]

    seed_circuit_managers(ctx)
    seed_designations(ctx)

    school_aliases = []
    for n, row in enumerate(read_csv("schools.csv"), start=2):
        where = f"data/schools.csv line {n}"
        if not row["short_name"]:
            raise SystemExit(f"{where}: short_name is blank")
        if key(row["short_name"]) in ctx.school_by_key:
            raise SystemExit(f"{where}: school {row['short_name']!r} is listed twice")
        lat, lon = coordinate(row.get("latitude", ""), 90, where), coordinate(
            row.get("longitude", ""), 180, where)
        if (lat is None) != (lon is None):
            raise SystemExit(f"{where}: give both latitude and longitude, or neither")
        school_id = ctx.school_by_key[key(row["short_name"])] = db.execute(
            "INSERT INTO school (short_name, name, city, state, latitude, longitude, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (row["short_name"], row["name"] or None, row.get("city") or None, row.get("state") or None,
             lat, lon, row["notes"] or None)).lastrowid
        school_aliases += [(where, a.strip(), school_id)
                           for a in row.get("aliases", "").split(";") if a.strip()]
    # aliases: other names for a school, ';'-separated. They work anywhere a short name does,
    # and Ekta affiliations are matched against them too. Added once every short name is known.
    for where, alias, school_id in school_aliases:
        if ctx.school_by_key.get(key(alias), school_id) != school_id:
            raise SystemExit(
                f"{where}: alias {alias!r} is already a short name or alias of another school")
        ctx.school_by_key[key(alias)] = school_id
        db.execute("INSERT OR IGNORE INTO school_alias (alias, school_id) VALUES (?, ?)",
                   (alias, school_id))

    load_venues(ctx)

    for n, row in enumerate(read_csv("teams.csv"), start=2):
        where = f"data/teams.csv line {n}"
        # A team is in one circuit; its names only need to be unique within it.
        if not row.get("circuit"):
            raise SystemExit(f"{where}: circuit is blank (one of {', '.join(ctx.circuit_by_name)})")
        if row["circuit"] not in ctx.circuit_by_name:
            raise SystemExit(f"{where}: unknown circuit {row['circuit']!r} (see data/circuits.csv)")
        circuit_id = ctx.circuit_by_name[row["circuit"]]
        school_id = school_for(ctx, row["school"], where)
        keys = []       # of the team's name and aliases
        for name in [row["name"], *row["aliases"].split(";")]:
            if name.strip():
                if (circuit_id, key(name)) in ctx.team_by_key:
                    raise SystemExit(f"{where}: {name.strip()!r} is already the name or an alias of another "
                                     f"{row['circuit']} team")
                keys.append(key(name))
        team_id = db.execute(
            "INSERT INTO team (name, circuit_id, school_id) VALUES (?, ?, ?)",
            (row["name"], circuit_id, school_id),
        ).lastrowid
        ctx.team_names[team_id] = row["name"]
        ctx.curated_team_ids.add(team_id)
        ctx.team_ref[team_id] = f"data/teams.csv line {n}"
        if row.get("ekta_org_id"):
            ctx.ekta_override[("team", team_id)] = row["ekta_org_id"]
        for k in keys:
            ctx.team_by_key[(circuit_id, k)] = team_id

    for n, row in enumerate(read_csv("award_categories.csv"), start=2):
        if row["kind"] not in ("individual", "team"):
            raise SystemExit(
                f"data/award_categories.csv line {n}: kind must be 'individual' or 'team'")
        has_song = (row.get("has_song") or "").strip().lower()
        if has_song not in ("", "yes"):
            raise SystemExit(
                f"data/award_categories.csv line {n}: has_song should be 'yes' or blank")
        ctx.category_ids[row["name"]] = db.execute(
            "INSERT INTO award_category (name, kind, description, has_song) VALUES (?, ?, ?, ?)",
            (row["name"], row["kind"], row["description"] or None, has_song == "yes")).lastrowid
        ctx.category_kind[row["name"]] = row["kind"]


def load_venues(ctx: Ctx):
    """data/venues.csv: venues whose position is known. Names and aliases are matched like
    team names (case and punctuation don't matter), and each must belong to one venue."""
    ctx.venue_by_key = {}
    for n, row in enumerate(read_csv("venues.csv"), start=2):
        where = f"data/venues.csv line {n}"
        if not row["name"]:
            raise SystemExit(f"{where}: name is blank")
        lat, lon = coordinate(row.get("latitude", ""), 90, where), coordinate(
            row.get("longitude", ""), 180, where)
        if (lat is None) != (lon is None):
            raise SystemExit(f"{where}: give both latitude and longitude, or neither")
        names = [row["name"], *(a.strip() for a in row.get("aliases", "").split(";") if a.strip())]
        for name in names:
            if (other := ctx.venue_by_key.get(key(name))) is not None:
                raise SystemExit(f"{where}: {name!r} is already the name or an alias of {other[1]!r} "
                                 f"({other[2]}); each name can only point to one venue")
        venue_id = ctx.db.execute("INSERT INTO venue (name, latitude, longitude, notes) VALUES (?, ?, ?, ?)",
                                  (row["name"], lat, lon, row.get("notes") or None)).lastrowid
        for name in names:
            ctx.venue_by_key[key(name)] = (venue_id, row["name"], where)
            if name != row["name"]:
                ctx.db.execute(
                    "INSERT INTO venue_alias (alias, venue_id) VALUES (?, ?)", (name, venue_id))


def link_venues(ctx: Ctx):
    """Point each event at the venues.csv row its venue names (once Ekta has filled in venues)."""
    used = set()
    for event_id, venue in ctx.db.execute("SELECT id, venue FROM event WHERE venue IS NOT NULL").fetchall():
        if (found := ctx.venue_by_key.get(key(venue))) is not None:
            ctx.db.execute("UPDATE event SET venue_id = ? WHERE id = ?", (found[0], event_id))
            used.add(found[0])
    for venue_id, name, where in {v[0]: v for v in ctx.venue_by_key.values()}.values():
        if venue_id not in used:
            ctx.issue(where, "info", "venue_unused",
                      f"No event's venue is {name!r} or one of its aliases. Check its spelling against the "
                      "venue in data/results/events.csv or Ekta, or add that spelling to its aliases.")


def coordinate(value: str, limit: int, where: str) -> float | None:
    """A latitude (limit 90) or longitude (limit 180) in decimal degrees, e.g. 30.2849, -97.7341."""
    if not value.strip():
        return None
    try:
        x = float(value)
    except ValueError:
        x = None
    if x is None or not -limit <= x <= limit:
        raise SystemExit(f"{where}: {value!r} isn't a valid {'latitude' if limit == 90 else 'longitude'}; "
                         "write decimal degrees, e.g. 30.2849, -97.7341")
    return x


def school_for(ctx: Ctx, short_name: str, where: str) -> int | None:
    """Look up a school in data/schools.csv by its short name (blank = none)."""
    if not short_name:
        return None
    if (school_id := ctx.school_by_key.get(key(short_name))) is None:
        raise SystemExit(f"{where}: unknown school {short_name!r}; add it to data/schools.csv")
    return school_id


def seed_sources(ctx: Ctx):
    """data/sources.csv: the sources that data files cite by key."""
    for n, row in enumerate(read_csv("sources.csv"), start=2):
        where = f"data/sources.csv line {n}"
        k = row["key"]
        if not k or " " in k or ";" in k:
            raise SystemExit(
                f"{where}: key must be a short name with no spaces or ';' (e.g. asa-xlsx)")
        if k.startswith(("http://", "https://")):
            raise SystemExit(f"{where}: key can't be a URL; put the URL in the url column")
        if k.casefold() in ctx.source_by_key:
            raise SystemExit(f"{where}: source key {k!r} is listed twice")
        url = row["url"] or None
        if url and url in ctx.source_by_url:
            raise SystemExit(f"{where}: url is already listed for another source")
        retrieved = (row.get("retrieved") or "").strip()
        if retrieved:
            try:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", retrieved):
                    raise ValueError
                dt.date.fromisoformat(retrieved)
            except ValueError:
                raise SystemExit(f"{where}: retrieved {retrieved!r} should be a date written YYYY-MM-DD, "
                                 "e.g. 2026-11-14") from None
        source_id = ctx.db.execute(
            "INSERT INTO source (key, type, title, url, author, published, retrieved, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (k, row["type"] or None, row["title"] or None, url, row["author"] or None,
             row["published"] or None, retrieved or None, row["notes"] or None)).lastrowid
        ctx.source_by_key[k.casefold()] = source_id
        if url:
            ctx.source_by_url[url] = source_id


# An event's links to the source for each part of its results, by events.csv column. Each
# backs that part for the whole event: who competed, the running order, the placings, the awards.
EVENT_LINKS = {"teams_source": "teams", "lineup_source": "lineup",
               "placings_source": "placings", "awards_source": "awards"}
# Columns a citation can't name in its [fields]: they aren't facts a source backs.
NOT_FACTS = frozenset({"id", "notes", "source", "secondary_source", *EVENT_LINKS})
# A citation's closing [field, field]: the columns of the row it backs.
CITED_FIELDS = re.compile(r"\s*\[([^\[\]]*)\]\s*$")


def cite(ctx: Ctx, entity: str, entity_id: int, row: dict, where: str):
    """Record the citations in a data row's source (primary) and secondary_source columns.

    Each column holds one or more citations separated by ';'. A citation is a key
    from data/sources.csv or a URL, optionally followed by a space and a locator
    (a timestamp, page or cell): "asa-xlsx A3!L7", "https://youtu.be/abc 1:02:15".
    It can end with the columns it backs, in brackets: "results-post [placement]",
    "https://youtu.be/abc 1:02:15 [show_order, video_url]". With none, it backs the whole row."""
    facts = [c for c in row if c not in NOT_FACTS]
    if entity not in ctx.fact_columns:
        ctx.fact_columns[entity] = facts
        ctx.db.executemany("INSERT INTO fact_column (entity, field, position) VALUES (?, ?, ?)",
                           [(entity, f, i) for i, f in enumerate(facts, 1)])
    for role, column in (("primary", "source"), ("secondary", "secondary_source")):
        for part in (row.get(column) or "").split(";"):
            part = part.strip()
            if not part:
                continue
            fields = []
            if m := CITED_FIELDS.search(part):
                fields = list(dict.fromkeys(f.strip() for f in m.group(1).split(",") if f.strip()))
                part = part[:m.start()].strip()
                if not fields:
                    raise SystemExit(f"{where}: {column} has empty brackets; name the columns the source "
                                     "backs, e.g. [placement, show_order], or leave the brackets off "
                                     "if it backs the whole row")
                for f in fields:
                    if f not in facts:
                        why = "isn't something a source backs" if f in NOT_FACTS else "isn't a column of this file"
                        raise SystemExit(f"{where}: {column} names {f!r}, which {why}; the columns a source "
                                         f"can back here are {', '.join(facts)}")
                if not part:
                    raise SystemExit(
                        f"{where}: {column} has [{m.group(1).strip()}] with no source before it")
            ref, _, locator = part.partition(" ")
            citation_id = ctx.db.execute(
                "INSERT INTO citation (entity, entity_id, role, source_id, locator, data_ref)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (entity, entity_id, role, source_for(ctx, ref, column, where), locator.strip() or None,
                 where)).lastrowid
            ctx.db.executemany("INSERT INTO citation_field (citation_id, field) VALUES (?, ?)",
                               [(citation_id, f) for f in fields])


def source_for(ctx: Ctx, ref: str, column: str, where: str) -> int:
    """The source a citation's key or URL refers to; a URL not seen before is added."""
    if ref.startswith(("http://", "https://")):
        source_id = ctx.source_by_url.get(ref)
        if source_id is None:
            source_id = ctx.db.execute("INSERT INTO source (url) VALUES (?)", (ref,)).lastrowid
            ctx.source_by_url[ref] = source_id
        return source_id
    if (source_id := ctx.source_by_key.get(ref.casefold())) is None:
        raise SystemExit(
            f"{where}: {column} {ref!r} is neither a key in data/sources.csv nor a URL")
    return source_id


# What each event link gives, for messages.
EVENT_LINK_WHAT = {"teams": "list of the teams that competed", "lineup": "line-up (the running order)",
                   "placings": "placings", "awards": "awards"}


def cite_event_link(ctx: Ctx, event_id: int, column: str, text: str, where: str):
    """Record an event's link for one part of its results (EVENT_LINKS): one source, a key
    from data/sources.csv or a URL, optionally followed by a space and a locator."""
    covers = EVENT_LINKS[column]
    what = EVENT_LINK_WHAT[covers]
    if ";" in text:
        raise SystemExit(f"{where}: {column} holds one source, the one that gives the event's {what}; "
                         "cite a source for one performance in its source column in performances.csv, "
                         "and any other source for the event in source")
    if CITED_FIELDS.search(text):
        raise SystemExit(f"{where}: {column} backs the event's {what} already, so it takes no [columns]; "
                         "those are for the source and secondary_source columns")
    ref, _, locator = text.strip().partition(" ")
    ctx.db.execute(
        "INSERT INTO citation (entity, entity_id, role, source_id, locator, covers, data_ref)"
        " VALUES ('event', ?, 'primary', ?, ?, ?, ?)",
        (event_id, source_for(ctx, ref, column, where), locator.strip() or None, covers, where))


# A URL ends at whitespace, a citation separator, a CSV quote or comma, or a citation's [columns].
URL_END = frozenset(' \t\r\n;,"\'[')


def first_committed(urls: set[str]) -> dict[str, str]:
    """The day (YYYY-MM-DD) each URL was first committed to a data file, from git history.

    A source is nearly always looked at the day it's cited, so this stands in for the day it
    was retrieved when data/sources.csv doesn't say. It reads every line ever added to data/
    (except data/ekta/, which only Ekta's export writes) in one `git log`. URLs that aren't
    committed yet, or a data folder outside git, get no date."""
    import subprocess

    pending = {u for u in urls if u}
    if not pending:
        return {}
    try:
        top = subprocess.run(["git", "-C", str(DATA), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, check=True).stdout.strip()
        rel = DATA.resolve().relative_to(Path(top).resolve()).as_posix() or "."
        log = subprocess.run(
            ["git", "-C", top, "-c", "core.quotepath=off", "log", "--reverse", "--no-merges",
             "--format=%x00%as", "-p", "--unified=0", "--no-color", "--no-ext-diff", "--",
             rel, f":(exclude){rel}/ekta"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=True).stdout
    except (OSError, ValueError, subprocess.CalledProcessError):
        return {}
    found: dict[str, str] = {}
    day = None
    for line in log.splitlines():
        if line.startswith("\0"):
            day = line[1:].strip()
        elif line.startswith("+") and not line.startswith("+++") and "http" in line and day:
            for url in [u for u in pending if u in line]:
                # The whole URL, not the start of a longer one ("…/watch?v=ab" in "…/watch?v=abc").
                i = line.find(url)
                while i != -1:
                    after = i + len(url)
                    if after == len(line) or line[after] in URL_END:
                        found[url] = day
                        pending.discard(url)
                        break
                    i = line.find(url, i + 1)
            if not pending:
                break
    return found


def date_sources(ctx: Ctx):
    """Give each source with a URL the day it was first committed to a data file (see first_committed)."""
    rows = ctx.db.execute("SELECT id, url FROM source WHERE url IS NOT NULL").fetchall()
    days = first_committed({url for _, url in rows})
    ctx.db.executemany("UPDATE source SET first_committed = ? WHERE id = ?",
                       [(days[url], i) for i, url in rows if url in days])


def csv_season(value: str, where: str) -> tuple[str | None, int | None]:
    """Parse a season from a curated CSV; blank means unknown.

    Accepts '2016-17', or a bare year read as the spring of a season:
    competitions are held in the spring, so 2017 -> 2016-17."""
    if not value:
        return None, None
    if (m := SEASON_RE.match(value)) and not m.group(3):
        start = int(m.group(1))
        if int(m.group(2)) % 100 == (start + 1) % 100:
            return f"{start}-{(start + 1) % 100:02d}", start
    elif (m := YEAR_RE.match(value)) and not m.group(2):
        start = int(m.group(1)) - 1
        return f"{start}-{(start + 1) % 100:02d}", start
    raise SystemExit(
        f"{where}: season {value!r} should look like 2016-17 (or a bare year like 2017)")


def today() -> dt.date:
    return dt.date.today()


# An event (as `e`) that has already happened, so its results could be in: dated before today,
# or, with no date, in a season before this one. Use it with happened_params().
HAPPENED = "(e.date < :today OR (e.date IS NULL AND e.season < :season))"


def happened_params() -> dict[str, str]:
    """Today, and the season it's in (from July: 2026-12-04 is in 2026-27, 2027-03-01 too)."""
    d = today()
    start = d.year if d.month >= 7 else d.year - 1
    return {"today": d.isoformat(), "season": f"{start}-{(start + 1) % 100:02d}"}


def season_range(row: dict[str, str], where: str):
    start_season, start_year = csv_season(row["start_season"], where)
    end_season, end_year = csv_season(row["end_season"], where)
    if start_year is not None and end_year is not None and start_year > end_year:
        raise SystemExit(f"{where}: start_season is after end_season")
    return start_season, start_year, end_season, end_year


def seed_circuit_managers(ctx: Ctx):
    """data/circuit_managers.csv has one row per (circuit, manager, term); rows
    sharing an abbreviation (or a name, if there's no abbreviation) are the same manager.
    Other files may refer to a manager by its abbreviation or its name."""
    db = ctx.db
    details: dict[int, dict[str, str]] = {}
    for n, row in enumerate(read_csv("circuit_managers.csv"), start=2):
        where = f"data/circuit_managers.csv line {n}"
        mgr_key = key(row["abbreviation"] or row["name"])
        if not mgr_key:
            raise SystemExit(f"{where}: needs an abbreviation or a name")
        if row["circuit"] not in ctx.circuit_by_name:
            raise SystemExit(f"{where}: unknown circuit {row['circuit']!r} (see data/circuits.csv)")

        fields = {f: row[f] or None for f in ("abbreviation", "name", "website")}
        if mgr_key not in ctx.manager_by_key:
            mgr_id = db.execute(
                "INSERT INTO circuit_manager (abbreviation, name, website) VALUES (?, ?, ?)",
                (fields["abbreviation"], fields["name"], fields["website"]),
            ).lastrowid
            ctx.manager_by_key[mgr_key] = mgr_id
            details[mgr_id] = fields
        else:
            mgr_id, known = ctx.manager_by_key[mgr_key], details[ctx.manager_by_key[mgr_key]]
            for f, v in fields.items():
                if v and known[f] and v != known[f]:
                    raise SystemExit(f"{where}: {f} {v!r} contradicts earlier {known[f]!r}")
                if v and not known[f]:
                    known[f] = v
                    db.execute(f"UPDATE circuit_manager SET {f} = ? WHERE id = ?", (v, mgr_id))
        if fields["name"]:
            ctx.manager_by_key.setdefault(key(fields["name"]), mgr_id)
        ctx.manager_names[mgr_id] = fields["abbreviation"] or fields["name"] or ctx.manager_names.get(
            mgr_id)

        start_season, start_year, end_season, end_year = season_range(row, where)
        circuit_id = ctx.circuit_by_name[row["circuit"]]
        ctx.manager_terms.setdefault((mgr_id, circuit_id), []).append((start_year, end_year))
        db.execute(
            "INSERT INTO circuit_manager_term (circuit_id, circuit_manager_id, start_season,"
            " start_year, end_season, end_year, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (circuit_id, mgr_id, start_season, start_year,
             end_season, end_year, row["notes"] or None),
        )


def lookup_manager(ctx: Ctx, name: str, where: str) -> int:
    if (mgr_id := ctx.manager_by_key.get(key(name))) is None:
        raise SystemExit(
            f"{where}: unknown circuit manager {name!r} (see data/circuit_managers.csv)")
    return mgr_id


def seed_designations(ctx: Ctx):
    """data/designations.csv: each manager's own list of designations."""
    for n, row in enumerate(read_csv("designations.csv"), start=2):
        where = f"data/designations.csv line {n}"
        mgr_id = lookup_manager(ctx, row["circuit_manager"], where)
        if not row["designation"]:
            raise SystemExit(f"{where}: designation is blank")
        k = (mgr_id, key(row["designation"]))
        if k in ctx.designation_ids:
            raise SystemExit(f"{where}: {row['circuit_manager']} already has a designation "
                             f"{row['designation']!r}")
        ctx.designation_ids[k] = ctx.db.execute(
            "INSERT INTO designation (circuit_manager_id, name, description) VALUES (?, ?, ?)",
            (mgr_id, row["designation"], row["description"] or None),
        ).lastrowid


def in_term(ctx: Ctx, mgr_id: int, circuit_ids, start_year: int | None) -> bool:
    """Was the manager running any of these circuits in this season?"""
    return any((s is None or (start_year is not None and start_year >= s)) and
               (e is None or (start_year is not None and start_year <= e))
               for c in circuit_ids for s, e in ctx.manager_terms.get((mgr_id, c), []))


def give_designation(ctx: Ctx, event_id: int, mgr_id: int, des_id: int, ref: str,
                     notes: str | None = None) -> tuple[int, str] | None:
    """Record a designation. Returns the earlier (designation, ref) if this event
    already has one from this manager (nothing is written in that case)."""
    if prior := ctx.assigned.get((event_id, mgr_id)):
        return prior
    ctx.assigned[(event_id, mgr_id)] = (des_id, ref)
    ctx.db.execute(
        "INSERT INTO event_designation (event_id, circuit_manager_id, designation_id, notes,"
        " data_ref) VALUES (?, ?, ?, ?, ?)", (event_id, mgr_id, des_id, notes, ref))
    return None


def assign_designations(ctx: Ctx):
    """data/event_designations.csv: one row per (event, designation).

    An event is identified by competition + season. An event can hold designations from several managers, but only one from each."""
    db = ctx.db
    data = read_csv("event_designations.csv")
    for where, row in zip(ids.refs("event_designations.csv", data), data):
        comp_name, comp_id, circuit_ids = ctx.competition(row["competition"], where)
        season, start_year = csv_season(row["season"], where)
        if season is None:
            raise SystemExit(f"{where}: season is blank")
        mgr_id = lookup_manager(ctx, row["circuit_manager"], where)
        mgr = ctx.manager_names[mgr_id]
        des_id = ctx.designation_ids.get((mgr_id, key(row["designation"])))
        if des_id is None:
            raise SystemExit(f"{where}: {mgr} has no designation {row['designation']!r} "
                             "(see data/designations.csv)")

        event = db.execute("SELECT id, name FROM event WHERE competition_id = ? AND season = ?",
                           (comp_id, season)).fetchone()
        if event is None:
            ctx.issue(where, "warning", "designation_no_event",
                      f"No {comp_name} {season} event in data/results/events.csv or Ekta; designation skipped.")
            continue
        event_id, event_name = event

        if prior := give_designation(ctx, event_id, mgr_id, des_id, where, row["notes"] or None):
            if prior[0] != des_id:
                raise SystemExit(f"{where}: {event_name} already has a different {mgr} designation "
                                 f"from {prior[1]}; an event can have only one per manager")
            ctx.issue(where, "info", "designation_duplicate",
                      f"{event_name} {mgr} {row['designation']!r} repeats {prior[1]}.")
            continue
        ed_id = db.execute("SELECT id FROM event_designation WHERE event_id = ? AND circuit_manager_id = ?",
                           (event_id, mgr_id)).fetchone()[0]
        cite(ctx, "event_designation", ed_id, row, where)
        if not in_term(ctx, mgr_id, circuit_ids, start_year):
            ctx.issue(where, "warning", "designation_outside_term",
                      f"{event_name} is designated {mgr} {row['designation']!r}, but that season is "
                      f"outside {mgr}'s term(s) managing this circuit (see data/circuit_managers.csv).")


COMPETITION_TYPES = ("competition", "championship")
# A competition's profile: optional columns in data/competitions.csv, which Ekta fills in where they're blank.
COMPETITION_DETAILS = ("website", "logo", "email", "facebook",
                       "instagram", "twitter", "snapchat", "tiktok")


def add_competition(ctx: Ctx, name: str, circuits: str, notes: str | None, where: str,
                    ekta_org_id: str = "", aliases: str = "", school: str = "", host: str = "",
                    type: str = "", details: dict[str, str] | None = None) -> int:
    """circuits: one circuit name, or several separated by ';'. aliases: other names
    (e.g. a former name) that other files may use for this competition, ';'-separated.
    type: 'competition' (blank) or 'championship' (a circuit's national championship).
    details: any of COMPETITION_DETAILS (website, logo, contact details)."""
    type = type.strip().lower() or "competition"
    if type not in COMPETITION_TYPES:
        raise SystemExit(
            f"{where}: type must be 'competition' or 'championship' (blank = competition)")
    names = [c.strip() for c in circuits.split(";") if c.strip()]
    if not names:
        raise SystemExit(f"{where}: circuit is blank")
    for c in names:
        if c not in ctx.circuit_by_name:
            raise SystemExit(f"{where}: unknown circuit {c!r} (see data/circuits.csv)")
    all_names = [name, *(a.strip() for a in aliases.split(";") if a.strip())]
    for n in all_names:
        if key(n) in ctx.competition_keys:
            raise SystemExit(
                f"{where}: {n!r} is already a name or alias of {ctx.competition_keys[key(n)]!r}")
    details = {c: (details or {}).get(c, "").strip() or None for c in COMPETITION_DETAILS}
    comp_id = ctx.db.execute(
        f"INSERT INTO competition (name, type, school_id, host, notes, {', '.join(details)})"
        f" VALUES (?, ?, ?, ?, ?{', ?' * len(details)})",
        (name, type, school_for(ctx, school, where), host or None, notes or None, *details.values())).lastrowid
    circuit_ids = tuple(dict.fromkeys(ctx.circuit_by_name[c] for c in names))
    for c in circuit_ids:
        ctx.db.execute("INSERT INTO competition_circuit VALUES (?, ?)", (comp_id, c))
    ctx.competition_by_name[name] = (comp_id, circuit_ids)
    for n in all_names:
        ctx.competition_keys[key(n)] = name
    ctx.competition_aliases[comp_id] = all_names[1:]
    if ekta_org_id:
        ctx.ekta_override[("competition", comp_id)] = ekta_org_id
    return comp_id


# ---------------------------------------------------------------- post-checks and report


def add_result_team_seasons(ctx: Ctx):
    """A team that appears in a season's results existed that season."""
    ctx.db.execute(
        "INSERT OR IGNORE INTO team_season (team_id, season)"
        " SELECT DISTINCT p.team_id, e.season"
        " FROM performance p JOIN event e ON e.id = p.event_id"
        " WHERE e.season IS NOT NULL")


def post_checks(ctx: Ctx):
    names = [r[0] for r in ctx.db.execute("SELECT name FROM person ORDER BY name")]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if difflib.SequenceMatcher(None, key(a), key(b)).ratio() >= 0.85:
                ctx.issue(None, "warning", "similar_people",
                          f"{a!r} and {b!r} look like the same person spelled differently.")
    award_teams(ctx)
    placeholders(ctx)
    teams_without_school(ctx)


def teams_without_school(ctx: Ctx):
    """A team's location (city, state, place on the map) is its school's, so a team with no
    school has none. Teams created from an unknown name are already reported as unknown_team."""
    for team_id, name in ctx.db.execute("SELECT id, name FROM team WHERE school_id IS NULL ORDER BY name"):
        if team_id in ctx.ekta_affiliation:
            affiliation = ctx.ekta_affiliation[team_id]
            said = (f"Ekta's affiliation {affiliation!r} doesn't match a school in data/schools.csv"
                    if affiliation else "Ekta gives no affiliation")
            fix = (f"add its school to data/schools.csv (or {affiliation!r} as an alias of it), or "
                   if affiliation else "")
            ctx.issue("data/ekta/clean/teams.csv", "warning", "ekta_team_no_school",
                      f"{name}: {said}, so the team has no school and no location. To fix, {fix}set its "
                      "school in data/teams.csv (adding the team there if it isn't).")
        elif team_id in ctx.curated_team_ids:
            ctx.issue(ctx.team_ref[team_id], "warning", "team_no_school",
                      f"{name} has no school, so it has no location; fill in its school.")


# Cell values that mean "nothing" (no account, not known yet): a blank cell says that, and these
# would otherwise show as real values (a link to x.com/NA).
PLACEHOLDERS = {"na", "n/a", "n.a.", "none", "null", "nil", "-", "--", "—", "tbd", "tba", "?", "??",
                "unknown", "x"}
# Columns where one of those words is meant: ekta_org_id = none marks a team or competition not in Ekta,
# and set = none a performance with none of its team's recorded sets.
PLACEHOLDER_OK = {("teams.csv", "ekta_org_id"), ("competitions.csv",
                                                 "ekta_org_id"), ("performances.csv", "set")}
# Ekta's cleaned files, and the column that names what a row is (a fix's target).
EKTA_CLEAN = {"teams.csv": "organization_id", "competitions.csv": "organization_id",
              "events.csv": "oiid"}


def placeholders(ctx: Ctx):
    """Report placeholder values in every CSV the build reads: ours, and Ekta's (cleaned) export."""
    ekta = DATA / "ekta"
    raw = ekta / "raw" / "org_instances.csv"
    settable = set()     # Ekta columns a `set` fix can change
    if raw.exists():
        with open(raw, newline="", encoding="utf-8") as f:
            settable = set(next(csv.reader(f), [])) - {"oiid", "organization_id"}
    files = [p for p in sorted(DATA.rglob("*.csv")) if ekta / "raw" not in p.parents]
    for path in files:
        rel = path.relative_to(DATA).as_posix()
        from_ekta = path.parent == ekta / "clean"
        with open(path, newline="", encoding="utf-8") as f:
            for n, row in enumerate(csv.DictReader(f), start=2):
                ref = f"data/{rel} id {row['id']}" if rel in ids.FILES else f"data/{rel} line {n}"
                for column, value in row.items():
                    if (not isinstance(value, str) or value.strip().lower() not in PLACEHOLDERS
                            or (path.name, column) in PLACEHOLDER_OK and not from_ekta):
                        continue
                    where = ref
                    if not from_ekta:
                        ctx.issue(where, "warning", "placeholder_value",
                                  f"{column} is {value.strip()!r}, which looks like a placeholder; "
                                  "leave it blank when there's nothing to put.")
                        continue
                    target = row.get(EKTA_CLEAN.get(path.name, ""), "")
                    what = row.get("name") or row.get("competition") or target
                    fix = (f"add `set,{target},{column},,` to data/ekta/fixes.csv to blank it, or correct it in Ekta"
                           if target and column in settable else "correct it in Ekta")
                    ctx.issue(where, "warning", "placeholder_value",
                              f"Ekta has {value.strip()!r} as {what}'s {column}, which looks like a placeholder; "
                              f"{fix}.")


def award_teams(ctx: Ctx):
    """A person whose awards are for different teams: a warning when it's at one event (almost
    certainly a mistake), info otherwise (they may have moved schools or sung with two teams)."""
    awards = collections.defaultdict(list)    # person -> [(event, team, data_ref), ...]
    for person, event, team, ref in ctx.db.execute(
            "SELECT pe.name, e.name, t.name, a.data_ref FROM award_person ap"
            " JOIN person pe ON pe.id = ap.person_id JOIN award a ON a.id = ap.award_id"
            " JOIN performance p ON p.id = a.performance_id JOIN event e ON e.id = p.event_id"
            " JOIN team t ON t.id = p.team_id ORDER BY pe.name, e.season, e.date, e.name, a.id"):
        awards[person].append((event, team, ref))

    def listed(rows, events=True):
        return "; ".join(f"{team} ({event + ', ' if events else ''}{ref or 'Ekta'})" for event, team, ref in rows)

    for person, rows in awards.items():
        clashes = [event for event in dict.fromkeys(e for e, _, _ in rows)
                   if len({t for e, t, _ in rows if e == event}) > 1]
        for event in clashes:
            ctx.issue(None, "warning", "person_awards_two_teams_one_event",
                      f"{person} has awards for different teams at {event}: "
                      f"{listed((r for r in rows if r[0] == event), events=False)}. Check the team on each award, "
                      "or whether these are two people with the same name.")
        teams = {}    # team -> its first award
        for row in rows:
            teams.setdefault(row[1], row)
        if len(teams) > 1 and not clashes:
            ctx.issue(None, "info", "person_awards_several_teams",
                      f"{person} has awards for {len(teams)} teams: {listed(teams.values())}. Fine if they "
                      "moved or sang with more than one team; otherwise check the team on each award.")


def where_defined(ref: str) -> str:
    """Where a record in a report's list is defined: " — `data/results/events.csv id 3`", or " — Ekta only"."""
    return f" — `{ref}`" if ref.startswith("data/") else " — Ekta only" if ref.startswith("ekta") else ""


def write_reports(db: sqlite3.Connection, folder: Path):
    """info.md: what the archive holds. issues.md: what to check or fix."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "info.md").write_text("\n".join(info_report(db)) + "\n", encoding="utf-8")
    (folder / "issues.md").write_text("\n".join(issues_report(db)) + "\n", encoding="utf-8")


REPORT_SOURCE = "Source: `data/`. Generated by `python -m sacaa.build`; do not edit by hand."
SEVERITY_ORDER = "CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END"


def issue_sections(db: sqlite3.Connection, kinds) -> list[str]:
    """Each issue kind's own section: every issue of that kind, with the row it points at."""
    out = []
    for kind in kinds:
        out += [f"### `{kind}`", ""]
        for ref, msg, raw in db.execute(
                "SELECT data_ref, message, raw FROM import_issue WHERE kind = ? ORDER BY id", (kind,)):
            line = f"- {'`' + ref + '` ' if ref else ''}{msg}"
            if raw and raw not in msg:
                line += f" — raw: `{raw.replace(chr(10), ' ⏎ ')}`"
            out.append(line)
        out.append("")
    return out


def info_report(db: sqlite3.Connection) -> list[str]:
    def q(sql): return db.execute(sql).fetchall()
    counts = {t: q(f"SELECT count(*) FROM {t}")[0][0] for t in
              ("competition", "event", "team", "performance", "award", "person", "song", "set_item")}
    out = [
        "# Data report: information", "", REPORT_SOURCE,
        "What the archive holds. What to check or fix is in issues.md.", "",
        "| Table | Rows |", "|---|---|",
        *[f"| {t} | {n} |" for t, n in counts.items()],
        "",
        "## Ekta matches to confirm", "",
        "Teams linked to Ekta by a looser rule than an exact name. Usually right; fix any that aren't.", "",
    ]
    out += issue_sections(db, [k for k in INFO_KINDS if q(f"SELECT 1 FROM import_issue WHERE kind = '{k}'")]) \
        or ["- (none)", ""]
    out += ["## Primary sources", "",
            "How many records cite a primary source (the `source` column of the data files).", "",
            "| Records | Total | With a primary source |", "|---|---|---|"]
    for entity, label, table in (("event", "Events", "event"), ("performance", "Performances", "performance"),
                                 ("award", "Awards", "award"), ("set_item", "Set items", "set_item"),
                                 ("event_designation", "Designations", "event_designation")):
        total = q(f"SELECT count(*) FROM {table}")[0][0]
        cited = q(
            f"SELECT count(DISTINCT entity_id) FROM citation WHERE entity = '{entity}' AND role = 'primary'")[0][0]
        out.append(f"| {label} | {total} | {cited} |")
    out += ["", "## Sources by fact", "",
            ("How many of these facts a primary source backs: the event's link for that part of its "
             "results (`placings_source` and the like in events.csv), a citation that names the column in "
             "brackets (`results-post [placement]`), or one that names no columns and so backs the whole row."),
            "", "| Fact | Recorded | With a primary source |", "|---|---|---|"]
    for label, table, recorded, columns in FACTS:
        total = q(f"SELECT count(*) FROM {table} r WHERE {recorded}")[0][0]
        backed = q(
            f"SELECT count(*) FROM {table} r WHERE ({recorded}) AND {backed_by_primary(table, columns)}")[0][0]
        out.append(f"| {label} | {total} | {backed} |")
    return out


# Facts the reports count sources for: (label, table (= citation entity), which rows have it, columns).
FACTS = [("Teams that competed", "performance", "1", ["team"]),
         ("Show orders", "performance", "r.show_order IS NOT NULL", ["show_order"]),
         ("Placements", "performance", "r.placement IS NOT NULL", ["placement"]),
         ("Awards", "award", "1", ["category"]),
         ("Event dates", "event", "r.date IS NOT NULL", ["date"]),
         ("Event venues", "event", "r.venue IS NOT NULL OR r.address IS NOT NULL", ["venue", "address"])]


def backed_by_primary(entity: str, columns: list[str], alias: str = "r") -> str:
    """SQL: the record `alias` has a primary source for one of these columns (see fact_sources)."""
    names = ", ".join(f"'{c}'" for c in columns)
    return (f"EXISTS (SELECT 1 FROM fact_sources f WHERE f.entity = '{entity}' AND f.entity_id = {alias}.id"
            f" AND f.role = 'primary' AND f.field IN ({names}))")


def issues_report(db: sqlite3.Connection) -> list[str]:
    def q(sql, params=()): return db.execute(sql, params).fetchall()
    shown = ", ".join(f"'{k}'" for k in INFO_KINDS)    # these are in info.md instead
    kinds = q(f"SELECT severity, kind, count(*) FROM import_issue WHERE kind NOT IN ({shown})"
              f" GROUP BY 1, 2 ORDER BY {SEVERITY_ORDER}, 3 DESC")
    out = [
        "# Data report: issues", "", REPORT_SOURCE,
        "Problems found while importing, and gaps in the data to fill. Counts and other information are in info.md.",
        "",
        "## Issues by kind", "",
        *(["| Severity | Kind | Count |", "|---|---|---|", *[f"| {s} | `{k}` | {n} |" for s, k, n in kinds]]
          if kinds else ["(none)"]),
        "",
    ]
    out += issue_sections(db, [k for k, in q(f"SELECT kind FROM import_issue WHERE kind NOT IN ({shown})"
                                             f" GROUP BY kind ORDER BY min({SEVERITY_ORDER}), kind")])
    out += ["## Events with no results", "",
            ("Events that have already happened (dated before today, or undated in an earlier season); "
             "events still to come aren't listed."), ""]
    out += [f"- {n}{where_defined(ref)}" for n, ref in db.execute(
        f"SELECT name, coalesce(data_ref, '') FROM event e WHERE status = 'held' AND {HAPPENED} AND NOT EXISTS"
        " (SELECT 1 FROM performance p WHERE p.event_id = e.id) ORDER BY name", happened_params())] or ["- (none)"]
    out += ["", "## Events with no date", "",
            ("After combining data/results/events.csv and Ekta. Add the date to events.csv (a new row if "
             "the event only comes from Ekta), or correct it in Ekta or data/ekta/fixes.csv. "
             "Cancelled events aren't listed."), ""]
    out += [f"- {n}{where_defined(ref)}" for n, ref in q(
        "SELECT name, coalesce(data_ref, '') FROM event WHERE date IS NULL AND status != 'cancelled' ORDER BY name")
    ] or ["- (none)"]
    out += ["", "## Events with performances but no awards", "",
            ("Events with placings or other teams listed, but no awards. (Events with neither are listed above; "
             "events marked no_awards in data/results/events.csv aren't listed.)"), ""]
    out += [f"- {n}" for n, in q(
        "SELECT name FROM event e WHERE status = 'held' AND NOT no_awards"
        " AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)"
        " AND NOT EXISTS (SELECT 1 FROM award a JOIN performance p ON p.id = a.performance_id"
        " WHERE p.event_id = e.id) ORDER BY name")] or ["- (none)"]
    out += ["", "## Awards with no song", "",
            ("Awards given for a song (the categories marked has_song in data/award_categories.csv: the "
             "solos and arrangements) with no `song` in their row of data/results/awards.csv. "
             "Newest events first."), ""]
    no_song = collections.defaultdict(list)
    for event, category, team, ref in q(
            "SELECT e.name, ac.name, t.name, a.data_ref FROM award a"
            " JOIN award_category ac ON ac.id = a.category_id JOIN performance p ON p.id = a.performance_id"
            " JOIN event e ON e.id = p.event_id JOIN team t ON t.id = p.team_id"
            " WHERE ac.has_song AND a.song_title IS NULL ORDER BY e.season DESC, e.name, a.id"):
        no_song[event].append(f"{category} ({team}), `{ref}`")
    out += [f"- {event} — {'; '.join(awards)}" for event, awards in no_song.items()] or ["- (none)"]
    # Only shown when there's something to fix: most competitions have a school.
    no_school = q(
        "SELECT eh.competition, group_concat(eh.season, ', ') FROM"
        " (SELECT * FROM event_host ORDER BY season) eh JOIN event e ON e.id = eh.event_id"
        " JOIN competition c ON c.id = e.competition_id"
        " WHERE eh.school IS NULL AND e.status = 'held' AND c.type != 'championship'"
        " GROUP BY eh.competition ORDER BY eh.competition")
    if no_school:
        out += ["", "## Events with no school", "",
                ("Held events with no school in data/results/events.csv or data/competitions.csv (nor from Ekta). "
                 "For a competition held somewhere new each year, give each season's school in events.csv. "
                 "Championships aren't listed: they're placed by their venue instead."), ""]
        out += [f"- {comp}: {seasons}" for comp, seasons in no_school]
    out += ["", "## Championship editions without a mapped venue", "",
            ("Held, in-person editions of a championship whose venue has no position, so the map can't place "
             "the championship there. Add the venue (or this spelling of it, as an alias) to data/venues.csv "
             "with its latitude and longitude."), ""]
    out += [f"- {name} — " + (f"venue {venue!r} isn't in data/venues.csv" if venue and vid is None else
                              f"venue {venue!r} has no latitude and longitude in data/venues.csv" if venue else
                              "no venue given") for name, venue, vid in q(
        "SELECT e.name, e.venue, e.venue_id FROM event e JOIN competition c ON c.id = e.competition_id"
        " LEFT JOIN venue v ON v.id = e.venue_id WHERE c.type = 'championship' AND e.status = 'held'"
        " AND coalesce(e.format, '') != 'virtual' AND v.latitude IS NULL ORDER BY e.name")] or ["- (none)"]
    out += ["", "## Songs with no artist", "",
            ("Songs in data/songs.csv with neither artists nor composers. Only a title is needed to use a song "
             "in a set, but who it's by makes it findable."), ""]
    out += [f"- {t} — `{ref}`" for t, ref in q(
        "SELECT title, data_ref FROM song s WHERE NOT EXISTS (SELECT 1 FROM song_artist sa WHERE sa.song_id = s.id)"
        " ORDER BY title COLLATE NOCASE")] or ["- (none)"]
    out += ["", "## Full line-ups without a complete show order", "",
            ("Events that list every team that competed (not just the placings), where at least one team "
             "has no `show_order` in data/results/performances.csv."), ""]
    out += [f"- {n} — show order for {known} of {total} teams" for n, known, total in q(
        "SELECT e.name, count(p.show_order), count(*) FROM event e JOIN performance p ON p.event_id = e.id"
        " GROUP BY e.id HAVING count(*) > count(p.placement) AND count(p.show_order) < count(*)"
        " ORDER BY e.name")] or ["- (none)"]
    out += ["", "## Events missing a results source", "",
            ("Events with results recorded but no link to where a part of them comes from: "
             "`teams_source` (once any team is in, unless the event has a `lineup_source`: a running "
             "order lists every team), `lineup_source` (once any show order is), "
             "`placings_source` (once any placing is) and `awards_source` (once any award is) in "
             "data/results/events.csv."), ""]
    missing = []
    for name, ref, *parts in q(
            "SELECT e.name, coalesce(e.data_ref, ''),"
            + ", ".join(f"EXISTS ({sql}) AND NOT EXISTS (SELECT 1 FROM citation ci WHERE ci.entity = 'event'"
                        f" AND ci.entity_id = e.id AND ci.covers = '{covers}')"
                        for covers, sql in EVENT_LINK_NEEDED.items())
            + " FROM event e ORDER BY e.season DESC, e.name"):
        if any(parts):
            columns = [c for (c, covers), lacking in zip(EVENT_LINKS.items(), parts) if lacking]
            missing.append(f"- {name} — {', '.join(columns)}{where_defined(ref)}")
    out += missing or ["- (none)"]
    return out


# Whether each part of an event's results (event e) is recorded: any team, show order, placing, award.
EVENT_PART_RECORDED = {
    "teams": "SELECT 1 FROM performance p WHERE p.event_id = e.id",
    "lineup": "SELECT 1 FROM performance p WHERE p.event_id = e.id AND p.show_order IS NOT NULL",
    "placings": "SELECT 1 FROM performance p WHERE p.event_id = e.id AND p.placement IS NOT NULL",
    "awards": "SELECT 1 FROM award a JOIN performance p ON p.id = a.performance_id WHERE p.event_id = e.id",
}

# When an event needs each link: once that part is recorded. A line-up lists every team that
# competed, so it stands in for the list of teams.
EVENT_LINK_NEEDED = {
    **EVENT_PART_RECORDED,
    "teams": EVENT_PART_RECORDED["teams"] + " AND NOT EXISTS (SELECT 1 FROM citation ci"
    " WHERE ci.entity = 'event' AND ci.entity_id = e.id AND ci.covers = 'lineup')",
}


# ---------------------------------------------------------------- main


def build(db_path: Path = DEFAULT_DB, reports: Path = DEFAULT_REPORTS):
    """Build into a temporary file and only replace db_path if everything succeeds,
    so a failed build never leaves a half-built database behind.

    An existing db_path gets the new contents copied into it (in one transaction)
    rather than being swapped for a new file: a running Datasette keeps the file
    open, and this way it sees the new data without a restart."""
    tmp = db_path.with_suffix(".db.tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        populate(db)
        write_reports(db, reports)
    except BaseException:
        db.close()
        tmp.unlink(missing_ok=True)
        raise
    if not db_path.exists():
        db.close()
        tmp.replace(db_path)
        return
    dst = sqlite3.connect(db_path)
    try:
        db.backup(dst)
    finally:
        dst.close()
        db.close()
        tmp.unlink(missing_ok=True)


def setup(db: sqlite3.Connection) -> Ctx:
    """Create the schema and load everything that comes before results: sources,
    circuits, managers, designations, categories, teams and competitions."""
    db.executescript((ROOT / "schema.sql").read_text())
    ctx = Ctx(db)
    seed_sources(ctx)
    seed(ctx)
    for n, row in enumerate(read_csv("competitions.csv"), start=2):
        add_competition(ctx, row["name"], row["circuit"], row["notes"], f"data/competitions.csv line {n}",
                        row.get("ekta_org_id", ""), row.get("aliases", ""),
                        row.get("school", ""), row.get("host", ""), row.get("type", ""),
                        {c: row[c] for c in COMPETITION_DETAILS if c in row})
    return ctx


def populate(db: sqlite3.Connection):
    from . import ekta, results

    ctx = setup(db)
    snapshot = ekta.load(ctx)
    if snapshot:
        ekta.link_identities(ctx, snapshot)

    # events.csv first, then Ekta's events (filling in what events.csv leaves blank),
    # then the performances, awards and links, which can refer to events from either.
    results.load_results(ctx, after_events=(
        lambda: ekta.link_events(ctx, snapshot)) if snapshot else None)
    link_venues(ctx)
    add_result_team_seasons(ctx)
    assign_designations(ctx)
    date_sources(ctx)
    post_checks(ctx)
    db.commit()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--reports", type=Path, default=DEFAULT_REPORTS,
                    help="folder for info.md and issues.md")
    args = ap.parse_args()
    build(args.db, args.reports)
    db = sqlite3.connect(args.db)
    for t in ("competition", "event", "team", "performance", "award", "person", "song", "set_item", "import_issue"):
        print(f"{t:>14}: {db.execute(f'SELECT count(*) FROM {t}').fetchone()[0]}")
    print(f"Wrote {args.db.relative_to(ROOT)}, {(args.reports / 'info.md').relative_to(ROOT)}"
          f" and {(args.reports / 'issues.md').relative_to(ROOT)}")


if __name__ == "__main__":
    # Run through the package module so sacaa.ekta and this file share one copy.
    from sacaa.build import main as _main
    _main()
