"""Fill in the teams' sets from their awards.

An award with a song (a solo, an arrangement) says the team sang that song that season, so
it belongs in the team's set. This adds a piece to the team's main set for each award song
that isn't there yet, and a row to data/songs.csv for each song that isn't there yet (its
title only; artists and the rest are for later).

    uv run python -m sacaa.sets_from_awards            # show what it would add
    uv run python -m sacaa.sets_from_awards --write    # add it, and rebuild

- An award's song can be a mashup: "Alive x Maahi Ve" or "Channa Mereya/Kabira" is one
  piece of two songs.
- Awards about the same piece in a season are one piece: at two competitions, in another
  order ("All For Us x Ae Dil Hai Mushkil"), or a solo naming one song of an arranged
  mashup. Mashups are read first, so a lone song goes into the mashup that has it.
- The piece's place in the set isn't known, so its position is blank. Its sources are the
  awards' sources (those that back the whole award or its song), and an Outstanding
  Arrangement award's people are its arrangers.
- Song titles are spelled many ways. Two titles that look alike ("Silsila Ye Chahat Ka",
  "Silsila Ye Chaahat") are listed as possibly the same song, to merge by hand: delete one
  row from songs.csv and add its title to the other's aliases (set_items.csv can stay).
- Pieces already in set_items.csv are left as they are: an award whose songs are all in
  one of the team's pieces that season adds nothing. One that only partly matches a piece
  there is listed to check by hand, as is a team whose only sets that season are labelled.

It reads the database, so it builds first. Running it again adds only what's new.
"""

from __future__ import annotations

import argparse
import difflib
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import build as b
from . import ids
from .sets import song_index, split_songs

SONGS = "songs.csv"
SET_ITEMS = "results/set_items.csv"
ARRANGEMENT = "Outstanding Arrangement"
def citations(*cells: str) -> list[str]:
    """An award's citations, for its piece. One naming the award's columns backs the piece
    if it names the song ("results-post [song]"), and is copied without them; one naming
    only others (people, category) doesn't."""
    out = []
    for c in (c.strip() for cell in cells for c in (cell or "").split(";")):
        if m := b.CITED_FIELDS.search(c):
            if "song" not in {f.strip() for f in m.group(1).split(",")}:
                continue
            c = c[:m.start()].strip()
        if c:
            out.append(c)
    return out


@dataclass
class Piece:
    songs: list[str]                                    # as written, in order
    existing: bool = False                              # already in set_items.csv
    sources: list[str] = field(default_factory=list)
    secondary: list[str] = field(default_factory=list)
    arrangers: list[str] = field(default_factory=list)
    awards: list[str] = field(default_factory=list)     # "Outstanding Arrangement at Jeena 2017-18"

    @property
    def keys(self) -> set[str]:
        return {b.key(s) for s in self.songs}


@dataclass
class Plan:
    pieces: dict[tuple[str, str], list[Piece]]          # (team, season) -> its new pieces
    songs: list[str]                                    # new songs.csv titles
    check: list[str]                                    # what to look at by hand
    alike: list[tuple[str, str]] = field(default_factory=list)   # titles that may be one song


def _squashed(title: str) -> str:
    return b.key(title).replace(" ", "")


def look_alike(titles: list[str]) -> list[tuple[str, str]]:
    """Pairs of titles that may be one song spelled two ways: close spellings, or one inside the
    other ("Bhare Naina", "Sapnon Se Bhare Naina")."""
    out = []
    for i, a in enumerate(titles):
        for c in titles[i + 1:]:
            x, y = _squashed(a), _squashed(c)
            if min(len(x), len(y)) >= 5 and (x in y or y in x or difflib.SequenceMatcher(None, x, y).ratio() >= 0.85):
                out.append((a, c))
    return out


