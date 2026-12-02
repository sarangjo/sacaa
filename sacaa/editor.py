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
a performance's links. Only those lines of the CSVs are rewritten (the others keep
their exact text), and a row that changed since the page was loaded is never
overwritten. Events and the event's own links are edited in the CSVs by hand.

An award goes to a team's performance, so the award form only offers the teams
already added to the event.

Anyone who can reach the server can write to data/, so don't load this plugin
(plugins/sacaa_editor.py) on a public Datasette.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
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
from .results import LINK_KINDS, URL

BASE = "/-/add-results"
TEMPLATES = Path(__file__).parent / "templates"

# Every form: its CSV and the columns it fills in (competition and season come from the event).
FORMS = {
    "performances": ("results/performances.csv",
                   ["placement", "team", "video_url", "notes", "source", "secondary_source"]),
    "awards": ("results/awards.csv",
               ["category", "award_as_printed", "people", "team", "whole_team", "song",
                "notes", "source", "secondary_source"]),
}
# Kept from the row just added, since the next row usually comes from the same place.
STICKY = ("source", "secondary_source")

_lock = threading.Lock()   # one change to data/ and one rebuild at a time


class EditError(Exception):
    pass


@dataclass
class Change:
    line: int                                   # the row's line, as the build counts them
    new_issues: list[tuple[str, str]] = field(default_factory=list)   # (severity, message)
    links: list[int] = field(default_factory=list)                  # links.csv lines added with it


# ---------------------------------------------------------------- CSV changes


def same_event(row: dict[str, str], competition: str, season: str) -> bool:
    """Whether a CSV row is for this event, reading its competition and season the way the
    build does: by name or alias (A3 for All-American Awaaz), and 2017 as 2016-17."""
    try:
        row_season, _ = b.csv_season((row.get("season") or "").strip(), "")
    except SystemExit:
        return False
    names = {b.key(n): c["name"] for c in b.read_csv("competitions.csv")
             for n in [c["name"], *c["aliases"].split(";")] if n.strip()}
    return row_season == season and names.get(b.key(row.get("competition") or "")) == competition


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


def _text(values: list[str]) -> str:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerow(values)
    return out.getvalue()


