"""Every change the editor makes to data/, with its checks, apart from any web page.

The CSVs stay the source of truth. Each change here writes to one or more CSVs and
rebuilds the database; if the build rejects the change, every file it touched is put
back as it was and EditError says why, in the terms of the form that made it. Rows are
found by their id where a file has ids (see sacaa/ids.py), and only the lines that
change are rewritten: every other line keeps its exact text. A row that changed since
a form was shown (its version, a hash of its text, differs) is never overwritten.

A file that's open in LibreOffice (it has a .~lock.<name># file beside it) is never
written, since saving it there would undo the change.

What's here:
- results rows: performances (with their links in links.csv) and awards: add, undo,
  edit, delete; a performance can create its team in teams.csv
- events: an event's own row in events.csv (details, videos, results sources)
- set lists: set_items.csv pieces, with new songs added to songs.csv
- teams (teams.csv), sources (sources.csv) and songs (songs.csv)

sacaa/editor.py is the web editor that uses it.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import build as b
from . import ids
from .ids import Record
from .results import LINK_KINDS, URL
from .sets import names, song_index

# Every form: its CSV and the columns it fills in (competition and season come from the event).
FORMS = {
    "performances": ("results/performances.csv",
                   ["placement", "show_order", "team", "title", "set", "video_url", "timestamp", "notes",
                    "source", "secondary_source"]),
    "awards": ("results/awards.csv",
               ["category", "people", "team", "whole_team", "song",
                "notes", "source", "secondary_source"]),
}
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


# ---------------------------------------------------------------- results rows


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


ORDER_FIELDS = ("placement", "show_order", "timestamp")   # the bulk edit's columns


def edit_order(competition: str, season: str, rows: dict[int, dict[str, str]],
               db_path: Path, reports: Path) -> Edited | None:
    """Set the place, slot and livestream time of many of this event's performances at once, in
    one rebuild: rows is {id: {"version": ..., "placement": ..., "show_order": ..., "timestamp": ...}};
    a column left out of a row is left as it is. Every row must be
    as it was when the page was loaded; nothing changes if any isn't, or if the build
    rejects the result. Returns None if nothing changed."""
    rel = FORMS["performances"][0]
    with _lock:
        changes, names = {}, {}
        for row_id, x in rows.items():
            rec = _check("performances", row_id, x.get("version", ""), competition, season)
            names[f"data/{rel} id {row_id}"] = rec.values.get("team", "").strip() or "this row"
            new = {c: x[c].strip() for c in ORDER_FIELDS if c in x}
            if any(rec.values.get(c, "").strip() != v for c, v in new.items()):
                changes[row_id] = new
        if not changes:
            return None
        originals = _originals([rel])
        ids.rewrite(b.DATA / rel, changes)
        try:
            return Edited(_rebuild(originals, db_path, reports), [f"data/{rel} id {n}" for n in changes])
        except EditError as e:
            raise EditError(_plain(str(e), names)) from None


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


# ---------------------------------------------------------------- events

EVENTS = "results/events.csv"
# The columns of an event's row the editor fills in; its competition and season say which
# event it is, so they stay as they are.
EVENT_COLUMNS = ("date", "venue", "address", "school", "host", "format", "status", "no_placings", "no_awards",
                 "livestream", "playlist", *b.EVENT_LINKS, "notes", "source", "secondary_source")
EVENT_FLAGS = ("no_placings", "no_awards")      # 'yes' or blank
EVENT_LINK_COLUMNS = ("livestream", "playlist", *b.EVENT_LINKS, "source", "secondary_source")


def _event_row_id(data_ref: str) -> int | None:
    prefix = f"data/{EVENTS} id "
    return ids.parse(data_ref[len(prefix):]) if data_ref.startswith(prefix) else None


def event_row(data_ref: str) -> dict[str, str]:
    """The event's row as written in events.csv, by column (blank for an event that's only in Ekta)."""
    rec = ids.find(b.DATA / EVENTS, row_id) if (row_id := _event_row_id(data_ref)) else None
    return {c: rec.values.get(c, "") if rec else "" for c in EVENT_COLUMNS}


def event_version(data_ref: str) -> str:
    rec = ids.find(b.DATA / EVENTS, row_id) if (row_id := _event_row_id(data_ref)) else None
    return version(rec) if rec else ""


def save_event(competition: str, season: str, data_ref: str, values: dict[str, str], db_path: Path, reports: Path,
               columns=EVENT_COLUMNS, version_seen: str | None = None) -> list[tuple[str, str]] | None:
    """Write these columns of the event's row in events.csv (the rest of the row stays as it
    is), adding a row for an event that's only in Ekta. A flag column is 'yes' when the form
    sent anything for it. Returns the new warnings, or None when nothing changed. With
    version_seen, a row that changed since the form was shown isn't overwritten."""
    new = {}
    for c in columns:
        value = " ".join((values.get(c) or "").split())
        if c in EVENT_FLAGS:
            value = "yes" if value else ""
        elif c in EVENT_LINK_COLUMNS:
            value = clean_links(value)
        new[c] = value
    path = b.DATA / EVENTS
    row_id = _event_row_id(data_ref)
    with _lock:
        originals = _originals([EVENTS])
        if row_id:
            rec = ids.find(path, row_id)
            if rec is None:
                raise EditError(f"data/{EVENTS} has no id {row_id} any more; reload the page")
            if version_seen is not None and version(rec) != version_seen:
                raise EditError(f"data/{EVENTS} id {row_id} changed since this page was loaded; "
                                "reload it and make the change again")
            if all(rec.values.get(c, "") == v for c, v in new.items()):
                return None
            ids.rewrite(path, {row_id: new})
        else:
            if not any(new.values()):
                return None
            row_id = ids.append(path, {"competition": competition, "season": season, **new})
        try:
            return _rebuild(originals, db_path, reports)
        except EditError as e:
            raise EditError(_plain(str(e), {f"data/{EVENTS} id {row_id}": ""})) from None


