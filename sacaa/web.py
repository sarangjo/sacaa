"""The archive's own pages, for readers: teams, competitions, each event, directories and a map.

Served by Datasette next to its tables (plugins/sacaa_web.py loads it), at

    /                                   home
    /teams, /teams/<team>               every team; one team's details and history
    /competitions, /competitions/<c>    every competition; one competition's events
    /competitions/<c>/<season>          one event: placings, the other teams, awards
    /seasons, /seasons/<season>         every event of a season with its top three (the latest by default)
    /songs, /songs/<song>               every song in a set; one song with every arrangement of it
    /map                                teams and competitions on a map

Display only: it reads the database and writes nothing, so it's safe on the public site.
Pages are rendered with this module's own templates (sacaa/templates/web/), not Datasette's.
Sources are footnotes, numbered on each page in order of first use: [1], [2], ...
"""

from __future__ import annotations

import datetime as dt
import json
import re
import unicodedata
import urllib.parse
from collections import defaultdict
from pathlib import Path

from datasette import hookimpl
from datasette.utils.asgi import Response
from jinja2 import Environment, FileSystemLoader, select_autoescape

TEMPLATES = Path(__file__).parent / "templates" / "web"
DATABASE = "sacaa"

env = Environment(loader=FileSystemLoader(TEMPLATES), autoescape=select_autoescape(["html"]),
                  trim_blocks=True, lstrip_blocks=True)


# ---------------------------------------------------------------- formatting


def slugify(name: str) -> str:
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "x"


def nice_date(value: str | None) -> str:
    """2017-11-11 -> Nov 11, 2017; 2017-11 -> Nov 2017; anything else as it is."""
    if not value:
        return ""
    for fmt, out in (("%Y-%m-%d", "%b %-d, %Y"), ("%Y-%m", "%b %Y")):
        try:
            return dt.datetime.strptime(value, fmt).strftime(out)
        except ValueError:
            pass
    return value


def web_url(value: str | None) -> str | None:
    """A website as Ekta has it (ucbindus.com) as a link."""
    if not value:
        return None
    return value if re.match(r"https?://", value) else "https://" + value


# "Nothing" as some Ekta profiles say it (the same words the build reports as placeholder_value).
PLACEHOLDERS = {"", "na", "n/a", "n.a.", "none", "null", "nil", "-", "--", "—", "tbd", "tba", "?", "??", "unknown", "x"}

SOCIAL = {   # column: (label, link for a bare handle)
    "instagram": ("Instagram", "https://www.instagram.com/{}"),
    "tiktok": ("TikTok", "https://www.tiktok.com/@{}"),
    "facebook": ("Facebook", "https://www.facebook.com/{}"),
    "twitter": ("X / Twitter", "https://x.com/{}"),
    "snapchat": ("Snapchat", "https://www.snapchat.com/add/{}"),
    "youtube": ("YouTube", "https://www.youtube.com/{}"),
    "spotify": ("Spotify", "https://open.spotify.com/artist/{}"),
    "apple_music": ("Apple Music", None),
    "soundcloud": ("SoundCloud", "https://soundcloud.com/{}"),
    "amazon_music": ("Amazon Music", None),
}


def profile_links(row) -> list[dict]:
    """The website, email and social and music profiles in a team or competition row."""
    links = []
    if (row["website"] or "").strip().lower() not in PLACEHOLDERS:
        links.append({"label": "Website", "url": web_url(row["website"].strip())})
    for column, (label, pattern) in SOCIAL.items():
        value = (row.get(column) or "").strip()
        if value.lower() in PLACEHOLDERS:
            continue
        # A link (instagram.com/x, www...) or a bare handle; handles can have dots (bu.suno), not slashes.
        if re.match(r"https?://|www\.", value) or "/" in value:
            url = web_url(value)
        elif pattern:
            url = pattern.format(urllib.parse.quote(value.lstrip("@")))
        else:
            continue
        links.append({"label": label, "url": url})
    if (row["email"] or "").strip().lower() not in PLACEHOLDERS:
        links.append({"label": row["email"], "url": "mailto:" + row["email"]})
    return links


YOUTUBE = re.compile(r"(youtu\.be/|youtube\.com/)")
# Between the songs of a mashup, as awards write it ("Alive x Maahi Ve"); as in sacaa/sets.py,
# which the public site doesn't have.
MASHUP = re.compile(r"(\s+x\s+|\s*/\s*)", re.IGNORECASE)


def name_key(s: str) -> str:
    """Matching key for names, as the build has it: case, punctuation and spacing don't count."""
    return " ".join(re.sub(r"[^\w&+]+", " ", s.casefold()).split())
TIMESTAMP = re.compile(r"^(?:(\d+):)?(\d{1,2}):(\d{2})$")


def at_time(url: str | None, locator: str | None) -> str | None:
    """A YouTube link that starts at the locator's timestamp (1:02:15), when there is one."""
    m = TIMESTAMP.match(locator or "")
    if not url or not m or not YOUTUBE.search(url):
        return url
    seconds = int(m.group(1) or 0) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    return f"{url}{'&' if '?' in url else '?'}t={seconds}"


def short_url(url: str | None) -> str | None:
    """https://www.facebook.com/events/123/?x=1 -> facebook.com/events/123"""
    if not url:
        return None
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc.removeprefix("www.")
    return (host + parts.path.rstrip("/")) or url


def place(*parts) -> str:
    """City, state; an all-capitals city in title case."""
    return ", ".join(p.title() if p.isupper() and len(p) > 2 else p for p in parts if p)


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


env.filters.update(nice_date=nice_date, ordinal=ordinal)
env.globals.update(place=place)


# ---------------------------------------------------------------- footnotes


# Event columns with their own footnotes on its page; the rest of its sources go by its name.
EVENT_FACTS_WITH_NOTES = ["date", "venue", "address"]
# Performance columns a team's page doesn't show, so a source for just those isn't noted there.
UNSHOWN_ON_TEAM_PAGE = ["show_order"]


def _covering(citations: list[dict], part: str | None) -> list[dict]:
    """An event's link for one part of its results (covers), or with None its other citations."""
    return [c for c in citations if c.get("covers") == part]


