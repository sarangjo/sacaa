"""Build sacaa.db from the CSVs in data/ (and an Ekta snapshot in data/ekta/, if present).

The database is rebuilt from scratch on every run, so fixes belong in
data/*.csv, never in the .db file itself.

    uv run python -m sacaa.build
"""

from __future__ import annotations

import argparse
import csv
import difflib
import re
import sqlite3
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DEFAULT_DB = ROOT / "sacaa.db"
DEFAULT_REPORT = ROOT / "reports" / "import_report.md"

# Teams in data/teams.csv belong to this circuit.
A_CAPPELLA = "A Cappella"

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
    competition_by_name: dict[str, tuple[int, tuple[int, ...]]] = field(default_factory=dict)  # -> (id, circuits)
    competition_keys: dict[str, str] = field(default_factory=dict)   # name/alias key -> competition name
    competition_aliases: dict[int, list[str]] = field(default_factory=dict)
    source_by_key: dict[str, int] = field(default_factory=dict)     # casefolded key -> source id
    school_by_key: dict[str, int] = field(default_factory=dict)     # short name key -> school id
    source_by_url: dict[str, int] = field(default_factory=dict)
    circuit_by_ekta: dict[str, int] = field(default_factory=dict)
    ekta_override: dict[tuple[str, int], str] = field(default_factory=dict)  # ('team'|'competition', id) -> org id / 'none'
    assigned: dict[tuple[int, int], tuple[int, str]] = field(default_factory=dict)  # (event, manager) -> (designation, ref)
    elevated_designation: dict[int, int] = field(default_factory=dict)  # manager -> designation
    # Filled in by sacaa.ekta when an Ekta snapshot is present.
    team_by_org: dict[str, int] = field(default_factory=dict)
    comp_by_org: dict[str, int] = field(default_factory=dict)
    event_by_oiid: dict[str, int] = field(default_factory=dict)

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
            "INSERT OR IGNORE INTO team_alias (alias, team_id) VALUES (?, ?)", (squash(raw), team_id)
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

    # ---- performances

    def performance(self, event_id, team_id, ref, placement=None, label=None, video=None) -> int:
        row = self.db.execute(
            "SELECT id, placement, video_url FROM performance WHERE event_id = ? AND team_id = ?",
            (event_id, team_id),
        ).fetchone()
        if row is None:
            return self.db.execute(
                "INSERT INTO performance (event_id, team_id, placement, placement_label, video_url,"
                " data_ref) VALUES (?, ?, ?, ?, ?, ?)",
                (event_id, team_id, placement, label, video, ref),
            ).lastrowid
        perf_id, old_placement, old_video = row
        if placement is not None:
            if old_placement is not None and old_placement != placement:
                self.issue(ref, "warning", "duplicate_placement",
                           f"{self.team_names[team_id]} is listed in two placements at the same event.")
            else:
                self.db.execute(
                    "UPDATE performance SET placement = ?, placement_label = ?, data_ref = ?"
                    " WHERE id = ?", (placement, label, ref, perf_id))
        if video and not old_video:
            self.db.execute("UPDATE performance SET video_url = ? WHERE id = ?", (video, perf_id))
        return perf_id


# ---------------------------------------------------------------- seeding


