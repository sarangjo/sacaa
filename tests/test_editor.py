"""The editor: its changes to the CSVs (sacaa/edits.py) and its pages (sacaa/editor.py)."""

import datetime as dt
import re
import sqlite3
from pathlib import Path

import pytest

import sacaa.build as b
from sacaa import editor, edits, ids

ROOT = Path(__file__).parent.parent


def next_id(path):
    return ids.next_id(ids.raw_records(path)[2])


def add_text(path, row: str) -> int:
    """Append a row by hand ("Jeena,2017-18,..."), with the next id. Returns the id."""
    row_id = next_id(path)
    path.write_text(path.read_text() + f"{row_id},{row}\n")
    return row_id


def performances(db_path, event="Jeena 2017-18"):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT result, team FROM event_results WHERE event = ? AND section != 'award'",
                          (event,)).fetchall()


def test_show_order_in_the_editor(data, client):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    row_id = next_id(csv_path)
    edits.add_row("performances", "Jeena", "2017-18", {"placement": "", "show_order": "4", "team": "UH Dhun"},
                   db_path, report)
    assert csv_path.read_text().endswith(f"\n{row_id},Jeena,2017-18,,4,UH Dhun,,,,,,,\n")
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT show_order FROM performance WHERE id = ?", (row_id,)).fetchone() == (4,)
    form = lambda page: re.search(r'<form[^>]*>(?:(?!</form>).)*name="form" value="performances".*?</form>',
                                  page, re.DOTALL).group(0)
    # Once an event has some show order, the next slot is filled in; otherwise it's left blank.
    jeena = client.get("/competitions/jeena/2017-18").text
    assert 'name="show_order" class="num" value="5"' in form(jeena)
    # The teams: with a slot first, in running order, then the rest by place; the awards in a table of their own.
    table = lambda name: [[re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.DOTALL)]
                          for tr in re.search(rf'<table class="list {name}">.*?</table>', jeena, re.DOTALL)
                          .group(0).split("<tr>")[2:]]
    assert [(r[0], r[2]) for r in table("teams")] == [
        ("competed", "UH Dhun"), ("1st", "CWRU Dhamakapella"), ("2nd", "TAMU Swaram"), ("3rd", "UMiami Tufaan")]
    assert table("awards") and all(r[0].startswith("Outstanding") for r in table("awards"))
    # Each row's sources, as written, linked: a key to its page here, a URL to itself.
    assert table("teams")[1][5:7] == ["", "asa-xlsx Jeena!B2"]
    assert '<a href="/sources/asa-xlsx">asa-xlsx</a> <span class="meta">Jeena!B2</span>' in jeena
    other = client.get("/competitions/jeena/2018-19").text
    assert 'name="show_order" class="num" value=""' in form(other)