class Notes:
    """The sources cited on one page, numbered in order of first use. A primary source cited at
    two timestamps is two notes; a compilation (the ASA spreadsheet) is one note however many
    of its cells are cited."""

    def __init__(self):
        self.items: list[dict] = []
        self._numbers: dict[tuple, int] = {}

    def cite(self, citations: list[dict], only=(), skip=()) -> list[int]:
        """The note numbers for these citations. A citation that names the columns it backs
        ("results-post [placement]") can be put next to just those facts: `only` keeps the
        citations that name one of these columns; `skip` leaves out those that name nothing
        but these (the facts that have their own footnotes on the page, or aren't shown)."""
        numbers = []
        for c in citations:
            fields = c.get("fields") or ()
            if only and not set(fields) & set(only) or skip and fields and set(fields) <= set(skip):
                continue
            locator = c["locator"] if c["role"] == "primary" else None
            key = (c["source_id"], locator)
            if key not in self._numbers:
                self.items.append({
                    "n": len(self.items) + 1, "role": c["role"], "locator": locator,
                    "title": c["title"] or short_url(c["url"]) or c["key"], "url": at_time(c["url"], locator),
                    "type": c["type"], "author": c["author"], "published": c["published"],
                    "retrieved": c.get("retrieved")})
                self._numbers[key] = len(self.items)
            if self._numbers[key] not in numbers:
                numbers.append(self._numbers[key])
        return numbers


# ---------------------------------------------------------------- queries


CIRCUIT_COOKIE = "sacaa_circuits"
DEFAULT_CIRCUITS = ("a-cappella",)
CIRCUIT_SPLIT = re.compile(r"[,+\s]+")
# A circuit has data once it has a team or a competition; the others can't be picked yet.
CIRCUITS = ("SELECT ci.id, ci.name, ci.slug, (EXISTS (SELECT 1 FROM team t WHERE t.circuit_id = ci.id)"
            " OR EXISTS (SELECT 1 FROM competition_circuit cc WHERE cc.circuit_id = ci.id)) AS has_data"
            " FROM circuit ci ORDER BY has_data DESC, ci.name")


class Circuits:
    """The circuits a reader is looking at. The list pages (home, teams, competitions,
    seasons, songs, the map) show only what's in them; a team, competition, event or song
    page always shows in full, and says when it's outside them.

    `chosen` is "all" or slugs joined by "+" or ","; anything unknown or without data is
    dropped, and nothing left means the default (A Cappella)."""

    def __init__(self, rows: list[dict], chosen: str | None):
        self.rows = rows
        by_slug = {r["slug"]: r for r in rows}
        usable = [r for r in rows if r["has_data"]]
        if (chosen or "").strip() == "all":
            pick = usable
        else:
            pick = [by_slug[x] for x in CIRCUIT_SPLIT.split(chosen or "") if x in by_slug and by_slug[x]["has_data"]]
            pick = pick or [by_slug[x] for x in DEFAULT_CIRCUITS if x in by_slug] or usable
        self.ids = {r["id"] for r in pick}
        self.selected = [r for r in rows if r["id"] in self.ids]
        self.all = not self.ids or {r["id"] for r in usable} <= self.ids
        self.value = "all" if self.all else "+".join(r["slug"] for r in self.selected)

    @property
    def label(self) -> str:
        return "All circuits" if self.all else " + ".join(r["name"] for r in self.selected)

    def _in(self) -> str:
        return ", ".join(str(i) for i in sorted(self.ids))

    # SQL conditions, true for what's in the circuits; ids come from the database, not the reader.
    def competition(self, c: str = "c") -> str:
        """The competition (alias c) is in one of them."""
        return "1" if self.all else (f"EXISTS (SELECT 1 FROM competition_circuit xcc"
                                     f" WHERE xcc.competition_id = {c}.id AND xcc.circuit_id IN ({self._in()}))")

    def event(self, e: str = "e") -> str:
        return "1" if self.all else (f"EXISTS (SELECT 1 FROM competition_circuit xcc"
                                     f" WHERE xcc.competition_id = {e}.competition_id AND xcc.circuit_id IN ({self._in()}))")

    def team(self, t: str = "t") -> str:
        """The team (alias t) is in one of them, or has competed at one of their competitions:
        Fusion's competitions have Classical and A Cappella teams, and no teams of its own."""
        return "1" if self.all else (
            f"({t}.circuit_id IN ({self._in()}) OR EXISTS (SELECT 1 FROM performance xp"
            f" JOIN event xe ON xe.id = xp.event_id JOIN competition_circuit xcc ON xcc.competition_id = xe.competition_id"
            f" WHERE xp.team_id = {t}.id AND xcc.circuit_id IN ({self._in()})))")

    def song(self, s: str = "s") -> str:
        """The song (alias s) is in a set of a team in them."""
        return "1" if self.all else (
            f"EXISTS (SELECT 1 FROM set_item_song xsis JOIN set_item xsi ON xsi.id = xsis.set_item_id"
            f" JOIN team_set xts ON xts.id = xsi.set_id JOIN team t ON t.id = xts.team_id"
            f" WHERE xsis.song_id = {s}.id AND {self.team('t')})")


