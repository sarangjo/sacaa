"""Add results rows to the CSVs from a form in Datasette. For local use only.

    uv run datasette sacaa.db -m metadata.yml --plugins-dir plugins

then open http://localhost:8001/-/add-results (also in Datasette's menu).

The CSVs stay the source of truth: a row typed into a form is appended to
data/results/performances.csv or awards.csv, and the database is rebuilt. If the
build rejects the row (an unknown team, a typo in a category), the CSV is put back
as it was and the error is shown next to the form.

The team form also takes the team's other videos and links (alternates, or every
part of a video in parts), written to data/results/links.csv: video_url holds the main
video only, and is blank for a video in parts.

Any performance or award row of an event can also be edited or deleted, along with
a performance's links. Rows are found by their id (see sacaa/ids.py), and a new row
gets the next one. Only those lines of the CSVs are rewritten (the others keep their
exact text), and a row that changed since the page was loaded is never overwritten.
The event page also has a form for the event's videos (livestream, playlist) and its four
results sources (teams_source, lineup_source, placings_source, awards_source) in
data/results/events.csv, saved to the event's row; an event that's only in Ekta gets a row.
The rest of an event, and its other links, are edited in the CSVs by hand.

An award goes to a team's performance, so the award form only offers the teams
already added to the event.

A team the build doesn't know (in the event's circuits) leads to a page for creating
it: confirming that page inserts the team into data/teams.csv (in name order) and adds
the performance, with one rebuild. Undo then removes both, unless the team has other
results by then.

A file that's open in LibreOffice (it has a .~lock.<name># file beside it) is never
written, since saving it there would undo the change.

Anyone who can reach the server can write to data/, so don't load this plugin
(plugins/sacaa_editor.py) on a public Datasette.
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import re
import sqlite3
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from datasette import hookimpl
from datasette.database import Database
from datasette.utils.asgi import Response

from . import build as b
from . import ids
from .ids import Record
from .results import LINK_KINDS, URL

BASE = "/-/add-results"
TEMPLATES = Path(__file__).parent / "templates"

# Every form: its CSV and the columns it fills in (competition and season come from the event).
FORMS = {
    "performances": ("results/performances.csv",
                   ["placement", "show_order", "team", "title", "set", "video_url", "timestamp", "notes",
                    "source", "secondary_source"]),
    "awards": ("results/awards.csv",
               ["category", "people", "team", "whole_team", "song",
                "notes", "source", "secondary_source"]),
}
EVENTS = "results/events.csv"
# The event form's boxes: its videos, then its source for each part of the results (build.EVENT_LINKS).
EVENT_VIDEOS = {"livestream": "Livestream (the whole show)", "playlist": "Playlist (the teams' sets)"}
EVENT_SOURCES = {"teams_source": "Teams that competed", "lineup_source": "Line-up (running order)",
                 "placings_source": "Placings", "awards_source": "Awards"}
EVENT_FIELDS = (*EVENT_VIDEOS, *EVENT_SOURCES)
# Kept from the row just added, since the next row usually comes from the same place.
STICKY = ("source", "secondary_source")

_lock = threading.Lock()   # one change to data/ and one rebuild at a time


class EditError(Exception):
    pass


class NewTeam(EditError):
    """The row names a team the build doesn't know: the editor offers to create it."""

    def __init__(self, message: str, name: str, where: str):
        super().__init__(message)
        self.name, self.where = name, where


@dataclass
class Change:
    id: int                                     # the new row's id
    new_issues: list[tuple[str, str]] = field(default_factory=list)   # (severity, message)
    links: list[int] = field(default_factory=list)                  # ids of the links.csv rows added with it
    team_line: int | None = None                                    # data/teams.csv line of a team created with it


# ---------------------------------------------------------------- CSV changes


def same_event(row: dict[str, str], competition: str, season: str) -> bool:
    """Whether a CSV row is for this event, reading its competition and season the way the
    build does: by name or alias (A3 for All-American Awaaz), and 2017 as 2016-17. A
    competition that's only in Ekta isn't in competitions.csv; the build knows it by its
    own name, so the row's name is compared with it directly."""
    try:
        row_season, _ = b.csv_season((row.get("season") or "").strip(), "")
    except SystemExit:
        return False
    names = {b.key(n): c["name"] for c in b.read_csv("competitions.csv")
             for n in [c["name"], *c["aliases"].split(";")] if n.strip()}
    written = b.key(row.get("competition") or "")
    same = names[written] == competition if written in names else written == b.key(competition)
    return row_season == season and same


YOUTUBE_HOSTS = {"youtu.be", "youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com"}


def strip_share_id(url: str) -> str:
    """Drop the si= tracking parameter YouTube adds to links copied with its Share button:
    https://youtu.be/abc?si=xyz -> https://youtu.be/abc. Other parameters (t=, list=) stay."""
    parts = urllib.parse.urlsplit(url)
    if parts.hostname not in YOUTUBE_HOSTS:
        return url
    query = "&".join(q for q in parts.query.split("&") if q and not q.startswith("si="))
    return urllib.parse.urlunsplit(parts._replace(query=query)) if query != parts.query else url


def clean_links(value: str) -> str:
    """strip_share_id on every URL in a field (a source can hold several, each with a locator).
    A URL ends at whitespace, ';' or ',' (YouTube links never contain them), so a list of
    links loses only the si= parts."""
    return URL.sub(lambda m: strip_share_id(m.group(0)), value)


def _path(form: str) -> Path:
    return b.DATA / FORMS[form][0]


def append_row(form: str, row: dict[str, str]) -> int:
    """Append a row to the form's CSV, in its column order, with the next id. Returns the id."""
    return _append(FORMS[form][0], row)


def _append(rel: str, row: dict[str, str]) -> int:
    path = b.DATA / rel
    header = ids.raw_records(path)[0]
    if unknown := set(row) - set(header):
        raise EditError(f"data/{rel} has no column {', '.join(sorted(unknown))}")
    return ids.append(path, row)


