"""Add results rows to the CSVs from a form in Datasette. For local use only.

    uv run datasette sacaa.db -m metadata.yml --plugins-dir plugins

then open http://localhost:8001/-/add-results (also in Datasette's menu).

The CSVs stay the source of truth: a row typed into a form is appended to
data/results/performances.csv or awards.csv, and the database is rebuilt. If the
build rejects the row (an unknown team, a typo in a category), the CSV is put back
as it was and the error is shown next to the form. Anything else (editing or
deleting older rows) is done in the CSVs by hand.

An award goes to a team's performance, so the award form only offers the teams
already added to the event.

Anyone who can reach the server can write to data/, so don't load this plugin
(plugins/sacaa_editor.py) on a public Datasette.
"""

from __future__ import annotations

import csv
import io
import sqlite3
import threading
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from datasette import hookimpl
from datasette.database import Database
from datasette.utils.asgi import Response

from . import build as b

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


# ---------------------------------------------------------------- CSV changes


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
    path = _path(form)
    records = _records(path)
    header = records[0]
    if unknown := set(row) - set(header):
        raise EditError(f"data/{FORMS[form][0]} has no column {', '.join(sorted(unknown))}")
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
    if len(records) != line or (row.get("competition"), row.get("season")) != (competition, season):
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


def _rebuild(path: Path, original: str, db_path: Path, report: Path) -> list[tuple[str, str]]:
    """Rebuild after a change to `path`; on failure, put the file back and raise EditError."""
    before = _issues(db_path)
    try:
        b.build(db_path, report)
    except SystemExit as e:
        path.write_text(original, encoding="utf-8")
        raise EditError(str(e)) from None
    except BaseException:
        path.write_text(original, encoding="utf-8")
        raise
    return [(s, m) for s, _, _, m in sorted(_issues(db_path) - before)]


def add_row(form: str, competition: str, season: str, values: dict[str, str],
            db_path: Path, report: Path) -> Change:
    """Append a row for this event and rebuild; nothing changes if the build rejects it."""
    row = {c: values.get(c, "") for c in FORMS[form][1]}
    if form == "performances" and not row["team"].strip():
        raise EditError("a performance needs a team")
    if form == "awards" and not row["category"].strip():
        raise EditError("an award needs a category")
    if form == "awards" and not row["team"].strip():
        raise EditError("an award needs a team (add the team above first if it isn't listed)")
    with _lock:
        path = _path(form)
        original = path.read_text(encoding="utf-8")
        line = append_row(form, {"competition": competition, "season": season, **row})
        try:
            return Change(line, _rebuild(path, original, db_path, report))
        except EditError as e:
            # The row's line number means nothing once it's been taken out again.
            raise EditError(str(e).removeprefix(f"data/{FORMS[form][0]} line {line}: ")) from None


def undo_row(form: str, line: int, competition: str, season: str, db_path: Path, report: Path) -> dict:
    with _lock:
        path = _path(form)
        original = path.read_text(encoding="utf-8")
        row = remove_last_row(form, line, competition, season)
        _rebuild(path, original, db_path, report)
        return row


def row_at(form: str, line: int) -> dict[str, str] | None:
    records = _records(_path(form))
    if 2 <= line <= len(records):
        return dict(zip(records[0], records[line - 1]))
    return None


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
        "SELECT section, result, award_as_printed, team, people, song, video_url, more_videos, notes, data_ref"
        " FROM event_results WHERE event_id = ?", [event["id"]])).rows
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
                (last["competition"], last["season"]) == (event["competition"], event["season"]):
            undo = {"form": added, "line": line, "file": f"data/{FORMS[added][0]}"}
    focus = added if added in FORMS else "performances"
    if error:
        values[error[0]] = posted
        focus = error[0]

    return await _render(datasette, request, "add_results_event.html", {
        "event": dict(event),
        "from_ekta": not event["data_ref"].startswith("data/"),
        "event_results_url": datasette.urls.path(
            f"/{db.route}/event_results?" + urllib.parse.urlencode({"event": event["name"]})),
        "results": [dict(r) for r in results],
        "teams": [r[0] for r in (await db.execute(
            "SELECT name FROM team UNION SELECT alias FROM team_alias ORDER BY 1")).rows],
        # An award can only go to a team already at the event.
        "event_teams": [r[0] for r in (await db.execute(
            "SELECT t.name FROM performance p JOIN team t ON t.id = p.team_id WHERE p.event_id = ?"
            " ORDER BY p.placement IS NULL, p.placement, t.name", [event["id"]])).rows],
        "categories": [r[0] for r in (await db.execute("SELECT name FROM award_category ORDER BY id")).rows],
        "values": values, "error": error, "focus": focus, "undo": undo,
        "files": {f: f"data/{path}" for f, (path, _) in FORMS.items()},
    }, 400 if error else 200)


async def _change(datasette, request, fn):
    """Run a change to data/ and the rebuild in a thread. The build copies the new data into the
    database file Datasette has open, so the next page shows it."""
    import asyncio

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
    datasette.add_message(request, f"Added to data/{FORMS[form][0]} line {change.line}.", datasette.INFO)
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
        await _change(datasette, request, lambda db_path, report: undo_row(
            form, int(line), event["competition"], event["season"], db_path, report))
        datasette.add_message(request, f"Removed line {line} from data/{FORMS[form][0]}.", datasette.INFO)
    except EditError as e:
        datasette.add_message(request, f"Couldn't undo: {e}", datasette.ERROR)
    return Response.redirect(_event_url(datasette, event["name"]))


@hookimpl
def register_routes():
    return [
        (rf"^{BASE}$", index),
        (rf"^{BASE}/event$", event_page),
        (rf"^{BASE}/add$", add),
        (rf"^{BASE}/undo$", undo),
    ]


@hookimpl
def menu_links(datasette):
    return [{"href": datasette.urls.path(BASE), "label": "Add results"}]