class Site:
    """One request's view of the database, with the slugs that make up page addresses."""

    def __init__(self, datasette, request=None):
        self.datasette = datasette
        self.request = request
        self.db = datasette.databases.get(DATABASE) or datasette.get_database()
        self.circuits: Circuits | None = None
        self.circuit_from_link = False

    async def load_circuits(self):
        """From ?circuit= (a shared link, which then becomes the reader's choice), else the cookie."""
        args = self.request.args if self.request else {}
        chosen = args.get("circuit")
        self.circuit_from_link = chosen is not None
        if chosen is None and self.request:
            chosen = self.request.cookies.get(CIRCUIT_COOKIE)
        self.circuits = Circuits(await self.rows(CIRCUITS), chosen)

    def here(self) -> str:
        """This page's address, without ?circuit=, to come back to after picking circuits."""
        if not self.request:
            return self.path("/")
        query = [(k, v) for k, v in urllib.parse.parse_qsl(self.request.query_string, keep_blank_values=True)
                 if k != "circuit"]
        return self.request.path + (f"?{urllib.parse.urlencode(query)}" if query else "")

    def pick_url(self, slugs) -> str:
        """The address that makes these circuits the reader's choice and comes back here."""
        return self.path("/circuits") + "?" + urllib.parse.urlencode([("c", x) for x in slugs] + [("next", self.here())])

    def outside(self, circuits: list[dict], team_circuit: dict | None = None) -> dict | None:
        """For a page about something in these circuits ({id, name, slug}): None if one of
        them is being looked at, else what to say and the links to switch to or add them.
        A team's page names only its own circuit (a Classical team that went to a Fusion
        competition is "a Classical team")."""
        if self.circuits.all or not circuits or any(c["id"] in self.circuits.ids for c in circuits):
            return None
        named = [team_circuit] if team_circuit else circuits
        names = " + ".join(c["name"] for c in named)
        mine = [r["slug"] for r in self.circuits.selected]
        return {"is": f"a {names} team" if team_circuit else f"in {names}", "names": names,
                "looking_at": self.circuits.label,
                "switch": self.pick_url([c["slug"] for c in named]),
                "add": self.pick_url(mine + [c["slug"] for c in named])}

    async def rows(self, sql: str, params=()) -> list[dict]:
        return [dict(r) for r in (await self.db.execute(sql, params)).rows]

    async def load_slugs(self):
        self.team_slug = _unique_slugs(await self.rows(TEAM_SLUGS))
        self.comp_slug = _unique_slugs(await self.rows(COMPETITION_SLUGS))
        self.song_slug = _unique_slugs(await self.rows(SONG_SLUGS))
        self.team_by_slug = {s: i for i, s in self.team_slug.items()}
        self.comp_by_slug = {s: i for i, s in self.comp_slug.items()}
        self.song_by_slug = {s: i for i, s in self.song_slug.items()}

    # page addresses
    def path(self, p: str) -> str:
        return self.datasette.urls.path(p)

    def team_url(self, team_id: int) -> str:
        return self.path(f"/teams/{self.team_slug[team_id]}")

    def comp_url(self, comp_id: int) -> str:
        return self.path(f"/competitions/{self.comp_slug[comp_id]}")

    def event_url(self, comp_id: int, season: str) -> str:
        return self.path(f"/competitions/{self.comp_slug[comp_id]}/{season}")

    def song_url(self, song_id: int) -> str:
        return self.path(f"/songs/{self.song_slug[song_id]}")

    async def citations(self, entity: str, ids) -> dict[int, list[dict]]:
        """Each record's citations, primary sources first, each with the columns it names
        (`fields`; none means it backs the whole row). An event's links for parts of its
        results (placings_source and the like) have `covers` set to the part."""
        ids = list(dict.fromkeys(ids))
        out = defaultdict(list)
        for chunk in (ids[i:i + 500] for i in range(0, len(ids), 500)):
            for c in await self.rows(
                    "SELECT ci.entity_id, ci.role, ci.locator, s.id AS source_id, s.key, s.type, s.title,"
                    " s.url, s.author, s.published, coalesce(s.retrieved, s.first_committed) AS retrieved,"
                    " ci.covers, (SELECT group_concat(cf.field, char(31)) FROM citation_field cf"
                    "   WHERE cf.citation_id = ci.id) AS fields"
                    " FROM citation ci JOIN source s ON s.id = ci.source_id"
                    f" WHERE ci.entity = ? AND ci.entity_id IN ({', '.join('?' * len(chunk))})"
                    " ORDER BY ci.role, ci.id", [entity, *chunk]):
                c["fields"] = c["fields"].split("\x1f") if c["fields"] else []
                out[c["entity_id"]].append(c)
        return out

    async def videos(self, performance_ids) -> dict[int, list[dict]]:
        """Each performance's videos: the main one, then alternates and parts, labelled."""
        ids = list(performance_ids)
        out = defaultdict(list)
        if not ids:
            return out
        for v in await self.rows(
                "SELECT performance_id, kind, url, notes FROM performance_videos"
                f" WHERE performance_id IN ({', '.join('?' * len(ids))}) ORDER BY performance_id, link_order, kind = 'livestream'", ids):
            out[v["performance_id"]].append({"url": v["url"], "label": _video_label(v), "notes": v["notes"]})
        return out

    async def sets(self, set_ids, notes: Notes) -> dict[int, dict]:
        """Each set with its pieces in order (their songs and arrangers), the events it was
        performed at, and its sources (footnote numbers)."""
        ids = list(dict.fromkeys(i for i in set_ids if i))
        out: dict[int, dict] = {}
        if not ids:
            return out
        marks = ", ".join("?" * len(ids))
        for st in await self.rows(f"SELECT id, team_id, season, label FROM team_set WHERE id IN ({marks})", ids):
            out[st["id"]] = {**st, "items": [], "performed_at": [], "cites": []}
        items = {}
        for it in await self.rows(
                "SELECT si.id, si.set_id, si.position, si.title, si.notes,"
                " (SELECT group_concat(pe.name, ', ') FROM set_item_arranger sa JOIN person pe ON pe.id = sa.person_id"
                "   WHERE sa.set_item_id = si.id) AS arrangers"
                f" FROM set_item si WHERE si.set_id IN ({marks})"
                " ORDER BY si.set_id, si.position IS NULL, si.position, si.id", ids):
            items[it["id"]] = {**it, "songs": []}
            out[it["set_id"]]["items"].append(items[it["id"]])
        for sg in await self.rows(
                f"SELECT sis.set_item_id, s.id, s.title, {SONG_BY} AS by FROM set_item_song sis"
                " JOIN song s ON s.id = sis.song_id JOIN set_item si ON si.id = sis.set_item_id"
                f" WHERE si.set_id IN ({marks}) ORDER BY sis.set_item_id, sis.position", ids):
            items[sg["set_item_id"]]["songs"].append(sg)
        for p in await self.rows(
                "SELECT p.set_id, p.event_id, e.season, c.id AS comp_id, c.name AS competition"
                " FROM performance p JOIN event e ON e.id = p.event_id JOIN competition c ON c.id = e.competition_id"
                f" WHERE p.set_id IN ({marks}) ORDER BY e.date, c.name", ids):
            out[p["set_id"]]["performed_at"].append(p)
        for a in [] if not items else await self.rows(
                "SELECT a.set_item_id, ac.name AS category, c.id AS comp_id, c.name AS competition, e.season,"
                " CASE WHEN a.whole_team THEN NULL ELSE (SELECT group_concat(pe.name, ', ') FROM award_person ap"
                "   JOIN person pe ON pe.id = ap.person_id WHERE ap.award_id = a.id) END AS people"
                " FROM award a JOIN award_category ac ON ac.id = a.category_id"
                " JOIN performance p ON p.id = a.performance_id JOIN event e ON e.id = p.event_id"
                f" JOIN competition c ON c.id = e.competition_id WHERE a.set_item_id IN ({', '.join('?' * len(items))})"
                " ORDER BY e.date, c.name, ac.id", list(items)):
            items[a["set_item_id"]].setdefault("awards", []).append(a)
        cites = await self.citations("set_item", list(items))
        for it in items.values():
            st = out[it["set_id"]]
            st["cites"] += [n for n in notes.cite(cites[it["id"]]) if n not in st["cites"]]
        return out

    async def awards(self, where: str, params) -> list[dict]:
        """Awards, each with its song in parts, linked to the songs' pages where it's in a set piece:
        a["songs"] = [{"text": "Alive", "id": 12}, {"text": " x "}, {"text": "Maahi Ve", "id": 40}]."""
        awards = await self._awards(where, params)
        pieces = [a["set_item_id"] for a in awards if a["set_item_id"]]
        known: dict[int, dict[str, int]] = defaultdict(dict)     # piece -> title/alias key -> song
        if pieces:
            for r in await self.rows(
                    "SELECT sis.set_item_id, s.id, s.title AS name FROM set_item_song sis JOIN song s ON s.id = sis.song_id"
                    f" WHERE sis.set_item_id IN ({', '.join('?' * len(pieces))}) UNION"
                    " SELECT sis.set_item_id, sa.song_id, sa.alias FROM set_item_song sis JOIN song_alias sa"
                    f" ON sa.song_id = sis.song_id WHERE sis.set_item_id IN ({', '.join('?' * len(pieces))})",
                    pieces + pieces):
                known[r["set_item_id"]][name_key(r["name"])] = r["id"]
        for a in awards:
            parts = MASHUP.split(a["song_title"] or "")
            a["songs"] = [{"text": p, "id": None if i % 2 else known[a["set_item_id"]].get(name_key(p))}
                          for i, p in enumerate(parts) if p] if a["song_title"] else []
        return awards

    async def _awards(self, where: str, params) -> list[dict]:
        return await self.rows(
            "SELECT a.id, a.performance_id, ac.name AS category, ac.kind,"
            " a.whole_team, a.song_title, a.set_item_id, a.notes, p.team_id, t.name AS team, t.logo,"
            " (SELECT group_concat(pe.name, ', ') FROM award_person ap JOIN person pe ON pe.id = ap.person_id"
            "   WHERE ap.award_id = a.id) AS people"
            " FROM award a JOIN award_category ac ON ac.id = a.category_id"
            " JOIN performance p ON p.id = a.performance_id JOIN team t ON t.id = p.team_id"
            f" WHERE {where} ORDER BY ac.id, a.id", params)


