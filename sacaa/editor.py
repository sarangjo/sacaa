"""The editor: a local web app for adding to and correcting the archive's data.

    uv run python -m sacaa.editor                  # http://127.0.0.1:8010
    uv run python -m sacaa.editor --port 8011 --site http://127.0.0.1:8001 --no-reload

Its pages have the public site's addresses, each with the forms for what's on it:

    /                                   start: find anything; events still to fill in
    /events, /teams, /songs, /sources   lists, to filter and pick from
    /competitions/<comp>/<season>       an event: its details, videos and results sources;
                                        its teams and awards, to add, edit or delete
    /competitions/<comp>/<season>/performances/<id>, .../awards/<id>   one row
    /teams/<team>                       a team's row in teams.csv, and its seasons
    /teams/<team>/<season>              the team's set list that season
    /songs/<song>, /sources/<key>       one song or source

Every change goes through sacaa/edits.py: it writes the CSVs in data/ and rebuilds
sacaa.db, and puts the files back if the build rejects the change, with the error shown
next to the form. Datasette (the site) reads the rebuilt database without a restart; the
"Site" link opens the same page there.

For local use only: it writes to data/ and has no login. It listens on 127.0.0.1, and
turns away a form posted from another site.
"""

from __future__ import annotations

import argparse
import difflib
import os
import sqlite3
import urllib.parse
from contextlib import closing
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse, RedirectResponse, Response
from starlette.routing import Route
from starlette.templating import Jinja2Templates

from . import build as b
from . import edits, ids
from .edits import EditError, NewSongs, NewTeam
from .results import FORMATS, LINK_KINDS, STATUSES
from .sets import names
from .web import (
    COMPETITION_SLUGS,
    SONG_SLUGS,
    TEAM_SLUGS,
    _unique_slugs,
    nice_date,
    ordinal,
    short_url,
)

TEMPLATES = Path(__file__).parent / "templates" / "editor"
DEFAULT_PORT = 8010
DEFAULT_SITE = "http://127.0.0.1:8001"

templates = Jinja2Templates(directory=str(TEMPLATES))
templates.env.filters.update(nice_date=nice_date, ordinal=ordinal)
templates.env.filters["q"] = lambda s: urllib.parse.quote(str(s), safe="")


# ---------------------------------------------------------------- reading the database


class Page:
    """One request's view of the database (read-only), with the slugs that make up addresses."""

    def __init__(self, request: Request):
        self.request = request
        self.db_path: Path = request.app.state.db_path
        self.reports: Path = request.app.state.reports
        self._slugs = None

    def rows(self, sql: str, params=()) -> list[dict]:
        with closing(sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, params)]

    def one(self, sql: str, params=()) -> dict | None:
        found = self.rows(sql, params)
        return found[0] if found else None

    def column(self, sql: str, params=()) -> list:
        return [next(iter(r.values())) for r in self.rows(sql, params)]

    @property
    def slugs(self) -> dict[str, dict[int, str]]:
        if self._slugs is None:
            self._slugs = {kind: _unique_slugs(self.rows(sql)) for kind, sql in
                           (("team", TEAM_SLUGS), ("competition", COMPETITION_SLUGS), ("song", SONG_SLUGS))}
        return self._slugs

    def by_slug(self, kind: str, slug: str) -> int | None:
        return next((i for i, s in self.slugs[kind].items() if s == slug), None)

    # addresses
    def event_url(self, comp_id: int, season: str) -> str:
        return f"/competitions/{self.slugs['competition'][comp_id]}/{season}"

    def team_url(self, team_id: int) -> str:
        return f"/teams/{self.slugs['team'][team_id]}"

    def set_url(self, team_id: int, season: str) -> str:
        return f"{self.team_url(team_id)}/{season}"

    def song_url(self, song_id: int) -> str:
        return f"/songs/{self.slugs['song'][song_id]}"

    @staticmethod
    def source_url(key: str) -> str:
        return f"/sources/{urllib.parse.quote(key, safe='')}"

    def site(self, path: str) -> str:
        return self.request.app.state.site_url.rstrip("/") + path

    # running a change
    async def change(self, fn, *args, **kwargs):
        """Run a change to data/ and the rebuild in a thread, with this database and reports folder."""
        return await run_in_threadpool(fn, *args, self.db_path, self.reports, **kwargs)


def citations(text: str | None) -> list[dict]:
    """A source column's citations, to show: each a link (the URL, or a key's page in the
    editor) with the rest of the citation after it (its locator and [columns])."""
    out = []
    for part in (text or "").split(";"):
        part = part.strip()
        if not part:
            continue
        columns = ""
        if m := b.CITED_FIELDS.search(part):
            part, columns = part[:m.start()].strip(), f"[{m.group(1).strip()}]"
        ref, _, locator = part.partition(" ")
        rest = " ".join(x for x in (locator.strip(), columns) if x)
        if ref.startswith(("http://", "https://")):
            query = urllib.parse.urlsplit(ref).query     # which video: youtube.com/watch?v=abc
            out.append({"href": ref, "label": short_url(ref) + (f"?{query}" if query else ""), "rest": rest,
                        "external": True})
        else:
            out.append({"href": Page.source_url(ref), "label": ref, "rest": rest, "external": False})
    return out


templates.env.filters["citations"] = citations


def flash(request: Request, text: str, level: str = "info"):
    request.session.setdefault("messages", []).append({"text": text, "level": level})


def report(request: Request, issues) -> None:
    """The build's new warnings after a change, as messages."""
    for severity, message in issues or []:
        flash(request, f"{severity}: {message}", "warning" if severity != "info" else "info")


def render(page: Page, template: str, context: dict, status: int = 200) -> Response:
    messages = page.request.session.pop("messages", [])
    return templates.TemplateResponse(page.request, template, {
        "p": page, "messages": messages, "site_url": page.request.app.state.site_url, **context},
        status_code=status)


def redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def not_found(page: Page, what: str) -> Response:
    return render(page, "not_found.html", {"what": what}, 404)


async def form_data(request: Request) -> dict[str, str]:
    return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


# ---------------------------------------------------------------- start, search and lists

NO_RESULTS = f"""
SELECT e.name, e.competition_id, e.season FROM event e WHERE e.status = 'held' AND {b.HAPPENED}
   AND NOT EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)
 ORDER BY e.season DESC, e.name"""
NO_AWARDS = """
SELECT e.name, e.competition_id, e.season FROM event e WHERE e.status = 'held' AND NOT e.no_awards
   AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)
   AND NOT EXISTS (SELECT 1 FROM award a JOIN performance p ON p.id = a.performance_id WHERE p.event_id = e.id)
 ORDER BY e.season DESC, e.name"""