def remove_row(form: str, row_id: int, competition: str, season: str) -> dict[str, str]:
    """Remove the form's row with this id, which must belong to this event. Returns the row."""
    rec = find_row(form, row_id, competition, season)
    ids.rewrite(_path(form), {row_id: None})
    return rec.values


def _originals(rels) -> dict[Path, str]:
    """The text of each file about to change, to put back if the build rejects the change.
    A file that's open in LibreOffice is left alone: saving it there would undo the change."""
    out = {}
    for rel in rels:
        path = b.DATA / rel
        if (path.parent / f".~lock.{path.name}#").exists():
            raise EditError(f"data/{rel} is open in LibreOffice; close it there and try again")
        out[path] = path.read_text(encoding="utf-8")
    return out


def _issues(db_path: Path) -> set[tuple[str, str, str, str]]:
    if not db_path.exists():
        return set()
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        return set(db.execute("SELECT severity, kind, coalesce(data_ref, ''), message FROM import_issue"))


def _rebuild(originals: dict[Path, str], db_path: Path, reports: Path) -> list[tuple[str, str]]:
    """Rebuild after changing the files in `originals` ({path: text before the change});
    on failure, put them all back and raise EditError. Returns the new warnings."""
    before = _issues(db_path)

    def restore():
        for path, text in originals.items():
            path.write_text(text, encoding="utf-8")

    try:
        b.build(db_path, reports)
    except SystemExit as e:
        restore()
        if isinstance(e, b.UnknownTeam):
            raise NewTeam(str(e), e.name, e.where) from None
        raise EditError(str(e)) from None
    except BaseException:
        restore()
        raise
    return [(s, m) for s, _, _, m in sorted(_issues(db_path) - before)]


LINK_FIELDS = ("kind", "url", "notes")
_LINK_KEY = re.compile(r"link-(\d+)-(\w+)")


def link_entries(values: dict[str, str]) -> list[dict]:
    """The links typed into a team form, in order: boxes named link-1-kind, link-1-url,
    link-1-notes, ... A link already in links.csv also has link-N-id and link-N-version."""
    numbers = sorted({int(m.group(1)) for k in values if (m := _LINK_KEY.fullmatch(k))})
    out = []
    for n in numbers:
        get = lambda f, n=n: (values.get(f"link-{n}-{f}") or "").strip()
        out.append({"id": ids.parse(get("id")), "version": get("version"),
                    "kind": get("kind") or LINK_KINDS[0], "url": clean_links(get("url")), "notes": get("notes")})
    return out


def _check_videos(row: dict[str, str], links: list[dict]) -> None:
    """What the build would reject, said in the form's terms."""
    if len(URL.findall(row.get("video_url", ""))) > 1:
        raise EditError("the Video URL box takes one video, the main one; add each of the others as a link")
    if row.get("video_url", "").strip() and any(x["kind"] == "part" and x["url"] for x in links):
        raise EditError("a video in parts has no main video: add every part as a link (Part 1, Part 2, ...) "
                        "and leave the Video URL box blank")
    for n, link in enumerate(links, 1):
        if link["kind"] not in LINK_KINDS:
            raise EditError(f"link {n}: kind must be one of {', '.join(LINK_KINDS)}")
        if link["notes"] and not link["url"] and link["id"] is None:
            raise EditError(f"link {n} has notes but no URL")
        if len(URL.findall(link["url"])) > 1:
            raise EditError(f"link {n} holds more than one URL; give each its own link")


def _plain(message: str, refs: dict[str, str]) -> str:
    """A build error about rows that were just taken out again: their ids mean nothing
    now, so name them the way the form does ({"data/... id 12": "link 1", ...})."""
    for ref, name in refs.items():
        if message.startswith(ref + ": "):
            message = message[len(ref) + 2:] if name in ("", "this row") else f"{name}: {message[len(ref) + 2:]}"
    for ref, name in refs.items():
        message = re.sub(re.escape(ref) + r"\b", name or "this row", message)    # id 3, not id 31
    return message


def add_row(form: str, competition: str, season: str, values: dict[str, str],
            db_path: Path, reports: Path, new_team: dict[str, str] | None = None) -> Change:
    """Append a row for this event (and, for a team, its links) and rebuild; nothing
    changes if the build rejects it. With new_team (a performance only: its name, circuit,
    school and aliases), the team is first added to data/teams.csv, and the row is for it.
    If the build doesn't know the row's team, NewTeam is raised."""
    row = {c: clean_links(values.get(c, "")) for c in FORMS[form][1]}
    if new_team is not None:
        if form != "performances":
            raise EditError("only a performance can create a team")
        new_team = {f: " ".join((new_team.get(f) or "").split()) for f in TEAM_FIELDS}
        if not new_team["name"]:
            raise EditError("the new team needs a name")
        if not new_team["circuit"]:
            raise EditError("pick the new team's circuit")
        row["team"] = new_team["name"]
    links = [x for x in link_entries(values) if x["url"] or x["notes"]] if form == "performances" else []
    if form == "performances" and not row["team"].strip():
        raise EditError("a performance needs a team")
    if form == "awards" and not row["category"].strip():
        raise EditError("an award needs a category")
    if form == "awards" and not row["team"].strip():
        raise EditError("an award needs a team (add the team above first if it isn't listed)")
    if form == "performances":
        _check_videos(row, links)
    with _lock:
        rels = [FORMS[form][0]] + ([LINKS] if links else []) + ([TEAMS] if new_team else [])
        originals = _originals(rels)
        team_line = insert_team(new_team) if new_team else None
        row_id = append_row(form, {"competition": competition, "season": season, **row})
        link_ids = [_append(LINKS, {"competition": competition, "season": season, "team": row["team"],
                                    **{f: x[f] for f in LINK_FIELDS}}) for x in links]
        try:
            return Change(row_id, _rebuild(originals, db_path, reports), link_ids, team_line)
        except EditError as e:
            refs = {f"data/{FORMS[form][0]} id {row_id}": "",
                    **{f"data/{LINKS} id {n}": f"link {k}" for k, n in enumerate(link_ids, 1)}}
            if team_line:
                refs[f"data/{TEAMS} line {team_line}"] = ""     # the page is about the new team
            message = _plain(str(e), refs)
            if isinstance(e, NewTeam) and e.where == f"data/{FORMS[form][0]} id {row_id}":
                raise NewTeam(message, e.name, e.where) from None
            raise EditError(message) from None