# Who a song is by, for a list: its artists, else its composers ("Arijit Singh", "Pritam").
SONG_BY = ("(SELECT group_concat(name, ', ') FROM (SELECT a.name FROM song_artist sa JOIN artist a ON a.id = sa.artist_id"
           " WHERE sa.song_id = s.id AND sa.role = (SELECT min(role) FROM song_artist WHERE song_id = s.id)"
           " ORDER BY sa.position))")


# The rows each kind of page's address is made from (see _unique_slugs). The editor
# (sacaa/editor.py) uses them too, so its pages have the same addresses.
TEAM_SLUGS = "SELECT t.id, t.name, c.slug AS extra FROM team t JOIN circuit c ON c.id = t.circuit_id ORDER BY t.id"
COMPETITION_SLUGS = "SELECT id, name, type AS extra FROM competition ORDER BY id"
# A song's clash gets who it's by: kabira-pritam.
SONG_SLUGS = ("SELECT s.id, s.title AS name, (SELECT a.name FROM song_artist sa JOIN artist a ON a.id = sa.artist_id"
              "   WHERE sa.song_id = s.id ORDER BY sa.role = 'composer', sa.position LIMIT 1) AS extra"
              " FROM song s ORDER BY s.id")


def _unique_slugs(rows) -> dict[int, str]:
    """name -> slug; a clash gets the circuit (or type), then the id, added."""
    slugs, taken = {}, set()
    for r in rows:
        for candidate in (slugify(r["name"]), f"{slugify(r['name'])}-{slugify(r['extra'] or '')}",
                          f"{slugify(r['name'])}-{r['id']}"):
            if candidate not in taken:
                break
        slugs[r["id"]] = candidate
        taken.add(candidate)
    return slugs


def _video_label(v) -> str:
    if v["kind"] == "main":
        return "Video"
    if v["kind"] == "part":
        return v["notes"] or "Part"
    if v["kind"] == "livestream" and v["notes"]:
        return f"Livestream {v['notes']}"        # the set in the event's livestream: "Livestream at 1:02:15"
    return v["kind"].capitalize()


def _people(award) -> str:
    return "Whole team" if award["whole_team"] else (award["people"] or "")


# ---------------------------------------------------------------- pages


async def _render(site: Site, template: str, context: dict, status: int = 200) -> Response:
    c = site.circuits
    html = env.get_template(template).render(
        path=site.path, team_url=site.team_url, comp_url=site.comp_url, event_url=site.event_url,
        song_url=site.song_url, circuits=c, here=site.here(),
        all_circuits_url=site.pick_url(["all"]),
        only_url={r["slug"]: site.pick_url([r["slug"]]) for r in c.rows},
        data_url=site.path(f"/{site.db.name}"), **context)
    response = Response.html(html, status=status)
    if site.circuit_from_link:
        _remember(response, site, c)
    return response


def _remember(response: Response, site: Site, circuits: Circuits):
    response.set_cookie(CIRCUIT_COOKIE, circuits.value, max_age=365 * 24 * 3600, path=site.path("/"),
                        samesite="lax")


async def _site(datasette, request=None) -> Site:
    site = Site(datasette, request)
    await site.load_slugs()
    await site.load_circuits()
    return site


def _local(next_url: str | None, site: Site) -> str:
    """Only an address on this site: never somewhere else (//evil.example, https://...)."""
    if not next_url or not next_url.startswith("/") or next_url.startswith("//") or "\\" in next_url:
        return site.path("/")
    return next_url