def read_csv(name: str) -> list[dict[str, str]]:
    with open(DATA / name, newline="", encoding="utf-8") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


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

    for n, row in enumerate(read_csv("schools.csv"), start=2):
        where = f"data/schools.csv line {n}"
        if not row["short_name"]:
            raise SystemExit(f"{where}: short_name is blank")
        if key(row["short_name"]) in ctx.school_by_key:
            raise SystemExit(f"{where}: school {row['short_name']!r} is listed twice")
        lat, lon = coordinate(row.get("latitude", ""), 90, where), coordinate(row.get("longitude", ""), 180, where)
        if (lat is None) != (lon is None):
            raise SystemExit(f"{where}: give both latitude and longitude, or neither")
        ctx.school_by_key[key(row["short_name"])] = db.execute(
            "INSERT INTO school (short_name, name, city, state, latitude, longitude, notes)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (row["short_name"], row["name"] or None, row.get("city") or None, row.get("state") or None,
             lat, lon, row["notes"] or None)).lastrowid

    a_cappella = ctx.circuit_by_name[A_CAPPELLA]
    for n, row in enumerate(read_csv("teams.csv"), start=2):
        school_id = school_for(ctx, row["school"], f"data/teams.csv line {n}")
        team_id = db.execute(
            "INSERT INTO team (name, circuit_id, school_id) VALUES (?, ?, ?)",
            (row["name"], a_cappella, school_id),
        ).lastrowid
        ctx.team_names[team_id] = row["name"]
        ctx.curated_team_ids.add(team_id)
        if row.get("ekta_org_id"):
            ctx.ekta_override[("team", team_id)] = row["ekta_org_id"]
        for name in [row["name"], *row["aliases"].split(";")]:
            if name.strip():
                k = (a_cappella, key(name))
                if k in ctx.team_by_key and ctx.team_by_key[k] != team_id:
                    raise SystemExit(f"teams.csv: alias {name!r} is assigned to two teams")
                ctx.team_by_key[k] = team_id

    for n, row in enumerate(read_csv("award_categories.csv"), start=2):
        if row["kind"] not in ("individual", "team"):
            raise SystemExit(f"data/award_categories.csv line {n}: kind must be 'individual' or 'team'")
        ctx.category_ids[row["name"]] = db.execute(
            "INSERT INTO award_category (name, kind, description) VALUES (?, ?, ?)",
            (row["name"], row["kind"], row["description"] or None)).lastrowid
        ctx.category_kind[row["name"]] = row["kind"]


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
            raise SystemExit(f"{where}: key must be a short name with no spaces or ';' (e.g. asa-xlsx)")
        if k.startswith(("http://", "https://")):
            raise SystemExit(f"{where}: key can't be a URL; put the URL in the url column")
        if k.casefold() in ctx.source_by_key:
            raise SystemExit(f"{where}: source key {k!r} is listed twice")
        url = row["url"] or None
        if url and url in ctx.source_by_url:
            raise SystemExit(f"{where}: url is already listed for another source")
        source_id = ctx.db.execute(
            "INSERT INTO source (key, type, title, url, author, published, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (k, row["type"] or None, row["title"] or None, url, row["author"] or None,
             row["published"] or None, row["notes"] or None)).lastrowid
        ctx.source_by_key[k.casefold()] = source_id
        if url:
            ctx.source_by_url[url] = source_id


def cite(ctx: Ctx, entity: str, entity_id: int, row: dict, where: str):
    """Record the citations in a data row's source (primary) and secondary_source columns.

    Each column holds one or more citations separated by ';'. A citation is a key
    from data/sources.csv or a URL, optionally followed by a space and a locator
    (a timestamp, page or cell): "asa-xlsx A3!L7", "https://youtu.be/abc 1:02:15"."""
    for role, column in (("primary", "source"), ("secondary", "secondary_source")):
        for part in (row.get(column) or "").split(";"):
            part = part.strip()
            if not part:
                continue
            ref, _, locator = part.partition(" ")
            if ref.startswith(("http://", "https://")):
                source_id = ctx.source_by_url.get(ref)
                if source_id is None:
                    source_id = ctx.db.execute("INSERT INTO source (url) VALUES (?)", (ref,)).lastrowid
                    ctx.source_by_url[ref] = source_id
            elif (source_id := ctx.source_by_key.get(ref.casefold())) is None:
                raise SystemExit(f"{where}: {column} {ref!r} is neither a key in data/sources.csv nor a URL")
            ctx.db.execute(
                "INSERT INTO citation (entity, entity_id, role, source_id, locator, data_ref)"
                " VALUES (?, ?, ?, ?, ?, ?)", (entity, entity_id, role, source_id, locator.strip() or None, where))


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
    raise SystemExit(f"{where}: season {value!r} should look like 2016-17 (or a bare year like 2017)")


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
        ctx.manager_names[mgr_id] = fields["abbreviation"] or fields["name"] or ctx.manager_names.get(mgr_id)

        start_season, start_year, end_season, end_year = season_range(row, where)
        circuit_id = ctx.circuit_by_name[row["circuit"]]
        ctx.manager_terms.setdefault((mgr_id, circuit_id), []).append((start_year, end_year))
        db.execute(
            "INSERT INTO circuit_manager_term (circuit_id, circuit_manager_id, start_season,"
            " start_year, end_season, end_year, notes) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (circuit_id, mgr_id, start_season, start_year, end_season, end_year, row["notes"] or None),
        )