def test_editing_every_place_and_slot_at_once(data, client):
    db_path = data.parent / "t.db"
    csv_path = data / "results" / "performances.csv"
    before = csv_path.read_text()
    url = "/competitions/jeena/2017-18"
    assert "?edit=order" in client.get(url).text and 'name="show_order-' not in client.get(url).text
    page = client.get(url + "?edit=order").text
    boxes = dict(re.findall(r'name="((?:placement|show_order|timestamp|version)-\d+)"\s+value="([^"]*)"', page))
    rows = {r.id: r for r in ids.raw_records(csv_path)[2]
            if (r.values["competition"], r.values["season"]) == ("Jeena", "2017-18")}
    assert {int(k.split("-")[1]) for k in boxes} == set(rows)
    assert all(boxes[f"placement-{n}"] == r.values["placement"] for n, r in rows.items())
    assert all(boxes[f"timestamp-{n}"] == "" for n in rows)        # Jeena 2017-18 has a livestream
    assert "Edit all places, slots and times" in client.get(url).text

    # Nothing typed: nothing written.
    r = client.post(url + "/order", data=boxes)
    assert r.status_code == 200 and "Nothing changed" in r.text and csv_path.read_text() == before

    # A slot for every team, and two places swapped: one save, only those lines rewritten.
    by_place = {r.values["placement"]: n for n, r in rows.items()}
    posted = dict(boxes) | {f"show_order-{n}": str(k) for k, n in enumerate(sorted(rows), 1)}
    posted[f"placement-{by_place['1']}"], posted[f"placement-{by_place['2']}"] = "2", "1"
    posted[f"timestamp-{by_place['3']}"] = "1:02:15"
    r = client.post(url + "/order", data=posted, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#teams")
    assert f"Saved the places, slots and times of {len(rows)} teams" in client.get(url).text
    with sqlite3.connect(db_path) as db:
        got = {n: db.execute("SELECT show_order FROM performance WHERE id = ?", (n,)).fetchone()[0] for n in rows}
        assert got == {n: k for k, n in enumerate(sorted(rows), 1)}
        assert db.execute("SELECT placement FROM performance WHERE id = ?", (by_place["1"],)).fetchone() == (2,)
        assert db.execute("SELECT timestamp, livestream_url FROM performance WHERE id = ?", (by_place["3"],)).fetchone() \
            == ("1:02:15", "https://www.youtube.com/watch?v=k7jCFx5c8BM&t=3735")
    changed = [a for a, b_ in zip(before.splitlines(), csv_path.read_text().splitlines()) if a != b_]
    assert len(changed) == len(rows)

    # The page as loaded before that save is out of date now: nothing is written, the typing is kept.
    stale = dict(boxes) | {f"show_order-{by_place['1']}": "9"}
    after = csv_path.read_text()
    r = client.post(url + "/order", data=stale)
    assert r.status_code == 400 and "changed since this page was loaded" in r.text
    assert f'name="show_order-{by_place["1"]}" value="9"' in r.text and csv_path.read_text() == after

    # A rejected build puts the file back and names the team, not a row id.
    fresh = dict(re.findall(r'name="((?:placement|show_order|timestamp|version)-\d+)"\s+value="([^"]*)"',
                            client.get(url + "?edit=order").text))
    team = rows[by_place["1"]].values["team"]
    r = client.post(url + "/order", data=fresh | {f"show_order-{by_place['1']}": "first"})
    assert r.status_code == 400 and team in r.text and csv_path.read_text() == after
    r = client.post(url + "/order", data=fresh | {f"timestamp-{by_place['1']}": "soon"})
    assert r.status_code == 400 and team in r.text and "timestamp" in r.text and csv_path.read_text() == after
    assert f'name="timestamp-{by_place["1"]}"\n      value="soon"' in r.text

    # A page with no time boxes (an event with no livestream) leaves the times as they are.
    fresh = {k: v for k, v in re.findall(r'name="((?:placement|show_order|version)-\d+)"\s+value="([^"]*)"',
                                          client.get(url + "?edit=order").text)}
    r = client.post(url + "/order", data=fresh | {f"show_order-{by_place['3']}": "7"}, follow_redirects=False)
    assert r.status_code == 303
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT show_order, timestamp FROM performance WHERE id = ?", (by_place["3"],)).fetchone() \
            == (7, "1:02:15")


def test_times_in_a_livestream_in_parts(data, client):
    """With the livestream in parts, the bulk edit's time boxes take the part and the time."""
    events = data / "results" / "events.csv"
    events.write_text(events.read_text().replace("https://www.youtube.com/watch?v=k7jCFx5c8BM,", ",", 1))   # Jeena 2017-18
    links = data / "results" / "links.csv"
    first_link = next_id(links)
    with links.open("a") as f:
        for n in (1, 2):
            f.write(f"{first_link + n - 1},Jeena,2017-18,,part,https://youtu.be/part{n}part{n}x,Part {n},\n")
    b.build(data.parent / "t.db", data.parent)
    url = "/competitions/jeena/2017-18"
    assert "Edit all places, slots and times" in client.get(url).text
    page = client.get(url + "?edit=order").text
    assert 'placeholder="Part 1 1:02:15"' in page and "name the part, as its link's notes do" in page
    boxes = dict(re.findall(r'name="((?:placement|show_order|timestamp|version)-\d+)"\s+value="([^"]*)"', page))
    first = min(int(k.split("-")[1]) for k in boxes)
    r = client.post(url + "/order", data=boxes | {f"timestamp-{first}": "Part 2 3:00"}, follow_redirects=False)
    assert r.status_code == 303
    with sqlite3.connect(data.parent / "t.db") as db:
        assert db.execute("SELECT livestream_part, livestream_url FROM performance WHERE id = ?", (first,)).fetchone() \
            == ("Part 2", "https://youtu.be/part2part2x?t=180")
    assert "livestream Part 2 at 3:00" in client.get(url).text


def test_team_suggestions_are_the_events_circuit(data, client):
    """The team box only suggests teams (and aliases) the build would accept for this event."""
    teams = data / "teams.csv"
    teams.write_text(teams.read_text() + "UTD Natya,Classical,UTD,Natya,\n")
    b.build(data.parent / "t.db", data.parent)
    perf = next(r.id for r in ids.raw_records(data / "results" / "performances.csv")[2]
                if (r.values["competition"], r.values["season"]) == ("Jeena", "2017-18"))
    for url in ("/competitions/jeena/2017-18", f"/competitions/jeena/2017-18/performances/{perf}"):
        page = client.get(url).text
        suggested = re.findall(r'<option value="([^"]*)">', re.search(r'<datalist id="teams">(.*?)</datalist>',
                                                                       page, re.DOTALL).group(1))
        assert "BU Suno" in suggested and "CWRU Dhamakapella" in suggested
        assert "UTD Natya" not in suggested and "Natya" not in suggested


def test_add_and_undo(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    original = csv_path.read_bytes()
    row_id = next_id(csv_path)

    change = edits.add_row("performances", "Jeena", "2017-18",
                            {"placement": "4", "team": "Dhun A Cappella", "notes": "a, b", "ignored": "x"},
                            db_path, report)
    assert change.id == row_id
    assert csv_path.read_text().endswith(f'\n{row_id},Jeena,2017-18,4,,Dhun A Cappella,,,,,"a, b",,\n')
    assert ("4th", "UH Dhun") in performances(db_path)
    with sqlite3.connect(db_path) as db:      # the database has the row's id too
        assert db.execute("SELECT data_ref FROM performance WHERE id = ?", (row_id,)).fetchone() == (
            f"data/results/performances.csv id {row_id}",)

    removed = edits.undo_row("performances", row_id, "Jeena", "2017-18", db_path, report)
    assert removed["team"] == "Dhun A Cappella"
    assert csv_path.read_bytes() == original
    assert ("4th", "UH Dhun") not in performances(db_path)


NEW_TEAM = {"name": "UTD Nritya", "circuit": "A Cappella", "school": "UTD", "aliases": "Nritya"}


def test_create_a_team_with_its_performance(data):
    """A performance can create its team: one row in teams.csv, in name order, and the performance.
    Undo takes both out again."""
    db_path, report = data.parent / "t.db", data.parent
    teams, perfs = data / "teams.csv", data / "results" / "performances.csv"
    original_teams, original_perfs = teams.read_bytes(), perfs.read_bytes()
    row_id = next_id(perfs)

    change = edits.add_row("performances", "Jeena", "2017-18", {"placement": "", "team": "Nritya!"},
                            db_path, report, new_team={**NEW_TEAM, "name": "  UTD   Nritya "})
    assert change.id == row_id
    lines = teams.read_text().splitlines()
    assert lines[change.team_line - 1] == "UTD Nritya,A Cappella,UTD,Nritya,"
    assert lines[change.team_line - 2].startswith("UTD Dhunki,") and lines[change.team_line].startswith("UW Awaaz,")
    assert perfs.read_text().endswith(f"\n{row_id},Jeena,2017-18,,,UTD Nritya,,,,,,,\n")    # the team's name
    assert ("competed", "UTD Nritya") in performances(db_path)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT s.short_name FROM team t JOIN school s ON s.id = t.school_id"
                          " WHERE t.name = 'UTD Nritya'").fetchone() == ("UTD",)

    removed = edits.undo_row("performances", row_id, "Jeena", "2017-18", db_path, report, new_team="UTD Nritya")
    assert removed["team_removed"]
    assert teams.read_bytes() == original_teams and perfs.read_bytes() == original_perfs


def test_undo_keeps_a_new_team_with_other_results(data):
    db_path, report = data.parent / "t.db", data.parent
    teams = data / "teams.csv"
    first = edits.add_row("performances", "Jeena", "2017-18", {"team": NEW_TEAM["name"]}, db_path, report,
                           new_team=NEW_TEAM)
    edits.add_row("performances", "Jeena", "2018-19", {"team": "Nritya"}, db_path, report)
    removed = edits.undo_row("performances", first.id, "Jeena", "2017-18", db_path, report, new_team="UTD Nritya")
    assert not removed["team_removed"] and "UTD Nritya,A Cappella" in teams.read_text()


@pytest.mark.parametrize("team, message", [
    ({"school": "Nowhere U"}, "^unknown school 'Nowhere U'; add it to data/schools.csv$"),
    ({"name": "UT Hum"}, "^'UT Hum' is already the name or an alias of another A Cappella team$"),
    ({"aliases": "Dhun A Cappella"}, "^'Dhun A Cappella' is already the name or an alias"),
    ({"circuit": "Classical"}, "^unknown team 'UTD Nritya'"),          # not a circuit Jeena is in
    ({"name": " "}, "needs a name"),
    ({"circuit": ""}, "pick the new team's circuit"),
])
def test_rejected_new_team_changes_nothing(data, team, message):
    db_path, report = data.parent / "t.db", data.parent
    teams, perfs = data / "teams.csv", data / "results" / "performances.csv"
    original_teams, original_perfs = teams.read_bytes(), perfs.read_bytes()
    with pytest.raises(edits.EditError, match=message):
        edits.add_row("performances", "Jeena", "2017-18", {"team": "x"}, db_path, report,
                       new_team={**NEW_TEAM, **team})
    assert teams.read_bytes() == original_teams and perfs.read_bytes() == original_perfs


def test_files_open_in_libreoffice_are_left_alone(data):
    db_path, report = data.parent / "t.db", data.parent
    perfs = data / "results" / "performances.csv"
    original = perfs.read_bytes()
    (data / ".~lock.teams.csv#").write_text("someone")
    with pytest.raises(edits.EditError, match="^data/teams.csv is open in LibreOffice"):
        edits.add_row("performances", "Jeena", "2017-18", {"team": "x"}, db_path, report, new_team=NEW_TEAM)
    (data / "results" / ".~lock.performances.csv#").write_text("someone")
    with pytest.raises(edits.EditError, match="^data/results/performances.csv is open in LibreOffice"):
        edits.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun"}, db_path, report)
    assert perfs.read_bytes() == original


def test_new_team_page(data, client):
    db_path = data.parent / "t.db"
    teams = data / "teams.csv"
    original_teams = teams.read_bytes()
    base = "/competitions/jeena/2017-18"
    form = {"form": "performances", "placement": "", "team": "UH Dhn", "notes": "from the program",
            "source": "asa-xlsx X1", "link-1-kind": "video", "link-1-url": "", "link-1-notes": ""}
    post = lambda url, **extra: client.post(base + url, data={**form, **extra}, follow_redirects=False)

    # An unknown team leads to the new-team page, which carries the performance along.
    new = post("/add")
    assert new.status_code == 200 and "<h1>New team: UH Dhn</h1>" in new.text
    assert 'name="new_name" class="wide" value="UH Dhn"' in new.text
    assert 'name="new_circuit" class="mid" value="A Cappella" readonly' in new.text
    assert '<input type="hidden" name="notes" value="from the program">' in new.text
    assert '<button type="submit" name="use_team" value="UH Dhun">UH Dhun</button>' in new.text
    assert new.text.count('name="form" value="performances"') == 2

    # Going back adds nothing and keeps what was typed.
    back = post("/new-team", action="back")
    assert back.status_code == 400 and "Nothing added" in back.text and 'value="from the program"' in back.text

    # A similar team instead.
    used = post("/new-team", use_team="UH Dhun")
    assert used.status_code == 303 and "new_team" not in used.headers["location"]
    assert ("competed", "UH Dhun") in performances(db_path)
    client.post(base + "/undo", data={"form": "performances",
                                      "id": re.search(r"id=(\d+)", used.headers["location"]).group(1)})

    # A rejected team shows the page again with what was typed.
    bad = post("/new-team", action="create", new_name="UTD Nritya", new_circuit="A Cappella",
               new_school="Nowhere U", new_aliases="Nritya")
    assert bad.status_code == 400 and "unknown school &#39;Nowhere U&#39;" in bad.text
    assert 'name="new_school" class="mid" value="Nowhere U"' in bad.text
    wrong = post("/new-team", action="create", new_name="UTD Nritya", new_circuit="Classical")
    assert wrong.status_code == 400 and "circuit must be A Cappella" in wrong.text
    assert teams.read_bytes() == original_teams

    # Creating it adds the team and the performance; undo removes both.
    made = post("/new-team", action="create", new_name="UTD Nritya", new_circuit="A Cappella", new_school="UTD",
                new_aliases="Nritya")
    assert made.status_code == 303 and "new_team=UTD+Nritya" in made.headers["location"]
    after = client.get(made.headers["location"])
    assert "Created the team UTD Nritya (data/teams.csv line" in after.text
    assert ", and the new team UTD Nritya</button>" in after.text
    assert ("competed", "UTD Nritya") in performances(db_path)
    perf = ids.find(data / "results" / "performances.csv",
                    int(re.search(r"id=(\d+)", made.headers["location"]).group(1)))
    assert (perf.values["notes"], perf.values["source"]) == ("from the program", "asa-xlsx X1")
    undone = client.post(base + "/undo", data={"form": "performances", "id": str(perf.id), "new_team": "UTD Nritya"},
                         follow_redirects=False)
    assert undone.status_code == 303
    assert teams.read_bytes() == original_teams
    assert ("competed", "UTD Nritya") not in performances(db_path)


@pytest.mark.parametrize("url, cleaned", [
    ("https://youtu.be/abc123?si=XyZ_09-a", "https://youtu.be/abc123"),
    ("https://youtu.be/abc123?si=XyZ&t=95", "https://youtu.be/abc123?t=95"),
    ("https://www.youtube.com/watch?v=abc123&si=XyZ", "https://www.youtube.com/watch?v=abc123"),
    ("https://youtu.be/abc123?t=95", "https://youtu.be/abc123?t=95"),             # nothing to drop
    ("https://example.com/page?si=keep", "https://example.com/page?si=keep"),   # not YouTube
])
def test_strip_share_id(url, cleaned):
    assert edits.strip_share_id(url) == cleaned


@pytest.mark.parametrize("sep", [" ", "; ", ";", ", ", ",", "\n"])
def test_share_ids_are_dropped_from_every_link_in_a_field(sep):
    value = sep.join(["https://youtu.be/a?si=x", "https://youtu.be/b?si=y&t=5", "https://example.com/c?si=z"])
    assert edits.clean_links(value) == sep.join(
        ["https://youtu.be/a", "https://youtu.be/b?t=5", "https://example.com/c?si=z"])


def test_share_ids_are_dropped_when_a_row_is_saved(data):
    db_path, report = data.parent / "t.db", data.parent
    change = edits.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "https://youtu.be/abc123?si=XyZ",
        "source": "https://youtu.be/full?si=Q 1:02:15; asa-xlsx Jeena!B2"}, db_path, report)
    row = edits.row_at("performances", change.id)
    assert row["video_url"] == "https://youtu.be/abc123"
    assert row["source"] == "https://youtu.be/full 1:02:15; asa-xlsx Jeena!B2"
    rec = edits.find_row("performances", change.id, "Jeena", "2017-18")
    edits.edit_row("performances", change.id, edits.version(rec),
                    {**rec.values, "video_url": "https://youtu.be/new?si=R"}, "Jeena", "2017-18", db_path, report)
    assert edits.row_at("performances", change.id)["video_url"] == "https://youtu.be/new"