# ---------------------------------------------------------------- files without ids: teams and sources


def _records(rel: str) -> tuple[list[str], str, list[Record]]:
    return ids.raw_records(b.DATA / rel)


def _replace(rel: str, at: int, values: dict[str, str] | None) -> None:
    """Rewrite record `at` of a file without ids, merging `values` into it (None deletes it)."""
    header, header_text, records = _records(rel)
    texts = [r.text for r in records]
    if values is None:
        del texts[at]
    else:
        merged = {**records[at].values, **values}
        texts[at] = ids.text([merged.get(c, "") for c in header])
    ids.write(b.DATA / rel, header_text, texts)


def _with_alias(aliases: str, old: str, new: str) -> str:
    """The aliases after a rename from `old` to `new`: the old name kept as one (rows written
    with it still find the record), the new name not."""
    out = [a for a in names(aliases) if b.key(a) != b.key(new)]
    if b.key(old) != b.key(new) and all(b.key(a) != b.key(old) for a in out):
        out.append(old)
    return "; ".join(out)


TEAM_COLUMNS = ("name", "school", "aliases", "ekta_org_id")     # a team stays in its circuit


def find_team(name: str, circuit: str) -> tuple[int, Record] | None:
    """The teams.csv record for this team (by name and circuit), with its index; None if the
    team is only in Ekta."""
    for i, rec in enumerate(_records(TEAMS)[2]):
        if (rec.values.get("name", "").strip(), rec.values.get("circuit", "").strip()) == (name, circuit):
            return i, rec
    return None