def lookup_manager(ctx: Ctx, name: str, where: str) -> int:
    if (mgr_id := ctx.manager_by_key.get(key(name))) is None:
        raise SystemExit(f"{where}: unknown circuit manager {name!r} (see data/circuit_managers.csv)")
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
        elevated = row.get("elevated", "").lower() in ("yes", "y", "1", "true")
        if elevated and mgr_id in ctx.elevated_designation:
            raise SystemExit(f"{where}: {row['circuit_manager']} already has an elevated designation; "
                             "only one designation per manager can mark its own competition")
        ctx.designation_ids[k] = ctx.db.execute(
            "INSERT INTO designation (circuit_manager_id, name, description, elevated) VALUES (?, ?, ?, ?)",
            (mgr_id, row["designation"], row["description"] or None, int(elevated)),
        ).lastrowid
        if elevated:
            ctx.elevated_designation[mgr_id] = ctx.designation_ids[k]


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

    An event is identified by competition + season + label; label is blank for
    the usual edition, or e.g. 'Non-Bid' for a second edition in the same season.
    An event can hold designations from several managers, but only one from each."""
    db = ctx.db
    for n, row in enumerate(read_csv("event_designations.csv"), start=2):
        where = f"data/event_designations.csv line {n}"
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

        label = row["label"] or None
        event = db.execute(
            "SELECT id, name FROM event WHERE competition_id = ? AND season = ?"
            " AND (label = ? COLLATE NOCASE OR (label IS NULL AND ? IS NULL))",
            (comp_id, season, label, label),
        ).fetchone()
        if event is None:
            others = [l or "(no label)" for l, in db.execute(
                "SELECT label FROM event WHERE competition_id = ? AND season = ?", (comp_id, season))]
            hint = f" Editions that season: {', '.join(others)}." if others else ""
            ctx.issue(where, "warning", "designation_no_event",
                      f"No {comp_name} {season}{f' ({label})' if label else ''} event "
                      f"in data/results/events.csv or Ekta; designation skipped.{hint}")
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


def add_competition(ctx: Ctx, name: str, circuits: str, notes: str | None, where: str,
                    ekta_org_id: str = "", aliases: str = "", school: str = "", host: str = "",
                    type: str = "") -> int:
    """circuits: one circuit name, or several separated by ';'. aliases: other names
    (e.g. a former name) that other files may use for this competition, ';'-separated.
    type: 'competition' (blank) or 'championship' (a circuit's national championship)."""
    type = type.strip().lower() or "competition"
    if type not in COMPETITION_TYPES:
        raise SystemExit(f"{where}: type must be 'competition' or 'championship' (blank = competition)")
    names = [c.strip() for c in circuits.split(";") if c.strip()]
    if not names:
        raise SystemExit(f"{where}: circuit is blank")
    for c in names:
        if c not in ctx.circuit_by_name:
            raise SystemExit(f"{where}: unknown circuit {c!r} (see data/circuits.csv)")
    all_names = [name, *(a.strip() for a in aliases.split(";") if a.strip())]
    for n in all_names:
        if key(n) in ctx.competition_keys:
            raise SystemExit(f"{where}: {n!r} is already a name or alias of {ctx.competition_keys[key(n)]!r}")
    comp_id = ctx.db.execute(
        "INSERT INTO competition (name, type, school_id, host, notes) VALUES (?, ?, ?, ?, ?)",
        (name, type, school_for(ctx, school, where), host or None, notes or None)).lastrowid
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
        "INSERT INTO team_season (team_id, season, season_start_year, source)"
        " SELECT DISTINCT p.team_id, e.season, e.season_start_year, 'results'"
        " FROM performance p JOIN event e ON e.id = p.event_id"
        " WHERE e.season_start_year IS NOT NULL"
        " ON CONFLICT (team_id, season_start_year) DO UPDATE SET source = 'ekta+results'"
        " WHERE source = 'ekta'")