async def home(request: Request):
    page = Page(request)
    return render(page, "home.html", {
        "no_results": page.rows(NO_RESULTS, b.happened_params()),
        "no_awards": page.rows(NO_AWARDS),
        "counts": page.one("SELECT (SELECT count(*) FROM event) AS events, (SELECT count(*) FROM team) AS teams,"
                           " (SELECT count(*) FROM song) AS songs, (SELECT count(*) FROM source WHERE key IS NOT NULL)"
                           " AS sources"),
    })


def _matches(page: Page, q: str) -> list[dict]:
    """Events, teams, songs and sources whose name (or another spelling) has `q` in it."""
    like = f"%{q}%"
    out = [{"kind": "Event", "name": r["name"], "url": page.event_url(r["competition_id"], r["season"]),
            "detail": nice_date(r["date"])}
           for r in page.rows("SELECT name, competition_id, season, date FROM event WHERE name LIKE ?"
                              " ORDER BY season DESC, name", [like])]
    out += [{"kind": "Team", "name": r["name"], "url": page.team_url(r["id"]), "detail": r["circuit"]}
            for r in page.rows("SELECT t.id, t.name, c.name AS circuit FROM team t JOIN circuit c ON c.id = t.circuit_id"
                               " WHERE t.name LIKE ? OR EXISTS (SELECT 1 FROM team_alias ta WHERE ta.team_id = t.id"
                               " AND ta.alias LIKE ?) ORDER BY t.name", [like, like])]
    out += [{"kind": "Song", "name": r["title"], "url": page.song_url(r["id"]), "detail": r["from_title"] or ""}
            for r in page.rows("SELECT id, title, from_title FROM song s WHERE title LIKE ? OR EXISTS"
                               " (SELECT 1 FROM song_alias sa WHERE sa.song_id = s.id AND sa.alias LIKE ?)"
                               " ORDER BY title", [like, like])]
    out += [{"kind": "Source", "name": r["key"], "url": page.source_url(r["key"]), "detail": r["title"] or ""}
            for r in page.rows("SELECT key, title FROM source WHERE key IS NOT NULL AND (key LIKE ? OR title LIKE ?)"
                               " ORDER BY key", [like, like])]
    return out


async def search(request: Request):
    page = Page(request)
    q = " ".join(request.query_params.get("q", "").split())
    found = _matches(page, q) if q else []
    exact = [m for m in found if m["name"].casefold() == q.casefold()]
    if len(found) == 1 or len(exact) == 1:
        return redirect((exact or found)[0]["url"])
    return render(page, "search.html", {"q": q, "found": found})


def missing(e: dict) -> list[str]:
    """What an event on /events still lacks, as its Missing column says it: a show order for
    some team, awards (unless it gave none), any video of the whole show (a livestream, a
    playlist, or a livestream in parts), or, with a livestream (or one in parts), a video or
    a timestamp in it for some team."""
    def of_teams(n: int) -> str:
        return f"{n} of {e['teams']} team{'' if e['teams'] == 1 else 's'}"
    return [what for what, lacking in (
        (f"show orders ({of_teams(e['teams'] - e['show_orders'])})", e["teams"] and e["show_orders"] < e["teams"]),
        ("awards", not e["awards"] and not e["no_awards"]),
        ("livestream or playlist", not e["livestream"] and not e["playlist"] and not e["parts"]),
        (f"timestamps ({of_teams(e['unvideoed'])})", (e["livestream"] or e["parts"]) and e["unvideoed"])) if lacking]


async def events_list(request: Request):
    page = Page(request)
    events = page.rows(
        "SELECT e.name, e.competition_id, e.season, e.date, e.status, e.data_ref, e.livestream, e.playlist,"
        f" e.no_awards, e.status = 'held' AND {b.HAPPENED} AS past,"
        " EXISTS (SELECT 1 FROM competition_circuit cc JOIN circuit ci ON ci.id = cc.circuit_id"
        "   WHERE cc.competition_id = e.competition_id AND ci.slug = 'a-cappella') AS a_cappella,"
        " (SELECT count(*) FROM performance p WHERE p.event_id = e.id) AS teams,"
        " (SELECT count(p.show_order) FROM performance p WHERE p.event_id = e.id) AS show_orders,"
        " (SELECT count(*) FROM award a JOIN performance p ON p.id = a.performance_id WHERE p.event_id = e.id) AS awards,"
        " (SELECT count(*) FROM citation ci WHERE ci.entity = 'event' AND ci.entity_id = e.id"
        "   AND ci.covers IS NOT NULL) AS results_sources,"
        " (SELECT count(*) FROM link l WHERE l.event_id = e.id AND l.team_id IS NULL AND l.kind = 'part') AS parts,"
        # Teams with no video of their own: no video_url, no timestamp in the livestream, no team link
        # (a video, or the parts of one; an alternate needs a main video, and an event page isn't one).
        " (SELECT count(*) FROM performance p WHERE p.event_id = e.id AND p.video_url IS NULL"
        "   AND p.timestamp IS NULL AND NOT EXISTS (SELECT 1 FROM link l WHERE l.performance_id = p.id"
        "   AND l.kind <> 'event page')) AS unvideoed,"
        " (SELECT group_concat(cc.circuit_id, ' ') FROM competition_circuit cc"
        "   WHERE cc.competition_id = e.competition_id) AS circuits"
        " FROM event e ORDER BY e.season DESC, e.date DESC, e.name", b.happened_params())
    for e in events:
        e["missing"] = missing(e)
        e["to_fill_in"] = e["past"] and e["a_cappella"] and bool(e["missing"])
    # The circuits with events, for the circuit filter; an event is in its competition's circuits.
    circuits = page.rows(
        "SELECT ci.id, ci.name, count(*) AS events FROM circuit ci"
        " JOIN competition_circuit cc ON cc.circuit_id = ci.id JOIN event e ON e.competition_id = cc.competition_id"
        " GROUP BY ci.id ORDER BY ci.name")
    return render(page, "events.html", {"events": events, "circuits": circuits})


async def teams_list(request: Request):
    page = Page(request)
    teams = page.rows(
        "SELECT t.id, t.name, c.name AS circuit, s.short_name AS school,"
        " (SELECT count(*) FROM performance p WHERE p.team_id = t.id) AS performances,"
        " (SELECT max(e.season) FROM performance p JOIN event e ON e.id = p.event_id WHERE p.team_id = t.id) AS latest"
        " FROM team t JOIN circuit c ON c.id = t.circuit_id LEFT JOIN school s ON s.id = t.school_id"
        " ORDER BY t.name COLLATE NOCASE")
    return render(page, "teams.html", {"teams": teams})