def test_lineup_rows_keep_the_place_blank(data):
    db_path, report = data.parent / "t.db", data.parent
    change = edits.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun"}, db_path, report)
    assert ("competed", "UH Dhun") in performances(db_path)
    assert edits.row_at("performances", change.id)["placement"] == ""


def test_rejected_row_changes_nothing(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    original, before = csv_path.read_bytes(), performances(db_path)

    with pytest.raises(edits.NewTeam, match="^unknown team 'Nobody'") as unknown:
        edits.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "Nobody"}, db_path, report)
    assert unknown.value.name == "Nobody"
    with pytest.raises(edits.EditError, match="already listed"):
        edits.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "TAMU Swaram"},
                       db_path, report)
    with pytest.raises(edits.EditError, match="needs a team"):
        edits.add_row("performances", "Jeena", "2017-18", {"placement": "4"}, db_path, report)
    assert csv_path.read_bytes() == original
    assert performances(db_path) == before


def test_new_issues_are_reported(data):
    db_path, report = data.parent / "t.db", data.parent
    change = edits.add_row("awards", "Jeena", "2017-18",
                            {"category": "Outstanding Male Solo", "team": "TAMU Swaram"}, db_path, report)
    assert change.new_issues == [("info", "Outstanding Male Solo: no winner name recorded.")]


def test_awards_go_to_teams_at_the_event(data):
    db_path, report = data.parent / "t.db", data.parent
    awards = data / "results" / "awards.csv"
    original = awards.read_bytes()
    with pytest.raises(edits.EditError, match="^UH Dhun isn't in data/results/performances.csv for Jeena 2017-18"):
        edits.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Male Solo", "team": "UH Dhun"},
                       db_path, report)
    with pytest.raises(edits.EditError, match="needs a team"):
        edits.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Male Solo"}, db_path, report)
    with pytest.raises(edits.EditError, match="Outstanding Arrangement is a team award"):
        edits.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Arrangement",
                                                      "team": "TAMU Swaram", "whole_team": "yes"}, db_path, report)
    assert awards.read_bytes() == original