def edit_team(name: str, circuit: str, version_seen: str, values: dict[str, str], db_path: Path, reports: Path,
              ekta_org_id: str = "") -> list[tuple[str, str]] | None:
    """Change a team's row in teams.csv: its name, school, aliases and Ekta id. Renaming keeps
    the old name as an alias, so results written with it still find the team. A team that's
    only in Ekta gets a row (with its Ekta id). Returns the new warnings, or None when nothing
    changed."""
    new = {c: " ".join((values.get(c) or "").split()) for c in TEAM_COLUMNS}
    new["aliases"] = "; ".join(names(new["aliases"]))
    if not new["name"]:
        raise EditError("a team needs a name")
    new["aliases"] = _with_alias(new["aliases"], name, new["name"])
    with _lock:
        found = find_team(name, circuit)
        if found is not None and version(found[1]) != version_seen:
            raise EditError(f"{name}'s row in data/{TEAMS} changed since this page was loaded; "
                            "reload it and make the change again")
        if found is not None and all(" ".join(found[1].values.get(c, "").split()) == v for c, v in new.items()):
            return None
        originals = _originals([TEAMS])
        if found is None:
            insert_team({"circuit": circuit, **new, "ekta_org_id": new["ekta_org_id"] or ekta_org_id})
        else:
            _replace(TEAMS, found[0], new)
        try:
            return _rebuild(originals, db_path, reports)
        except EditError as e:
            raise EditError(re.sub(rf"data/{TEAMS} line \d+: ", "", str(e))) from None


SOURCES = "sources.csv"
SOURCE_COLUMNS = ("key", "type", "title", "url", "author", "published", "retrieved", "notes")


def find_source(key: str) -> tuple[int, Record] | None:
    for i, rec in enumerate(_records(SOURCES)[2]):
        if rec.values.get("key", "").strip().casefold() == key.strip().casefold():
            return i, rec
    return None


def _source_row(values: dict[str, str]) -> dict[str, str]:
    row = {c: " ".join((values.get(c) or "").split()) for c in SOURCE_COLUMNS}
    row["url"] = clean_links(row["url"])
    return row


def add_source(values: dict[str, str], db_path: Path, reports: Path) -> list[tuple[str, str]]:
    """Add a source to sources.csv, at the end. Its key is how rows cite it."""
    row = _source_row(values)
    if not row["key"]:
        raise EditError("a source needs a key, a short name to cite it by (e.g. anahat-2019-video)")
    if " " in row["key"] or ";" in row["key"]:
        raise EditError("a source's key can't have spaces or ';' (a citation is the key, then a space and a locator)")
    with _lock:
        if find_source(row["key"]):
            raise EditError(f"there's already a source with the key {row['key']!r}")
        originals = _originals([SOURCES])
        header, header_text, records = _records(SOURCES)
        ids.write(b.DATA / SOURCES, header_text, [r.text for r in records] + [ids.text([row.get(c, "") for c in header])])
        try:
            return _rebuild(originals, db_path, reports)
        except EditError as e:
            raise EditError(re.sub(rf"data/{SOURCES} line \d+: ", "", str(e))) from None


def edit_source(key: str, version_seen: str, values: dict[str, str], db_path: Path,
                reports: Path) -> list[tuple[str, str]] | None:
    """Change a source in sources.csv. Its key stays: rows cite it by that."""
    row = _source_row({**values, "key": key})
    with _lock:
        found = find_source(key)
        if found is None:
            raise EditError(f"data/{SOURCES} has no source with the key {key!r}; reload the page")
        at, rec = found
        if version(rec) != version_seen:
            raise EditError(f"{key} in data/{SOURCES} changed since this page was loaded; "
                            "reload it and make the change again")
        row["key"] = rec.values.get("key", key)
        if all(" ".join(rec.values.get(c, "").split()) == v for c, v in row.items()):
            return None
        originals = _originals([SOURCES])
        _replace(SOURCES, at, row)
        try:
            return _rebuild(originals, db_path, reports)
        except EditError as e:
            raise EditError(re.sub(rf"data/{SOURCES} line \d+: ", "", str(e))) from None


# ---------------------------------------------------------------- set lists


SET_ITEMS = "results/set_items.csv"
SONGS = "songs.csv"
ITEM_FIELDS = ("set", "position", "title", "songs", "arrangers", "notes", "source", "secondary_source")
SONG_FIELDS = ("title", "artists", "composers", "from", "language", "year", "url")
SET_STICKY = ("set", "source", "secondary_source")     # kept for the next piece, usually from the same set
_SONG_KEY = re.compile(r"song-(\d+)")
_NEW_SONG_KEY = re.compile(r"new_song-(\d+)-(\w+)")