def _records(path: Path) -> list[list[str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.reader(f))


def append_row(form: str, row: dict[str, str]) -> int:
    """Append a row to the form's CSV, in its column order. Returns the row's line
    as the build counts them (the header is line 1)."""
    return _append(FORMS[form][0], row)


def _append(rel: str, row: dict[str, str]) -> int:
    path = b.DATA / rel
    records = _records(path)
    header = records[0]
    if unknown := set(row) - set(header):
        raise EditError(f"data/{rel} has no column {', '.join(sorted(unknown))}")
    text = path.read_text(encoding="utf-8")
    with open(path, "a", newline="", encoding="utf-8") as f:
        if text and not text.endswith("\n"):
            f.write("\n")
        f.write(_text([row.get(c, "").strip() for c in header]))
    return len(records) + 1


def remove_last_row(form: str, line: int, competition: str, season: str) -> dict[str, str]:
    """Remove the form's last CSV row, if it is still `line` and belongs to this event.
    Returns the row that was removed."""
    path = _path(form)
    records = _records(path)
    header, last = records[0], records[-1]
    row = dict(zip(header, last))
    if len(records) != line or not same_event(row, competition, season):
        raise EditError(f"line {line} is no longer the last row of data/{FORMS[form][0]}; edit the file by hand")
    text = path.read_text(encoding="utf-8")
    tail = _text(last)
    if not text.endswith(tail):
        raise EditError(f"the last row of data/{FORMS[form][0]} isn't written the way this editor writes it; "
                        "edit the file by hand")
    path.write_text(text[: -len(tail)], encoding="utf-8")
    return row


def _issues(db_path: Path) -> set[tuple[str, str, str, str]]:
    if not db_path.exists():
        return set()
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        return set(db.execute("SELECT severity, kind, coalesce(data_ref, ''), message FROM import_issue"))


def _rebuild(originals: dict[Path, str], db_path: Path, report: Path) -> list[tuple[str, str]]:
    """Rebuild after changing the files in `originals` ({path: text before the change});
    on failure, put them all back and raise EditError. Returns the new warnings."""
    before = _issues(db_path)

    def restore():
        for path, text in originals.items():
            path.write_text(text, encoding="utf-8")

    try:
        b.build(db_path, report)
    except SystemExit as e:
        restore()
        raise EditError(str(e)) from None
    except BaseException:
        restore()
        raise
    return [(s, m) for s, _, _, m in sorted(_issues(db_path) - before)]


LINK_FIELDS = ("kind", "url", "notes")
_LINK_KEY = re.compile(r"link-(\d+)-(\w+)")


def link_entries(values: dict[str, str]) -> list[dict]:
    """The links typed into a team form, in order: boxes named link-1-kind, link-1-url,
    link-1-notes, ... A link already in links.csv also has link-N-line and link-N-version."""
    numbers = sorted({int(m.group(1)) for k in values if (m := _LINK_KEY.fullmatch(k))})
    out = []
    for n in numbers:
        get = lambda f, n=n: (values.get(f"link-{n}-{f}") or "").strip()
        out.append({"line": int(get("line")) if get("line").isdigit() else None, "version": get("version"),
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
        if link["notes"] and not link["url"] and link["line"] is None:
            raise EditError(f"link {n} has notes but no URL")
        if len(URL.findall(link["url"])) > 1:
            raise EditError(f"link {n} holds more than one URL; give each its own link")


def _plain(message: str, refs: dict[str, str]) -> str:
    """A build error about rows that were just taken out again: their line numbers mean
    nothing now, so name them the way the form does ({"data/... line 12": "link 1", ...})."""
    for ref, name in refs.items():
        if message.startswith(ref + ": "):
            message = message[len(ref) + 2:] if name in ("", "this row") else f"{name}: {message[len(ref) + 2:]}"
    for ref, name in refs.items():
        message = re.sub(re.escape(ref) + r"\b", name or "this row", message)    # line 3, not line 31
    return message


def add_row(form: str, competition: str, season: str, values: dict[str, str],
            db_path: Path, report: Path) -> Change:
    """Append a row for this event (and, for a team, its links) and rebuild; nothing
    changes if the build rejects it."""
    row = {c: clean_links(values.get(c, "")) for c in FORMS[form][1]}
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
        rels = [FORMS[form][0]] + ([LINKS] if links else [])
        originals = {b.DATA / rel: (b.DATA / rel).read_text(encoding="utf-8") for rel in rels}
        line = append_row(form, {"competition": competition, "season": season, **row})
        link_lines = [_append(LINKS, {"competition": competition, "season": season, "team": row["team"],
                                      **{f: x[f] for f in LINK_FIELDS}}) for x in links]
        try:
            return Change(line, _rebuild(originals, db_path, report), link_lines)
        except EditError as e:
            refs = {f"data/{FORMS[form][0]} line {line}": "",
                    **{f"data/{LINKS} line {n}": f"link {k}" for k, n in enumerate(link_lines, 1)}}
            raise EditError(_plain(str(e), refs)) from None


def undo_row(form: str, line: int, competition: str, season: str, db_path: Path, report: Path) -> dict:
    """Remove the row just added (and a team's links). Returns the removed row, with the
    number of links removed under "links"."""
    with _lock:
        path = _path(form)
        originals = {path: path.read_text(encoding="utf-8")}
        links = []
        if form == "performances":
            attached = _attached(db_path, line)
            if attached[FORMS["awards"][0]]:
                raise EditError("this team has awards now; delete them first, or edit the team instead")
            links = attached[LINKS]
        row = remove_last_row(form, line, competition, season)
        if links:
            originals[b.DATA / LINKS] = (b.DATA / LINKS).read_text(encoding="utf-8")
            _rewrite(b.DATA / LINKS, {n: None for n in links})
        _rebuild(originals, db_path, report)
        return {**row, "links": len(links)}


def row_at(form: str, line: int) -> dict[str, str] | None:
    records = _records(_path(form))
    if 2 <= line <= len(records):
        return dict(zip(records[0], records[line - 1]))
    return None


# ---------------------------------------------------------------- editing and deleting rows

LINKS = "results/links.csv"     # not a form, but a performance's links follow it to a new team


@dataclass
class Record:
    line: int                   # as the build counts them: the header is line 1
    values: dict[str, str]
    text: str                   # exactly as written in the file

    @property
    def version(self) -> str:
        """Identifies what the row said when a form was shown, to catch changes made since."""
        return hashlib.sha1(self.text.encode()).hexdigest()[:12]


def _raw_records(path: Path) -> tuple[list[str], str, list[Record]]:
    """The header, its text, and every row with its exact text, so one row can be
    rewritten without touching the others. A blank line stays attached to the text
    before it (the build skips blank lines, so they don't count as lines)."""
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    consumed: list[str] = []

    def feed():
        for line in lines:
            consumed.append(line)
            yield line

    header: list[str] | None = None
    header_text = ""
    records: list[Record] = []
    for values in csv.reader(feed()):
        text = "".join(consumed)
        consumed.clear()
        if header is None:
            header, header_text = values, text
        elif not values:
            if records:
                records[-1].text += text
            else:
                header_text += text
        else:
            records.append(Record(len(records) + 2, dict(zip(header, values)), text))
    return header or [], header_text, records


def _record(path: Path, line: int) -> Record | None:
    _, _, records = _raw_records(path)
    return records[line - 2] if 2 <= line < len(records) + 2 else None


def find_row(form: str, line: int, competition: str, season: str) -> Record:
    """The form's row at `line`, which must belong to this event."""
    rec = _record(_path(form), line)
    if rec is None or not same_event(rec.values, competition, season):
        raise EditError(f"line {line} of data/{FORMS[form][0]} isn't a row for {competition} {season}; "
                        "the file may have changed, so reload the page")
    return rec


def _rewrite(path: Path, changes: dict[int, dict[str, str] | None]) -> None:
    """Replace (a dict of new values) or delete (None) rows by line. The header and every
    other row keep their exact text."""
    header, header_text, records = _raw_records(path)
    out = [header_text]
    for rec in records:
        if not out[-1].endswith("\n"):
            out[-1] += "\n"
        if rec.line not in changes:
            out.append(rec.text)
        elif (new := changes[rec.line]) is not None:
            row = {**rec.values, **new}
            out.append(_text([row.get(c, "").strip() for c in header]))
    path.write_text("".join(out), encoding="utf-8")


def _attached(db_path: Path, line: int) -> dict[str, list[int]]:
    """The awards.csv and links.csv lines that belong to the performance at performances.csv `line`."""
    out: dict[str, list[int]] = {FORMS["awards"][0]: [], LINKS: []}
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
        found = db.execute("SELECT id FROM performance WHERE data_ref = ?",
                           (f"data/{FORMS['performances'][0]} line {line}",)).fetchone()
        if found:
            for rel, table in ((FORMS["awards"][0], "award"), (LINKS, "link")):
                for ref, in db.execute(f"SELECT data_ref FROM {table} WHERE performance_id = ? ORDER BY id", found):
                    out[rel].append(int(ref.rsplit(" ", 1)[1]))
    return out


def _check(form: str, line: int, version: str, competition: str, season: str) -> Record:
    rec = find_row(form, line, competition, season)
    if rec.version != version:
        raise EditError(f"line {line} of data/{FORMS[form][0]} changed since this page was loaded; "
                        "reload it and make the change again")
    return rec


@dataclass
class Edited:
    new_issues: list[tuple[str, str]] = field(default_factory=list)
    also: list[str] = field(default_factory=list)    # other rows changed with it, e.g. "data/results/awards.csv line 29"
    links: list[str] = field(default_factory=list)   # what happened to the links, e.g. "added line 31"


def edit_row(form: str, line: int, version: str, values: dict[str, str], competition: str, season: str,
             db_path: Path, report: Path) -> Edited | None:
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
        rec = _check(form, line, version, competition, season)
        changes: dict[str, dict[int, dict[str, str] | None]] = {FORMS[form][0]: {}, LINKS: {}}
        if any(rec.values.get(c, "").strip() != v for c, v in new.items()):
            changes[FORMS[form][0]][line] = new
        attached = _attached(db_path, line) if form == "performances" else {}

        # The links shown on the form.
        lpath = b.DATA / LINKS
        added, done = [], []
        for k, x in enumerate(entries, 1):
            if x["line"] is None:
                if x["url"]:
                    added.append(x)
                continue
            r = _record(lpath, x["line"])
            if x["line"] not in attached[LINKS] or r is None or r.version != x["version"]:
                raise EditError(f"link {k} (data/{LINKS} line {x['line']}) changed since this page was loaded; "
                                "reload it and make the change again")
            if not x["url"]:
                changes[LINKS][x["line"]] = None
                done.append(f"removed line {x['line']}")
            elif any(r.values.get(f, "").strip() != x[f] for f in LINK_FIELDS):
                changes[LINKS][x["line"]] = {f: x[f] for f in LINK_FIELDS}
                done.append(f"changed line {x['line']}")

        also = []
        if form == "performances" and new["team"].casefold() != rec.values.get("team", "").strip().casefold():
            # The performance's awards and links follow it to the new team.
            for rel, lines in attached.items():
                for n in lines:
                    r = _record(b.DATA / rel, n)
                    if r is None or not same_event(r.values, competition, season):
                        raise EditError(f"data/{rel} line {n} doesn't match the database; "
                                        "rebuild (python -m sacaa.build) and try again")
                    ch = changes.setdefault(rel, {})
                    if n in ch and ch[n] is None:
                        continue                    # being deleted anyway
                    ch.setdefault(n, {})["team"] = new["team"]
                    also.append(f"data/{rel} line {n}")

        changes = {rel: ch for rel, ch in changes.items() if ch}
        if not changes and not added:
            return None
        rels = set(changes) | ({LINKS} if added else set())
        originals = {b.DATA / rel: (b.DATA / rel).read_text(encoding="utf-8") for rel in rels}
        for rel, ch in changes.items():
            _rewrite(b.DATA / rel, ch)
        new_lines = [_append(LINKS, {"competition": competition, "season": season, "team": new["team"],
                                     **{f: x[f] for f in LINK_FIELDS}}) for x in added]
        done += [f"added line {n}" for n in new_lines]
        try:
            return Edited(_rebuild(originals, db_path, report), also, done)
        except EditError as e:
            # Name the links the way the form numbers them, by their lines in the file the build read.
            deleted = sorted(n for n, v in changes.get(LINKS, {}).items() if v is None)
            refs = {f"data/{FORMS[form][0]} line {line}": "this row"}
            new_at = iter(new_lines)
            for k, x in enumerate(entries, 1):
                if x["line"] is None:
                    if x["url"]:
                        refs[f"data/{LINKS} line {next(new_at)}"] = f"link {k}"
                elif x["url"]:
                    refs[f"data/{LINKS} line {x['line'] - sum(d < x['line'] for d in deleted)}"] = f"link {k}"
            raise EditError(_plain(str(e), refs)) from None


def delete_row(form: str, line: int, version: str, competition: str, season: str,
               db_path: Path, report: Path) -> dict[str, str]:
    """Delete a row of this event and rebuild; a performance's links go with it. A performance
    with awards can't be deleted until they are. Returns the deleted row, with the number of
    links deleted under "links"."""
    with _lock:
        rec = _check(form, line, version, competition, season)
        links = []
        if form == "performances":
            attached = _attached(db_path, line)
            if n := len(attached[FORMS["awards"][0]]):
                raise EditError(f"{rec.values.get('team')} has {n} award{'s' if n > 1 else ''} at this event; "
                                "delete those first")
            links = attached[LINKS]
        path = _path(form)
        originals = {path: path.read_text(encoding="utf-8")}
        if links:
            originals[b.DATA / LINKS] = (b.DATA / LINKS).read_text(encoding="utf-8")
            _rewrite(b.DATA / LINKS, {n: None for n in links})
        _rewrite(path, {line: None})
        _rebuild(originals, db_path, report)
        return {**rec.values, "links": len(links)}


# ---------------------------------------------------------------- Datasette pages


def _db(datasette) -> Database:
    return datasette.databases.get("sacaa") or datasette.get_database()


def _event_url(datasette, name: str, **extra) -> str:
    return datasette.urls.path(f"{BASE}/event?" + urllib.parse.urlencode({"name": name, **extra}))


async def _render(datasette, request, template: str, context: dict, status: int = 200) -> Response:
    tmpl = datasette.jinja_env.from_string((TEMPLATES / template).read_text(encoding="utf-8"))
    html = await datasette.render_template(tmpl, {"base": datasette.urls.path(BASE), **context}, request=request)
    return Response.html(html, status=status)


NO_RESULTS = """
SELECT e.name FROM event e WHERE e.status = 'held'
   AND NOT EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)
 ORDER BY e.name"""
NO_AWARDS = """
SELECT e.name FROM event e WHERE e.status = 'held'
   AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)
   AND NOT EXISTS (SELECT 1 FROM award a JOIN performance p ON p.id = a.performance_id
                    WHERE p.event_id = e.id)
 ORDER BY e.name"""


async def index(datasette, request):
    db = _db(datasette)
    names = lambda res: [r[0] for r in res.rows]
    return await _render(datasette, request, "add_results.html", {
        "no_results": names(await db.execute(NO_RESULTS)),
        "no_awards": names(await db.execute(NO_AWARDS)),
        "events": names(await db.execute("SELECT name FROM event ORDER BY name")),
    })


async def _event(db: Database, name: str):
    res = await db.execute(
        "SELECT e.id, e.name, c.name AS competition, e.season, e.date, e.location, e.format, e.status,"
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
        "SELECT section, result, award_as_printed, team, people, song, video_url, notes, data_ref"
        " FROM event_results WHERE event_id = ?", [event["id"]])).rows
    videos: dict[str, list[dict]] = {}       # team -> its main video, then its links
    for v in (await db.execute("SELECT team, kind, url, notes FROM performance_videos WHERE event_id = ?"
                               " ORDER BY performance_id, link_order", [event["id"]])).rows:
        label = "video" if v["kind"] == "main" else (v["notes"] if v["kind"] == "part" and v["notes"] else v["kind"])
        videos.setdefault(v["team"], []).append({"url": v["url"], "label": label, "notes": v["notes"]})
    next_place = (await db.execute(
        "SELECT coalesce(max(placement), 0) + 1 FROM performance WHERE event_id = ?", [event["id"]])).first()[0]

    values = {"performances": {"placement": str(next_place)}, "awards": {}}
    added, line = request.args.get("added"), request.args.get("line", "")
    undo = None
    last = row_at(added, int(line)) if added in FORMS and line.isdigit() else None
    if last:
        values[added].update({k: last.get(k, "") for k in STICKY})
        if added == "performances" and not last.get("placement"):
            values[added]["placement"] = ""     # typing a line-up: keep the place blank
        if int(line) == len(_records(_path(added))) and \
                same_event(last, event["competition"], event["season"]):
            links = 0
            if added == "performances":
                links = len((await asyncio.to_thread(_attached, Path(db.path), int(line)))[LINKS])
            undo = {"form": added, "line": line, "file": f"data/{FORMS[added][0]}", "links": links}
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
                     # An award row shows only the team's main video.
                     "videos": videos.get(r["team"], []) if r["section"] != "award" else
                     [{"url": r["video_url"], "label": "video"}] if r["video_url"] else []}
                    for r in results],
        "links": links, "link_kinds": LINK_KINDS,
        "teams": [r[0] for r in (await db.execute(
            "SELECT name FROM team UNION SELECT alias FROM team_alias ORDER BY 1")).rows],
        # An award can only go to a team already at the event.
        "event_teams": [r[0] for r in (await db.execute(
            "SELECT t.name FROM performance p JOIN team t ON t.id = p.team_id WHERE p.event_id = ?"
            " ORDER BY p.placement IS NULL, p.placement, t.name", [event["id"]])).rows],
        "categories": await _categories(db),
        "values": values, "error": error, "focus": focus, "undo": undo,
        "files": {f: f"data/{path}" for f, (path, _) in FORMS.items()},
    }, 400 if error else 200)