def test_undo_finds_the_row_by_its_id(data):
    """Undo works after other rows were added (it needn't be the last row), but only for this event."""
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    first = edits.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "UH Dhun"},
                           db_path, report)
    second = edits.add_row("performances", "Jeena", "2017-18", {"team": "USC Asli Baat"}, db_path, report)
    with pytest.raises(edits.EditError, match=f"has no row with id {first.id} for Jeena 2018-19"):
        edits.undo_row("performances", first.id, "Jeena", "2018-19", db_path, report)
    edits.undo_row("performances", first.id, "Jeena", "2017-18", db_path, report)
    assert ("4th", "UH Dhun") not in performances(db_path)
    assert csv_path.read_text().endswith(f"\n{second.id},Jeena,2017-18,,,USC Asli Baat,,,,,,,\n")
    # The id just freed isn't the largest, so it isn't given out again.
    assert edits.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun"}, db_path, report).id == second.id + 1


def awards_at(db_path, event="Jeena 2017-18"):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT result, team FROM event_results WHERE event = ? AND section = 'award'"
                          " ORDER BY data_ref", (event,)).fetchall()


def test_edit_row(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    before = csv_path.read_text().splitlines()
    rec = edits.find_row("performances", 2, "Jeena", "2017-18")
    assert rec.values["team"] == "TAMU Swaram"

    values = {**rec.values, "placement": "4", "notes": "moved, per the results post"}
    assert edits.edit_row("performances", 2, edits.version(rec), values, "Jeena", "2017-18",
                           db_path, report).also == []
    after = csv_path.read_text().splitlines()
    assert after[2] == '2,Jeena,2017-18,4,,TAMU Swaram,,,,,"moved, per the results post",,asa-xlsx Jeena!C2'
    assert after[:2] + after[3:] == before[:2] + before[3:]      # no other line touched
    assert ("4th", "TAMU Swaram") in performances(db_path)

    # Saving what's already there changes nothing.
    rec = edits.find_row("performances", 2, "Jeena", "2017-18")
    assert edits.edit_row("performances", 2, edits.version(rec), rec.values, "Jeena", "2017-18",
                           db_path, report) is None


def test_performance_titles(data, client):
    """A set's name or theme: typed into the add and edit forms, shown on the event's editor page."""
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    row_id = next_id(csv_path)
    edits.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun", "title": "Kahaani"}, db_path, report)
    assert csv_path.read_text().endswith(f"\n{row_id},Jeena,2017-18,,,UH Dhun,Kahaani,,,,,,\n")
    rec = edits.find_row("performances", row_id, "Jeena", "2017-18")
    edits.edit_row("performances", row_id, edits.version(rec), {**rec.values, "title": "Kahaani: A Story"},
                    "Jeena", "2017-18", db_path, report)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT title FROM performance WHERE id = ?", (row_id,)).fetchone() == ("Kahaani: A Story",)
    page = client.get("/competitions/jeena/2017-18").text
    assert 'name="title"' in page and 'UH Dhun</a> <span class="meta">(Kahaani: A Story)</span>' in page
    page = client.get(f"/competitions/jeena/2017-18/performances/{row_id}").text
    assert 'name="title" class="mid" value="Kahaani: A Story"' in page


def test_timestamps_in_the_editor(data, client):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    row_id = next_id(csv_path)
    edits.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun", "timestamp": "1:02:15"}, db_path, report)
    assert csv_path.read_text().endswith(f"\n{row_id},Jeena,2017-18,,,UH Dhun,,,,1:02:15,,,\n")
    page = client.get("/competitions/jeena/2017-18").text
    assert 'name="livestream" value="https://www.youtube.com/watch?v=k7jCFx5c8BM"' in page
    assert 'name="playlist" value=""' in page
    assert 'name="timestamp" class="time"' in page
    assert 'href="https://www.youtube.com/watch?v=k7jCFx5c8BM&amp;t=3735"' in page and "livestream at 1:02:15" in page
    # An event with no livestream: the build says where it goes, and nothing is written.
    before = csv_path.read_text()
    with pytest.raises(edits.EditError, match="has none; add it to the livestream column"):
        edits.add_row("performances", "A3", "2018-19", {"team": "UH Dhun", "timestamp": "5:00"}, db_path, report)
    assert csv_path.read_text() == before


def test_events_that_gave_no_placings_or_awards_in_the_editor(data, client):
    db_path, report = data.parent / "t.db", data.parent
    ids.rewrite(data / "results" / "events.csv", {28: {"no_placings": "yes", "no_awards": "yes"}})    # Sangeet Saagar 2014-15
    ids.rewrite(data / "results" / "performances.csv", {91: {"placement": ""}, 92: {"placement": ""}})
    b.build(db_path, report)
    index = client.get("/").text
    no_awards = index.split("Teams but no awards", 1)[1].split("</section>", 1)[0]
    assert "Sangeet Saagar 2015-16" in no_awards and "Sangeet Saagar 2014-15" not in no_awards
    page = client.get("/competitions/sangeet-saagar/2014-15").text
    assert "<strong>Gave no placings or awards</strong>" in page
    assert "this event gave no placings, so every team's place is blank" in page
    assert "<strong>This event gave no awards</strong>" in page
    csv_path = data / "results" / "performances.csv"
    before = csv_path.read_text()
    with pytest.raises(edits.EditError, match="Sangeet Saagar 2014-15 gave no placings"):
        edits.add_row("performances", "Sangeet Saagar", "2014-15", {"team": "UH Dhun", "placement": "3"}, db_path, report)
    assert csv_path.read_text() == before


def test_rows_are_found_by_id_wherever_they_are(data):
    """Sorting the file (or adding rows above) doesn't change which row an id is."""
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    header, *rows = csv_path.read_text().splitlines()
    csv_path.write_text("\n".join([header, *reversed(rows)]) + "\n")
    b.build(db_path, report)
    rec = edits.find_row("performances", 2, "Jeena", "2017-18")
    assert rec.values["team"] == "TAMU Swaram"
    edits.edit_row("performances", 2, edits.version(rec), {**rec.values, "notes": "checked"},
                    "Jeena", "2017-18", db_path, report)
    assert edits.row_at("performances", 2)["notes"] == "checked"


def test_rejected_or_stale_edits_change_nothing(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    original = csv_path.read_bytes()
    rec = edits.find_row("performances", 2, "Jeena", "2017-18")
    with pytest.raises(edits.EditError, match="unknown team 'Nobody'"):
        edits.edit_row("performances", 2, edits.version(rec), {**rec.values, "team": "Nobody"}, "Jeena", "2017-18",
                        db_path, report)
    with pytest.raises(edits.EditError, match="changed since this page was loaded"):
        edits.edit_row("performances", 2, "0000", {**rec.values, "placement": "4"}, "Jeena", "2017-18",
                        db_path, report)
    with pytest.raises(edits.EditError, match="has no row with id 2 for Jeena 2018-19"):
        edits.edit_row("performances", 2, edits.version(rec), rec.values, "Jeena", "2018-19", db_path, report)
    assert csv_path.read_bytes() == original


def test_rows_written_with_an_alias_or_a_bare_year(data):
    """A row can name the competition by an alias (A3) and the season by its spring year (2017);
    the build reads them as All-American Awaaz 2016-17, and so does the editor."""
    db_path, report = data.parent / "t.db", data.parent
    assert edits.same_event({"competition": "A3", "season": "2017"}, "All-American Awaaz", "2016-17")
    assert edits.same_event({"competition": "all-american awaaz", "season": "2016-17"}, "All-American Awaaz", "2016-17")
    assert not edits.same_event({"competition": "A3", "season": "2018"}, "All-American Awaaz", "2016-17")
    assert not edits.same_event({"competition": "A3", "season": "16-17"}, "All-American Awaaz", "2016-17")
    row_id = int(re.search(r"^(\d+),A3,2016-17,2,", (data / "results" / "performances.csv").read_text(),
                           re.MULTILINE).group(1))
    rec = edits.find_row("performances", row_id, "All-American Awaaz", "2016-17")
    edits.edit_row("performances", row_id, edits.version(rec), {**rec.values, "notes": "checked"},
                    "All-American Awaaz", "2016-17", db_path, report)
    assert edits.find_row("performances", row_id, "All-American Awaaz", "2016-17").values["notes"] == "checked"


def test_changing_a_team_moves_its_awards_and_links(data):
    db_path, report = data.parent / "t.db", data.parent
    links = data / "results" / "links.csv"
    link_id = add_text(links, "Jeena,2017-18,CWRU Dhamakapella,video,https://v.example/a,,")
    b.build(db_path, report)

    rec = edits.find_row("performances", 1, "Jeena", "2017-18")
    result = edits.edit_row("performances", 1, edits.version(rec), {**rec.values, "team": "UH Dhun"},
                             "Jeena", "2017-18", db_path, report)
    assert result.also == ["data/results/awards.csv id 1", "data/results/awards.csv id 3",
                           f"data/results/links.csv id {link_id}"]
    assert ("1st", "UH Dhun") in performances(db_path)
    assert [t for r, t in awards_at(db_path) if r in ("Outstanding Male Solo", "Outstanding Arrangement")] == [
        "UH Dhun", "UH Dhun"]
    assert links.read_text().splitlines()[-1] == f"{link_id},Jeena,2017-18,UH Dhun,video,https://v.example/a,,"


def test_delete_row(data):
    db_path, report = data.parent / "t.db", data.parent
    rec = edits.find_row("performances", 3, "Jeena", "2017-18")
    with pytest.raises(edits.EditError, match="UMiami Tufaan has 2 awards at this event; delete those first"):
        edits.delete_row("performances", 3, edits.version(rec), "Jeena", "2017-18", db_path, report)
    for award_id in (2, 4):     # deleting one doesn't move the other
        rec = edits.find_row("awards", award_id, "Jeena", "2017-18")
        assert edits.delete_row("awards", award_id, edits.version(rec), "Jeena", "2017-18",
                                 db_path, report)["team"] == "UMiami Tufaan"
    assert "UMiami Tufaan" not in {t for _, t in awards_at(db_path)}
    rec = edits.find_row("performances", 3, "Jeena", "2017-18")
    edits.delete_row("performances", 3, edits.version(rec), "Jeena", "2017-18", db_path, report)
    assert performances(db_path) == [("1st", "CWRU Dhamakapella"), ("2nd", "TAMU Swaram")]


def videos(db_path, team, event="Jeena 2017-18"):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT kind, url, notes FROM performance_videos WHERE event = ? AND team = ?"
                          " ORDER BY link_order", (event, team)).fetchall()


def link_form(*links, start=1) -> dict[str, str]:
    """Form boxes for links: (kind, url, notes) or (kind, url, notes, id, version)."""
    out = {}
    for n, link in enumerate(links, start):
        for name, value in zip(("kind", "url", "notes", "id", "version"), link):
            out[f"link-{n}-{name}"] = str(value)
    return out


def test_add_a_team_with_its_links(data):
    db_path, report = data.parent / "t.db", data.parent
    links = data / "results" / "links.csv"
    first = next_id(links)
    # A video in parts: no main video, every part a link.
    change = edits.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "",
        **link_form(("part", "https://youtu.be/part0000001", "Part 1"), ("alternate", "", ""),   # blank: left out
                    ("part", "https://youtu.be/part0000002?si=y", "Part 2"))}, db_path, report)
    assert change.links == [first, first + 1]
    assert links.read_text().splitlines()[-2:] == [
        f"{first},Jeena,2017-18,UH Dhun,part,https://youtu.be/part0000001,Part 1,",
        f"{first + 1},Jeena,2017-18,UH Dhun,part,https://youtu.be/part0000002,Part 2,"]
    assert videos(db_path, "UH Dhun") == [
        ("part", "https://youtu.be/part0000001", "Part 1"), ("part", "https://youtu.be/part0000002", "Part 2")]

    # Undo takes the links out too.
    original = links.read_text().splitlines()[:-2]
    assert edits.undo_row("performances", change.id, "Jeena", "2017-18", db_path, report)["links"] == 2
    assert links.read_text().splitlines() == original
    assert videos(db_path, "UH Dhun") == []