class NewSongs(EditError):
    """The piece names songs that aren't in data/songs.csv: the form asks for their details."""

    def __init__(self, titles: list[str]):
        super().__init__(f"{', '.join(repr(t) for t in titles)} {'is' if len(titles) == 1 else 'are'}n't in "
                         f"data/{SONGS} yet; fill in what you know about "
                         f"{'it' if len(titles) == 1 else 'them'} below (the title is enough), or fix the spelling")
        self.titles = titles


@dataclass
class Added:
    id: int
    new_issues: list[tuple[str, str]] = field(default_factory=list)
    songs: list[int] = field(default_factory=list)      # ids of the songs.csv rows added with it


def posted_songs(values: dict[str, str]) -> list[str]:
    """The piece's songs, in order: the form's song-1, song-2, ... fields (each may hold several,
    separated by ';'), or a 'songs' field."""
    numbered = sorted((int(m[1]), v) for k, v in values.items() if (m := _SONG_KEY.fullmatch(k)))
    return [s for _, v in numbered for s in names(v)] if numbered else names(values.get("songs", ""))


def new_song_entries(values: dict[str, str]) -> list[dict[str, str]]:
    """The new songs' details from the form: new_song-1-title, new_song-1-artists, ..."""
    out: dict[int, dict[str, str]] = {}
    for k, v in values.items():
        if (m := _NEW_SONG_KEY.fullmatch(k)) and m[2] in SONG_FIELDS:
            out.setdefault(int(m[1]), {})[m[2]] = " ".join(v.split())
    return [{f: e.get(f, "") for f in SONG_FIELDS} for _, e in sorted(out.items()) if e.get("title")]


def _item_row(team: str, season: str, values: dict[str, str]) -> dict[str, str]:
    row = {f: " ".join((values.get(f) or "").split()) for f in ITEM_FIELDS}
    row["source"], row["secondary_source"] = clean_links(row["source"]), clean_links(row["secondary_source"])
    row["songs"] = "; ".join(posted_songs(values))
    if row["position"] and (not row["position"].isdigit() or int(row["position"]) < 1):
        raise EditError("the position should be a whole number (1 = first in the set), or blank if it isn't known")
    if not row["songs"] and not row["title"]:
        raise EditError("give the piece's songs, or a title for a piece with no songs (an intro, a skit)")
    return {"team": team, "season": season, **row}


def _new_songs(songs: list[str], values: dict[str, str]) -> list[dict[str, str]]:
    """The songs.csv rows to add with the piece: its songs that aren't there yet, with the details
    typed for them. NewSongs if one hasn't had its details confirmed."""
    index = song_index()
    unknown = [s for s in dict.fromkeys(songs) if not index.known(s)]
    confirmed = {b.key(e["title"]): e for e in new_song_entries(values)} if values.get("add_songs") else {}
    if missing := [s for s in unknown if b.key(s) not in confirmed]:
        raise NewSongs(missing)
    return [confirmed[b.key(s)] for s in unknown]


def _write(changes: dict[int, dict[str, str] | None], add: dict[str, str] | None, new_songs: list[dict[str, str]],
           db_path: Path, reports: Path, what: str) -> Added:
    """Add the new songs, then change set_items.csv (rewrite or delete rows by id, or add one), and
    rebuild; everything is put back if the build rejects it."""
    originals = _originals([SET_ITEMS] + ([SONGS] if new_songs else []))
    song_ids = [_append(SONGS, s) for s in new_songs]
    if changes:
        ids.rewrite(b.DATA / SET_ITEMS, changes)
    row_id = _append(SET_ITEMS, add) if add is not None else next(iter(changes), 0)
    try:
        return Added(row_id, _rebuild(originals, db_path, reports), song_ids)
    except EditError as e:
        refs = {f"data/{SET_ITEMS} id {row_id}": what,
                **{f"data/{SONGS} id {n}": f"the new song {s['title']!r}" for n, s in zip(song_ids, new_songs)}}
        raise EditError(_plain(str(e), refs)) from None


def add_set_item(team: str, season: str, values: dict[str, str], db_path: Path, reports: Path) -> Added:
    """Add a piece to the team's set that season (a blank position: its place isn't known)."""
    row = _item_row(team, season, values)
    new_songs = _new_songs(posted_songs(values), values)
    with _lock:
        return _write({}, row, new_songs, db_path, reports, "")