async def pick_circuits(request, datasette):
    """/circuits?c=a-cappella&c=classical&next=/teams: remember the choice, and go back."""
    site = Site(datasette, request)
    chosen = "+".join(request.args.getlist("c")) if "c" in request.args else None
    circuits = Circuits(await site.rows(CIRCUITS), chosen)
    response = Response.redirect(_local(request.args.get("next"), site))
    _remember(response, site, circuits)
    return response


async def _not_found(site: Site, what: str) -> Response:
    return await _render(site, "not_found.html", {"what": what}, status=404)


async def _circuits_of(site: Site, sql: str, params) -> list[dict]:
    return await site.rows(f"SELECT DISTINCT ci.id, ci.name, ci.slug FROM circuit ci WHERE ci.id IN ({sql})"
                           " ORDER BY ci.name", params)


async def home(request, datasette):
    site = await _site(datasette, request)
    ci = site.circuits
    counts = (await site.rows(
        f"SELECT (SELECT count(*) FROM team t WHERE {ci.team()}) AS teams,"
        f" (SELECT count(*) FROM competition c WHERE {ci.competition()}) AS competitions,"
        f" (SELECT count(*) FROM event e WHERE e.status = 'held' AND {ci.event()}) AS events,"
        f" (SELECT count(*) FROM performance p JOIN event e ON e.id = p.event_id WHERE {ci.event()}) AS performances,"
        " (SELECT count(*) FROM award a JOIN performance p ON p.id = a.performance_id"
        f"   JOIN event e ON e.id = p.event_id WHERE {ci.event()}) AS awards"))[0]
    latest = await site.rows(
        "SELECT e.season, e.date, c.id AS comp_id, c.name AS competition, c.type, el.logo,"
        " (SELECT t.id FROM performance p JOIN team t ON t.id = p.team_id"
        "   WHERE p.event_id = e.id AND p.placement = 1 ORDER BY t.name LIMIT 1) AS winner_id,"
        " (SELECT t.name FROM performance p JOIN team t ON t.id = p.team_id"
        "   WHERE p.event_id = e.id AND p.placement = 1 ORDER BY t.name LIMIT 1) AS winner"
        " FROM event e JOIN competition c ON c.id = e.competition_id JOIN event_logo el ON el.event_id = e.id"
        f" WHERE e.status = 'held' AND {ci.event()} AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)"
        " ORDER BY e.season DESC, c.type = 'championship' DESC, e.date DESC LIMIT 8")
    return await _render(site, "home.html", {"counts": counts, "latest": latest})


TEAM_SUMMARY = """
SELECT ts.*, t.name, t.logo, s.city, s.state, s.short_name AS school, s.name AS school_name,
       ci.name AS circuit
FROM team_summary ts JOIN team t ON t.id = ts.team_id
LEFT JOIN school s ON s.id = t.school_id JOIN circuit ci ON ci.id = t.circuit_id
"""


async def teams(request, datasette):
    site = await _site(datasette, request)
    rows = await site.rows(TEAM_SUMMARY + f" WHERE {site.circuits.team()} ORDER BY t.name COLLATE NOCASE")
    return await _render(site, "teams.html", {"teams": rows})


async def team(request, datasette):
    site = await _site(datasette, request)
    team_id = site.team_by_slug.get(request.url_vars["slug"])
    if team_id is None:
        return await _not_found(site, "team")
    t = (await site.rows(
        "SELECT t.*, s.short_name AS school, s.name AS school_name, s.city, s.state,"
        " ci.name AS circuit FROM team t LEFT JOIN school s ON s.id = t.school_id"
        " JOIN circuit ci ON ci.id = t.circuit_id WHERE t.id = ?", [team_id]))[0]
    summary = (await site.rows(TEAM_SUMMARY + " WHERE t.id = ?", [team_id]))[0]
    performances = await site.rows(
        "SELECT p.id, p.placement, p.placement_label, p.title, p.notes, p.set_id, e.id AS event_id, e.season, e.date,"
        " c.id AS comp_id, c.name AS competition, c.type FROM performance p"
        " JOIN event e ON e.id = p.event_id JOIN competition c ON c.id = e.competition_id"
        " WHERE p.team_id = ? ORDER BY e.season DESC, c.type = 'championship' DESC, e.date DESC, c.name",
        [team_id])
    awards = await site.awards("p.team_id = ?", [team_id])
    perf_ids = [p["id"] for p in performances]
    perf_cites = await site.citations("performance", perf_ids)
    award_cites = await site.citations("award", [a["id"] for a in awards])
    event_links = await site.citations("event", [p["event_id"] for p in performances])
    videos = await site.videos(perf_ids)
    by_perf = defaultdict(list)
    for a in awards:
        by_perf[a["performance_id"]].append(a)

    notes = Notes()
    seasons = []
    for p in performances:
        p["videos"] = videos[p["id"]]
        # A medal is backed by the event's placings link too; "Competed" by its list of teams.
        # With no list of teams, the line-up (which lists them all) backs "Competed".
        links = event_links[p["event_id"]]
        backing = (_covering(links, "placings") if p["placement"] is not None else
                   _covering(links, "teams") or _covering(links, "lineup"))
        p["cites"] = notes.cite([*backing,
                                 *perf_cites[p["id"]]], skip=UNSHOWN_ON_TEAM_PAGE)
        p["awards"] = by_perf[p["id"]]
        for a in p["awards"]:
            a["winners"] = _people(a)
            a["cites"] = notes.cite([*_covering(event_links[p["event_id"]], "awards"), *award_cites[a["id"]]])
        if not seasons or seasons[-1]["season"] != p["season"]:
            seasons.append({"season": p["season"], "rows": [], "sets": []})
        seasons[-1]["rows"].append(p)
    sets = await site.sets([p["set_id"] for p in performances], notes)
    for season in seasons:
        season["sets"] = sorted((st for st in sets.values() if st["season"] == season["season"]),
                                key=lambda st: (st["label"] != "", st["label"]))
    outside = site.outside(await _circuits_of(
        site, "SELECT circuit_id FROM team WHERE id = ? UNION SELECT cc.circuit_id FROM performance p"
              " JOIN event e ON e.id = p.event_id JOIN competition_circuit cc ON cc.competition_id = e.competition_id"
              " WHERE p.team_id = ?", [team_id, team_id]),
        team_circuit=(await site.rows("SELECT ci.id, ci.name, ci.slug FROM circuit ci JOIN team t"
                                      " ON t.circuit_id = ci.id WHERE t.id = ?", [team_id]))[0])
    return await _render(site, "team.html", {
        "outside": outside, "t": t, "summary": summary, "seasons": seasons, "links": profile_links(t),
        "award_count": len(awards), "notes": notes.items})