TEAMS = "teams.csv"
TEAM_FIELDS = ("name", "circuit", "school", "aliases")


def insert_team(team: dict[str, str]) -> int:
    """Insert a row into data/teams.csv before the first team whose name sorts after it
    (ignoring case), so a file kept in name order stays that way; every other row keeps its
    exact text. Returns the new row's line, as the build counts lines."""
    path = b.DATA / TEAMS
    header, header_text, records = ids.raw_records(path)
    if unknown := set(team) - set(header):
        raise EditError(f"data/{TEAMS} has no column {', '.join(sorted(unknown))}")
    at = next((i for i, r in enumerate(records)
               if r.values.get("name", "").casefold() > team["name"].casefold()), len(records))
    texts = [r.text for r in records]
    texts.insert(at, ids.text([team.get(c, "") for c in header]))
    ids.write(path, header_text, texts)
    return at + 2


def remove_team(name: str, circuit: str) -> bool:
    """Remove the data/teams.csv row with this name and circuit. Whether there was one."""
    path = b.DATA / TEAMS
    _, header_text, records = ids.raw_records(path)
    keep = [r for r in records if (r.values.get("name", "").strip(), r.values.get("circuit", "").strip())
            != (name, circuit)]
    if len(keep) == len(records):
        return False
    ids.write(path, header_text, [r.text for r in keep])
    return True


def undo_row(form: str, row_id: int, competition: str, season: str, db_path: Path, reports: Path,
             new_team: str | None = None) -> dict:
    """Remove the row just added (and a team's links). new_team is the name of a team created
    with it, which goes too if it has no other performances. Returns the removed row, with the
    number of links removed under "links" and whether the team was removed under "team_removed"."""
    with _lock:
        links, team = [], None
        if form == "performances":
            attached = _attached(db_path, row_id)
            if attached[FORMS["awards"][0]]:
                raise EditError("this team has awards now; delete them first, or edit the team instead")
            links = attached[LINKS]
            if new_team:
                team = _sole_team(db_path, row_id, new_team)
        originals = _originals([FORMS[form][0]] + ([LINKS] if links else []) + ([TEAMS] if team else []))
        row = remove_row(form, row_id, competition, season)
        if links:
            ids.rewrite(b.DATA / LINKS, {n: None for n in links})
        removed = remove_team(*team) if team else False
        _rebuild(originals, db_path, reports)
        return {**row, "links": len(links), "team_removed": removed}


def _sole_team(db_path: Path, perf_id: int, name: str) -> tuple[str, str] | None:
    """(name, circuit) of the performance's team, if it's called `name` and has no other
    performance; None otherwise."""
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        found = db.execute(
            "SELECT t.name, c.name, (SELECT count(*) FROM performance o WHERE o.team_id = t.id AND o.id != p.id)"
            " FROM performance p JOIN team t ON t.id = p.team_id JOIN circuit c ON c.id = t.circuit_id"
            " WHERE p.id = ?", (perf_id,)).fetchone()
    return (found[0], found[1]) if found and found[0] == name and found[2] == 0 else None


def row_at(form: str, row_id: int) -> dict[str, str] | None:
    rec = ids.find(_path(form), row_id)
    return rec.values if rec else None


# ---------------------------------------------------------------- editing and deleting rows

LINKS = "results/links.csv"     # not a form, but a performance's links follow it to a new team


def version(rec: Record) -> str:
    """Identifies what a row said when a form was shown, to catch changes made since."""
    return hashlib.sha1(rec.text.encode()).hexdigest()[:12]


def find_row(form: str, row_id: int, competition: str, season: str) -> Record:
    """The form's row with this id, which must belong to this event."""
    rec = ids.find(_path(form), row_id)
    if rec is None or not same_event(rec.values, competition, season):
        raise EditError(f"data/{FORMS[form][0]} has no row with id {row_id} for {competition} {season}; "
                        "the file may have changed, so reload the page")
    return rec


def _attached(db_path: Path, perf_id: int) -> dict[str, list[int]]:
    """The ids of the awards.csv and links.csv rows that belong to the performance with this id.
    In the database a performance, award or link has its row's id, so these stay right
    however the files' rows move."""
    out: dict[str, list[int]] = {FORMS["awards"][0]: [], LINKS: []}
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        for rel, table in ((FORMS["awards"][0], "award"), (LINKS, "link")):
            out[rel] = [i for i, in db.execute(f"SELECT id FROM {table} WHERE performance_id = ? ORDER BY id",
                                               (perf_id,))]
    return out


def _check(form: str, row_id: int, version_seen: str, competition: str, season: str) -> Record:
    rec = find_row(form, row_id, competition, season)
    if version(rec) != version_seen:
        raise EditError(f"data/{FORMS[form][0]} id {row_id} changed since this page was loaded; "
                        "reload it and make the change again")
    return rec


@dataclass
class Edited:
    new_issues: list[tuple[str, str]] = field(default_factory=list)
    also: list[str] = field(default_factory=list)    # other rows changed with it, e.g. "data/results/awards.csv id 29"
    links: list[str] = field(default_factory=list)   # what happened to the links, e.g. "added id 31"