def _owned(db_path: Path, row_id: int, team: str, season: str, version_seen: str) -> ids.Record:
    """The set_items.csv row with this id, which must be one of the team's pieces that season and
    unchanged since the page was loaded."""
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        found = db.execute("SELECT t.name, ts.season FROM set_item si JOIN team_set ts ON ts.id = si.set_id"
                           " JOIN team t ON t.id = ts.team_id WHERE si.id = ?", (row_id,)).fetchone()
    rec = ids.find(b.DATA / SET_ITEMS, row_id)
    if rec is None or found != (team, season):
        raise EditError(f"data/{SET_ITEMS} has no piece with id {row_id} in {team}'s {season} sets; "
                        "the file may have changed, so reload the page")
    if version(rec) != version_seen:
        raise EditError(f"data/{SET_ITEMS} id {row_id} changed since this page was loaded; "
                        "reload it and make the change again")
    return rec


def edit_set_item(row_id: int, version_seen: str, team: str, season: str, values: dict[str, str],
                  db_path: Path, reports: Path) -> Added | None:
    """Replace one of the team's pieces; None if nothing changed."""
    row = _item_row(team, season, values)
    new_songs = _new_songs(posted_songs(values), values)
    with _lock:
        rec = _owned(db_path, row_id, team, season, version_seen)
        new = {f: row[f] for f in ITEM_FIELDS}
        if not new_songs and all(" ".join(rec.values.get(f, "").split()) == v for f, v in new.items()):
            return None
        return _write({row_id: new}, None, new_songs, db_path, reports, "this piece")


def delete_set_item(row_id: int, version_seen: str, team: str, season: str, db_path: Path, reports: Path) -> dict:
    """Delete one of the team's pieces. Returns the deleted row. Its songs stay in songs.csv."""
    with _lock:
        rec = _owned(db_path, row_id, team, season, version_seen)
        _write({row_id: None}, None, [], db_path, reports, "this piece")
        return rec.values




# ---------------------------------------------------------------- songs

SONG_COLUMNS = ("title", "aliases", "artists", "composers", "from", "language", "year", "url", "musicbrainz", "notes")


def _song_row(values: dict[str, str]) -> dict[str, str]:
    row = {c: " ".join((values.get(c) or "").split()) for c in SONG_COLUMNS}
    for c in ("aliases", "artists", "composers"):
        row[c] = "; ".join(names(row[c]))
    row["url"] = clean_links(row["url"])
    if not row["title"]:
        raise EditError("a song needs a title")
    return row


def add_song(values: dict[str, str], db_path: Path, reports: Path) -> Added:
    """Add a song to songs.csv, with the next id."""
    row = _song_row(values)
    with _lock:
        originals = _originals([SONGS])
        song_id = _append(SONGS, row)
        try:
            return Added(song_id, _rebuild(originals, db_path, reports), [song_id])
        except EditError as e:
            raise EditError(_plain(str(e), {f"data/{SONGS} id {song_id}": ""})) from None


def edit_song(song_id: int, version_seen: str, values: dict[str, str], db_path: Path,
              reports: Path) -> list[tuple[str, str]] | None:
    """Change a song in songs.csv. A new title keeps the old one as an alias, so the set
    pieces written with it still find the song."""
    row = _song_row(values)
    path = b.DATA / SONGS
    with _lock:
        rec = ids.find(path, song_id)
        if rec is None:
            raise EditError(f"data/{SONGS} has no song with id {song_id}; reload the page")
        if version(rec) != version_seen:
            raise EditError(f"data/{SONGS} id {song_id} changed since this page was loaded; "
                            "reload it and make the change again")
        row["aliases"] = _with_alias(row["aliases"], rec.values.get("title", ""), row["title"])
        if all(" ".join(rec.values.get(c, "").split()) == v for c, v in row.items()):
            return None
        originals = _originals([SONGS])
        ids.rewrite(path, {song_id: row})
        try:
            return _rebuild(originals, db_path, reports)
        except EditError as e:
            raise EditError(_plain(str(e), {f"data/{SONGS} id {song_id}": ""})) from None