COMPETITIONS = """
SELECT c.id, c.name, c.type, c.host, c.logo, s.short_name AS school, s.name AS school_name, s.city, s.state,
       (SELECT group_concat(ci.name, ', ') FROM competition_circuit cc JOIN circuit ci ON ci.id = cc.circuit_id
         WHERE cc.competition_id = c.id) AS circuits,
       (SELECT count(*) FROM event e WHERE e.competition_id = c.id AND e.status = 'held') AS events,
       (SELECT count(*) FROM event e WHERE e.competition_id = c.id
         AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)) AS events_with_results,
       (SELECT min(season) FROM event e WHERE e.competition_id = c.id) AS first_season,
       (SELECT max(season) FROM event e WHERE e.competition_id = c.id) AS last_season
FROM competition c LEFT JOIN school s ON s.id = c.school_id
"""


async def competitions(request, datasette):
    site = await _site(datasette, request)
    rows = await site.rows(COMPETITIONS + f" WHERE {site.circuits.competition()}"
                                          " ORDER BY c.type = 'championship' DESC, c.name COLLATE NOCASE")
    return await _render(site, "competitions.html", {"competitions": rows})


async def _podiums(site: Site, event_ids) -> dict[int, list[dict]]:
    """Each event's placed teams, in order."""
    ids = list(event_ids)
    out = defaultdict(list)
    if ids:
        for r in await site.rows(
                "SELECT p.event_id, p.placement, p.placement_label, t.id AS team_id, t.name AS team, t.logo"
                " FROM performance p JOIN team t ON t.id = p.team_id"
                f" WHERE p.placement IS NOT NULL AND p.event_id IN ({', '.join('?' * len(ids))})"
                " ORDER BY p.placement, t.name", ids):
            out[r["event_id"]].append(r)
    return out


async def _designations(site: Site, event_ids) -> dict[int, list[str]]:
    ids = list(event_ids)
    out = defaultdict(list)
    if ids:
        for r in await site.rows(
                "SELECT ed.event_id, d.name FROM event_designation ed JOIN designation d ON d.id = ed.designation_id"
                f" WHERE ed.event_id IN ({', '.join('?' * len(ids))}) ORDER BY d.name", ids):
            out[r["event_id"]].append(r["name"])
    return out


async def competition(request, datasette):
    site = await _site(datasette, request)
    comp_id = site.comp_by_slug.get(request.url_vars["slug"])
    if comp_id is None:
        return await _not_found(site, "competition")
    c = (await site.rows(
        "SELECT c.*, s.short_name AS school, s.name AS school_name, s.city, s.state,"
        " (SELECT group_concat(ci.name, ', ') FROM competition_circuit cc JOIN circuit ci ON ci.id = cc.circuit_id"
        "   WHERE cc.competition_id = c.id) AS circuits,"
        " (c.school_id IS NULL AND EXISTS (SELECT 1 FROM event e WHERE e.competition_id = c.id AND e.school_id IS NOT NULL)) AS travels"
        " FROM competition c LEFT JOIN school s ON s.id = c.school_id WHERE c.id = ?", [comp_id]))[0]
    events = await site.rows(
        "SELECT e.*, (SELECT count(*) FROM performance p WHERE p.event_id = e.id) AS teams,"
        " (SELECT count(*) FROM award a JOIN performance p ON p.id = a.performance_id"
        "   WHERE p.event_id = e.id) AS awards,"
        " s.short_name AS own_school, s.name AS own_school_name,"     # only where it isn't the competition's
        " el.logo AS shown_logo FROM event e LEFT JOIN school s ON s.id = e.school_id"
        " JOIN event_logo el ON el.event_id = e.id WHERE e.competition_id = ? ORDER BY e.season DESC",
        [comp_id])
    ids = [e["id"] for e in events]
    podiums = await _podiums(site, ids)
    designations = await _designations(site, ids)
    cites = await site.citations("event", ids)
    notes = Notes()
    for e in events:
        e["podium"] = podiums[e["id"]]
        e["by_place"] = {n: [p for p in e["podium"] if p["placement"] == n] for n in (1, 2, 3)}
        e["designations"] = designations[e["id"]]
        e["cites"] = notes.cite(cites[e["id"]])
    # A championship: its champions, and each team's titles.
    titles = []
    if c["type"] == "championship":
        count = defaultdict(lambda: {"1": 0, "2": 0, "3": 0})
        names = {}
        for e in events:
            for p in e["podium"]:
                if p["placement"] <= 3:
                    count[p["team_id"]][str(p["placement"])] += 1
                    names[p["team_id"]] = p
        titles = sorted(({"team_id": tid, "team": names[tid]["team"], "logo": names[tid]["logo"], **n}
                         for tid, n in count.items()),
                        key=lambda r: (-r["1"], -r["2"], -r["3"], r["team"]))
    outside = site.outside(await _circuits_of(
        site, "SELECT circuit_id FROM competition_circuit WHERE competition_id = ?", [comp_id]))
    return await _render(site, "competition.html", {
        "outside": outside, "c": c, "events": events, "links": profile_links(c), "titles": titles, "notes": notes.items})