def check_championships(ctx: Ctx):
    """A championship-type competition and its manager's elevated designation
    (e.g. ASA Championship) say the same thing in two places; flag disagreements."""
    for event_id, event_name, ref, managers in ctx.db.execute(
            "SELECT e.id, e.name, e.data_ref, group_concat(DISTINCT t.circuit_manager_id)"
            " FROM event e JOIN competition c ON c.id = e.competition_id"
            " JOIN competition_circuit cc ON cc.competition_id = c.id"
            " LEFT JOIN circuit_manager_term t ON t.circuit_id = cc.circuit_id"
            "  AND (t.start_year IS NULL OR e.season_start_year >= t.start_year)"
            "  AND (t.end_year IS NULL OR e.season_start_year <= t.end_year)"
            " WHERE c.type = 'championship' AND NOT EXISTS (SELECT 1 FROM event_designation ed"
            "  JOIN designation d ON d.id = ed.designation_id WHERE ed.event_id = e.id AND d.elevated = 1)"
            " GROUP BY e.id ORDER BY e.id").fetchall():
        mgrs = [ctx.manager_names[int(m)] for m in (managers or "").split(",")
                if m and int(m) in ctx.elevated_designation]
        if mgrs:
            ctx.issue(ref, "warning", "championship_not_designated",
                      f"{event_name} is a championship, but has no {' or '.join(mgrs)} championship designation "
                      "(see data/event_designations.csv).")
    for ed_ref, event_name, mgr, des in ctx.db.execute(
            "SELECT ed.data_ref, e.name, cm.abbreviation, d.name FROM event_designation ed"
            " JOIN designation d ON d.id = ed.designation_id AND d.elevated = 1"
            " JOIN circuit_manager cm ON cm.id = ed.circuit_manager_id"
            " JOIN event e ON e.id = ed.event_id JOIN competition c ON c.id = e.competition_id"
            " WHERE c.type != 'championship' ORDER BY ed.id"):
        ctx.issue(ed_ref, "warning", "designation_not_championship",
                  f"{event_name} has {mgr}'s {des!r} designation, but its competition isn't a championship "
                  "(set type = championship in data/competitions.csv).")


def post_checks(ctx: Ctx):
    check_championships(ctx)
    names = [r[0] for r in ctx.db.execute("SELECT name FROM person ORDER BY name")]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            if difflib.SequenceMatcher(None, key(a), key(b)).ratio() >= 0.85:
                ctx.issue(None, "warning", "similar_people",
                          f"{a!r} and {b!r} look like the same person spelled differently.")