def test_rejected_videos_change_nothing(data):
    db_path, report = data.parent / "t.db", data.parent
    files = [data / "results" / f for f in ("performances.csv", "links.csv")]
    before = [f.read_bytes() for f in files]
    row = {"team": "UH Dhun", "video_url": "https://youtu.be/main0000000"}
    with pytest.raises(edits.EditError, match="^the Video URL box takes one video"):
        edits.add_row("performances", "Jeena", "2017-18", {**row, "video_url": "https://youtu.be/a https://youtu.be/b"},
                       db_path, report)
    with pytest.raises(edits.EditError, match="^a video in parts has no main video"):
        edits.add_row("performances", "Jeena", "2017-18", {**row, **link_form(("part", "https://a.example", "Part 1"))},
                       db_path, report)
    with pytest.raises(edits.EditError, match="^link 1 has notes but no URL"):
        edits.add_row("performances", "Jeena", "2017-18", {**row, **link_form(("part", "", "Part 2"))}, db_path, report)
    with pytest.raises(edits.EditError, match="^link 1: kind must be one of"):
        edits.add_row("performances", "Jeena", "2017-18", {**row, **link_form(("clip", "https://a.example", ""))},
                       db_path, report)
    # The build's errors name the link as the form does.
    with pytest.raises(edits.EditError, match=r"^link 2: this video is already listed for UH Dhun at this event "
                                               r"\(the video_url in this row\)"):
        edits.add_row("performances", "Jeena", "2017-18", {**row, **link_form(
            ("alternate", "https://youtu.be/other000000", ""),
            ("alternate", "https://www.youtube.com/watch?v=main0000000", ""))}, db_path, report)
    with pytest.raises(edits.EditError, match="^link 1: an alternate needs a main video"):
        edits.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun", **link_form(
            ("alternate", "https://youtu.be/other000000", ""))}, db_path, report)
    assert [f.read_bytes() for f in files] == before


