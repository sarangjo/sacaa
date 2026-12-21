"""The editor's set lists: a team's sets in a season, piece by piece, written to
data/results/set_items.csv, with new songs added to data/songs.csv. For local use only,
like the rest of the editor (sacaa/editor.py), whose rebuild-and-restore it shares: a
change the build rejects is undone, and the error is shown next to the form.

    /-/add-results/set?team=<team>&season=<season>     the team's sets that season

A set belongs to the team's season (see sacaa/sets.py), so the page is per team and
season, not per event; each event's page links to it for every team there. A song
that isn't in songs.csv yet is caught before anything is written: the form comes back
asking for the new songs' details (only the title is needed), and confirming adds them
with the piece, in one rebuild.
"""

from __future__ import annotations

import re
import sqlite3
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from datasette.utils.asgi import Response

from . import build as b
from . import ids
from .editor import (
    BASE,
    EditError,
    _append,
    _change,
    _db,
    _event_url,
    _lock,
    _originals,
    _plain,
    _rebuild,
    _render,
    clean_links,
    version,
)
from .sets import names, song_index

SET_ITEMS = "results/set_items.csv"
SONGS = "songs.csv"
ITEM_FIELDS = ("set", "position", "title", "songs", "arrangers", "notes", "source", "secondary_source")
SONG_FIELDS = ("title", "artists", "composers", "from", "language", "year", "url")
STICKY = ("set", "source", "secondary_source")     # kept for the next piece, usually from the same set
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


# ---------------------------------------------------------------- CSV changes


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


# ---------------------------------------------------------------- the page


def _set_url(datasette, team: str, season: str, **extra) -> str:
    return datasette.urls.path(f"{BASE}/set?" + urllib.parse.urlencode({"team": team, "season": season, **extra}))


async def set_page(datasette, request, error: str | None = None, posted: dict[str, str] | None = None,
                   new_songs: list[str] | None = None):
    db = _db(datasette)
    args = posted or request.args
    team_name, season, event = args.get("team", ""), args.get("season", ""), args.get("event", "")
    team = (await db.execute("SELECT id, name FROM team WHERE name = ?", [team_name])).first()
    if team is None:
        return Response.html(f"<p>No team called {team_name!r}.</p>", status=404)
    performances = [dict(r) for r in (await db.execute(
        "SELECT e.name AS event, ts.label, p.set_id FROM performance p JOIN event e ON e.id = p.event_id"
        " LEFT JOIN team_set ts ON ts.id = p.set_id WHERE p.team_id = ? AND e.season = ? ORDER BY e.date, e.name",
        [team["id"], season])).rows]
    records = {r.id: r for r in ids.raw_records(b.DATA / SET_ITEMS)[2]}
    sets = []
    for st in (await db.execute("SELECT id, label FROM team_set WHERE team_id = ? AND season = ?"
                                " ORDER BY label != '', label", [team["id"], season])).rows:
        items = [dict(r) for r in (await db.execute(
            "SELECT si.id, si.position, si.title, si.notes, si.data_ref,"
            " (SELECT group_concat(title, '; ') FROM (SELECT s.title FROM set_item_song sis JOIN song s"
            "   ON s.id = sis.song_id WHERE sis.set_item_id = si.id ORDER BY sis.position)) AS songs,"
            " (SELECT group_concat(pe.name, '; ') FROM set_item_arranger sa JOIN person pe ON pe.id = sa.person_id"
            "   WHERE sa.set_item_id = si.id) AS arrangers"
            " FROM set_item si WHERE si.set_id = ? ORDER BY si.position IS NULL, si.position, si.id",
            [st["id"]])).rows]
        for it in items:
            rec = records.get(it["id"])
            it["version"] = version(rec) if rec else ""
            it["source"] = rec.values.get("source", "") if rec else ""
            it["edit_url"] = _set_url(datasette, team["name"], season, event=event, edit=it["id"])
        sets.append({"label": st["label"], "items": items,
                     "performed_at": [p["event"] for p in performances if p["set_id"] == st["id"]]})

    # The song list: a title shared by two songs is offered with who each is by.
    songs = [dict(r) for r in (await db.execute(
        "SELECT s.title, (SELECT a.name FROM song_artist sa JOIN artist a ON a.id = sa.artist_id"
        "   WHERE sa.song_id = s.id ORDER BY sa.role = 'composer', sa.position LIMIT 1) AS by"
        " FROM song s ORDER BY s.title COLLATE NOCASE")).rows]
    counts = {}
    for s in songs:
        counts[b.key(s["title"])] = counts.get(b.key(s["title"]), 0) + 1
    song_options = [f"{s['title']} ({s['by']})" if counts[b.key(s["title"])] > 1 and s["by"] else s["title"]
                    for s in songs]

    # The form: a piece being edited (?edit=<id>), or a new one after the last piece added.
    editing = ids.parse(posted.get("id")) if posted and posted.get("action") == "edit" else \
        ids.parse(request.args.get("edit"))
    rec = records.get(editing) if editing else None
    if rec is None:
        editing = None
    if posted is not None:
        values = dict(posted)
        typed = sorted((int(m[1]), v) for k, v in posted.items() if (m := _SONG_KEY.fullmatch(k)))
        song_values = [v for _, v in typed] or names(posted.get("songs", ""))
    elif rec is not None:
        values = {**{f: rec.values.get(f, "") for f in ITEM_FIELDS}, "version": version(rec)}
        song_values = names(values["songs"])
    else:
        last = records.get(ids.parse(request.args.get("added")))
        values = {k: last.values.get(k, "") for k in STICKY} if last else {}
        song_values = []
    if editing is None and not values.get("position"):
        label = values.get("set", "").casefold()
        values["position"] = str(1 + max((it["position"] or 0 for st in sets if st["label"].casefold() == label
                                          for it in st["items"]), default=0))
    return await _render(datasette, request, "add_results_set.html", {
        "team": team["name"], "season": season, "event": event,
        "event_url": _event_url(datasette, event) if event else None,
        "performances": performances, "sets": sets, "labels": [st["label"] for st in sets if st["label"]],
        "song_options": song_options, "values": values, "editing": editing,
        # One box per song, with at least one empty and three in all.
        "song_values": song_values + [""] * max(1, 3 - len(song_values)),
        "error": error, "new_songs": new_songs or [],
        "new_song_values": {e["title"]: e for e in new_song_entries(posted or {})},
        "files": {"set_items": f"data/{SET_ITEMS}", "songs": f"data/{SONGS}"},
    }, 400 if error else 200)