def plan(db: sqlite3.Connection) -> Plan:
    award_rows = {r.id: r.values for r in ids.raw_records(b.DATA / "results" / "awards.csv")[2]}
    awards = db.execute(
        "SELECT a.id, a.song_title, ac.name, t.name, e.season, e.name,"
        " (SELECT group_concat(pe.name, '; ') FROM award_person ap JOIN person pe ON pe.id = ap.person_id"
        "   WHERE ap.award_id = a.id) FROM award a JOIN award_category ac ON ac.id = a.category_id"
        " JOIN performance p ON p.id = a.performance_id JOIN team t ON t.id = p.team_id"
        " JOIN event e ON e.id = p.event_id WHERE a.song_title IS NOT NULL").fetchall()
    # Mashups first, so a solo naming one of its songs joins it; arrangements before solos.
    awards.sort(key=lambda a: (a[4], a[3], -len(split_songs(a[1])), a[2] != ARRANGEMENT, a[0]))

    existing: dict[tuple[str, str], list[Piece]] = defaultdict(list)
    for team, season, item_id in db.execute(
            "SELECT t.name, ts.season, si.id FROM set_item si JOIN team_set ts ON ts.id = si.set_id"
            " JOIN team t ON t.id = ts.team_id"):
        titles = [s for s, in db.execute(
            "SELECT s.title FROM set_item_song sis JOIN song s ON s.id = sis.song_id WHERE sis.set_item_id = ?"
            " UNION SELECT sa.alias FROM set_item_song sis JOIN song_alias sa ON sa.song_id = sis.song_id"
            " WHERE sis.set_item_id = ?", (item_id, item_id))]
        existing[(team, season)].append(Piece(titles, existing=True))
    labelled_only = {(t, s) for t, s in db.execute(
        "SELECT t.name, ts.season FROM team_set ts JOIN team t ON t.id = ts.team_id"
        " GROUP BY ts.team_id, ts.season HAVING min(ts.label) != ''")}

    pieces: dict[tuple[str, str], list[Piece]] = defaultdict(list)
    check = []
    for award_id, song, category, team, season, event, people in awards:
        songs = split_songs(song)
        if not songs:
            continue
        keys = {b.key(s) for s in songs}
        where = f"{category} at {event} (data/results/awards.csv id {award_id})"
        if (team, season) in labelled_only:
            check.append(f"{team} {season}: only labelled sets, so {song!r} ({where}) wasn't added")
            continue
        if any(keys <= p.keys for p in existing[(team, season)]):
            continue
        if any(keys & p.keys for p in existing[(team, season)]):
            check.append(f"{team} {season}: {song!r} ({where}) partly matches a piece already in "
                         f"data/{SET_ITEMS}; add or fix it by hand")
            continue
        piece = next((p for p in pieces[(team, season)] if keys <= p.keys), None)
        if piece is None:
            piece = Piece(songs)
            pieces[(team, season)].append(piece)
        row = award_rows.get(award_id, {})
        piece.sources += [c for c in citations(row.get("source", "")) if c not in piece.sources]
        piece.secondary += [c for c in citations(row.get("secondary_source", "")) if c not in piece.secondary]
        if category == ARRANGEMENT and people:
            piece.arrangers += [n for n in people.split("; ") if n not in piece.arrangers]
        piece.awards.append(f"{category} at {event}")

    index = song_index()
    new_songs: dict[str, str] = {}
    for team_pieces in pieces.values():
        for p in team_pieces:
            for s in p.songs:
                if not index.known(s):
                    new_songs.setdefault(b.key(s), s)
    known = [r["title"] for r in b.read_csv(SONGS) if r.get("title")]
    alike = [pair for pair in look_alike(known + list(new_songs.values()))
             if pair[0] in new_songs.values() or pair[1] in new_songs.values()]
    return Plan(dict(pieces), list(new_songs.values()), check, alike)


def rows(p: Plan) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """The songs.csv rows and set_items.csv rows to add."""
    songs = [{"title": t} for t in p.songs]
    items = [{"team": team, "season": season, "set": "", "position": "", "title": "",
              "songs": "; ".join(piece.songs), "arrangers": "; ".join(piece.arrangers), "notes": "",
              "source": "; ".join(piece.sources), "secondary_source": "; ".join(piece.secondary)}
             for (team, season), team_pieces in sorted(p.pieces.items()) for piece in team_pieces]
    return songs, items


def write(p: Plan, db_path: Path, reports: Path) -> tuple[list[int], list[int]]:
    """Append the rows and rebuild; if the build rejects them, put both files back and stop."""
    songs, items = rows(p)
    paths = [b.DATA / SONGS, b.DATA / SET_ITEMS]
    for path in paths:
        if (path.parent / f".~lock.{path.name}#").exists():
            raise SystemExit(f"data/{path.relative_to(b.DATA)} is open in LibreOffice; close it there and try again")
    originals = {path: path.read_text(encoding="utf-8") for path in paths}
    song_ids = [ids.append(paths[0], r) for r in songs]
    item_ids = [ids.append(paths[1], r) for r in items]
    try:
        b.build(db_path, reports)
    except BaseException:
        for path, text in originals.items():
            path.write_text(text, encoding="utf-8")
        raise
    return song_ids, item_ids


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--write", action="store_true", help="add the songs and pieces to the CSVs, and rebuild")
    args = ap.parse_args(argv)
    b.build(b.DEFAULT_DB, b.DEFAULT_REPORTS)
    with sqlite3.connect(b.DEFAULT_DB) as db:
        p = plan(db)
    n = sum(len(v) for v in p.pieces.values())
    for (team, season), team_pieces in sorted(p.pieces.items()):
        print(f"{team} {season}")
        for piece in team_pieces:
            arr = f"  (arr. {', '.join(piece.arrangers)})" if piece.arrangers else ""
            print(f"  - {' / '.join(piece.songs)}{arr}  <- {'; '.join(piece.awards)}")
    print(f"\n{n} piece{'s' if n != 1 else ''} for {len(p.pieces)} team season{'s' if len(p.pieces) != 1 else ''}, "
          f"{len(p.songs)} new song{'s' if len(p.songs) != 1 else ''}.")
    for line in p.check:
        print(f"check: {line}")
    for a, c in p.alike:
        print(f"maybe the same song: {a!r} and {c!r}")
    if not args.write:
        if n:
            print("Nothing written; run again with --write to add them.")
        return
    if not n:
        return
    song_ids, item_ids = write(p, b.DEFAULT_DB, b.DEFAULT_REPORTS)
    if song_ids:
        print(f"Added data/{SONGS} ids {song_ids[0]}–{song_ids[-1]}.")
    print(f"Added data/{SET_ITEMS} ids {item_ids[0]}–{item_ids[-1]}, and rebuilt.")


if __name__ == "__main__":
    main()