def edit_row(form: str, row_id: int, version_seen: str, values: dict[str, str], competition: str, season: str,
             db_path: Path, reports: Path) -> Edited | None:
    """Replace a row of this event with `values` and rebuild; nothing changes if the build
    rejects it. For a performance, `values` also holds its links (see link_entries): a
    changed one is rewritten, one with its URL cleared is deleted, a new one is added.
    Changing a performance's team changes it on that performance's awards and links too.
    Returns None if nothing changed."""
    new = {c: clean_links(values.get(c, "").strip()) for c in FORMS[form][1]}
    if not new["team"]:
        raise EditError("a performance needs a team" if form == "performances" else "an award needs a team")
    if form == "awards" and not new["category"]:
        raise EditError("an award needs a category")
    entries = link_entries(values) if form == "performances" else []
    if form == "performances":
        _check_videos(new, entries)
    with _lock:
        rec = _check(form, row_id, version_seen, competition, season)
        changes: dict[str, dict[int, dict[str, str] | None]] = {FORMS[form][0]: {}, LINKS: {}}
        if any(rec.values.get(c, "").strip() != v for c, v in new.items()):
            changes[FORMS[form][0]][row_id] = new
        attached = _attached(db_path, row_id) if form == "performances" else {}

        # The links shown on the form.
        lpath = b.DATA / LINKS
        added, done = [], []
        for k, x in enumerate(entries, 1):
            if x["id"] is None:
                if x["url"]:
                    added.append(x)
                continue
            r = ids.find(lpath, x["id"])
            if x["id"] not in attached[LINKS] or r is None or version(r) != x["version"]:
                raise EditError(f"link {k} (data/{LINKS} id {x['id']}) changed since this page was loaded; "
                                "reload it and make the change again")
            if not x["url"]:
                changes[LINKS][x["id"]] = None
                done.append(f"removed id {x['id']}")
            elif any(r.values.get(f, "").strip() != x[f] for f in LINK_FIELDS):
                changes[LINKS][x["id"]] = {f: x[f] for f in LINK_FIELDS}
                done.append(f"changed id {x['id']}")

        also = []
        if form == "performances" and new["team"].casefold() != rec.values.get("team", "").strip().casefold():
            # The performance's awards and links follow it to the new team.
            for rel, row_ids in attached.items():
                for n in row_ids:
                    r = ids.find(b.DATA / rel, n)
                    if r is None or not same_event(r.values, competition, season):
                        raise EditError(f"data/{rel} id {n} doesn't match the database; "
                                        "rebuild (python -m sacaa.build) and try again")
                    ch = changes.setdefault(rel, {})
                    if n in ch and ch[n] is None:
                        continue                    # being deleted anyway
                    ch.setdefault(n, {})["team"] = new["team"]
                    also.append(f"data/{rel} id {n}")

        changes = {rel: ch for rel, ch in changes.items() if ch}
        if not changes and not added:
            return None
        originals = _originals(set(changes) | ({LINKS} if added else set()))
        for rel, ch in changes.items():
            ids.rewrite(b.DATA / rel, ch)
        new_ids = [_append(LINKS, {"competition": competition, "season": season, "team": new["team"],
                                   **{f: x[f] for f in LINK_FIELDS}}) for x in added]
        done += [f"added id {n}" for n in new_ids]
        try:
            return Edited(_rebuild(originals, db_path, reports), also, done)
        except EditError as e:
            # Name the links the way the form numbers them.
            refs = {f"data/{FORMS[form][0]} id {row_id}": "this row"}
            new_at = iter(new_ids)
            for k, x in enumerate(entries, 1):
                if x["id"] is None:
                    if x["url"]:
                        refs[f"data/{LINKS} id {next(new_at)}"] = f"link {k}"
                elif x["url"]:
                    refs[f"data/{LINKS} id {x['id']}"] = f"link {k}"
            raise EditError(_plain(str(e), refs)) from None


def delete_row(form: str, row_id: int, version_seen: str, competition: str, season: str,
               db_path: Path, reports: Path) -> dict[str, str]:
    """Delete a row of this event and rebuild; a performance's links go with it. A performance
    with awards can't be deleted until they are. Returns the deleted row, with the number of
    links deleted under "links"."""
    with _lock:
        rec = _check(form, row_id, version_seen, competition, season)
        links = []
        if form == "performances":
            attached = _attached(db_path, row_id)
            if n := len(attached[FORMS["awards"][0]]):
                raise EditError(f"{rec.values.get('team')} has {n} award{'s' if n > 1 else ''} at this event; "
                                "delete those first")
            links = attached[LINKS]
        originals = _originals([FORMS[form][0]] + ([LINKS] if links else []))
        if links:
            ids.rewrite(b.DATA / LINKS, {n: None for n in links})
        ids.rewrite(_path(form), {row_id: None})
        _rebuild(originals, db_path, reports)
        return {**rec.values, "links": len(links)}


# ---------------------------------------------------------------- Datasette pages


def _event_row_id(data_ref: str) -> int | None:
    prefix = f"data/{EVENTS} id "
    return ids.parse(data_ref[len(prefix):]) if data_ref.startswith(prefix) else None


def event_fields(data_ref: str) -> dict[str, str]:
    """The event's videos and results sources as written in its events.csv row (blank for an
    event that's only in Ekta)."""
    rec = ids.find(b.DATA / EVENTS, row_id) if (row_id := _event_row_id(data_ref)) else None
    return {c: rec.values.get(c, "") if rec else "" for c in EVENT_FIELDS}