async def event(request, datasette):
    site = await _site(datasette, request)
    comp_id = site.comp_by_slug.get(request.url_vars["slug"])
    rows = await site.rows(
        "SELECT e.*, c.name AS competition, c.type, c.id AS comp_id, el.logo AS shown_logo,"
        # The season's own school and host, else the competition's.
        " eh.host AS hosted_by, eh.school AS held_at, eh.school_name AS held_at_name FROM event e"
        " JOIN competition c ON c.id = e.competition_id JOIN event_host eh ON eh.event_id = e.id"
        " JOIN event_logo el ON el.event_id = e.id WHERE e.competition_id = ? AND e.season = ?",
        [comp_id, request.url_vars["season"]]) if comp_id is not None else []
    if not rows:
        return await _not_found(site, "event")
    e = rows[0]
    seasons = [r["season"] for r in await site.rows(
        "SELECT season FROM event WHERE competition_id = ? ORDER BY season", [comp_id])]
    i = seasons.index(e["season"])
    nav = {"prev": seasons[i - 1] if i > 0 else None, "next": seasons[i + 1] if i + 1 < len(seasons) else None}
    # The season's page lists the events held that season, so it's there if one was.
    season_page = bool(await site.rows(
        "SELECT 1 FROM event WHERE season = ? AND status = 'held' LIMIT 1", [e["season"]]))

    performances = await site.rows(
        "SELECT p.id, p.placement, p.placement_label, p.show_order, p.title, p.notes, p.set_id, t.id AS team_id, t.name AS team,"
        " t.logo, s.short_name AS school FROM performance p JOIN team t ON t.id = p.team_id"
        " LEFT JOIN school s ON s.id = t.school_id WHERE p.event_id = ?"
        " ORDER BY p.placement IS NULL, p.placement, t.name COLLATE NOCASE", [e["id"]])
    awards = await site.awards("p.event_id = ?", [e["id"]])
    event_links = await site.rows(
        "SELECT id, kind, url, notes FROM link WHERE event_id = ? AND team_id IS NULL ORDER BY id", [e["id"]])
    perf_ids = [p["id"] for p in performances]
    videos = await site.videos(perf_ids)
    notes = Notes()
    event_cites = (await site.citations("event", [e["id"]]))[e["id"]]
    links_for = {part: _covering(event_cites, part) for part in ("teams", "lineup", "placings", "awards")}
    event_cites = _covering(event_cites, None)
    e["cites"] = notes.cite(event_cites, skip=EVENT_FACTS_WITH_NOTES)
    e["date_cites"] = notes.cite(event_cites, only=["date"]) if e["date"] else []
    e["venue_cites"] = notes.cite(event_cites, only=["venue", "address"]) if e["venue"] or e["address"] else []
    link_cites = await site.citations("link", [lk["id"] for lk in event_links])
    for lk in event_links:
        lk["cites"] = notes.cite(link_cites[lk["id"]])
    placed = [p for p in performances if p["placement"] is not None]
    competed = [p for p in performances if p["placement"] is None]
    running_order = sorted((p for p in performances if p["show_order"] is not None), key=lambda p: p["show_order"])
    # Every team has a slot: the running order lists them all, so it stands in for "Also competed".
    order_complete = bool(performances) and all(p["show_order"] is not None for p in performances)
    # The event's link for each part of its results is one note, by that part's heading. The
    # list of teams goes by the table that lists them all, else by the placings.
    teams_at = "competed" if competed and not order_complete else "order" if order_complete else "placed"
    results_cites = {
        "placings": notes.cite(links_for["placings"]) if placed else [],
        "teams": notes.cite(links_for["teams"]) if performances else [],
        "lineup": notes.cite(links_for["lineup"]) if running_order else [],
        "awards": notes.cite(links_for["awards"]) if awards else []}
    # One post with the teams and the placings is one note by the heading, not two.
    shared = {"placed": "placings", "order": "lineup"}.get(teams_at)
    if shared:
        results_cites["teams"] = [n for n in results_cites["teams"] if n not in results_cites[shared]]
    perf_cites = await site.citations("performance", perf_ids)
    for p in performances:
        p["videos"] = videos[p["id"]]
        # A show order's sources go by its slot in the running order, not by the team.
        p["cites"] = notes.cite(perf_cites[p["id"]], skip=["show_order"])
    for p in sorted(performances, key=lambda p: p["show_order"] or 0):
        p["order_cites"] = notes.cite(perf_cites[p["id"]], only=["show_order"]) if p["show_order"] is not None else []
    award_cites = await site.citations("award", [a["id"] for a in awards])
    for a in awards:
        a["winners"] = _people(a)
        a["videos"] = videos[a["performance_id"]]
        a["cites"] = notes.cite(award_cites[a["id"]])
    sets = await site.sets([p["set_id"] for p in performances], notes)
    team_sets = [{"p": p, "set": sets[p["set_id"]],
                  "elsewhere": [x for x in sets[p["set_id"]]["performed_at"] if x["event_id"] != e["id"]]}
                 for p in performances if p["set_id"]]
    outside = site.outside(await _circuits_of(
        site, "SELECT circuit_id FROM competition_circuit WHERE competition_id = ?", [comp_id]))
    return await _render(site, "event.html", {
        "outside": outside, "e": e, "nav": nav, "season_page": season_page, "designations": (await _designations(site, [e["id"]]))[e["id"]],
        "placed": placed, "competed": competed, "running_order": running_order,
        "order_complete": order_complete, "results_cites": results_cites, "teams_at": teams_at,
        "awards": awards, "event_links": event_links, "team_sets": team_sets, "notes": notes.items})


async def seasons(request, datasette):
    site = await _site(datasette, request)
    ci = site.circuits
    held = "SELECT DISTINCT e.season FROM event e WHERE e.status = 'held' AND e.season IS NOT NULL"
    every_season = {r["season"] for r in await site.rows(held)}
    # The seasons listed are those with events in the circuits being looked at.
    all_seasons = [r["season"] for r in await site.rows(f"{held} AND {ci.event()} ORDER BY e.season")]
    season = request.url_vars.get("season")
    if season is None:      # the latest season with results, as on the home page
        season = (await site.rows(
            f"SELECT max(e.season) AS s FROM event e WHERE e.status = 'held' AND {ci.event()}"
            " AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)"))[0]["s"]
        if season is None and all_seasons:
            season = all_seasons[-1]
    if season not in every_season:
        return await _not_found(site, "season")
    events = await site.rows(
        "SELECT e.id, e.season, e.date, e.livestream, e.playlist, e.no_placings, c.id AS comp_id,"
        " c.name AS competition, c.type,"
        " EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id) AS has_teams,"
        " el.logo FROM event e JOIN competition c ON c.id = e.competition_id"
        f" JOIN event_logo el ON el.event_id = e.id WHERE e.status = 'held' AND e.season = ? AND {ci.event()}"
        " ORDER BY c.type = 'championship' DESC, e.date DESC, c.name COLLATE NOCASE", [season])
    ids = [e["id"] for e in events]
    podiums = await _podiums(site, ids)
    links = defaultdict(list)
    if ids:
        for lk in await site.rows(
                "SELECT event_id, kind, url, notes FROM link WHERE team_id IS NULL"
                f" AND event_id IN ({', '.join('?' * len(ids))}) ORDER BY id", ids):
            links[lk["event_id"]].append({"url": lk["url"], "label": lk["notes"] or lk["kind"].capitalize()})
    for e in events:
        e["by_place"] = {n: [p for p in podiums[e["id"]] if p["placement"] == n] for n in (1, 2, 3)}
        e["links"] = [{"url": e[k], "label": k.capitalize()} for k in ("livestream", "playlist") if e[k]] + links[e["id"]]
    # A season with nothing in these circuits can still be opened (from a link): its neighbours are theirs.
    nav = {"prev": max((x for x in all_seasons if x < season), default=None),
           "next": min((x for x in all_seasons if x > season), default=None)}
    return await _render(site, "seasons.html", {
        "season": season, "seasons": all_seasons, "nav": nav, "events": events,
        # An event that gave no placings has its results once its teams are in.
        "with_results": sum(1 for e in events
                            if any(e["by_place"].values()) or (e["no_placings"] and e["has_teams"]))})