def test_edit_a_teams_links(data):
    db_path, report = data.parent / "t.db", data.parent
    links = data / "results" / "links.csv"
    change = edits.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "https://youtu.be/main0000000",
        **link_form(("video", "https://youtu.be/one00000000", ""), ("video", "https://youtu.be/two00000000", ""),
                    ("video", "https://youtu.be/three000000", ""))}, db_path, report)
    one, two, three = change.links
    rec = edits.find_row("performances", change.id, "Jeena", "2017-18")
    version = lambda n: edits.version(ids.find(links, n))

    # Change the first, remove the second, keep the third, add one.
    result = edits.edit_row("performances", change.id, edits.version(rec), {**rec.values, **link_form(
        ("alternate", "https://youtu.be/one00000000", "From the side", one, version(one)),
        ("video", "", "", two, version(two)),
        ("video", "https://youtu.be/three000000", "", three, version(three)),
        ("alternate", "https://youtu.be/four0000000?si=z", "Alt 2"))}, "Jeena", "2017-18", db_path, report)
    assert result.links == [f"changed id {one}", f"removed id {two}", f"added id {three + 1}"]
    assert links.read_text().splitlines()[-3:] == [
        f"{one},Jeena,2017-18,UH Dhun,alternate,https://youtu.be/one00000000,From the side,",
        f"{three},Jeena,2017-18,UH Dhun,video,https://youtu.be/three000000,,",
        f"{three + 1},Jeena,2017-18,UH Dhun,alternate,https://youtu.be/four0000000,Alt 2,"]
    assert [k for k, _, _ in videos(db_path, "UH Dhun")] == ["main", "alternate", "video", "alternate"]

    # Nothing changed; a link changed since the page was loaded; a rejected change.
    four = three + 1
    shown = link_form(*[(r["kind"], r["url"], r["notes"], n, version(n)) for n in (one, three, four)
                        for r in [ids.find(links, n).values]])
    assert edits.edit_row("performances", change.id, edits.version(rec), {**rec.values, **shown},
                           "Jeena", "2017-18", db_path, report) is None
    before = links.read_bytes()
    with pytest.raises(edits.EditError, match=f"link 1 \\(data/results/links.csv id {one}\\) changed since"):
        edits.edit_row("performances", change.id, edits.version(rec), {**rec.values, **link_form(
            ("video", "https://youtu.be/one00000000", "", one, "0000"))}, "Jeena", "2017-18", db_path, report)
    with pytest.raises(edits.EditError, match="^link 3: this video is already listed"):
        edits.edit_row("performances", change.id, edits.version(rec), {**rec.values, **shown, **link_form(
            ("alternate", "https://youtu.be/main0000000", "", four, version(four)), start=3)},
            "Jeena", "2017-18", db_path, report)
    assert links.read_bytes() == before


def test_deleting_a_team_deletes_its_links(data):
    db_path, report = data.parent / "t.db", data.parent
    links = data / "results" / "links.csv"
    before = links.read_text()
    change = edits.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "https://youtu.be/main0000000",
        **link_form(("alternate", "https://youtu.be/one00000000", ""))}, db_path, report)
    rec = edits.find_row("performances", change.id, "Jeena", "2017-18")
    assert edits.delete_row("performances", change.id, edits.version(rec), "Jeena", "2017-18",
                             db_path, report)["links"] == 1
    assert links.read_text() == before


def test_pages(data, client):
    db_path = data.parent / "t.db"
    base = "/competitions/jeena/2017-18"
    post = lambda url, fields: client.post(url, data=fields, follow_redirects=False)
    new_id = next_id(data / "results" / "performances.csv")
    index = client.get("/")
    assert index.status_code == 200 and "Events with no results" in index.text

    page = client.get(base)
    assert page.status_code == 200
    assert "TAMU Swaram" in page.text and 'name="placement"' in page.text
    assert 'value="4"' in page.text     # the next place
    # An award's team is picked from the teams at the event.
    award_teams = re.search(r'<select name="team".*?</select>', page.text, re.DOTALL).group(0)
    assert re.findall(r"<option>(.*?)</option>", award_teams) == ["CWRU Dhamakapella", "TAMU Swaram", "UMiami Tufaan"]
    # "Whole team" is hidden for a team category; the page knows each category's kind.
    assert '<option data-kind="team">Outstanding Arrangement</option>' in page.text
    assert '<option data-kind="individual">Outstanding Male Solo</option>' in page.text
    assert '<label class="check whole-team"><input type="checkbox" name="whole_team"' in page.text

    form = {"form": "performances", "placement": "4", "team": "Nobody"}
    new_team = post(base + "/add", form)
    assert new_team.status_code == 200
    assert "New team: Nobody" in new_team.text and 'value="Nobody"' in new_team.text

    ok = post(base + "/add", {**form, "team": "UH Dhun", "source": "asa-xlsx X1"})
    assert ok.status_code == 303
    after = client.get(ok.headers["location"])
    assert "UH Dhun" in after.text and f"Undo: remove data/results/performances.csv id {new_id}" in after.text
    assert f"Added data/results/performances.csv id {new_id}." in after.text
    assert 'value="asa-xlsx X1"' in after.text      # source carried over to the next row
    assert 'value="5"' in after.text
    assert ("4th", "UH Dhun") in performances(db_path)      # the database is rebuilt
    undone = post(base + "/undo", {"form": "performances", "id": str(new_id)})
    assert undone.status_code == 303
    assert "UH Dhun" not in {team for _, team in performances(db_path)}

    # A team with its links: the event page lists every video, the edit page each link.
    assert 'name="link-1-url"' in page.text and "<template>" in page.text
    with_links = post(base + "/add", {
        **form, "team": "UH Dhun", "video_url": "https://youtu.be/main0000000",
        "link-1-kind": "alternate", "link-1-url": "https://youtu.be/alt00000001", "link-1-notes": "From the side",
        "link-2-kind": "alternate", "link-2-url": "", "link-2-notes": ""})
    assert with_links.status_code == 303
    after = client.get(with_links.headers["location"])
    assert ('<a href="https://youtu.be/main0000000" target="_blank" rel="noopener">video</a>, '
            '<a href="https://youtu.be/alt00000001" target="_blank" rel="noopener" title="From the side">alternate</a>'
            ) in after.text
    assert f"Undo: remove data/results/performances.csv id {new_id} and its 1 link" in after.text
    edit_page = client.get(f"{base}/performances/{new_id}")
    assert 'name="link-1-url" class="url" value="https://youtu.be/alt00000001"' in edit_page.text
    assert 'name="link-1-id"' in edit_page.text and 'name="link-2-url" class="url" value=""' in edit_page.text
    # A rejected link keeps what was typed.
    bad = post(base + "/add", {**form, "team": "USC Asli Baat", "link-1-kind": "alternate",
                               "link-1-url": "https://youtu.be/x0000000000"})
    assert bad.status_code == 400 and "an alternate needs a main video" in bad.text
    assert 'value="https://youtu.be/x0000000000"' in bad.text
    assert post(base + "/undo", {"form": "performances", "id": str(new_id)}).status_code == 303

    lineup = post(base + "/add", {**form, "placement": "", "team": "USC Asli Baat"})
    after = client.get(lineup.headers["location"])
    assert "USC Asli Baat" in after.text and 'name="placement" class="num" value=""' in after.text

    # Editing an existing row.
    page = client.get(base)
    assert f'href="{base}/awards/1"' in page.text
    edit_page = client.get(f"{base}/performances/2")
    assert edit_page.status_code == 200
    assert 'value="TAMU Swaram"' in edit_page.text and "Jeena,2017-18,2,,TAMU Swaram" in edit_page.text
    version = re.search(r'name="version" value="(\w+)"', edit_page.text).group(1)
    fields = {"version": version, "placement": "2", "team": "TAMU Swaram", "notes": "checked",
              "source": "", "secondary_source": "asa-xlsx Jeena!C2", "action": "save"}
    saved = post(f"{base}/performances/2", fields)
    assert saved.status_code == 303
    assert "Jeena,2017-18,2,,TAMU Swaram,,,,,checked,," in (data / "results" / "performances.csv").read_text()
    assert "Saved data/results/performances.csv id 2." in client.get(base).text
    # The page it came from is out of date now.
    stale = post(f"{base}/performances/2", {**fields, "notes": "again"})
    assert stale.status_code == 400 and "changed since this page was loaded" in stale.text
    award = client.get(f"{base}/awards/1")
    assert "<option selected>CWRU Dhamakapella</option>" in award.text
    assert '<label class="check whole-team"><input' in award.text      # Outstanding Male Solo
    arrangement = client.get(f"{base}/awards/3")
    assert '<option data-kind="team" selected>Outstanding Arrangement</option>' in arrangement.text
    assert '<label class="check whole-team" hidden><input' in arrangement.text
    version = re.search(r'name="version" value="(\w+)"', award.text).group(1)
    deleted = post(f"{base}/awards/1", {"version": version, "action": "delete"})
    assert deleted.status_code == 303
    assert "Jeena,2017-18,Outstanding Male Solo," not in (data / "results" / "awards.csv").read_text()

    assert client.get("/competitions/nope/2017-18").status_code == 404
    assert client.get(f"{base}/awards/999", follow_redirects=False).status_code == 303   # gone: back to the event
    assert not re.search(r"UH Dhun", (data / "results" / "performances.csv").read_text().splitlines()[-1])