def save_event_fields(competition: str, season: str, data_ref: str, values: dict[str, str],
                      db_path: Path, reports: Path) -> list[tuple[str, str]] | None:
    """Write the event's livestream, playlist and four results sources to its events.csv row,
    adding a row for an event that's only in Ekta. Returns the new warnings, or None when
    nothing changed."""
    links = {c: clean_links((values.get(c) or "").strip()) for c in EVENT_FIELDS}
    path = b.DATA / EVENTS
    row_id = _event_row_id(data_ref)
    with _lock:
        originals = _originals([EVENTS])
        if row_id:
            rec = ids.find(path, row_id)
            if rec is None:
                raise EditError(f"data/{EVENTS} has no id {row_id} any more; reload the page")
            if all(rec.values.get(c, "") == v for c, v in links.items()):
                return None
            ids.rewrite(path, {row_id: links})
        else:
            if not any(links.values()):
                return None
            ids.append(path, {"competition": competition, "season": season, **links})
        return _rebuild(originals, db_path, reports)


def _db(datasette) -> Database:
    return datasette.databases.get("sacaa") or datasette.get_database()


def _event_url(datasette, name: str, **extra) -> str:
    return datasette.urls.path(f"{BASE}/event?" + urllib.parse.urlencode({"name": name, **extra}))


async def _render(datasette, request, template: str, context: dict, status: int = 200) -> Response:
    tmpl = datasette.jinja_env.from_string((TEMPLATES / template).read_text(encoding="utf-8"))
    html = await datasette.render_template(tmpl, {"base": datasette.urls.path(BASE), **context}, request=request)
    return Response.html(html, status=status)


NO_RESULTS = f"""
SELECT e.name FROM event e WHERE e.status = 'held' AND {b.HAPPENED}
   AND NOT EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)
 ORDER BY e.name"""
NO_AWARDS = """
SELECT e.name FROM event e WHERE e.status = 'held' AND NOT e.no_awards
   AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)
   AND NOT EXISTS (SELECT 1 FROM award a JOIN performance p ON p.id = a.performance_id
                    WHERE p.event_id = e.id)
 ORDER BY e.name"""


async def index(datasette, request):
    db = _db(datasette)
    names = lambda res: [r[0] for r in res.rows]
    return await _render(datasette, request, "add_results.html", {
        "no_results": names(await db.execute(NO_RESULTS, b.happened_params())),
        "no_awards": names(await db.execute(NO_AWARDS)),
        "events": names(await db.execute("SELECT name FROM event ORDER BY name")),
    })


async def _event(db: Database, name: str):
    res = await db.execute(
        "SELECT e.id, e.name, c.name AS competition, e.season, e.date, e.venue, e.address, e.format, e.status,"
        " e.livestream, e.playlist, e.no_placings, e.no_awards,"
        " coalesce(e.data_ref, '') AS data_ref FROM event e JOIN competition c ON c.id = e.competition_id"
        " WHERE e.name = ?", [name])
    return res.first()


async def event_page(datasette, request):
    return await _event_page(datasette, request)


async def _event_page(datasette, request, error: tuple[str, str] | None = None,
                      posted: dict[str, str] | None = None):
    """error is (form, message) after a rejected row; posted is what was typed into it."""
    db = _db(datasette)
    name = (posted or {}).get("event") or request.args.get("name", "")
    event = await _event(db, name)
    if event is None:
        return await _render(datasette, request, "add_results.html", {
            "missing": name, "no_results": [], "no_awards": [],
            "events": [r[0] for r in (await db.execute("SELECT name FROM event ORDER BY name")).rows]}, 404)
    results = (await db.execute(
        "SELECT section, result, show_order, team, title, people, song, video_url, notes, data_ref"
        " FROM event_results WHERE event_id = ?"
        # Teams in running order where it's known, then by place, then the rest; awards last.
        " ORDER BY section = 'award', show_order IS NULL, show_order, section_order, sort_key, team",
        [event["id"]])).rows
    videos: dict[str, list[dict]] = {}       # team -> its main video, then its links
    for v in (await db.execute("SELECT team, kind, url, notes FROM performance_videos WHERE event_id = ?"
                               " ORDER BY performance_id, link_order, kind = 'livestream'", [event["id"]])).rows:
        label = ("video" if v["kind"] == "main" else v["notes"] if v["kind"] == "part" and v["notes"] else
                 f"livestream {v['notes']}" if v["kind"] == "livestream" and v["notes"] else v["kind"])
        videos.setdefault(v["team"], []).append({"url": v["url"], "label": label, "notes": v["notes"]})
    next_place, next_slot = (await db.execute(
        "SELECT coalesce(max(placement), 0) + 1, max(show_order) + 1 FROM performance WHERE event_id = ?",
        [event["id"]])).first()

    # The next slot only once the running order is being typed in (some team has one).
    values = {"performances": {"placement": str(next_place), "show_order": str(next_slot or "")}, "awards": {}}
    added, row_id = request.args.get("added"), ids.parse(request.args.get("id"))
    undo = None
    last = row_at(added, row_id) if added in FORMS and row_id else None
    if last:
        values[added].update({k: last.get(k, "") for k in STICKY})
        if added == "performances" and not last.get("placement"):
            values[added]["placement"] = ""     # typing a line-up: keep the place blank
        if same_event(last, event["competition"], event["season"]):
            links = 0
            if added == "performances":
                links = len((await asyncio.to_thread(_attached, Path(db.path), row_id))[LINKS])
            undo = {"form": added, "id": row_id, "file": f"data/{FORMS[added][0]}", "links": links}
            # A team created with the row goes with it (if it has no other results by then).
            if added == "performances" and (team := request.args.get("new_team")) and last.get("team") == team:
                undo["new_team"] = team
    values["event_fields"] = event_fields(event["data_ref"])
    focus = added if added in FORMS else "performances"
    links = [{}]
    if error:
        values[error[0]] = posted
        focus = error[0]
        if error[0] == "performances":
            links = _with_blank(link_entries(posted))

    return await _render(datasette, request, "add_results_event.html", {
        "event": dict(event),
        "from_ekta": not event["data_ref"].startswith("data/"),
        "event_results_url": datasette.urls.path(
            f"/{db.route}/event_results?" + urllib.parse.urlencode({"event": event["name"]})),
        "results": [{**dict(r), "edit_url": _edit_url(datasette, event["name"], r["data_ref"]),
                     "set_url": datasette.urls.path(f"{BASE}/set?" + urllib.parse.urlencode(
                         {"team": r["team"], "season": event["season"], "event": event["name"]}))
                     if r["section"] != "award" and r["team"] else None,
                     # An award row shows only the team's main video.
                     "videos": videos.get(r["team"], []) if r["section"] != "award" else
                     [{"url": r["video_url"], "label": "video"}] if r["video_url"] else []}
                    for r in results],
        "links": links, "link_kinds": LINK_KINDS,
        "teams": await _teams(db, event["id"]),
        # An award can only go to a team already at the event.
        "event_teams": [r[0] for r in (await db.execute(
            "SELECT t.name FROM performance p JOIN team t ON t.id = p.team_id WHERE p.event_id = ?"
            " ORDER BY p.placement IS NULL, p.placement, t.name", [event["id"]])).rows],
        "categories": await _categories(db),
        "event_videos": EVENT_VIDEOS, "event_sources": EVENT_SOURCES,
        "values": values, "error": error, "focus": focus, "undo": undo,
        "files": {f: f"data/{path}" for f, (path, _) in FORMS.items()},
    }, 400 if error else 200)