async def _categories(db) -> list[dict]:
    """The award categories, in file order, each with its kind ('individual' or 'team')."""
    return [{"name": r[0], "kind": r[1]}
            for r in (await db.execute("SELECT name, kind FROM award_category ORDER BY id")).rows]


def _with_blank(links: list[dict]) -> list[dict]:
    """The link rows to show: these, then an empty one to type a new link into."""
    return links if links and not (links[-1]["line"] or links[-1]["url"] or links[-1]["notes"]) else [*links, {}]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


async def _change(datasette, request, fn):
    """Run a change to data/ and the rebuild in a thread. The build copies the new data into the
    database file Datasette has open, so the next page shows it."""
    db = _db(datasette)
    return await asyncio.to_thread(fn, Path(db.path), b.DEFAULT_REPORT)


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
        change = await _change(datasette, request, lambda db_path, report: add_row(
            form, event["competition"], event["season"], posted, db_path, report))
    except EditError as e:
        return await _event_page(datasette, request, error=(form, str(e)), posted=posted)
    msg = f"Added to data/{FORMS[form][0]} line {change.line}"
    if change.links:
        msg += f", and {_plural(len(change.links), 'link')} to data/{LINKS} " + \
            (f"line {change.links[0]}" if len(change.links) == 1 else f"lines {change.links[0]}–{change.links[-1]}")
    datasette.add_message(request, msg + ".", datasette.INFO)
    for severity, message in change.new_issues:
        datasette.add_message(request, f"{severity}: {message}",
                              datasette.WARNING if severity != "info" else datasette.INFO)
    return Response.redirect(_event_url(datasette, event["name"], added=form, line=change.line))