# ---------------------------------------------------------------- an event


def _event(page: Page, request: Request) -> dict | None:
    comp_id = page.by_slug("competition", request.path_params["comp"])
    if comp_id is None:
        return None
    return page.one(
        "SELECT e.id, e.name, c.name AS competition, c.id AS comp_id, e.season, e.date, e.venue, e.address,"
        " e.format, e.status, e.livestream, e.playlist, e.no_placings, e.no_awards,"
        " (SELECT count(*) FROM link l WHERE l.event_id = e.id AND l.team_id IS NULL AND l.kind = 'part') AS parts,"
        " coalesce(e.data_ref, '') AS data_ref FROM event e JOIN competition c ON c.id = e.competition_id"
        " WHERE e.competition_id = ? AND e.season = ?", [comp_id, request.path_params["season"]])


def _teams_for(page: Page, event_id: int) -> list[str]:
    """The names and aliases of the teams in the event's circuit(s): the build only looks a
    team up there, so a team from another circuit would be rejected."""
    return page.column(
        "SELECT t.name FROM team t WHERE t.circuit_id IN (SELECT cc.circuit_id FROM competition_circuit cc"
        "   JOIN event e ON e.competition_id = cc.competition_id WHERE e.id = :event)"
        " UNION SELECT ta.alias FROM team_alias ta JOIN team t ON t.id = ta.team_id"
        " WHERE t.circuit_id IN (SELECT cc.circuit_id FROM competition_circuit cc"
        "   JOIN event e ON e.competition_id = cc.competition_id WHERE e.id = :event)"
        " ORDER BY 1", {"event": event_id})


def _circuits(page: Page, event_id: int) -> list[str]:
    return page.column(
        "SELECT ci.name FROM circuit ci JOIN competition_circuit cc ON cc.circuit_id = ci.id"
        " JOIN event e ON e.competition_id = cc.competition_id WHERE e.id = ? ORDER BY ci.id", [event_id])


def _event_teams(page: Page, event_id: int) -> list[str]:
    return page.column("SELECT t.name FROM performance p JOIN team t ON t.id = p.team_id WHERE p.event_id = ?"
                       " ORDER BY p.placement IS NULL, p.placement, t.name", [event_id])


def _similar_teams(page: Page, event_id: int, typed: str, n: int = 5) -> list[str]:
    """Teams in the event's circuits with a name or alias like `typed`, in case it's a typo
    or another spelling: close matches, then names that contain it or are contained in it."""
    circuits = _circuits(page, event_id)
    marks = ", ".join("?" * len(circuits))
    spellings: dict[str, str] = {}      # key of a name or alias -> the team's name
    for r in page.rows(
            f"SELECT t.name AS spelling, t.name FROM team t JOIN circuit ci ON ci.id = t.circuit_id WHERE ci.name IN ({marks})"
            " UNION ALL SELECT ta.alias, t.name FROM team_alias ta JOIN team t ON t.id = ta.team_id"
            f" JOIN circuit ci ON ci.id = t.circuit_id WHERE ci.name IN ({marks})", circuits * 2):
        spellings.setdefault(b.key(r["spelling"]), r["name"])
    for row in b.read_csv(edits.TEAMS):       # aliases no result has used yet aren't in the database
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


def _categories(page: Page) -> list[dict]:
    return page.rows("SELECT name, kind FROM award_category ORDER BY id")


def _with_blank(links: list[dict]) -> list[dict]:
    """The link rows to show: these, then an empty one to type a new link into."""
    return links if links and not (links[-1]["id"] or links[-1]["url"] or links[-1]["notes"]) else [*links, {}]


def _row_ref(data_ref: str | None) -> tuple[str, int] | None:
    """'data/results/awards.csv id 29' -> ('awards', 29), for the results forms' files."""
    for form, (rel, _) in edits.FORMS.items():
        prefix = f"data/{rel} id "
        if data_ref and data_ref.startswith(prefix) and (row_id := ids.parse(data_ref[len(prefix):])):
            return form, row_id
    return None


