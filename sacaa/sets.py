"""Load songs and the teams' sets: data/songs.csv and data/results/set_items.csv.

- songs.csv      one row per original song: its title, other spellings (aliases), artists
                 and composers (';'-separated), the film or album it's from, language,
                 year, a link to the original, and its original recording's MusicBrainz
                 id (see sacaa/musicbrainz.py). Only the title is required.
- set_items.csv  one row per piece of a team's set in a season: an arrangement of one or
                 more songs (';'-separated, in order), or an intro or skit with a title and
                 no songs. Its position is its place in the set (1 = first), or blank when
                 that isn't known (a piece known only from an award, say).

An award with a song (awards.csv's `song`, e.g. a solo or an arrangement) is linked to the
piece of its performance's set that has that song (link_awards): every song the award
names ("Alive x Maahi Ve" is two) is in the piece, by title or alias, or the award names
the piece's own title. An award song that isn't in the set is reported, not an error.

A team usually performs one set at every competition in a season, so a set belongs to the
team's season rather than to a performance. A team that changed its set has more than one,
each with a label in the `set` column ("Spring"); the unlabelled one is its main set. A
performance in performances.csv performs the team's main set that season (or its only one,
if that one has a label) unless its own `set` column names another, or says `none` for a
performance whose set wasn't any of these.

A song is written by its title or one of its aliases. Two songs with the same title are
told apart by who it's by: "Kabira (Pritam)" picks the one whose artists or composers
include Pritam. A song that isn't in songs.csv stops the build, as an unknown team does,
so a typo can't quietly make a second copy of a song.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

from . import ids
from .build import Ctx, UnknownTeam, cite, csv_season, key, read_csv, squash

NONE = "none"           # performances.csv: a performance with none of the team's recorded sets
BY_WHOM = re.compile(r"^(.*\S)\s*\(([^()]+)\)$")
SPLIT = re.compile(r"\s+x\s+|\s*/\s*", re.IGNORECASE)     # between the songs of a mashup, as awards write it
MBID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def names(text: str) -> list[str]:
    return [squash(n) for n in (text or "").split(";") if n.strip()]


def split_songs(text: str) -> list[str]:
    """An award's song as its songs: 'Alive x Maahi Ve' -> ['Alive', 'Maahi Ve']; 'Channa Mereya/Kabira' too."""
    return [squash(s) for s in SPLIT.split(text or "") if s.strip()]


@dataclass
class Songs:
    by_key: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))   # title/alias key -> ids
    credits: dict[int, set[str]] = field(default_factory=dict)     # id -> keys of its artists and composers

    def add(self, song_id: int, title: str, aliases: list[str], credits: set[str]):
        for k in {key(title), *(key(a) for a in aliases)}:
            self.by_key[k].append(song_id)
        self.credits[song_id] = credits

    def known(self, text: str) -> bool:
        """Whether songs.csv has a song by this title or alias (find says which, or why not)."""
        m = BY_WHOM.match(squash(text))
        return key(text) in self.by_key or bool(m and key(m[1]) in self.by_key)

    def find(self, text: str, where: str) -> int:
        text = squash(text)
        found = self.by_key.get(key(text), [])
        if len(found) == 1:
            return found[0]
        if len(found) > 1:
            raise SystemExit(f"{where}: more than one song in data/songs.csv is called {text!r} "
                             f"(ids {', '.join(map(str, found))}); "
                             f"say who it's by to tell them apart, e.g. '{text} (artist or composer)'")
        if m := BY_WHOM.match(text):
            titled = self.by_key.get(key(m[1]), [])
            by = [s for s in titled if key(m[2]) in self.credits[s]]
            if len(by) == 1:
                return by[0]
            if titled:
                raise SystemExit(f"{where}: {'more than one' if by else 'no'} song called {m[1]!r} in "
                                 f"data/songs.csv is by {m[2]} (its artists and composers)")
        raise SystemExit(f"{where}: song {text!r} isn't in data/songs.csv; add a row for it (its title is "
                         "enough), or add this spelling to its aliases")