async def songs(request, datasette):
    site = await _site(datasette, request)
    rows = await site.rows(
        f"SELECT s.id, s.title, s.from_title, s.year, {SONG_BY} AS by,"
        # Counted among the teams in the circuits being looked at.
        " (SELECT count(*) FROM set_item_song sis JOIN set_item si ON si.id = sis.set_item_id"
        "   JOIN team_set ts ON ts.id = si.set_id JOIN team t ON t.id = ts.team_id"
        f"   WHERE sis.song_id = s.id AND {site.circuits.team()}) AS arrangements,"
        " (SELECT count(DISTINCT ts.team_id) FROM set_item_song sis JOIN set_item si ON si.id = sis.set_item_id"
        "   JOIN team_set ts ON ts.id = si.set_id JOIN team t ON t.id = ts.team_id"
        f"   WHERE sis.song_id = s.id AND {site.circuits.team()}) AS teams"
        f" FROM song s WHERE {site.circuits.song()} ORDER BY s.title COLLATE NOCASE")
    return await _render(site, "songs.html", {"songs": rows})


async def song(request, datasette):
    site = await _site(datasette, request)
    song_id = site.song_by_slug.get(request.url_vars["slug"])
    if song_id is None:
        return await _not_found(site, "song")
    s = (await site.rows("SELECT * FROM song WHERE id = ?", [song_id]))[0]
    credits = await site.rows(
        "SELECT a.name, sa.role FROM song_artist sa JOIN artist a ON a.id = sa.artist_id"
        " WHERE sa.song_id = ? ORDER BY sa.role, sa.position", [song_id])
    aliases = [r["alias"] for r in await site.rows(
        "SELECT alias FROM song_alias WHERE song_id = ? ORDER BY alias", [song_id])]
    uses = await site.rows(
        "SELECT DISTINCT ts.id AS set_id, si.id AS item_id, ts.season, t.id AS team_id, t.name AS team, t.logo"
        " FROM set_item_song sis JOIN set_item si ON si.id = sis.set_item_id JOIN team_set ts ON ts.id = si.set_id"
        " JOIN team t ON t.id = ts.team_id WHERE sis.song_id = ? ORDER BY ts.season DESC, t.name COLLATE NOCASE",
        [song_id])
    notes = Notes()
    sets = await site.sets([u["set_id"] for u in uses], notes)
    for u in uses:
        u["set"] = sets[u["set_id"]]
        u["item"] = next(it for it in u["set"]["items"] if it["id"] == u["item_id"])
    outside = site.outside(await _circuits_of(
        site, "SELECT t.circuit_id FROM set_item_song sis JOIN set_item si ON si.id = sis.set_item_id"
              " JOIN team_set ts ON ts.id = si.set_id JOIN team t ON t.id = ts.team_id WHERE sis.song_id = ?",
        [song_id]))
    return await _render(site, "song.html", {
        "outside": outside, "s": s, "aliases": aliases, "uses": uses, "notes": notes.items,
        "artists": [c["name"] for c in credits if c["role"] == "artist"],
        "composers": [c["name"] for c in credits if c["role"] == "composer"]})


async def map_page(request, datasette):
    site = await _site(datasette, request)
    points = []
    for r in await site.rows(
            "SELECT m.*, coalesce(t.logo, c.logo) AS logo FROM map m"
            " LEFT JOIN team t ON t.id = m.team_id LEFT JOIN competition c ON c.id = m.competition_id"
            f" WHERE (m.team_id IS NOT NULL AND {site.circuits.team()})"
            f"    OR (m.competition_id IS NOT NULL AND {site.circuits.competition()})"):
        url = site.team_url(r["team_id"]) if r["team_id"] else site.comp_url(r["competition_id"])
        # A championship at its latest edition's venue: the venue, and which season it was.
        points.append({"kind": r["kind"], "name": r["name"], "school": r["school_name"] or r["school"] or r["venue"],
                       "place": f"{r['edition']} edition" if r["edition"] else place(r["city"], r["state"]),
                       "events": r["events_recorded"], "lat": r["latitude"], "lng": r["longitude"], "url": url,
                       "logo": r["logo"]})
    static = site.datasette.urls.static_plugins
    return await _render(site, "map.html", {
        "kinds": {p["kind"] for p in points},
        # </script> can't end the block early: json.dumps escapes "/" as needed below.
        "points": json.dumps(points).replace("</", "<\\/"),
        "leaflet_js": static("datasette-leaflet", "leaflet-v1.9.4.min.js"),
        "leaflet_css": static("datasette-leaflet", "leaflet-v1.9.4.css"),
        "cluster_js": static("datasette-cluster-map", "leaflet.markercluster.min.js"),
        "cluster_css": static("datasette-cluster-map", "leaflet.markercluster.css")})


@hookimpl
def register_routes():
    return [
        (r"^/$", home),
        (r"^/teams/?$", teams),
        (r"^/teams/(?P<slug>[^/]+)/?$", team),
        (r"^/competitions/?$", competitions),
        (r"^/competitions/(?P<slug>[^/]+)/?$", competition),
        (r"^/competitions/(?P<slug>[^/]+)/(?P<season>[^/]+)/?$", event),
        (r"^/seasons/?$", seasons),
        (r"^/seasons/(?P<season>[^/]+)/?$", seasons),
        (r"^/songs/?$", songs),
        (r"^/songs/(?P<slug>[^/]+)/?$", song),
        (r"^/map/?$", map_page),
        (r"^/circuits/?$", pick_circuits),
    ]