async def event_page(request: Request, error: tuple[str, str] | None = None, posted: dict | None = None):
    """error is (form, message) after a rejected change; posted is what was typed into that form."""
    page = Page(request)
    e = _event(page, request)
    if e is None:
        return not_found(page, "event")
    here = page.event_url(e["comp_id"], e["season"])
    results = page.rows(
        "SELECT section, result, show_order, team, title, people, song, video_url, notes, data_ref"
        " FROM event_results WHERE event_id = ?"
        # Teams in running order where it's known, then by place, then the rest; awards last.
        " ORDER BY section = 'award', show_order IS NULL, show_order, section_order, sort_key, team", [e["id"]])
    team_ids = {r["name"]: r["id"] for r in page.rows(
        "SELECT DISTINCT t.id, t.name FROM performance p JOIN team t ON t.id = p.team_id WHERE p.event_id = ?",
        [e["id"]])}
    videos: dict[str, list[dict]] = {}       # team -> its main video, then its links
    for v in page.rows("SELECT team, kind, url, notes FROM performance_videos WHERE event_id = ?"
                       " ORDER BY performance_id, link_order, kind = 'livestream'", [e["id"]]):
        label = ("video" if v["kind"] == "main" else v["notes"] if v["kind"] == "part" and v["notes"] else
                 f"livestream {v['notes']}" if v["kind"] == "livestream" and v["notes"] else v["kind"])
        videos.setdefault(v["team"], []).append({"url": v["url"], "label": label, "notes": v["notes"]})
    # Each row's sources as written in its CSV row, locators and [columns] included.
    written = {form: {rec.id: rec for rec in ids.raw_records(b.DATA / rel)[2]}
               for form, (rel, _) in edits.FORMS.items()}
    for r in results:
        ref = _row_ref(r["data_ref"])
        rec = written[ref[0]].get(ref[1]) if ref else None
        row = rec.values if rec else {}
        r["source"], r["secondary_source"] = row.get("source", ""), row.get("secondary_source", "")
        # For editing every team's place and slot at once: the row as written in the CSV.
        if rec and ref[0] == "performances":
            r["row_id"], r["version"] = ref[1], edits.version(rec)
            r["order"] = {c: row.get(c, "").strip() for c in edits.ORDER_FIELDS}
            if error and error[0] == "order":
                r["order"] = {c: posted.get(f"{c}-{ref[1]}", "") for c in edits.ORDER_FIELDS}
        r["edit_url"] = f"{here}/{ref[0]}/{ref[1]}" if ref else None
        team_id = team_ids.get(r["team"])
        r["team_url"] = page.team_url(team_id) if team_id else None
        r["set_url"] = page.set_url(team_id, e["season"]) if team_id and r["section"] != "award" else None
        # An award row shows only the team's main video.
        r["videos"] = (videos.get(r["team"], []) if r["section"] != "award" else
                       [{"url": r["video_url"], "label": "video"}] if r["video_url"] else [])

    next_place, next_slot = page.one(
        "SELECT coalesce(max(placement), 0) + 1 AS place, max(show_order) + 1 AS slot FROM performance"
        " WHERE event_id = ?", [e["id"]]).values()
    # The next slot only once the running order is being typed in (some team has one).
    values = {"performances": {"placement": str(next_place), "show_order": str(next_slot or "")}, "awards": {},
              "details": edits.event_row(e["data_ref"])}
    added, row_id = request.query_params.get("added"), ids.parse(request.query_params.get("id"))
    undo = None
    last = edits.row_at(added, row_id) if added in edits.FORMS and row_id else None
    if last:
        values[added].update({k: last.get(k, "") for k in edits.STICKY})
        if added == "performances" and not last.get("placement"):
            values[added]["placement"] = ""     # typing a line-up: keep the place blank
        if edits.same_event(last, e["competition"], e["season"]):
            n_links = len(edits._attached(page.db_path, row_id)[edits.LINKS]) if added == "performances" else 0
            undo = {"form": added, "id": row_id, "file": f"data/{edits.FORMS[added][0]}", "links": n_links}
            # A team created with the row goes with it (if it has no other results by then).
            if added == "performances" and (team := request.query_params.get("new_team")) and last.get("team") == team:
                undo["new_team"] = team
    focus = added if added in edits.FORMS else "performances"
    links = [{}]
    ordering = request.query_params.get("edit") == "order" or bool(error and error[0] == "order")
    if ordering:
        focus = "order"         # the table's first box, not Add a team's
    if error and error[0] != "order":
        values[error[0]] = posted
        focus = error[0]
        if error[0] == "performances":
            links = _with_blank(edits.link_entries(posted))

    return render(page, "event.html", {
        "e": e, "here": here, "site_link": page.site(here), "from_ekta": not e["data_ref"].startswith("data/"),
        "version": edits.event_version(e["data_ref"]),
        "placings": [r for r in results if r["section"] != "award"],
        "awards": [r for r in results if r["section"] == "award"], "links": links, "link_kinds": LINK_KINDS,
        "teams": _teams_for(page, e["id"]), "event_teams": _event_teams(page, e["id"]),
        "categories": _categories(page),
        "schools": page.column("SELECT short_name FROM school UNION SELECT alias FROM school_alias ORDER BY 1"),
        "formats": FORMATS, "statuses": STATUSES,
        "values": values, "error": error, "focus": focus, "undo": undo, "ordering": ordering, "order_what": _order_what(e),
        "files": {f: f"data/{path}" for f, (path, _) in edits.FORMS.items()} | {"events": f"data/{edits.EVENTS}"},
    }, 400 if error else 200)


async def event_details(request: Request):
    """POST: save the event's own row: details, videos, results sources."""
    page = Page(request)
    e = _event(page, request)
    if e is None:
        return not_found(page, "event")
    posted = await form_data(request)
    try:
        result = await page.change(edits.save_event, e["competition"], e["season"], e["data_ref"], posted,
                                   version_seen=posted.get("version") or None)
    except EditError as err:
        return await event_page(request, error=("details", str(err)), posted=posted)
    if result is None:
        flash(request, "Nothing changed in the event's details.")
    else:
        row = e["data_ref"] if e["data_ref"].startswith("data/") else f"a new row of data/{edits.EVENTS}"
        flash(request, f"Saved the event's details ({row}).")
        report(request, result)
    return redirect(page.event_url(e["comp_id"], e["season"]))


def _order_what(e: dict) -> str:
    """What the bulk edit of an event's teams covers: a time only with a livestream (or one in
    parts) to be in."""
    return "places, slots and times" if e["livestream"] or e["parts"] else "places and slots"


async def event_order(request: Request):
    """POST: every team's place, slot and (with a livestream) time from the Teams table, saved in
    one go. A column the page didn't show isn't posted, so it's left as it is."""
    page = Page(request)
    e = _event(page, request)
    if e is None:
        return not_found(page, "event")
    posted = await form_data(request)
    rows = {}
    for k, v in posted.items():
        if k.startswith("version-") and (row_id := ids.parse(k[len("version-"):])):
            rows[row_id] = {"version": v} | {c: posted[f"{c}-{row_id}"] for c in edits.ORDER_FIELDS
                                             if f"{c}-{row_id}" in posted}
    try:
        result = await page.change(edits.edit_order, e["competition"], e["season"], rows)
    except EditError as err:
        return await event_page(request, error=("order", str(err)), posted=posted)
    if result is None:
        flash(request, f"Nothing changed in the {_order_what(e)}.")
    else:
        flash(request, f"Saved the {_order_what(e)} of {plural(len(result.also), 'team')}"
                       f" (data/{edits.FORMS['performances'][0]}).")
        report(request, result.new_issues)
    return redirect(page.event_url(e["comp_id"], e["season"]) + "#teams")


def _added(request: Request, page: Page, e: dict, form: str, change: edits.Change, team: str | None = None):
    """Report a row just added (and a team created with it) and go back to the event."""
    msg = f"Added data/{edits.FORMS[form][0]} id {change.id}"
    if change.links:
        msg += f", and {plural(len(change.links), 'link')} (data/{edits.LINKS} " + \
            (f"id {change.links[0]})" if len(change.links) == 1 else f"ids {change.links[0]}–{change.links[-1]})")
    if change.team_line:
        msg = f"Created the team {team} (data/{edits.TEAMS} line {change.team_line}). {msg}"
    flash(request, msg + ".")
    report(request, change.new_issues)
    extra = {"added": form, "id": change.id} | ({"new_team": team} if change.team_line else {})
    return redirect(f"{page.event_url(e['comp_id'], e['season'])}?{urllib.parse.urlencode(extra)}#{form}")


async def event_add(request: Request):
    page = Page(request)
    e = _event(page, request)
    if e is None:
        return not_found(page, "event")
    posted = await form_data(request)
    form = posted.get("form")
    if form not in edits.FORMS:
        return PlainTextResponse("Unknown form", status_code=400)
    if form == "awards":
        posted["whole_team"] = "yes" if posted.get("whole_team") else ""
    try:
        change = await page.change(edits.add_row, form, e["competition"], e["season"], posted)
    except EditError as err:
        if isinstance(err, NewTeam) and form == "performances":
            return new_team_page(request, page, e, posted)
        return await event_page(request, error=(form, str(err)), posted=posted)
    return _added(request, page, e, form, change)


