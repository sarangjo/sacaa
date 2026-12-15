"""Row ids (sacaa/ids.py): the build's checks, and the fill and gaps commands."""

import pytest

import sacaa.build as b
from sacaa import ids


def awards_csv(data):
    return data / "results" / "awards.csv"


def set_id(path, old: str, new: str):
    """Change the id of the row whose id is `old`."""
    lines = path.read_text().splitlines(keepends=True)
    i = next(i for i, line in enumerate(lines) if line.startswith(f"{old},"))
    lines[i] = new + lines[i][len(old):]
    path.write_text("".join(lines))


@pytest.mark.parametrize("new, message", [
    ("", r"awards.csv line 3: id is blank; run `uv run python -m sacaa.ids fill`"),
    ("x", r"awards.csv line 3: id 'x' should be a whole number"),
    ("02", r"awards.csv line 3: id '02' should be a whole number"),
    ("1", r"awards.csv line 3: id 1 is also the id on line 2; blank the id of the row that's new"),
])
def test_bad_ids_stop_the_build(data, new, message):
    set_id(awards_csv(data), "2", new)
    with pytest.raises(SystemExit, match=message):
        b.build(data.parent / "t.db", data.parent)


def test_an_id_column_is_needed(data):
    path = data / "event_designations.csv"
    path.write_text("competition,season,circuit_manager,designation,notes\nJeena,2018-19,ASA,Bid,\n")
    with pytest.raises(SystemExit, match="data/event_designations.csv has no id column"):
        b.build(data.parent / "t.db", data.parent)


def test_fill_numbers_blank_ids_from_the_largest(data):
    path = awards_csv(data)
    set_id(path, "5", "")
    set_id(path, "279", "300")            # the largest, so new rows start after it
    path.write_text(path.read_text() + ',Jeena,2017-18,Outstanding Male Solo,,TAMU Swaram,,"a, b",,,\n')
    before = path.read_text().splitlines()
    assert ids.fill(data) == ["data/results/awards.csv: numbered 2 rows (id 301–302)"]
    after = path.read_text().splitlines()
    assert after[5].startswith("301,Jeena,") and after[-1].startswith('302,Jeena,2017-18,Outstanding Male Solo,')
    assert after[-1].endswith(',"a, b",,,')
    # No other line touched.
    assert [x for i, x in enumerate(after) if i not in (5, len(after) - 1)] == \
        [x for i, x in enumerate(before) if i not in (5, len(before) - 1)]
    b.build(data.parent / "t.db", data.parent)
    assert ids.fill(data) == []


def test_fill_leaves_a_file_open_in_libreoffice_alone(data):
    path = awards_csv(data)
    set_id(path, "5", "")
    (path.parent / ".~lock.awards.csv#").write_text("")
    before = path.read_text()
    with pytest.raises(SystemExit, match="data/results/awards.csv is open in LibreOffice"):
        ids.fill(data)
    assert path.read_text() == before


def test_gaps(data, monkeypatch, capsys):
    monkeypatch.setattr(b, "DATA", data)
    assert ids.main(["gaps"]) == 1                      # links.csv: 12 and 14 moved into events.csv
    assert "data/results/awards.csv: no gaps" in capsys.readouterr().out
    path = awards_csv(data)
    for old, new in (("3", ""), ("7", ""), ("8", ""), ("9", ""), ("279", "")):
        set_id(path, old, new)
    path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                            if not line.startswith(",")))      # the rows are deleted
    assert ids.gaps(data)["results/awards.csv"] == [3, 7, 8, 9]      # the largest id is now 278
    assert ids.main(["gaps"]) == 1
    out = capsys.readouterr().out
    assert "data/results/awards.csv: 4 missing: 3, 7–9" in out
    assert "data/results/performances.csv: no gaps" in out