async def undo(datasette, request):
    if request.method != "POST":
        return Response.redirect(datasette.urls.path(BASE))
    posted = await request.post_vars()
    form, line = posted.get("form"), posted.get("line", "")
    event = await _event(_db(datasette), posted.get("event", ""))
    if form not in FORMS or not line.isdigit() or event is None:
        return Response.text("Unknown form, line or event", status=400)
    try:
        row = await _change(datasette, request, lambda db_path, report: undo_row(
            form, int(line), event["competition"], event["season"], db_path, report))
        links = f", and its {_plural(row['links'], 'link')} from data/{LINKS}" if row["links"] else ""
        datasette.add_message(request, f"Removed line {line} from data/{FORMS[form][0]}{links}.", datasette.INFO)
    except EditError as e:
        datasette.add_message(request, f"Couldn't undo: {e}", datasette.ERROR)
    return Response.redirect(_event_url(datasette, event["name"]))


def _ref(data_ref: str | None) -> tuple[str, int] | None:
    """'data/results/awards.csv line 29' -> ('awards', 29), for the forms' files."""
    for form, (rel, _) in FORMS.items():
        prefix = f"data/{rel} line "
        if data_ref and data_ref.startswith(prefix) and data_ref[len(prefix):].isdigit():
            return form, int(data_ref[len(prefix):])
    return None