async def _teams(db, event_id: int) -> list[str]:
    """The names and aliases of the teams in the event's circuit(s): the build only looks a
    team up there, so a team from another circuit would be rejected."""
    return [r[0] for r in (await db.execute(
        "SELECT t.name FROM team t WHERE t.circuit_id IN (SELECT cc.circuit_id FROM competition_circuit cc"
        "   JOIN event e ON e.competition_id = cc.competition_id WHERE e.id = :event)"
        " UNION SELECT ta.alias FROM team_alias ta JOIN team t ON t.id = ta.team_id"
        " WHERE t.circuit_id IN (SELECT cc.circuit_id FROM competition_circuit cc"
        "   JOIN event e ON e.competition_id = cc.competition_id WHERE e.id = :event)"
        " ORDER BY 1", {"event": event_id})).rows]


async def _circuits(db, event_id: int) -> list[str]:
    """The names of the event's competition's circuits."""
    return [r[0] for r in (await db.execute(
        "SELECT ci.name FROM circuit ci JOIN competition_circuit cc ON cc.circuit_id = ci.id"
        " JOIN event e ON e.competition_id = cc.competition_id WHERE e.id = ? ORDER BY ci.id", [event_id])).rows]


async def _similar_teams(db, event_id: int, typed: str, n: int = 5) -> list[str]:
    """Teams in the event's circuits with a name or alias like `typed`, in case it's a typo
    or another spelling: close matches, then names that contain it or are contained in it."""
    circuits = await _circuits(db, event_id)
    spellings: dict[str, str] = {}      # key of a name or alias -> the team's name
    for spelling, name in (await db.execute(
            "SELECT t.name, t.name FROM team t JOIN circuit ci ON ci.id = t.circuit_id WHERE ci.name IN"
            f" ({', '.join('?' * len(circuits))})"
            " UNION ALL SELECT ta.alias, t.name FROM team_alias ta JOIN team t ON t.id = ta.team_id"
            f" JOIN circuit ci ON ci.id = t.circuit_id WHERE ci.name IN ({', '.join('?' * len(circuits))})",
            circuits * 2)).rows:
        spellings.setdefault(b.key(spelling), name)
    for row in b.read_csv(TEAMS):       # aliases no result has used yet aren't in the database
        if row["circuit"] in circuits:
            for spelling in [row["name"], *row["aliases"].split(";")]:
                if spelling.strip():
                    spellings.setdefault(b.key(spelling), row["name"])
    k = b.key(typed)
    hits = difflib.get_close_matches(k, spellings, n=n, cutoff=0.6)
    if len(k) >= 3:
        hits += [x for x in spellings if k in x or (len(x) >= 4 and x in k)]
    out: list[str] = []
    for h in hits:
        if spellings[h] not in out:
            out.append(spellings[h])
    return out[:n]


async def _categories(db) -> list[dict]:
    """The award categories, in file order, each with its kind ('individual' or 'team')."""
    return [{"name": r[0], "kind": r[1]}
            for r in (await db.execute("SELECT name, kind FROM award_category ORDER BY id")).rows]


def _with_blank(links: list[dict]) -> list[dict]:
    """The link rows to show: these, then an empty one to type a new link into."""
    return links if links and not (links[-1]["id"] or links[-1]["url"] or links[-1]["notes"]) else [*links, {}]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


async def _change(datasette, request, fn):
    """Run a change to data/ and the rebuild in a thread. The build copies the new data into the
    database file Datasette has open, so the next page shows it."""
    db = _db(datasette)
    return await asyncio.to_thread(fn, Path(db.path), b.DEFAULT_REPORTS)


async def add(datasette, request):
    if request.method != "POST":
        return Response.redirect(datasette.urls.path(BASE))
    posted = await request.post_vars()
    form = posted.get("form")
    event = await _event(_db(datasette), posted.get("event", ""))
    if form not in FORMS or event is None:
        return Response.text("Unknown form or event", status=400)
    if form == "awards":
        posted["whole_team"] = "yes" if posted.get("whole_team") else ""
    try:
        change = await _change(datasette, request, lambda db_path, reports: add_row(
            form, event["competition"], event["season"], posted, db_path, reports))
    except EditError as e:
        if isinstance(e, NewTeam) and form == "performances":
            return await _new_team_page(datasette, request, event, posted)
        return await _event_page(datasette, request, error=(form, str(e)), posted=posted)
    return _added(datasette, request, event, form, change)


