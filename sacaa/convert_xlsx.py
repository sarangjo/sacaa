"""One-off: convert 'ASA Competition Results.xlsx' into data/results/*.csv.

After this, the CSVs are the source of truth and the spreadsheet can be retired.
It refuses to overwrite existing results CSVs (which may have been edited since)
unless --force is given.

    uv run python -m sacaa.convert_xlsx
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
from pathlib import Path

import openpyxl

from . import build, xlsx_legacy

DEFAULT_XLSX = build.ROOT / "ASA Competition Results.xlsx"
# Every row cites the spreadsheet as its secondary source; primary sources ('source') start blank.
# These are the files as first converted: awards.csv's video_url column was later moved to
# performances.csv by hand, and every awarded team given a performances.csv row; its
# award_as_printed column (the award's name as the spreadsheet printed it) was later dropped,
# so it isn't written. events.csv's location column was later split by hand into venue and
# address (its column order then changed too). Each file also starts with an id column (see sacaa/ids.py), numbering
# the rows from 1.
FILES = {
    "events.csv": ["competition", "season", "date", "location", "format", "status", "video_url",
                   "notes", "source", "secondary_source"],
    "performances.csv": ["competition", "season", "placement", "team", "video_url", "notes",
                         "source", "secondary_source"],
    "awards.csv": ["competition", "season", "category", "people", "team",
                   "whole_team", "song", "video_url", "notes", "source", "secondary_source"],
    "links.csv": ["competition", "season", "team", "kind", "url", "notes", "secondary_source"],
}
SPREADSHEET_KEY = "asa-xlsx"   # its entry in data/sources.csv
EVENT_ORDER = "c.id, e.season, e.id"


def convert(xlsx: Path, out: Path, force: bool = False) -> sqlite3.Connection:
    existing = [f for f in FILES if (out / f).exists()]
    if existing and not force:
        raise SystemExit(f"{out} already has {', '.join(existing)}; these may have been edited since the "
                         "conversion. Re-run with --force to overwrite them.")
    db = sqlite3.connect(":memory:")
    ctx = build.setup(db)
    # The spreadsheet's awards, as it had them: by event, team optional, with a video.
    # (The database's award table now belongs to a performance; see schema.sql.)
    db.executescript("""
        DROP TABLE award;
        CREATE TABLE award (id INTEGER PRIMARY KEY, event_id INTEGER, category_id INTEGER, label TEXT,
            team_id INTEGER, performance_id INTEGER, song_title TEXT, video_url TEXT, raw_text TEXT,
            needs_review INTEGER, notes TEXT, data_ref TEXT);""")
    xlsx_legacy.import_workbook(ctx, openpyxl.load_workbook(xlsx))

    # (primary source, secondary source) for a row taken from spreadsheet cell `ref`
    origin = lambda ref: ["", f"{SPREADSHEET_KEY} {ref}" if ref else ""]
    v = lambda x: "" if x is None else x
    key_cols = "c.name, e.season"

    events = [[c, s, v(d), v(loc), "", st, v(url), v(notes), *origin(ref)]
              for c, s, d, loc, st, url, notes, ref in db.execute(
                  f"SELECT {key_cols}, e.date, e.address, e.status, e.livestream, e.notes, e.data_ref"
                  f" FROM event e JOIN competition c ON c.id = e.competition_id ORDER BY {EVENT_ORDER}")]
    placements = [[c, s, p, t, v(url), v(notes), *origin(ref)]
                  for c, s, p, t, url, notes, ref in db.execute(
                      f"SELECT {key_cols}, p.placement, t.name, p.video_url, p.notes, p.data_ref"
                      " FROM performance p JOIN event e ON e.id = p.event_id"
                      " JOIN competition c ON c.id = e.competition_id JOIN team t ON t.id = p.team_id"
                      f" WHERE p.placement IS NOT NULL ORDER BY {EVENT_ORDER}, p.placement, p.id")]
    awards = []
    for award_id, c, s, cat, t, song, url, notes, ref in db.execute(
            f"SELECT a.id, {key_cols}, ac.name, t.name, a.song_title, a.video_url, a.notes, a.data_ref"
            " FROM award a JOIN event e ON e.id = a.event_id JOIN competition c ON c.id = e.competition_id"
            " JOIN award_category ac ON ac.id = a.category_id LEFT JOIN team t ON t.id = a.team_id"
            f" ORDER BY {EVENT_ORDER}, a.id"):
        people = "; ".join(n for n, in db.execute(
            "SELECT p.name FROM award_person ap JOIN person p ON p.id = ap.person_id"
            " WHERE ap.award_id = ? ORDER BY ap.rowid", (award_id,)))
        awards.append([c, s, cat, people, v(t), "", v(song), v(url),
                       v(notes), *origin(ref)])
    links = [[c, s, v(t), kind, url, v(notes), origin(ref)[1]]
             for c, s, t, kind, url, notes, ref in db.execute(
                 f"SELECT {key_cols}, t.name, l.kind, l.url, l.notes, l.data_ref FROM link l"
                 " JOIN event e ON e.id = l.event_id JOIN competition c ON c.id = e.competition_id"
                 f" LEFT JOIN team t ON t.id = l.team_id ORDER BY {EVENT_ORDER}, l.id")]

    out.mkdir(parents=True, exist_ok=True)
    for (name, columns), data in zip(FILES.items(), (events, placements, awards, links)):
        with open(out / name, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f, lineterminator="\n")
            w.writerow(["id", *columns])
            w.writerows([n, *row] for n, row in enumerate(data, 1))
        print(f"{name:>15}: {len(data)} rows")
    return db


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--xlsx", type=Path, default=DEFAULT_XLSX)
    ap.add_argument("--out", type=Path, default=None, help="default: data/results")
    ap.add_argument("--force", action="store_true", help="overwrite existing results CSVs")
    args = ap.parse_args()
    db = convert(args.xlsx, args.out or build.DATA / "results", args.force)
    print("\nWhat the spreadsheet parser skipped or flagged (not carried into the CSVs):")
    for sev, kind, ref, msg in db.execute(
            "SELECT severity, kind, data_ref, message FROM import_issue"
            " WHERE kind NOT IN ('season_inferred', 'no_results') ORDER BY id"):
        print(f"  [{sev}] {kind} {ref or ''}: {msg}")


if __name__ == "__main__":
    from sacaa.convert_xlsx import main as _main  # one module copy, as in sacaa.build
    _main()