def _edit_url(datasette, event: str, data_ref: str | None) -> str | None:
    if (ref := _ref(data_ref)) is None:
        return None
    return datasette.urls.path(f"{BASE}/edit?" + urllib.parse.urlencode(
        {"event": event, "form": ref[0], "line": ref[1]}))


async def _edit_page(datasette, request, event, form: str, line: int, error: str | None = None,
                     posted: dict[str, str] | None = None):
    db = _db(datasette)
    try:
        rec = find_row(form, line, event["competition"], event["season"])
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
        found = await asyncio.to_thread(_attached, Path(db.path), line)
        attached = {"awards": len(found[FORMS["awards"][0]]), "links": len(found[LINKS])}
        if posted is not None:
            links = link_entries(posted)
        else:
            for n in found[LINKS]:
                if r := _record(b.DATA / LINKS, n):
                    links.append({"line": n, "version": r.version, **{f: r.values.get(f, "") for f in LINK_FIELDS}})
        links = _with_blank(links)
    return await _render(datasette, request, "add_results_edit.html", {
        "event": dict(event), "form": form, "line": line, "file": f"data/{FORMS[form][0]}",
        "version": posted.get("version", rec.version) if posted else rec.version,
        "row_text": rec.text.rstrip("\n"), "values": values, "error": error, "attached": attached,
        "links": links, "link_kinds": LINK_KINDS, "links_file": f"data/{LINKS}",
        "event_url": _event_url(datasette, event["name"]),
        "teams": [r[0] for r in (await db.execute(
            "SELECT name FROM team UNION SELECT alias FROM team_alias ORDER BY 1")).rows],
        "event_teams": event_teams,
        "categories": await _categories(db),
    }, 400 if error else 200)


