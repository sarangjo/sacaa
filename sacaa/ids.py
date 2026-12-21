"""Row ids in the data files that hold one fact per row.

Every row of these files has an `id`: a whole number, unique within its file. Other
records point at a row by its id ("data/results/awards.csv id 41"), so the pointer
stays right when rows are added, deleted or sorted. In the database, a performance,
award, link, set item or song has its row's id as its own.

A new row gets one more than the largest id in its file. Rows can be in any order,
and a deleted row leaves a gap, which is fine: an id in the middle is never given to
another row, so nothing that pointed at the deleted row ends up at the wrong one.

Adding rows by hand, leave id blank and number them afterwards:

    uv run python -m sacaa.ids fill    # number the rows whose id is blank
    uv run python -m sacaa.ids gaps    # list the ids missing between 1 and the largest
"""

from __future__ import annotations

import argparse
import csv
import io
import sys
from dataclasses import dataclass
from pathlib import Path

FILES = ("results/events.csv", "results/performances.csv", "results/awards.csv", "results/links.csv",
         "results/set_items.csv", "event_designations.csv", "songs.csv")
FILL = "uv run python -m sacaa.ids fill"


def parse(value: str | None) -> int | None:
    """An id as written: a whole number from 1, with no leading zeros. None if it isn't one."""
    value = (value or "").strip()
    return int(value) if value.isdigit() and not value.startswith("0") else None


def refs(rel: str, rows: list[dict[str, str]]) -> list[str]:
    """Each row's data_ref ("data/results/awards.csv id 41"), checking that every row has an
    id and that no two share one. `rows` are as build.read_csv returns them, in file order."""
    if rows and "id" not in rows[0]:
        raise SystemExit(f"data/{rel} has no id column; it should be the first column")
    seen: dict[int, int] = {}       # id -> line
    out = []
    for n, row in enumerate(rows, start=2):
        if not row["id"]:
            raise SystemExit(f"data/{rel} line {n}: id is blank; run `{FILL}` to number new rows")
        if (i := parse(row["id"])) is None:
            raise SystemExit(f"data/{rel} line {n}: id {row['id']!r} should be a whole number (1, 2, 3, ...)")
        if i in seen:
            raise SystemExit(f"data/{rel} line {n}: id {i} is also the id on line {seen[i]}; blank the id "
                             f"of the row that's new and run `{FILL}`")
        seen[i] = n
        out.append(f"data/{rel} id {i}")
    return out


# ---------------------------------------------------------------- rows with their exact text


@dataclass
class Record:
    line: int                   # as the build counts them: the header is line 1
    values: dict[str, str]
    text: str                   # exactly as written in the file

    @property
    def id(self) -> int | None:
        return parse(self.values.get("id"))


def text(values: list[str]) -> str:
    """One CSV row, written the way the editor writes rows."""
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerow(values)
    return out.getvalue()


def raw_records(path: Path) -> tuple[list[str], str, list[Record]]:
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
        chunk = "".join(consumed)
        consumed.clear()
        if header is None:
            header, header_text = values, chunk
        elif not values:
            if records:
                records[-1].text += chunk
            else:
                header_text += chunk
        else:
            records.append(Record(len(records) + 2, dict(zip(header, values)), chunk))
    return header or [], header_text, records


def find(path: Path, row_id: int) -> Record | None:
    """The row with this id."""
    return next((r for r in raw_records(path)[2] if r.id == row_id), None)


def write(path: Path, header_text: str, texts: list[str]) -> None:
    out = [header_text]
    for t in texts:
        if not out[-1].endswith("\n"):
            out[-1] += "\n"
        out.append(t)
    path.write_text("".join(out), encoding="utf-8")


def rewrite(path: Path, changes: dict[int, dict[str, str] | None]) -> None:
    """Replace (a dict of new values) or delete (None) rows by id. The header and every
    other row keep their exact text."""
    header, header_text, records = raw_records(path)
    texts = []
    for rec in records:
        if rec.id not in changes:
            texts.append(rec.text)
        elif (new := changes[rec.id]) is not None:
            row = {**rec.values, **new}
            texts.append(text([row.get(c, "").strip() for c in header]))
    write(path, header_text, texts)


def next_id(records: list[Record]) -> int:
    return max((r.id or 0 for r in records), default=0) + 1


def append(path: Path, row: dict[str, str]) -> int:
    """Append a row, in the file's column order, with the next id. Returns the id."""
    header, _, records = raw_records(path)
    row_id = next_id(records)
    content = path.read_text(encoding="utf-8")
    with open(path, "a", newline="", encoding="utf-8") as f:
        if content and not content.endswith("\n"):
            f.write("\n")
        f.write(text([str(row_id) if c == "id" else row.get(c, "").strip() for c in header]))
    return row_id


# ---------------------------------------------------------------- the commands


def _locked(path: Path) -> bool:
    """Whether LibreOffice has the file open (it would write its own copy back over ours)."""
    return (path.parent / f".~lock.{path.name}#").exists()


def fill(data: Path) -> list[str]:
    """Number every row whose id is blank, in file order, from one more than the file's
    largest id. Returns what was done, one line per file changed."""
    done = []
    for rel in FILES:
        path = data / rel
        header, header_text, records = raw_records(path)
        blank = [r for r in records if not r.values.get("id", "").strip()]
        if not blank:
            continue
        if _locked(path):
            raise SystemExit(f"data/{rel} is open in LibreOffice; close it and run this again")
        start = next_id(records)
        for i, rec in enumerate(blank, start):
            rec.text = text([str(i) if c == "id" else rec.values.get(c, "") for c in header])
        write(path, header_text, [r.text for r in records])
        last = start + len(blank) - 1
        done.append(f"data/{rel}: numbered {len(blank)} row{'s' if len(blank) > 1 else ''} "
                    f"(id {start}{f'–{last}' if last > start else ''})")
    return done


def _spans(numbers: list[int]) -> str:
    """[3, 7, 8, 9] -> '3, 7–9'"""
    out: list[list[int]] = []
    for n in numbers:
        if out and n == out[-1][1] + 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in out)


def gaps(data: Path) -> dict[str, list[int]]:
    """The ids missing between 1 and each file's largest id."""
    out = {}
    for rel in FILES:
        used = {r.id for r in raw_records(data / rel)[2]} - {None}
        out[rel] = sorted(set(range(1, max(used, default=0) + 1)) - used)
    return out


def main(argv: list[str] | None = None) -> int:
    from .build import DATA

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("fill", help="number the rows whose id is blank")
    sub.add_parser("gaps", help="list the ids missing between 1 and each file's largest (exits 1 if any are)")
    args = ap.parse_args(argv)
    if args.command == "fill":
        print("\n".join(fill(DATA)) or "Every row has an id.")
        return 0
    found = gaps(DATA)
    for rel, missing in found.items():
        print(f"data/{rel}: " + (f"{len(missing)} missing: {_spans(missing)}" if missing else "no gaps"))
    return 1 if any(found.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