# The new-team page's own fields; everything else on it is the performance being added.
NEW_TEAM_KEYS = ("action", "use_team", *(f"new_{f}" for f in edits.TEAM_FIELDS))


def new_team_page(request: Request, page: Page, e: dict, posted: dict, error: str | None = None):
    """Shown when a performance names a team the build doesn't know: create the team, use a
    similar existing team instead, or go back. The performance comes along as hidden fields."""
    typed = (posted.get("team") or "").strip()
    circuits = _circuits(page, e["id"])
    if "new_name" in posted:
        team = {f: posted.get(f"new_{f}", "") for f in edits.TEAM_FIELDS}
    else:
        team = {"name": typed, "circuit": circuits[0] if len(circuits) == 1 else "", "school": "", "aliases": ""}
    return render(page, "new_team.html", {
        "e": e, "here": page.event_url(e["comp_id"], e["season"]),
        "typed": typed, "team": team, "circuits": circuits,
        "schools": page.column("SELECT short_name FROM school UNION SELECT alias FROM school_alias ORDER BY 1"),
        "suggestions": _similar_teams(page, e["id"], typed),
        "hidden": [(k, v) for k, v in posted.items() if k not in NEW_TEAM_KEYS],
        "error": error, "teams_file": f"data/{edits.TEAMS}", "file": f"data/{edits.FORMS['performances'][0]}",
    }, 400 if error else 200)


async def event_new_team(request: Request):
    """POST from the new-team page: create the team and add its performance, add the
    performance for an existing team instead (use_team), or go back (action=back)."""
    page = Page(request)
    e = _event(page, request)
    if e is None:
        return not_found(page, "event")
    posted = await form_data(request)
    perf = {k: v for k, v in posted.items() if k not in NEW_TEAM_KEYS}
    if posted.get("action") == "back":
        note = (f"Nothing added: {perf.get('team', '')!r} isn't a team yet. Fix the spelling, "
                "or add it again to create the team.")
        return await event_page(request, error=("performances", note), posted=perf)
    if use := posted.get("use_team"):
        perf["team"] = use
        try:
            change = await page.change(edits.add_row, "performances", e["competition"], e["season"], perf)
        except EditError as err:
            return await event_page(request, error=("performances", str(err)), posted=perf)
        return _added(request, page, e, "performances", change)
    team = {f: " ".join(posted.get(f"new_{f}", "").split()) for f in edits.TEAM_FIELDS}
    circuits = _circuits(page, e["id"])
    try:
        if team["circuit"] not in circuits:
            raise EditError(f"the team's circuit must be {' or '.join(circuits)}, the competition's")
        change = await page.change(edits.add_row, "performances", e["competition"], e["season"], perf,
                                   new_team=team)
    except EditError as err:
        return new_team_page(request, page, e, posted, error=str(err))
    return _added(request, page, e, "performances", change, team["name"])


async def event_undo(request: Request):
    page = Page(request)
    e = _event(page, request)
    if e is None:
        return not_found(page, "event")
    posted = await form_data(request)
    form, row_id = posted.get("form"), ids.parse(posted.get("id"))
    if form not in edits.FORMS or row_id is None:
        return PlainTextResponse("Unknown form or id", status_code=400)
    try:
        row = await page.change(edits.undo_row, form, row_id, e["competition"], e["season"],
                                new_team=posted.get("new_team"))
        links = f", and its {plural(row['links'], 'link')} from data/{edits.LINKS}" if row["links"] else ""
        team = f", and the team {posted['new_team']} from data/{edits.TEAMS}" if row["team_removed"] else ""
        flash(request, f"Removed data/{edits.FORMS[form][0]} id {row_id}{links}{team}.")
    except EditError as err:
        flash(request, f"Couldn't undo: {err}", "error")
    return redirect(page.event_url(e["comp_id"], e["season"]))


async def row_page(request: Request, error: str | None = None, posted: dict | None = None):
    """One performance or award of an event. GET: its form. POST: save it, or delete it (action=delete)."""
    page = Page(request)
    e = _event(page, request)
    form, row_id = request.path_params["form"], ids.parse(request.path_params["id"])
    if e is None or form not in edits.FORMS or row_id is None:
        return not_found(page, "row")
    here = page.event_url(e["comp_id"], e["season"])
    if request.method == "POST" and posted is None:
        return await _save_row(request, page, e, form, row_id, here)
    try:
        rec = edits.find_row(form, row_id, e["competition"], e["season"])
    except EditError as err:
        flash(request, f"Couldn't edit: {err}", "error")
        return redirect(here)
    values = dict(posted) if posted is not None else dict(rec.values)
    event_teams = _event_teams(page, e["id"])
    if values.get("team") and values["team"] not in event_teams:
        event_teams.append(values["team"])      # e.g. an alias, as the row spells it
    attached, links = None, []
    if form == "performances":
        found = edits._attached(page.db_path, row_id)
        attached = {"awards": len(found[edits.FORMS["awards"][0]]), "links": len(found[edits.LINKS])}
        if posted is not None:
            links = edits.link_entries(posted)
        else:
            for n in found[edits.LINKS]:
                if r := ids.find(b.DATA / edits.LINKS, n):
                    links.append({"id": n, "version": edits.version(r),
                                  **{f: r.values.get(f, "") for f in edits.LINK_FIELDS}})
        links = _with_blank(links)
    return render(page, "row.html", {
        "e": e, "here": here, "form": form, "id": row_id, "file": f"data/{edits.FORMS[form][0]}",
        "version": posted.get("version", edits.version(rec)) if posted else edits.version(rec),
        "row_text": rec.text.rstrip("\n"), "values": values, "error": error, "attached": attached,
        "links": links, "link_kinds": LINK_KINDS, "links_file": f"data/{edits.LINKS}",
        "teams": _teams_for(page, e["id"]), "event_teams": event_teams, "categories": _categories(page),
    }, 400 if error else 200)