async def edit(datasette, request):
    """GET: a form holding one row of the event. POST: save it (action=save) or delete it (action=delete)."""
    params = await request.post_vars() if request.method == "POST" else dict(request.args)
    form, line = params.get("form"), params.get("line", "")
    event = await _event(_db(datasette), params.get("event", ""))
    if form not in FORMS or not line.isdigit() or event is None:
        return Response.text("Unknown form, line or event", status=400)
    line = int(line)
    if request.method != "POST":
        return await _edit_page(datasette, request, event, form, line)
    file = f"data/{FORMS[form][0]}"
    if form == "awards":
        params["whole_team"] = "yes" if params.get("whole_team") else ""
    try:
        if params.get("action") == "delete":
            row = await _change(datasette, request, lambda db_path, report: delete_row(
                form, line, params.get("version", ""), event["competition"], event["season"], db_path, report))
            links = f", and its {_plural(row['links'], 'link')} from data/{LINKS}" if row.get("links") else ""
            datasette.add_message(request, f"Deleted {file} line {line} ({row.get('team') or row.get('category')})"
                                  f"{links}; the rows below moved up.", datasette.INFO)
            return Response.redirect(_event_url(datasette, event["name"]))
        result = await _change(datasette, request, lambda db_path, report: edit_row(
            form, line, params.get("version", ""), params, event["competition"], event["season"], db_path, report))
    except EditError as e:
        return await _edit_page(datasette, request, event, form, line, error=str(e), posted=params)
    if result is None:
        datasette.add_message(request, f"Nothing changed on {file} line {line}.", datasette.INFO)
    else:
        datasette.add_message(request, f"Saved {file} line {line}.", datasette.INFO)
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


@hookimpl
def register_routes():
    return [
        (rf"^{BASE}$", index),
        (rf"^{BASE}/event$", event_page),
        (rf"^{BASE}/add$", add),
        (rf"^{BASE}/undo$", undo),
        (rf"^{BASE}/edit$", edit),
    ]


@hookimpl
def menu_links(datasette):
    return [{"href": datasette.urls.path(BASE), "label": "Add results"}]