def load_songs(ctx: Ctx) -> Songs:
    songs = Songs()
    data = read_csv("songs.csv")
    artist_ids: dict[str, int] = {}
    seen: dict[tuple[str, frozenset[str]], str] = {}
    mbids: dict[str, str] = {}
    for where, row in zip(ids.refs("songs.csv", data), data):
        song_id, title = int(row["id"]), squash(row["title"])
        if not title:
            raise SystemExit(f"{where}: title is blank")
        year = row.get("year") or ""
        if year and not (year.isdigit() and len(year) == 4):
            raise SystemExit(f"{where}: year {year!r} should be four digits, like 2015")
        url = row.get("url") or ""
        if url and (not url.startswith(("http://", "https://")) or any(c.isspace() for c in url)):
            raise SystemExit(f"{where}: url should be one link, starting with https://")
        mbid = (row.get("musicbrainz") or "").strip().lower()
        if mbid and not MBID.match(mbid):
            raise SystemExit(f"{where}: musicbrainz {mbid!r} should be a MusicBrainz recording id, "
                             "like 0b1ba5ae-3b2a-4b7e-9e3c-2d3c1f2b5a6e")
        if mbid in mbids:
            raise SystemExit(f"{where}: musicbrainz {mbid} is already {mbids[mbid]}'s; one recording is one song")
        if mbid:
            mbids[mbid] = where
        artists, composers, aliases = names(row.get("artists")), names(row.get("composers")), names(row.get("aliases"))
        credits = {key(n) for n in artists + composers}
        same = (key(title), frozenset(credits))
        if same in seen:
            raise SystemExit(f"{where}: {title} is already {seen[same]}, by the same artists and composers; "
                             "if it's a different song, say who it's by")
        seen[same] = where
        ctx.db.execute(
            "INSERT INTO song (id, title, from_title, language, year, url, musicbrainz, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (song_id, title, squash(row.get("from") or "") or None, squash(row.get("language") or "") or None,
             int(year) if year else None, url or None, mbid or None, row.get("notes") or None, where))
        for role, people in (("artist", artists), ("composer", composers)):
            for n, name in enumerate(people, start=1):
                if key(name) not in artist_ids:
                    artist_ids[key(name)] = ctx.db.execute("INSERT INTO artist (name) VALUES (?)", (name,)).lastrowid
                ctx.db.execute("INSERT OR IGNORE INTO song_artist (song_id, artist_id, role, position)"
                               " VALUES (?, ?, ?, ?)", (song_id, artist_ids[key(name)], role, n))
        for alias in aliases:
            ctx.db.execute("INSERT OR IGNORE INTO song_alias (song_id, alias) VALUES (?, ?)", (song_id, alias))
        songs.add(song_id, title, aliases, credits)
    return songs


def song_index() -> Songs:
    """The songs in data/songs.csv by title and alias, without checking them (the build does)."""
    songs = Songs()
    for row in read_csv("songs.csv"):
        if (song_id := ids.parse(row.get("id"))) is not None:
            songs.add(song_id, row.get("title") or "", names(row.get("aliases")),
                      {key(n) for n in names(row.get("artists")) + names(row.get("composers"))})
    return songs


def set_team(ctx: Ctx, name: str, season: str, performing: dict[str, set[int]], where: str) -> int:
    """The team a set_items.csv row names: one of the teams that performed that season."""
    named = {team_id for (_, k), team_id in ctx.team_by_key.items() if k == key(name)}
    if not named:
        raise UnknownTeam(where, name)
    found = named & performing.get(season, set())
    if not found:
        raise SystemExit(f"{where}: {name} has no performance in {season} in data/results/performances.csv; "
                         "a set belongs to the team's performances that season, so add one there first")
    if len(found) > 1:
        raise SystemExit(f"{where}: {name!r} is more than one team that performed in {season} "
                         f"({', '.join(sorted(ctx.team_names[t] for t in found))}); use the team's full name")
    team_id = found.pop()
    ctx.remember_alias(name, team_id)
    return team_id