async def _save_row(request: Request, page: Page, e: dict, form: str, row_id: int, here: str):
    posted = await form_data(request)
    row = f"data/{edits.FORMS[form][0]} id {row_id}"
    if form == "awards":
        posted["whole_team"] = "yes" if posted.get("whole_team") else ""
    try:
        if posted.get("action") == "delete":
            deleted = await page.change(edits.delete_row, form, row_id, posted.get("version", ""),
                                        e["competition"], e["season"])
            links = f", and its {plural(deleted['links'], 'link')} from data/{edits.LINKS}" if deleted.get("links") else ""
            flash(request, f"Deleted {row} ({deleted.get('team') or deleted.get('category')}){links}.")
            return redirect(here)
        result = await page.change(edits.edit_row, form, row_id, posted.get("version", ""), posted,
                                   e["competition"], e["season"])
    except EditError as err:
        return await row_page(request, error=str(err), posted=posted)
    if result is None:
        flash(request, f"Nothing changed on {row}.")
    else:
        flash(request, f"Saved {row}.")
        if result.links:
            flash(request, f"Links (data/{edits.LINKS}): " + ", ".join(result.links) + ".")
        if result.also:
            flash(request, "Also changed the team on " + ", ".join(result.also) + ".")
        report(request, result.new_issues)
    return redirect(here)


# ---------------------------------------------------------------- a team


def _team(page: Page, request: Request) -> dict | None:
    team_id = page.by_slug("team", request.path_params["team"])
    if team_id is None:
        return None
    return page.one("SELECT t.id, t.name, c.name AS circuit, s.short_name AS school, t.ekta_org_id"
                    " FROM team t JOIN circuit c ON c.id = t.circuit_id LEFT JOIN school s ON s.id = t.school_id"
                    " WHERE t.id = ?", [team_id])


async def team_page(request: Request, error: str | None = None, posted: dict | None = None):
    page = Page(request)
    t = _team(page, request)
    if t is None:
        return not_found(page, "team")
    if request.method == "POST" and posted is None:
        return await _save_team(request, page, t)
    found = edits.find_team(t["name"], t["circuit"])
    row = found[1].values if found else {"name": t["name"], "school": "", "aliases": "", "ekta_org_id": ""}
    performances = page.rows(
        "SELECT e.name AS event, e.competition_id, e.season, e.date, p.placement, ts.label,"
        " p.set_id FROM performance p JOIN event e ON e.id = p.event_id LEFT JOIN team_set ts ON ts.id = p.set_id"
        " WHERE p.team_id = ? ORDER BY e.season DESC, e.date DESC, e.name", [t["id"]])
    seasons: list[dict] = []
    for p in performances:
        p["url"] = page.event_url(p["competition_id"], p["season"])
        if not seasons or seasons[-1]["season"] != p["season"]:
            pieces = page.one("SELECT count(*) AS n FROM set_item si JOIN team_set ts ON ts.id = si.set_id"
                              " WHERE ts.team_id = ? AND ts.season = ?", [t["id"], p["season"]])["n"]
            seasons.append({"season": p["season"], "set_url": page.set_url(t["id"], p["season"]),
                            "pieces": pieces, "performances": []})
        seasons[-1]["performances"].append(p)
    return render(page, "team.html", {
        "t": t, "here": page.team_url(t["id"]), "site_link": page.site(page.team_url(t["id"])),
        "in_file": found is not None, "version": edits.version(found[1]) if found else "",
        "values": posted if posted is not None else row, "error": error, "seasons": seasons,
        "schools": page.column("SELECT short_name FROM school UNION SELECT alias FROM school_alias ORDER BY 1"),
        "file": f"data/{edits.TEAMS}",
    }, 400 if error else 200)


async def _save_team(request: Request, page: Page, t: dict):
    posted = await form_data(request)
    try:
        result = await page.change(edits.edit_team, t["name"], t["circuit"], posted.get("version", ""), posted,
                                   ekta_org_id=t["ekta_org_id"] or "")
    except EditError as err:
        return await team_page(request, error=str(err), posted=posted)
    if result is None:
        flash(request, f"Nothing changed for {t['name']}.")
        return redirect(page.team_url(t["id"]))
    name = " ".join(posted.get("name", "").split())
    flash(request, f"Saved {name} in data/{edits.TEAMS}"
          + (f"; {t['name']} is kept as an alias" if name != t["name"] else "") + ".")
    report(request, result)
    fresh = Page(request)       # a new name is a new address
    team_id = next((r["id"] for r in fresh.rows("SELECT t.id FROM team t JOIN circuit c ON c.id = t.circuit_id"
                                                 " WHERE t.name = ? AND c.name = ?", [name, t["circuit"]])), None)
    return redirect(fresh.team_url(team_id) if team_id else "/teams")


# ---------------------------------------------------------------- a team's set list