def test_rows_of_an_event_only_in_ekta(data):
    """A competition only Ekta has isn't in competitions.csv; its rows can still be edited and undone."""
    from test_build import ekta_data

    ekta_data(data)
    raw = data / "ekta" / "raw" / "org_instances.csv"
    raw.write_text(raw.read_text() + "oi_bl26,org_bl,competition,2026,aCappella,Buckeye Laya,,,,,,,,1,,,,,,,\n")
    db_path, report = data.parent / "t.db", data.parent
    b.build(db_path, report)
    change = edits.add_row("performances", "Buckeye Laya", "2025-26", {"placement": "1", "team": "UH Dhun"},
                            db_path, report)
    assert edits.same_event({"competition": "buckeye laya", "season": "2026"}, "Buckeye Laya", "2025-26")
    assert not edits.same_event({"competition": "Jeena", "season": "2025-26"}, "Buckeye Laya", "2025-26")
    rec = edits.find_row("performances", change.id, "Buckeye Laya", "2025-26")
    edits.edit_row("performances", change.id, edits.version(rec), {**rec.values, "placement": "2"},
                    "Buckeye Laya", "2025-26", db_path, report)
    assert performances(db_path, "Buckeye Laya 2025-26") == [("2nd", "UH Dhun")]
    edits.undo_row("performances", change.id, "Buckeye Laya", "2025-26", db_path, report)
    assert performances(db_path, "Buckeye Laya 2025-26") == []


# ---------------------------------------------------------------- teams, songs, sources and finding things


def version_on(page: str) -> str:
    return re.search(r'name="version" value="(\w*)"', page).group(1)


def test_editing_a_team(data, client):
    db_path, teams = data.parent / "t.db", data / "teams.csv"
    page = client.get("/teams/uh-dhun").text
    assert 'name="name" class="wide" value="UH Dhun"' in page and 'name="aliases" class="url" value="Dhun A Cappella"' in page
    assert 'href="/teams/uh-dhun/2020-21">Set list</a>' in page and 'href="/competitions/all-american-awaaz/2020-21">All-American Awaaz 2020-21</a> · 1st' in page
    form = {"version": version_on(page), "name": "UH Dhun", "school": "UH", "aliases": "Dhun A Cappella",
            "ekta_org_id": ""}
    post = lambda **fields: client.post("/teams/uh-dhun", data={**form, **fields}, follow_redirects=False)
    # A school the build doesn't know is refused, and the file put back.
    before = teams.read_text()
    bad = post(school="Nowhere U")
    assert bad.status_code == 400 and "unknown school" in bad.text and 'value="Nowhere U"' in bad.text
    assert teams.read_text() == before
    # Renaming keeps the old name as an alias, so its results still find it; the page moves with the name.
    with sqlite3.connect(db_path) as db:
        results = db.execute("SELECT count(*) FROM performance p JOIN team t ON t.id = p.team_id"
                             " WHERE t.name = 'UH Dhun'").fetchone()[0]
    renamed = post(name="Houston Dhun")
    assert renamed.status_code == 303 and renamed.headers["location"] == "/teams/houston-dhun"
    assert edits.find_team("Houston Dhun", "A Cappella")[1].text == "Houston Dhun,A Cappella,UH,Dhun A Cappella; UH Dhun,\n"
    assert [line for line in teams.read_text().splitlines() if "Dhun" not in line] == [
        line for line in before.splitlines() if "Dhun" not in line]       # every other line as it was
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT count(*) FROM performance p JOIN team t ON t.id = p.team_id"
                          " WHERE t.name = 'Houston Dhun'").fetchone()[0] == results
    assert "Saved Houston Dhun in data/teams.csv; UH Dhun is kept as an alias." in client.get("/teams/houston-dhun").text
    # The page it came from is out of date now.
    stale = post(name="UH Dhun")
    assert stale.status_code == 404       # its old address is gone
    stale = client.post("/teams/houston-dhun", data={**form, "name": "UH Dhun"}, follow_redirects=False)
    assert stale.status_code == 400 and "changed since this page was loaded" in stale.text


def test_songs(data, client):
    songs = data / "songs.csv"
    added = client.post("/songs", data={"title": "Kabira", "artists": "Tochi Raina;  Rekha Bhardwaj",
                                        "composers": "Pritam", "year": "2013"}, follow_redirects=False)
    assert added.status_code == 303 and added.headers["location"] == "/songs/kabira"
    assert songs.read_text().endswith("1,Kabira,,Tochi Raina; Rekha Bhardwaj,Pritam,,,2013,,,\n")
    page = client.get("/songs/kabira").text
    assert "Added data/songs.csv id 1." in page and "No team's set has it yet." in page
    bad = client.post("/songs", data={"title": "Dil Se", "year": "98"})
    assert bad.status_code == 400 and "year" in bad.text and 'value="Dil Se"' in bad.text
    assert "Dil Se" not in songs.read_text()
    # A new title keeps the old one as another spelling.
    saved = client.post("/songs/kabira", data={"version": version_on(page), "title": "Kabeera", "aliases": "",
                                               "artists": "Tochi Raina; Rekha Bhardwaj", "composers": "Pritam",
                                               "year": "2013"}, follow_redirects=False)
    assert saved.status_code == 303 and saved.headers["location"] == "/songs/kabeera"
    assert ids.find(songs, 1).values["aliases"] == "Kabira"
    assert "Kabeera" in client.get("/songs").text


def test_sources(data, client):
    sources = data / "sources.csv"
    page = client.get("/sources/asa-xlsx").text
    assert "Cited by" in page and "Jeena!B2" in page           # the rows that cite it
    added = client.post("/sources", data={"key": "jeena-2018-post", "type": "social post", "title": "Jeena results",
                                          "url": "https://www.instagram.com/p/abc/?si=x", "retrieved": "2026-12-01"},
                        follow_redirects=False)
    assert added.status_code == 303 and added.headers["location"] == "/sources/jeena-2018-post"
    assert sources.read_text().endswith(
        "jeena-2018-post,social post,Jeena results,https://www.instagram.com/p/abc/?si=x,,,2026-12-01,\n")
    for key, error in (("jeena-2018-post", "already a source with the key"), ("two words", "can&#39;t have spaces")):
        bad = client.post("/sources", data={"key": key})
        assert bad.status_code == 400 and error in bad.text
    bad = client.post("/sources", data={"key": "x-post", "retrieved": "Dec 1"})
    assert bad.status_code == 400 and "retrieved &#39;Dec 1&#39; should be a date" in bad.text
    assert "x-post" not in sources.read_text()
    # Its key stays; the rest can change.
    page = client.get("/sources/jeena-2018-post").text
    saved = client.post("/sources/jeena-2018-post", data={"version": version_on(page), "key": "renamed",
                                                          "title": "Jeena 2018 results"}, follow_redirects=False)
    assert saved.status_code == 303
    assert edits.find_source("jeena-2018-post")[1].values["title"] == "Jeena 2018 results"
    assert client.get("/sources/nope").status_code == 404