def load_sets(ctx: Ctx, songs: Songs, chosen: dict[int, tuple[str, str]]):
    """set_items.csv, then each performance's set. `chosen`: performance id -> (its set column, data_ref)."""
    performances = ctx.db.execute(
        "SELECT p.id, p.team_id, e.season FROM performance p JOIN event e ON e.id = p.event_id").fetchall()
    performing: dict[str, set[int]] = defaultdict(set)
    for _, team_id, season in performances:
        performing[season].add(team_id)

    sets: dict[tuple[int, str], dict[str, tuple[int, str]]] = defaultdict(dict)   # (team, season) -> label key -> (id, ref)
    labels: dict[int, str] = {}
    positions: dict[tuple[int, int], str] = {}      # (set, position) -> data_ref
    data = read_csv("results/set_items.csv")
    for where, row in zip(ids.refs("results/set_items.csv", data), data):
        season, _ = csv_season(row["season"], where)
        if season is None:
            raise SystemExit(f"{where}: season is blank")
        if not row["team"]:
            raise SystemExit(f"{where}: team is blank")
        team_id = set_team(ctx, row["team"], season, performing, where)
        label = squash(row.get("set") or "")
        if label.casefold() == NONE:
            raise SystemExit(f"{where}: '{NONE}' is for the set column of performances.csv (a performance with "
                             "none of the team's sets); give this set another label")
        if label.casefold() not in sets[(team_id, season)]:
            set_id = ctx.db.execute("INSERT INTO team_set (team_id, season, label) VALUES (?, ?, ?)",
                                    (team_id, season, label)).lastrowid
            sets[(team_id, season)][label.casefold()] = (set_id, where)
            labels[set_id] = label
        set_id = sets[(team_id, season)][label.casefold()][0]
        position = row.get("position") or ""
        if position and (not position.isdigit() or int(position) < 1):
            raise SystemExit(f"{where}: position should be a whole number (1 = first in the set), "
                             "or blank if it isn't known")
        if position and (set_id, int(position)) in positions:
            raise SystemExit(f"{where}: position {position} is already {positions[(set_id, int(position))]} in "
                             "this set; two pieces can't share a place")
        if position:
            positions[(set_id, int(position))] = where
        song_ids = [songs.find(s, where) for s in names(row.get("songs"))]
        title = squash(row.get("title") or "") or None
        if not song_ids and not title:
            raise SystemExit(f"{where}: give its songs, or a title for a piece with no songs (an intro, a skit)")
        item_id = ctx.db.execute(
            "INSERT INTO set_item (id, set_id, position, title, notes, data_ref) VALUES (?, ?, ?, ?, ?, ?)",
            (int(row["id"]), set_id, int(position) if position else None, title, row.get("notes") or None,
             where)).lastrowid
        for n, song_id in enumerate(song_ids, start=1):
            ctx.db.execute("INSERT INTO set_item_song (set_item_id, position, song_id) VALUES (?, ?, ?)",
                           (item_id, n, song_id))
        for name in names(row.get("arrangers")):
            ctx.db.execute("INSERT OR IGNORE INTO set_item_arranger (set_item_id, person_id) VALUES (?, ?)",
                           (item_id, ctx.person(name)))
        cite(ctx, "set_item", item_id, row, where)

    used = set()
    for perf_id, team_id, season in performances:
        have = sets.get((team_id, season), {})
        label, where = chosen.get(perf_id, ("", ""))
        if label.casefold() == NONE:
            continue
        if label:
            if label.casefold() not in have:
                listed = ", ".join(f"'{labels[s]}'" if labels[s] else "the unlabelled one" for s, _ in have.values())
                raise SystemExit(f"{where}: set {label!r} isn't one of {ctx.team_names[team_id]}'s {season} sets in "
                                 f"data/results/set_items.csv ({listed or 'it has none'})")
            set_id = have[label.casefold()][0]
        elif "" in have:
            set_id = have[""][0]
        elif len(have) == 1:
            set_id = next(iter(have.values()))[0]
        elif have:
            raise SystemExit(f"{where}: {ctx.team_names[team_id]} has {len(have)} sets in {season} "
                             f"({', '.join(repr(labels[s]) for s, _ in have.values())}) and none is unlabelled; "
                             "say which this was in the set column")
        else:
            continue
        ctx.db.execute("UPDATE performance SET set_id = ? WHERE id = ?", (set_id, perf_id))
        used.add(set_id)
    for (team_id, season), have in sets.items():
        for set_id, where in have.values():
            if set_id not in used:
                ctx.issue(where, "warning", "set_unused",
                          f"{ctx.team_names[team_id]} {season}: no performance has the set {labels[set_id]!r}; "
                          "name it in the set column of the performances.csv rows that performed it.")


def link_awards(ctx: Ctx):
    """Link each award with a song to the piece of its performance's set that has the song."""
    keys: dict[int, set[str]] = defaultdict(set)        # piece -> its title and its songs' titles and aliases
    by_set: dict[int, list[int]] = defaultdict(list)
    for item_id, set_id, title in ctx.db.execute("SELECT id, set_id, title FROM set_item"):
        by_set[set_id].append(item_id)
        if title:
            keys[item_id].add(key(title))
    for item_id, title in ctx.db.execute(
            "SELECT sis.set_item_id, s.title FROM set_item_song sis JOIN song s ON s.id = sis.song_id"
            " UNION SELECT sis.set_item_id, sa.alias FROM set_item_song sis JOIN song_alias sa"
            " ON sa.song_id = sis.song_id"):
        keys[item_id].add(key(title))

    def has(item_id: int, part: str) -> bool:
        m = BY_WHOM.match(part)                         # "Kabira (Pritam)": the title is enough here
        return key(part) in keys[item_id] or bool(m and key(m[1]) in keys[item_id])

    for award_id, song, set_id, team, event, season, ref in ctx.db.execute(
            "SELECT a.id, a.song_title, p.set_id, t.name, e.name, e.season, a.data_ref FROM award a"
            " JOIN performance p ON p.id = a.performance_id JOIN team t ON t.id = p.team_id"
            " JOIN event e ON e.id = p.event_id WHERE a.song_title IS NOT NULL ORDER BY a.id").fetchall():
        if set_id is None:
            ctx.issue(ref, "info", "award_song_unlinked",
                      f"{team} at {event}: no set is recorded for this performance, so the award's song {song!r} "
                      "isn't linked to it (`python -m sacaa.sets_from_awards` adds the songs awards name).")
            continue
        parts = split_songs(song)
        found = [i for i in by_set[set_id] if key(song) in keys[i] or all(has(i, p) for p in parts)]
        if len(found) == 1:
            ctx.db.execute("UPDATE award SET set_item_id = ? WHERE id = ?", (found[0], award_id))
        elif not found:
            ctx.issue(ref, "info", "award_song_unlinked",
                      f"{team} at {event}: the award's song {song!r} isn't in the team's {season} set "
                      "(data/results/set_items.csv); add it there, or check how one or the other spells it.")
        else:
            ctx.issue(ref, "info", "award_song_unlinked",
                      f"{team} at {event}: the award's song {song!r} is in more than one piece of the team's "
                      f"{season} set (data/results/set_items.csv ids {', '.join(map(str, found))}).")