async def set_page(request: Request, error: str | None = None, posted: dict | None = None,
                   new_songs: list[str] | None = None):
    page = Page(request)
    t = _team(page, request)
    season = request.path_params["season"]
    if t is None:
        return not_found(page, "team")
    here = page.set_url(t["id"], season)
    if request.method == "POST" and posted is None:
        return await _save_set(request, page, t, season, here)
    performances = page.rows(
        "SELECT e.name AS event, e.competition_id, e.season, ts.label, p.set_id FROM performance p"
        " JOIN event e ON e.id = p.event_id LEFT JOIN team_set ts ON ts.id = p.set_id"
        " WHERE p.team_id = ? AND e.season = ? ORDER BY e.date, e.name", [t["id"], season])
    for p in performances:
        p["url"] = page.event_url(p["competition_id"], p["season"])
    records = {r.id: r for r in ids.raw_records(b.DATA / edits.SET_ITEMS)[2]}
    sets = []
    for st in page.rows("SELECT id, label FROM team_set WHERE team_id = ? AND season = ? ORDER BY label != '', label",
                        [t["id"], season]):
        items = page.rows(
            "SELECT si.id, si.position, si.title, si.notes, si.data_ref,"
            " (SELECT group_concat(title, '; ') FROM (SELECT s.title FROM set_item_song sis JOIN song s"
            "   ON s.id = sis.song_id WHERE sis.set_item_id = si.id ORDER BY sis.position)) AS songs,"
            " (SELECT group_concat(pe.name, '; ') FROM set_item_arranger sa JOIN person pe ON pe.id = sa.person_id"
            "   WHERE sa.set_item_id = si.id) AS arrangers"
            " FROM set_item si WHERE si.set_id = ? ORDER BY si.position IS NULL, si.position, si.id", [st["id"]])
        for it in items:
            rec = records.get(it["id"])
            it["version"] = edits.version(rec) if rec else ""
            it["source"] = rec.values.get("source", "") if rec else ""
        sets.append({"label": st["label"], "items": items,
                     "performed_at": [p for p in performances if p["set_id"] == st["id"]]})

    # The song list: a title shared by two songs is offered with who each is by.
    songs = page.rows("SELECT s.title, (SELECT a.name FROM song_artist sa JOIN artist a ON a.id = sa.artist_id"
                      "   WHERE sa.song_id = s.id ORDER BY sa.role = 'composer', sa.position LIMIT 1) AS by"
                      " FROM song s ORDER BY s.title COLLATE NOCASE")
    counts: dict[str, int] = {}
    for s in songs:
        counts[b.key(s["title"])] = counts.get(b.key(s["title"]), 0) + 1
    song_options = [f"{s['title']} ({s['by']})" if counts[b.key(s["title"])] > 1 and s["by"] else s["title"]
                    for s in songs]

    # The form: a piece being edited (?edit=<id>), or a new one after the last piece added.
    editing = ids.parse(posted.get("id")) if posted and posted.get("action") == "edit" else \
        ids.parse(request.query_params.get("edit"))
    rec = records.get(editing) if editing else None
    if rec is None:
        editing = None
    if posted is not None:
        values = dict(posted)
        typed = sorted((int(k[5:]), v) for k, v in posted.items() if k.startswith("song-") and k[5:].isdigit())
        song_values = [v for _, v in typed] or names(posted.get("songs", ""))
    elif rec is not None:
        values = {**{f: rec.values.get(f, "") for f in edits.ITEM_FIELDS}, "version": edits.version(rec)}
        song_values = names(values["songs"])
    else:
        last = records.get(ids.parse(request.query_params.get("added")))
        values = {k: last.values.get(k, "") for k in edits.SET_STICKY} if last else {}
        song_values = []
    if editing is None and not values.get("position"):
        label = values.get("set", "").casefold()
        values["position"] = str(1 + max((it["position"] or 0 for st in sets if st["label"].casefold() == label
                                          for it in st["items"]), default=0))
    seasons = page.column("SELECT DISTINCT e.season FROM performance p JOIN event e ON e.id = p.event_id"
                          " WHERE p.team_id = ? ORDER BY e.season DESC", [t["id"]])
    return render(page, "set.html", {
        "t": t, "season": season, "here": here, "team_url": page.team_url(t["id"]),
        "site_link": page.site(page.team_url(t["id"])), "seasons": seasons,
        "performances": performances, "sets": sets, "labels": [st["label"] for st in sets if st["label"]],
        "song_options": song_options, "values": values, "editing": editing,
        # One box per song, with at least one empty and three in all.
        "song_values": song_values + [""] * max(1, 3 - len(song_values)),
        "error": error, "new_songs": new_songs or [],
        "new_song_values": {x["title"]: x for x in edits.new_song_entries(posted or {})},
        "files": {"set_items": f"data/{edits.SET_ITEMS}", "songs": f"data/{edits.SONGS}"},
    }, 400 if error else 200)


def _report_piece(request: Request, msg: str, result: edits.Added | None):
    if result is not None and result.songs:
        msg += (f", with {plural(len(result.songs), 'new song')} in data/{edits.SONGS} (id "
                + ", ".join(map(str, result.songs)) + ")")
    flash(request, msg + ".")
    report(request, result.new_issues if result else [])


async def _save_set(request: Request, page: Page, t: dict, season: str, here: str):
    posted = await form_data(request)
    action, row_id = posted.get("action", "add"), ids.parse(posted.get("id"))
    team = t["name"]
    try:
        if action == "delete" and row_id:
            await page.change(edits.delete_set_item, row_id, posted.get("version", ""), team, season)
            _report_piece(request, f"Deleted data/{edits.SET_ITEMS} id {row_id}", None)
            return redirect(here)
        if action == "edit" and row_id:
            result = await page.change(edits.edit_set_item, row_id, posted.get("version", ""), team, season, posted)
            _report_piece(request, f"Saved data/{edits.SET_ITEMS} id {row_id}" if result else "Nothing changed", result)
            return redirect(here)
        result = await page.change(edits.add_set_item, team, season, posted)
    except NewSongs as err:
        return await set_page(request, error=str(err), posted=posted, new_songs=err.titles)
    except EditError as err:
        if action == "delete":
            flash(request, str(err), "error")
            return redirect(here)
        return await set_page(request, error=str(err), posted=posted)
    _report_piece(request, f"Added data/{edits.SET_ITEMS} id {result.id}", result)
    return redirect(f"{here}?added={result.id}#piece")


# ---------------------------------------------------------------- songs


async def songs_list(request: Request, error: str | None = None, posted: dict | None = None):
    page = Page(request)
    if request.method == "POST" and posted is None:
        posted = await form_data(request)
        try:
            added = await page.change(edits.add_song, posted)
        except EditError as err:
            return await songs_list(request, error=str(err), posted=posted)
        flash(request, f"Added data/{edits.SONGS} id {added.id}.")
        report(request, added.new_issues)
        return redirect(Page(request).song_url(added.id))
    songs = page.rows(
        "SELECT s.id, s.title, s.from_title, s.year, s.language,"
        " (SELECT group_concat(a.name, ', ') FROM song_artist sa JOIN artist a ON a.id = sa.artist_id"
        "   WHERE sa.song_id = s.id AND sa.role = 'artist') AS artists,"
        " (SELECT count(*) FROM set_item_song sis WHERE sis.song_id = s.id) AS pieces"
        " FROM song s ORDER BY s.title COLLATE NOCASE")
    return render(page, "songs.html", {"songs": songs, "error": error, "values": posted or {},
                                       "file": f"data/{edits.SONGS}"}, 400 if error else 200)


async def song_page(request: Request, error: str | None = None, posted: dict | None = None):
    page = Page(request)
    song_id = page.by_slug("song", request.path_params["song"])
    rec = ids.find(b.DATA / edits.SONGS, song_id) if song_id else None
    if rec is None:
        return not_found(page, "song")
    if request.method == "POST" and posted is None:
        posted = await form_data(request)
        try:
            result = await page.change(edits.edit_song, song_id, posted.get("version", ""), posted)
        except EditError as err:
            return await song_page(request, error=str(err), posted=posted)
        if result is None:
            flash(request, "Nothing changed.")
        else:
            flash(request, f"Saved data/{edits.SONGS} id {song_id}.")
            report(request, result)
        return redirect(Page(request).song_url(song_id))
    pieces = page.rows(
        "SELECT t.id AS team_id, t.name AS team, ts.season, ts.label, si.title, si.position,"
        " (SELECT group_concat(title, '; ') FROM (SELECT s.title FROM set_item_song x JOIN song s ON s.id = x.song_id"
        "   WHERE x.set_item_id = si.id ORDER BY x.position)) AS songs"
        " FROM set_item_song sis JOIN set_item si ON si.id = sis.set_item_id JOIN team_set ts ON ts.id = si.set_id"
        " JOIN team t ON t.id = ts.team_id WHERE sis.song_id = ? ORDER BY ts.season DESC, t.name", [song_id])
    for x in pieces:
        x["url"] = page.set_url(x["team_id"], x["season"])
    return render(page, "song.html", {
        "song_id": song_id, "here": page.song_url(song_id), "site_link": page.site(page.song_url(song_id)),
        "version": edits.version(rec), "values": posted if posted is not None else rec.values,
        "title": rec.values.get("title", ""), "error": error, "pieces": pieces, "file": f"data/{edits.SONGS}",
    }, 400 if error else 200)