def _added(datasette, request, event, form: str, change: Change, team: str | None = None):
    """Report a row just added (and a team created with it) and go back to the event."""
    msg = f"Added data/{FORMS[form][0]} id {change.id}"
    if change.links:
        msg += f", and {_plural(len(change.links), 'link')} (data/{LINKS} " + \
            (f"id {change.links[0]})" if len(change.links) == 1 else f"ids {change.links[0]}–{change.links[-1]})")
    if change.team_line:
        msg = f"Created the team {team} (data/{TEAMS} line {change.team_line}). {msg}"
    datasette.add_message(request, msg + ".", datasette.INFO)
    for severity, message in change.new_issues:
        datasette.add_message(request, f"{severity}: {message}",
                              datasette.WARNING if severity != "info" else datasette.INFO)
    extra = {"new_team": team} if change.team_line else {}
    return Response.redirect(_event_url(datasette, event["name"], added=form, id=change.id, **extra))


# The new-team page's own fields; everything else on it is the performance being added.
NEW_TEAM_KEYS = ("action", "use_team", *(f"new_{f}" for f in TEAM_FIELDS))


async def _new_team_page(datasette, request, event, posted: dict[str, str], error: str | None = None):
    """Shown when a performance names a team the build doesn't know: create the team, use a
    similar existing team instead, or go back. The performance comes along as hidden fields."""
    db = _db(datasette)
    typed = (posted.get("team") or "").strip()
    circuits = await _circuits(db, event["id"])
    if "new_name" in posted:
        team = {f: posted.get(f"new_{f}", "") for f in TEAM_FIELDS}
    else:
        team = {"name": typed, "circuit": circuits[0] if len(circuits) == 1 else "", "school": "", "aliases": ""}
    schools = [r[0] for r in (await db.execute(
        "SELECT short_name FROM school UNION SELECT alias FROM school_alias ORDER BY 1")).rows]
    return await _render(datasette, request, "add_results_team.html", {
        "event": dict(event), "event_url": _event_url(datasette, event["name"]),
        "typed": typed, "team": team, "circuits": circuits, "schools": schools,
        "suggestions": await _similar_teams(db, event["id"], typed),
        "hidden": [(k, v) for k, v in posted.items() if k != "csrftoken" and k not in NEW_TEAM_KEYS],
        "error": error, "teams_file": f"data/{TEAMS}", "file": f"data/{FORMS['performances'][0]}",
    }, 400 if error else 200)


async def new_team(datasette, request):
    """POST from the new-team page: create the team and add its performance, add the
    performance for an existing team instead (use_team), or go back (action=back)."""
    if request.method != "POST":
        return Response.redirect(datasette.urls.path(BASE))
    posted = await request.post_vars()
    db = _db(datasette)
    event = await _event(db, posted.get("event", ""))
    if event is None:
        return Response.text("Unknown event", status=400)
    perf = {k: v for k, v in posted.items() if k not in NEW_TEAM_KEYS}
    if posted.get("action") == "back":
        note = (f"Nothing added: {perf.get('team', '')!r} isn't a team yet. Fix the spelling, "
                "or add it again to create the team.")
        return await _event_page(datasette, request, posted=perf, error=("performances", note))
    if use := posted.get("use_team"):
        perf["team"] = use
        try:
            change = await _change(datasette, request, lambda db_path, reports: add_row(
                "performances", event["competition"], event["season"], perf, db_path, reports))
        except EditError as e:
            return await _event_page(datasette, request, error=("performances", str(e)), posted=perf)
        return _added(datasette, request, event, "performances", change)
    team = {f: " ".join(posted.get(f"new_{f}", "").split()) for f in TEAM_FIELDS}
    circuits = await _circuits(db, event["id"])
    try:
        if team["circuit"] not in circuits:
            raise EditError(f"the team's circuit must be {' or '.join(circuits)}, the competition's")
        change = await _change(datasette, request, lambda db_path, reports: add_row(
            "performances", event["competition"], event["season"], perf, db_path, reports, new_team=team))
    except EditError as e:
        return await _new_team_page(datasette, request, event, posted, error=str(e))
    return _added(datasette, request, event, "performances", change, team["name"])


async def undo(datasette, request):
    if request.method != "POST":
        return Response.redirect(datasette.urls.path(BASE))
    posted = await request.post_vars()
    form, row_id = posted.get("form"), ids.parse(posted.get("id"))
    event = await _event(_db(datasette), posted.get("event", ""))
    if form not in FORMS or row_id is None or event is None:
        return Response.text("Unknown form, id or event", status=400)
    try:
        row = await _change(datasette, request, lambda db_path, reports: undo_row(
            form, row_id, event["competition"], event["season"], db_path, reports, posted.get("new_team")))
        links = f", and its {_plural(row['links'], 'link')} from data/{LINKS}" if row["links"] else ""
        team = f", and the team {posted['new_team']} from data/{TEAMS}" if row["team_removed"] else ""
        datasette.add_message(request, f"Removed data/{FORMS[form][0]} id {row_id}{links}{team}.", datasette.INFO)
    except EditError as e:
        datasette.add_message(request, f"Couldn't undo: {e}", datasette.ERROR)
    return Response.redirect(_event_url(datasette, event["name"]))


def _ref(data_ref: str | None) -> tuple[str, int] | None:
    """'data/results/awards.csv id 29' -> ('awards', 29), for the forms' files."""
    for form, (rel, _) in FORMS.items():
        prefix = f"data/{rel} id "
        if data_ref and data_ref.startswith(prefix) and (row_id := ids.parse(data_ref[len(prefix):])):
            return form, row_id
    return None


def _edit_url(datasette, event: str, data_ref: str | None) -> str | None:
    if (ref := _ref(data_ref)) is None:
        return None
    return datasette.urls.path(f"{BASE}/edit?" + urllib.parse.urlencode(
        {"event": event, "form": ref[0], "id": ref[1]}))