def write_report(db: sqlite3.Connection, path: Path):
    q = lambda sql: db.execute(sql).fetchall()  # noqa: E731
    counts = {t: q(f"SELECT count(*) FROM {t}")[0][0] for t in
              ("competition", "event", "team", "performance", "award", "person")}
    out = [
        "# Import report",
        "",
        "Source: `data/`. Generated by `python -m sacaa.build`; do not edit by hand.",
        "",
        "| Table | Rows |", "|---|---|",
        *[f"| {t} | {n} |" for t, n in counts.items()],
        "",
        "## Issues by kind",
        "",
        "| Severity | Kind | Count |", "|---|---|---|",
        *[f"| {s} | `{k}` | {n} |" for s, k, n in q(
            "SELECT severity, kind, count(*) FROM import_issue GROUP BY 1, 2"
            " ORDER BY CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, 3 DESC")],
        "",
    ]
    for kind, in q("SELECT kind FROM import_issue GROUP BY kind ORDER BY"
                   " min(CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END), kind"):
        out += [f"### `{kind}`", ""]
        for ref, msg, raw in db.execute(
                "SELECT data_ref, message, raw FROM import_issue WHERE kind = ? ORDER BY id", (kind,)):
            line = f"- {'`' + ref + '` ' if ref else ''}{msg}"
            if raw and raw not in msg:
                line += f" — raw: `{raw.replace(chr(10), ' ⏎ ')}`"
            out.append(line)
        out.append("")
    out += ["## Primary sources", "",
            "How many records cite a primary source (the `source` column of the data files).", "",
            "| Records | Total | With a primary source |", "|---|---|---|"]
    for entity, label, table in (("event", "Events", "event"), ("performance", "Placements", "performance"),
                                 ("award", "Awards", "award"), ("link", "Links", "link"),
                                 ("event_designation", "Designations", "event_designation")):
        where = " WHERE placement IS NOT NULL" if table == "performance" else ""
        total = q(f"SELECT count(*) FROM {table}{where}")[0][0]
        cited = q(f"SELECT count(DISTINCT entity_id) FROM citation WHERE entity = '{entity}' AND role = 'primary'")[0][0]
        out.append(f"| {label} | {total} | {cited} |")
    out.append("")
    out += ["## Events with no results", ""]
    out += [f"- {n}" for n, in q(
        "SELECT name FROM event e WHERE status = 'held' AND NOT EXISTS"
        " (SELECT 1 FROM performance p WHERE p.event_id = e.id)"
        " AND NOT EXISTS (SELECT 1 FROM award a WHERE a.event_id = e.id) ORDER BY name")] or ["- (none)"]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- main


def build(db_path: Path = DEFAULT_DB, report: Path = DEFAULT_REPORT):
    """Build into a temporary file and only replace db_path if everything succeeds,
    so a failed build never leaves a half-built database behind."""
    tmp = db_path.with_suffix(".db.tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    try:
        populate(db)
        write_report(db, report)
    except BaseException:
        db.close()
        tmp.unlink(missing_ok=True)
        raise
    db.close()
    tmp.replace(db_path)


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
                        row.get("school", ""), row.get("host", ""), row.get("type", ""))
    return ctx


def populate(db: sqlite3.Connection):
    from . import ekta, results

    ctx = setup(db)
    snapshot = ekta.load(ctx)
    if snapshot:
        ekta.link_identities(ctx, snapshot)

    results.load_results(ctx)

    if snapshot:
        ekta.link_seasons(ctx, snapshot)
    add_result_team_seasons(ctx)
    assign_designations(ctx)
    if snapshot:
        ekta.apply_designations(ctx, snapshot)
    post_checks(ctx)
    db.commit()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--report", type=Path, default=DEFAULT_REPORT)
    args = ap.parse_args()
    build(args.db, args.report)
    db = sqlite3.connect(args.db)
    for t in ("competition", "event", "team", "performance", "award", "person", "import_issue"):
        print(f"{t:>14}: {db.execute(f'SELECT count(*) FROM {t}').fetchone()[0]}")
    print(f"Wrote {args.db.relative_to(ROOT)} and {args.report.relative_to(ROOT)}")


if __name__ == "__main__":
    # Run through the package module so sacaa.ekta and this file share one copy.
    from sacaa.build import main as _main
    _main()