# ---------------------------------------------------------------- sources


async def sources_list(request: Request, error: str | None = None, posted: dict | None = None):
    page = Page(request)
    if request.method == "POST" and posted is None:
        posted = await form_data(request)
        try:
            issues = await page.change(edits.add_source, posted)
        except EditError as err:
            return await sources_list(request, error=str(err), posted=posted)
        key = posted.get("key", "").strip()
        flash(request, f"Added {key} to data/{edits.SOURCES}.")
        report(request, issues)
        return redirect(page.source_url(key))
    sources = page.rows(
        "SELECT s.key, s.type, s.title, s.url, s.retrieved,"
        " (SELECT count(*) FROM citation ci WHERE ci.source_id = s.id) AS citations"
        " FROM source s WHERE s.key IS NOT NULL ORDER BY s.key")
    return render(page, "sources.html", {"sources": sources, "error": error, "values": posted or {},
                                         "file": f"data/{edits.SOURCES}"}, 400 if error else 200)


async def source_page(request: Request, error: str | None = None, posted: dict | None = None):
    page = Page(request)
    key = request.path_params["key"]
    found = edits.find_source(key)
    if found is None:
        return not_found(page, "source")
    rec = found[1]
    if request.method == "POST" and posted is None:
        posted = await form_data(request)
        try:
            result = await page.change(edits.edit_source, key, posted.get("version", ""), posted)
        except EditError as err:
            return await source_page(request, error=str(err), posted=posted)
        if result is None:
            flash(request, "Nothing changed.")
        else:
            flash(request, f"Saved {key} in data/{edits.SOURCES}.")
            report(request, result)
        return redirect(page.source_url(key))
    cited = page.rows("SELECT entity, fact, role, locator, fields, covers, data_ref FROM citations"
                      " WHERE lower(source_key) = lower(?) ORDER BY entity, data_ref LIMIT 500", [key])
    return render(page, "source.html", {
        "key": rec.values.get("key", key), "here": page.source_url(key), "version": edits.version(rec),
        "values": posted if posted is not None else rec.values, "error": error, "cited": cited,
        "file": f"data/{edits.SOURCES}",
    }, 400 if error else 200)


# ---------------------------------------------------------------- the app


class SameOrigin:
    """Turns away a form posted from another site: anyone's page could otherwise post to a
    server on this computer. A browser says where a form came from in Origin (or
    Sec-Fetch-Site); a request with neither, like a test's, is let through."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS"):
            headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
            origin, host = headers.get("origin"), headers.get("host", "")
            fetch_site = headers.get("sec-fetch-site", "")
            if (origin and urllib.parse.urlsplit(origin).netloc != host) or fetch_site in ("cross-site", "same-site"):
                await PlainTextResponse("Forms can only be sent from the editor's own pages.", status_code=403)(
                    scope, receive, send)
                return
        await self.app(scope, receive, send)


def create_app(db_path: Path | None = None, reports: Path | None = None, site_url: str = DEFAULT_SITE) -> Starlette:
    """The editor, for this database and reports folder (by default sacaa.db and reports/)."""
    edit = ["GET", "POST"]
    app = Starlette(routes=[
        Route("/", home),
        Route("/search", search),
        Route("/events", events_list),
        Route("/competitions/{comp}/{season}", event_page),
        Route("/competitions/{comp}/{season}/details", event_details, methods=["POST"]),
        Route("/competitions/{comp}/{season}/add", event_add, methods=["POST"]),
        Route("/competitions/{comp}/{season}/order", event_order, methods=["POST"]),
        Route("/competitions/{comp}/{season}/new-team", event_new_team, methods=["POST"]),
        Route("/competitions/{comp}/{season}/undo", event_undo, methods=["POST"]),
        Route("/competitions/{comp}/{season}/{form}/{id}", row_page, methods=edit),
        Route("/teams", teams_list),
        Route("/teams/{team}", team_page, methods=edit),
        Route("/teams/{team}/{season}", set_page, methods=edit),
        Route("/songs", songs_list, methods=edit),
        Route("/songs/{song}", song_page, methods=edit),
        Route("/sources", sources_list, methods=edit),
        Route("/sources/{key}", source_page, methods=edit),
    ], middleware=[
        Middleware(SameOrigin),
        # Messages shown on the next page; the key only has to last as long as the process.
        Middleware(SessionMiddleware, secret_key=os.urandom(24).hex(), session_cookie="sacaa_editor"),
    ])
    app.state.db_path = Path(db_path or b.DEFAULT_DB)
    app.state.reports = Path(reports or b.DEFAULT_REPORTS)
    app.state.site_url = site_url
    return app


def _app_from_env() -> Starlette:
    """For uvicorn's reloader, which imports the app by name: the settings come from main()."""
    return create_app(os.environ.get("SACAA_EDITOR_DB"), os.environ.get("SACAA_EDITOR_REPORTS"),
                      os.environ.get("SACAA_EDITOR_SITE", DEFAULT_SITE))


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    parser = argparse.ArgumentParser(description="The archive's editor, on this computer only.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--site", default=DEFAULT_SITE, help="where Datasette serves the site, for the Site links")
    parser.add_argument("--db", type=Path, default=b.DEFAULT_DB)
    parser.add_argument("--no-reload", action="store_true", help="don't restart when the code changes")
    args = parser.parse_args(argv)
    if not args.db.exists():
        print("Building the database first.")
        b.build(args.db)
    os.environ.update(SACAA_EDITOR_DB=str(args.db), SACAA_EDITOR_SITE=args.site)
    print(f"The editor is at http://127.0.0.1:{args.port} (Ctrl-C to stop).")
    uvicorn.run("sacaa.editor:_app_from_env", factory=True, host="127.0.0.1", port=args.port,
                # Templates are read again when they change anyway; the code needs a restart.
                reload=not args.no_reload, reload_dirs=[str(Path(__file__).parent)], log_level="warning")


if __name__ == "__main__":
    main()