async def _edit_page(datasette, request, event, form: str, row_id: int, error: str | None = None,
                     posted: dict[str, str] | None = None):
    db = _db(datasette)
    try:
        rec = find_row(form, row_id, event["competition"], event["season"])
    except EditError as e:
        datasette.add_message(request, f"Couldn't edit: {e}", datasette.ERROR)
        return Response.redirect(_event_url(datasette, event["name"]))
    values = dict(posted) if posted is not None else dict(rec.values)
    event_teams = [r[0] for r in (await db.execute(
        "SELECT t.name FROM performance p JOIN team t ON t.id = p.team_id WHERE p.event_id = ?"
        " ORDER BY p.placement IS NULL, p.placement, t.name", [event["id"]])).rows]
    if values.get("team") and values["team"] not in event_teams:
        event_teams.append(values["team"])      # e.g. an alias, as the row spells it
    attached, links = None, []
    if form == "performances":
        found = await asyncio.to_thread(_attached, Path(db.path), row_id)
        attached = {"awards": len(found[FORMS["awards"][0]]), "links": len(found[LINKS])}
        if posted is not None:
            links = link_entries(posted)
        else:
            for n in found[LINKS]:
                if r := ids.find(b.DATA / LINKS, n):
                    links.append({"id": n, "version": version(r), **{f: r.values.get(f, "") for f in LINK_FIELDS}})
        links = _with_blank(links)
    return await _render(datasette, request, "add_results_edit.html", {
        "event": dict(event), "form": form, "id": row_id, "file": f"data/{FORMS[form][0]}",
        "version": posted.get("version", version(rec)) if posted else version(rec),
        "row_text": rec.text.rstrip("\n"), "values": values, "error": error, "attached": attached,
        "links": links, "link_kinds": LINK_KINDS, "links_file": f"data/{LINKS}",
        "event_url": _event_url(datasette, event["name"]),
        "teams": await _teams(db, event["id"]),
        "event_teams": event_teams,
        "categories": await _categories(db),
    }, 400 if error else 200)


async def edit(datasette, request):
    """GET: a form holding one row of the event. POST: save it (action=save) or delete it (action=delete)."""
    params = await request.post_vars() if request.method == "POST" else dict(request.args)
    form, row_id = params.get("form"), ids.parse(params.get("id"))
    event = await _event(_db(datasette), params.get("event", ""))
    if form not in FORMS or row_id is None or event is None:
        return Response.text("Unknown form, id or event", status=400)
    if request.method != "POST":
        return await _edit_page(datasette, request, event, form, row_id)
    row = f"data/{FORMS[form][0]} id {row_id}"
    if form == "awards":
        params["whole_team"] = "yes" if params.get("whole_team") else ""
    try:
        if params.get("action") == "delete":
            deleted = await _change(datasette, request, lambda db_path, reports: delete_row(
                form, row_id, params.get("version", ""), event["competition"], event["season"], db_path, reports))
            links = f", and its {_plural(deleted['links'], 'link')} from data/{LINKS}" if deleted.get("links") else ""
            datasette.add_message(request, f"Deleted {row} ({deleted.get('team') or deleted.get('category')})"
                                  f"{links}.", datasette.INFO)
            return Response.redirect(_event_url(datasette, event["name"]))
        result = await _change(datasette, request, lambda db_path, reports: edit_row(
            form, row_id, params.get("version", ""), params, event["competition"], event["season"], db_path, reports))
    except EditError as e:
        return await _edit_page(datasette, request, event, form, row_id, error=str(e), posted=params)
    if result is None:
        datasette.add_message(request, f"Nothing changed on {row}.", datasette.INFO)
    else:
        datasette.add_message(request, f"Saved {row}.", datasette.INFO)
        if result.links:
            datasette.add_message(request, f"Links (data/{LINKS}): " + ", ".join(result.links) + ".",
                                  datasette.INFO)
        if result.also:
            datasette.add_message(request, "Also changed the team on " + ", ".join(result.also) + ".",
                                  datasette.INFO)
        for severity, message in result.new_issues:
            datasette.add_message(request, f"{severity}: {message}",
                                  datasette.WARNING if severity != "info" else datasette.INFO)
    return Response.redirect(_event_url(datasette, event["name"]))


async def save_event(datasette, request):
    """POST: save the event's videos and results sources."""
    if request.method != "POST":
        return Response.redirect(datasette.urls.path(BASE))
    posted = await request.post_vars()
    event = await _event(_db(datasette), posted.get("event", ""))
    if event is None:
        return Response.text("Unknown event", status=400)
    try:
        result = await _change(datasette, request, lambda db_path, reports: save_event_fields(
            event["competition"], event["season"], event["data_ref"], posted, db_path, reports))
    except EditError as e:
        return await _event_page(datasette, request, error=("event_fields", str(e)), posted=posted)
    if result is None:
        datasette.add_message(request, "Nothing changed in the event's videos and sources.", datasette.INFO)
    else:
        row = event["data_ref"] if _event_row_id(event["data_ref"]) else f"a new row of data/{EVENTS}"
        datasette.add_message(request, f"Saved the event's videos and sources ({row}).", datasette.INFO)
        for severity, message in result:
            datasette.add_message(request, f"{severity}: {message}",
                                  datasette.WARNING if severity != "info" else datasette.INFO)
    return Response.redirect(_event_url(datasette, event["name"]))


@hookimpl
def register_routes():
    from . import editor_sets  # it builds on this module

    return [
        (rf"^{BASE}$", index),
        (rf"^{BASE}/event$", event_page),
        (rf"^{BASE}/add$", add),
        (rf"^{BASE}/undo$", undo),
        (rf"^{BASE}/new-team$", new_team),
        (rf"^{BASE}/edit$", edit),
        (rf"^{BASE}/event-fields$", save_event),
        *editor_sets.ROUTES,
    ]


@hookimpl
def menu_links(datasette):
    return [{"href": datasette.urls.path(BASE), "label": "Add results"}]