def test_finding_things(data, client):
    assert client.get("/search?q=UMD+Anokha", follow_redirects=False).headers["location"] == "/teams/umd-anokha"
    many = client.get("/search?q=jeena").text
    assert 'href="/competitions/jeena/2017-18">Jeena 2017-18</a>' in many and "Jeena 2018-19" in many
    assert client.get("/search?q=asa-xlsx", follow_redirects=False).headers["location"] == "/sources/asa-xlsx"
    assert "Nothing has “zzz” in its name" in client.get("/search?q=zzz").text
    events = client.get("/events").text
    assert 'href="/competitions/jeena/2017-18"' in events and 'data-filter="events"' in events
    # What each event still lacks, for the to-fill-in list (Jeena 2017-18 has a livestream).
    row = lambda html, name: [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(
        r"<td[^>]*>(.*?)</td>", re.search(rf'<tr[^>]*>\s*<td><a href="[^"]*">{name}</a>.*?</tr>', html, re.DOTALL).group(0),
        re.DOTALL)]
    assert row(events, "Jeena 2017-18")[2] == "show orders (3 of 3 teams), timestamps (3 of 3 teams)"
    for gone in ("Show orders", "Livestream", "Playlist", "Teams"):
        assert f">{gone}</th>" not in events
    # The circuit filter: each row says its competition's circuits.
    assert re.search(r'<tr data-circuits="1"[^>]*>\s*<td><a href="/competitions/jeena/2017-18">', events)
    assert re.search(r'<select class="filter-by" id="circuit" data-filter="events" data-by="circuits"[^>]*>\s*'
                     r'<option value="">All circuits</option>\s*<option value="1">A Cappella \(\d+\)</option>', events)
    edits.edit_order("Jeena", "2017-18", {r.id: {"version": edits.version(r), "placement": r.values["placement"],
                                                 "show_order": "1" if r.values["placement"] == "1" else ""}
                                          for r in ids.raw_records(data / "results" / "performances.csv")[2]
                                          if (r.values["competition"], r.values["season"]) == ("Jeena", "2017-18")},
                     data.parent / "t.db", data.parent)
    after = client.get("/events").text
    assert row(after, "Jeena 2017-18")[2] == "show orders (2 of 3 teams), timestamps (3 of 3 teams)"
    assert 'href="/teams/umd-anokha"' in client.get("/teams").text


def test_events_left_to_fill_in(data, client, monkeypatch):
    """/events starts on the past A Cappella events still missing a show order, awards, a video,
    or (with a livestream) a team's video or timestamp."""
    monkeypatch.setattr(b, "today", lambda: dt.date(2026, 12, 4))
    events_csv = data / "results" / "events.csv"
    with events_csv.open("a") as f:
        f.write(f"{next_id(events_csv)},Jeena,2026-27,2027-02-06,,,,,,held,,,,,,,,,,,\n")    # still to come
    b.build(data.parent / "t.db", data.parent)

    def flag(name):
        html = client.get("/events").text
        return re.search(rf'<tr data-circuits="[^"]*" data-to-fill-in="([^"]*)">\s*<td><a href="[^"]*">{name}</a>',
                         html).group(1)

    page = client.get("/events").text
    assert 'id="to-fill-in" data-filter="events" data-by="toFillIn" value="yes" checked' in page
    assert flag("Jeena 2017-18") == "yes"           # 0 of 3 show orders
    assert flag("Jeena 2026-27") == ""              # not held yet
    # The Missing column shows only with the box ticked, and only for the events on the list.
    assert '<table class="list show-missing" id="events">' in page and "#events:not(.show-missing) .missing" in page
    assert re.search(r'<a href="[^"]*">Jeena 2026-27</a>.*?<td class="missing"></td>', page, re.DOTALL)
    # Every team's slot in: Jeena 2017-18 has awards and a livestream, but no team's set is found in it.
    perfs_csv = data / "results" / "performances.csv"
    perfs = [r for r in ids.raw_records(perfs_csv)[2]
             if (r.values["competition"], r.values["season"]) == ("Jeena", "2017-18")]
    edits.edit_order("Jeena", "2017-18", {r.id: {"version": edits.version(r), "placement": r.values["placement"],
                                                 "show_order": str(n)} for n, r in enumerate(perfs, 1)},
                     data.parent / "t.db", data.parent)
    assert flag("Jeena 2017-18") == "yes"
    # A timestamp for one team, a video for another, and the third's video in parts: nothing is left.
    ids.rewrite(perfs_csv, {perfs[0].id: {"timestamp": "12:30"},
                            perfs[1].id: {"video_url": "https://www.youtube.com/watch?v=aaaaaaaaaaa"}})
    links_csv = data / "results" / "links.csv"
    with links_csv.open("a") as f:
        f.write(f"{next_id(links_csv)},Jeena,2017-18,{perfs[2].values['team']},part,"
                "https://www.youtube.com/watch?v=bbbbbbbbbbb,Part 1,\n")
    b.build(data.parent / "t.db", data.parent)
    assert flag("Jeena 2017-18") == ""
    assert editor.missing({"teams": 3, "show_orders": 3, "awards": 0, "no_awards": 1,
                           "livestream": None, "playlist": "https://youtube.com/playlist?list=x", "parts": 0,
                           "unvideoed": 3}) == []          # no livestream to find the sets in
    assert editor.missing({"teams": 0, "show_orders": 0, "awards": 0, "no_awards": 0,
                           "livestream": None, "playlist": None, "parts": 0, "unvideoed": 0}) == ["awards", "livestream or playlist"]
    assert editor.missing({"teams": 0, "show_orders": 0, "awards": 0, "no_awards": 1,
                           "livestream": None, "playlist": None, "parts": 2, "unvideoed": 0}) == []   # a livestream in parts
    assert editor.missing({"teams": 2, "show_orders": 2, "awards": 1, "no_awards": 0, "livestream": None,
                           "playlist": None, "parts": 2, "unvideoed": 1}) == ["timestamps (1 of 2 teams)"]
    assert editor.missing({"teams": 2, "show_orders": 2, "awards": 1, "no_awards": 0,
                           "livestream": "https://www.youtube.com/watch?v=x", "playlist": None, "parts": 0,
                           "unvideoed": 1}) == ["timestamps (1 of 2 teams)"]


def test_forms_from_other_sites_are_turned_away(data, client):
    before = (data / "results" / "performances.csv").read_text()
    for headers in ({"origin": "https://evil.example"}, {"sec-fetch-site": "cross-site"}):
        r = client.post("/competitions/jeena/2017-18/add", data={"form": "performances", "team": "UH Dhun"},
                        headers=headers)
        assert r.status_code == 403
    assert (data / "results" / "performances.csv").read_text() == before
    same = client.post("/competitions/jeena/2017-18/add", data={"form": "performances", "team": "UH Dhun"},
                       headers={"origin": "http://testserver", "sec-fetch-site": "same-origin"},
                       follow_redirects=False)
    assert same.status_code == 303


def test_citations_as_shown():
    from sacaa.editor import citations
    assert citations("https://www.youtube.com/watch?v=abc 1:02:15 [show_order, video_url]; asa-xlsx A3!L7; ") == [
        {"href": "https://www.youtube.com/watch?v=abc", "label": "youtube.com/watch?v=abc", "rest": "1:02:15 [show_order, video_url]",
         "external": True},
        {"href": "/sources/asa-xlsx", "label": "asa-xlsx", "rest": "A3!L7", "external": False}]
    assert citations("") == []