async def set_get(datasette, request):
    return await set_page(datasette, request)


def _report(datasette, request, msg: str, result: Added | None):
    if result is not None and result.songs:
        msg += f", with {len(result.songs)} new song{'s' if len(result.songs) > 1 else ''} in data/{SONGS} (id " + \
            ", ".join(map(str, result.songs)) + ")"
    datasette.add_message(request, msg + ".", datasette.INFO)
    for severity, message in (result.new_issues if result else []):
        datasette.add_message(request, f"{severity}: {message}",
                              datasette.WARNING if severity != "info" else datasette.INFO)


async def set_post(datasette, request):
    if request.method != "POST":
        return Response.redirect(datasette.urls.path(BASE))
    posted = await request.post_vars()
    team, season, event, action = posted.get("team", ""), posted.get("season", ""), posted.get("event", ""), \
        posted.get("action", "add")
    row_id = ids.parse(posted.get("id"))
    try:
        if action == "delete" and row_id:
            await _change(datasette, request, lambda db_path, reports: delete_set_item(
                row_id, posted.get("version", ""), team, season, db_path, reports))
            _report(datasette, request, f"Deleted data/{SET_ITEMS} id {row_id}", None)
            return Response.redirect(_set_url(datasette, team, season, event=event))
        if action == "edit" and row_id:
            result = await _change(datasette, request, lambda db_path, reports: edit_set_item(
                row_id, posted.get("version", ""), team, season, posted, db_path, reports))
            _report(datasette, request, f"Saved data/{SET_ITEMS} id {row_id}" if result else "Nothing changed", result)
            return Response.redirect(_set_url(datasette, team, season, event=event))
        result = await _change(datasette, request, lambda db_path, reports: add_set_item(
            team, season, posted, db_path, reports))
    except NewSongs as e:
        return await set_page(datasette, request, error=str(e), posted=posted, new_songs=e.titles)
    except EditError as e:
        if action == "delete":
            datasette.add_message(request, str(e), datasette.ERROR)
            return Response.redirect(_set_url(datasette, team, season, event=event))
        return await set_page(datasette, request, error=str(e), posted=posted)
    _report(datasette, request, f"Added data/{SET_ITEMS} id {result.id}", result)
    return Response.redirect(_set_url(datasette, team, season, event=event, added=result.id))


ROUTES = [
    (rf"^{BASE}/set$", set_get),
    (rf"^{BASE}/set/save$", set_post),
]
