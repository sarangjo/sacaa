"""The add-results editor (sacaa/editor.py): CSV changes and the Datasette pages."""

import asyncio
import re
import sqlite3
from pathlib import Path

import pytest
from datasette.app import Datasette

import sacaa.build as b
from sacaa import editor, ids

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


def test_show_order_in_the_editor(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    row_id = next_id(csv_path)
    editor.add_row("performances", "Jeena", "2017-18", {"placement": "", "show_order": "4", "team": "UH Dhun"},
                   db_path, report)
    assert csv_path.read_text().endswith(f"\n{row_id},Jeena,2017-18,,4,UH Dhun,,,,,,,\n")
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT show_order FROM performance WHERE id = ?", (row_id,)).fetchone() == (4,)
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))
    form = lambda page: re.search(r'<form[^>]*>(?:(?!</form>).)*name="form" value="performances".*?</form>',
                                  page, re.DOTALL).group(0)
    # Once an event has some show order, the next slot is filled in; otherwise it's left blank.
    jeena = asyncio.run(ds.client.get("/-/add-results/event?name=Jeena+2017-18")).text
    assert 'name="show_order" class="ar-num" value="5"' in form(jeena)
    # "Recorded so far": teams with a slot first, in running order, then the rest by place.
    recorded = re.search(r'<table class="rows-and-columns ar-results">.*?</table>', jeena, re.DOTALL).group(0)
    rows = [[re.sub(r"<[^>]+>", "", c) for c in re.findall(r"<td[^>]*>(.*?)</td>", tr, re.DOTALL)]
            for tr in recorded.split("<tr>")[2:]]
    assert [(r[0], r[2]) for r in rows[:4]] == [
        ("competed", "UH Dhun"), ("1st", "CWRU Dhamakapella"), ("2nd", "TAMU Swaram"), ("3rd", "UMiami Tufaan")]
    assert all(r[0].startswith("Outstanding") for r in rows[4:])     # awards after the teams
    other = asyncio.run(ds.client.get("/-/add-results/event?name=Jeena+2018-19")).text
    assert 'name="show_order" class="ar-num" value=""' in form(other)


def test_team_suggestions_are_the_events_circuit(data):
    """The team box only suggests teams (and aliases) the build would accept for this event."""
    teams = data / "teams.csv"
    teams.write_text(teams.read_text() + "UTD Natya,Classical,UTD,Natya,\n")
    db_path = data.parent / "t.db"
    b.build(db_path, data.parent)
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))
    perf = next(r.id for r in ids.raw_records(data / "results" / "performances.csv")[2]
                if (r.values["competition"], r.values["season"]) == ("Jeena", "2017-18"))
    for url in ("/-/add-results/event?name=Jeena+2017-18",
                f"/-/add-results/edit?event=Jeena+2017-18&form=performances&id={perf}"):
        page = asyncio.run(ds.client.get(url)).text
        suggested = re.findall(r'<option value="([^"]*)">', re.search(r'<datalist id="ar-teams">(.*?)</datalist>',
                                                                       page, re.DOTALL).group(1))
        assert "BU Suno" in suggested and "CWRU Dhamakapella" in suggested
        assert "UTD Natya" not in suggested and "Natya" not in suggested


def test_add_and_undo(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    original = csv_path.read_bytes()
    row_id = next_id(csv_path)

    change = editor.add_row("performances", "Jeena", "2017-18",
                            {"placement": "4", "team": "Dhun A Cappella", "notes": "a, b", "ignored": "x"},
                            db_path, report)
    assert change.id == row_id
    assert csv_path.read_text().endswith(f'\n{row_id},Jeena,2017-18,4,,Dhun A Cappella,,,,,"a, b",,\n')
    assert ("4th", "UH Dhun") in performances(db_path)
    with sqlite3.connect(db_path) as db:      # the database has the row's id too
        assert db.execute("SELECT data_ref FROM performance WHERE id = ?", (row_id,)).fetchone() == (
            f"data/results/performances.csv id {row_id}",)

    removed = editor.undo_row("performances", row_id, "Jeena", "2017-18", db_path, report)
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

    change = editor.add_row("performances", "Jeena", "2017-18", {"placement": "", "team": "Nritya!"},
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

    removed = editor.undo_row("performances", row_id, "Jeena", "2017-18", db_path, report, new_team="UTD Nritya")
    assert removed["team_removed"]
    assert teams.read_bytes() == original_teams and perfs.read_bytes() == original_perfs


def test_undo_keeps_a_new_team_with_other_results(data):
    db_path, report = data.parent / "t.db", data.parent
    teams = data / "teams.csv"
    first = editor.add_row("performances", "Jeena", "2017-18", {"team": NEW_TEAM["name"]}, db_path, report,
                           new_team=NEW_TEAM)
    editor.add_row("performances", "Jeena", "2018-19", {"team": "Nritya"}, db_path, report)
    removed = editor.undo_row("performances", first.id, "Jeena", "2017-18", db_path, report, new_team="UTD Nritya")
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
    with pytest.raises(editor.EditError, match=message):
        editor.add_row("performances", "Jeena", "2017-18", {"team": "x"}, db_path, report,
                       new_team={**NEW_TEAM, **team})
    assert teams.read_bytes() == original_teams and perfs.read_bytes() == original_perfs


def test_files_open_in_libreoffice_are_left_alone(data):
    db_path, report = data.parent / "t.db", data.parent
    perfs = data / "results" / "performances.csv"
    original = perfs.read_bytes()
    (data / ".~lock.teams.csv#").write_text("someone")
    with pytest.raises(editor.EditError, match="^data/teams.csv is open in LibreOffice"):
        editor.add_row("performances", "Jeena", "2017-18", {"team": "x"}, db_path, report, new_team=NEW_TEAM)
    (data / "results" / ".~lock.performances.csv#").write_text("someone")
    with pytest.raises(editor.EditError, match="^data/results/performances.csv is open in LibreOffice"):
        editor.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun"}, db_path, report)
    assert perfs.read_bytes() == original


def test_new_team_page(data):
    db_path = data.parent / "t.db"
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))
    teams = data / "teams.csv"
    original_teams = teams.read_bytes()

    async def run():
        page = await ds.client.get("/-/add-results/event?name=Jeena+2017-18")
        token = page.cookies["ds_csrftoken"]
        cookies = {"ds_csrftoken": token}
        form = {"csrftoken": token, "event": "Jeena 2017-18", "form": "performances", "placement": "",
                "team": "UH Dhn", "notes": "from the program", "source": "asa-xlsx X1",
                "link-1-kind": "video", "link-1-url": "", "link-1-notes": ""}
        post = lambda url, **extra: ds.client.post(url, cookies=cookies, data={**form, **extra})

        # An unknown team leads to the new-team page, which carries the performance along.
        new = await post("/-/add-results/add")
        assert new.status_code == 200 and "<h1>New team: UH Dhn</h1>" in new.text
        assert 'name="new_name" class="ar-wide" value="UH Dhn"' in new.text
        assert 'name="new_circuit" class="ar-mid" value="A Cappella" readonly' in new.text
        assert '<input type="hidden" name="notes" value="from the program">' in new.text
        assert '<button type="submit" name="use_team" value="UH Dhun">UH Dhun</button>' in new.text
        assert 'name="csrftoken"' in new.text and new.text.count('name="form" value="performances"') == 2

        # Going back adds nothing and keeps what was typed.
        back = await post("/-/add-results/new-team", action="back")
        assert back.status_code == 400 and "Nothing added" in back.text and 'value="from the program"' in back.text

        # A similar team instead.
        used = await post("/-/add-results/new-team", use_team="UH Dhun")
        assert used.status_code == 302 and "new_team" not in used.headers["location"]
        assert ("competed", "UH Dhun") in performances(db_path)
        await ds.client.post("/-/add-results/undo", cookies=cookies, data={
            "csrftoken": token, "event": "Jeena 2017-18", "form": "performances",
            "id": re.search(r"id=(\d+)", used.headers["location"]).group(1)})

        # A rejected team shows the page again with what was typed.
        bad = await post("/-/add-results/new-team", action="create", new_name="UTD Nritya", new_circuit="A Cappella",
                         new_school="Nowhere U", new_aliases="Nritya")
        assert bad.status_code == 400 and "unknown school &#39;Nowhere U&#39;" in bad.text
        assert 'name="new_school" class="ar-mid" value="Nowhere U"' in bad.text
        wrong = await post("/-/add-results/new-team", action="create", new_name="UTD Nritya", new_circuit="Classical")
        assert wrong.status_code == 400 and "circuit must be A Cappella" in wrong.text
        assert teams.read_bytes() == original_teams

        # Creating it adds the team and the performance; undo removes both.
        made = await post("/-/add-results/new-team", action="create", new_name="UTD Nritya",
                          new_circuit="A Cappella", new_school="UTD", new_aliases="Nritya")
        assert made.status_code == 302 and "new_team=UTD+Nritya" in made.headers["location"]
        after = await ds.client.get(made.headers["location"], cookies={**cookies, **made.cookies})
        assert "Created the team UTD Nritya (data/teams.csv line" in after.text
        assert ", and the new team UTD Nritya</button>" in after.text
        assert ("competed", "UTD Nritya") in performances(db_path)
        perf = ids.find(data / "results" / "performances.csv",
                        int(re.search(r"id=(\d+)", made.headers["location"]).group(1)))
        assert (perf.values["notes"], perf.values["source"]) == ("from the program", "asa-xlsx X1")
        undone = await ds.client.post("/-/add-results/undo", cookies=cookies, data={
            "csrftoken": token, "event": "Jeena 2017-18", "form": "performances", "id": str(perf.id),
            "new_team": "UTD Nritya"})
        assert undone.status_code == 302
        assert teams.read_bytes() == original_teams
        assert ("competed", "UTD Nritya") not in performances(db_path)

    asyncio.run(run())


@pytest.mark.parametrize("url, cleaned", [
    ("https://youtu.be/abc123?si=XyZ_09-a", "https://youtu.be/abc123"),
    ("https://youtu.be/abc123?si=XyZ&t=95", "https://youtu.be/abc123?t=95"),
    ("https://www.youtube.com/watch?v=abc123&si=XyZ", "https://www.youtube.com/watch?v=abc123"),
    ("https://youtu.be/abc123?t=95", "https://youtu.be/abc123?t=95"),             # nothing to drop
    ("https://example.com/page?si=keep", "https://example.com/page?si=keep"),   # not YouTube
])
def test_strip_share_id(url, cleaned):
    assert editor.strip_share_id(url) == cleaned


@pytest.mark.parametrize("sep", [" ", "; ", ";", ", ", ",", "\n"])
def test_share_ids_are_dropped_from_every_link_in_a_field(sep):
    value = sep.join(["https://youtu.be/a?si=x", "https://youtu.be/b?si=y&t=5", "https://example.com/c?si=z"])
    assert editor.clean_links(value) == sep.join(
        ["https://youtu.be/a", "https://youtu.be/b?t=5", "https://example.com/c?si=z"])


def test_share_ids_are_dropped_when_a_row_is_saved(data):
    db_path, report = data.parent / "t.db", data.parent
    change = editor.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "https://youtu.be/abc123?si=XyZ",
        "source": "https://youtu.be/full?si=Q 1:02:15; asa-xlsx Jeena!B2"}, db_path, report)
    row = editor.row_at("performances", change.id)
    assert row["video_url"] == "https://youtu.be/abc123"
    assert row["source"] == "https://youtu.be/full 1:02:15; asa-xlsx Jeena!B2"
    rec = editor.find_row("performances", change.id, "Jeena", "2017-18")
    editor.edit_row("performances", change.id, editor.version(rec),
                    {**rec.values, "video_url": "https://youtu.be/new?si=R"}, "Jeena", "2017-18", db_path, report)
    assert editor.row_at("performances", change.id)["video_url"] == "https://youtu.be/new"


def test_lineup_rows_keep_the_place_blank(data):
    db_path, report = data.parent / "t.db", data.parent
    change = editor.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun"}, db_path, report)
    assert ("competed", "UH Dhun") in performances(db_path)
    assert editor.row_at("performances", change.id)["placement"] == ""


def test_rejected_row_changes_nothing(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    original, before = csv_path.read_bytes(), performances(db_path)

    with pytest.raises(editor.NewTeam, match="^unknown team 'Nobody'") as unknown:
        editor.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "Nobody"}, db_path, report)
    assert unknown.value.name == "Nobody"
    with pytest.raises(editor.EditError, match="already listed"):
        editor.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "TAMU Swaram"},
                       db_path, report)
    with pytest.raises(editor.EditError, match="needs a team"):
        editor.add_row("performances", "Jeena", "2017-18", {"placement": "4"}, db_path, report)
    assert csv_path.read_bytes() == original
    assert performances(db_path) == before


def test_new_issues_are_reported(data):
    db_path, report = data.parent / "t.db", data.parent
    change = editor.add_row("awards", "Jeena", "2017-18",
                            {"category": "Outstanding Male Solo", "team": "TAMU Swaram"}, db_path, report)
    assert change.new_issues == [("info", "Outstanding Male Solo: no winner name recorded.")]


def test_awards_go_to_teams_at_the_event(data):
    db_path, report = data.parent / "t.db", data.parent
    awards = data / "results" / "awards.csv"
    original = awards.read_bytes()
    with pytest.raises(editor.EditError, match="^UH Dhun isn't in data/results/performances.csv for Jeena 2017-18"):
        editor.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Male Solo", "team": "UH Dhun"},
                       db_path, report)
    with pytest.raises(editor.EditError, match="needs a team"):
        editor.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Male Solo"}, db_path, report)
    with pytest.raises(editor.EditError, match="Outstanding Arrangement is a team award"):
        editor.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Arrangement",
                                                      "team": "TAMU Swaram", "whole_team": "yes"}, db_path, report)
    assert awards.read_bytes() == original


def test_undo_finds_the_row_by_its_id(data):
    """Undo works after other rows were added (it needn't be the last row), but only for this event."""
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    first = editor.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "UH Dhun"},
                           db_path, report)
    second = editor.add_row("performances", "Jeena", "2017-18", {"team": "USC Asli Baat"}, db_path, report)
    with pytest.raises(editor.EditError, match=f"has no row with id {first.id} for Jeena 2018-19"):
        editor.undo_row("performances", first.id, "Jeena", "2018-19", db_path, report)
    editor.undo_row("performances", first.id, "Jeena", "2017-18", db_path, report)
    assert ("4th", "UH Dhun") not in performances(db_path)
    assert csv_path.read_text().endswith(f"\n{second.id},Jeena,2017-18,,,USC Asli Baat,,,,,,,\n")
    # The id just freed isn't the largest, so it isn't given out again.
    assert editor.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun"}, db_path, report).id == second.id + 1


def awards_at(db_path, event="Jeena 2017-18"):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT result, team FROM event_results WHERE event = ? AND section = 'award'"
                          " ORDER BY data_ref", (event,)).fetchall()


def test_edit_row(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    before = csv_path.read_text().splitlines()
    rec = editor.find_row("performances", 2, "Jeena", "2017-18")
    assert rec.values["team"] == "TAMU Swaram"

    values = {**rec.values, "placement": "4", "notes": "moved, per the results post"}
    assert editor.edit_row("performances", 2, editor.version(rec), values, "Jeena", "2017-18",
                           db_path, report).also == []
    after = csv_path.read_text().splitlines()
    assert after[2] == '2,Jeena,2017-18,4,,TAMU Swaram,,,,,"moved, per the results post",,asa-xlsx Jeena!C2'
    assert after[:2] + after[3:] == before[:2] + before[3:]      # no other line touched
    assert ("4th", "TAMU Swaram") in performances(db_path)

    # Saving what's already there changes nothing.
    rec = editor.find_row("performances", 2, "Jeena", "2017-18")
    assert editor.edit_row("performances", 2, editor.version(rec), rec.values, "Jeena", "2017-18",
                           db_path, report) is None


def test_performance_titles(data):
    """A set's name or theme: typed into the add and edit forms, shown on the event's editor page."""
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    row_id = next_id(csv_path)
    editor.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun", "title": "Kahaani"}, db_path, report)
    assert csv_path.read_text().endswith(f"\n{row_id},Jeena,2017-18,,,UH Dhun,Kahaani,,,,,,\n")
    rec = editor.find_row("performances", row_id, "Jeena", "2017-18")
    editor.edit_row("performances", row_id, editor.version(rec), {**rec.values, "title": "Kahaani: A Story"},
                    "Jeena", "2017-18", db_path, report)
    with sqlite3.connect(db_path) as db:
        assert db.execute("SELECT title FROM performance WHERE id = ?", (row_id,)).fetchone() == ("Kahaani: A Story",)
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))
    page = asyncio.run(ds.client.get("/-/add-results/event?name=Jeena+2017-18")).text
    assert 'name="title"' in page and "UH Dhun <span class=\"ar-meta\">(Kahaani: A Story)</span>" in page
    page = asyncio.run(ds.client.get(f"/-/add-results/edit?event=Jeena+2017-18&form=performances&id={row_id}")).text
    assert 'name="title" class="ar-mid" value="Kahaani: A Story"' in page


def test_timestamps_in_the_editor(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    row_id = next_id(csv_path)
    editor.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun", "timestamp": "1:02:15"}, db_path, report)
    assert csv_path.read_text().endswith(f"\n{row_id},Jeena,2017-18,,,UH Dhun,,,,1:02:15,,,\n")
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))
    page = asyncio.run(ds.client.get("/-/add-results/event?name=Jeena+2017-18")).text
    assert 'name="livestream" value="https://www.youtube.com/watch?v=k7jCFx5c8BM"' in page
    assert 'name="playlist" value=""' in page
    assert 'name="timestamp" class="ar-time"' in page
    assert 'href="https://www.youtube.com/watch?v=k7jCFx5c8BM&amp;t=3735"' in page and "livestream at 1:02:15" in page
    # An event with no livestream: the build says where it goes, and nothing is written.
    before = csv_path.read_text()
    with pytest.raises(editor.EditError, match="has none; add it to the livestream column"):
        editor.add_row("performances", "A3", "2018-19", {"team": "UH Dhun", "timestamp": "5:00"}, db_path, report)
    assert csv_path.read_text() == before


def test_events_that_gave_no_placings_or_awards_in_the_editor(data):
    db_path, report = data.parent / "t.db", data.parent
    ids.rewrite(data / "results" / "events.csv", {28: {"no_placings": "yes", "no_awards": "yes"}})    # Sangeet Saagar 2014-15
    ids.rewrite(data / "results" / "performances.csv", {91: {"placement": ""}, 92: {"placement": ""}})
    b.build(db_path, report)
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))
    index = asyncio.run(ds.client.get("/-/add-results")).text
    no_awards = index.split("Teams but no awards", 1)[1].split("</section>", 1)[0]
    assert "Sangeet Saagar 2015-16" in no_awards and "Sangeet Saagar 2014-15" not in no_awards
    page = asyncio.run(ds.client.get("/-/add-results/event?name=Sangeet+Saagar+2014-15")).text
    assert "<strong>Gave no placings or awards</strong>" in page
    assert "this event gave no placings, so every team's place is blank" in page
    assert "<strong>This event gave no awards</strong>" in page
    csv_path = data / "results" / "performances.csv"
    before = csv_path.read_text()
    with pytest.raises(editor.EditError, match="Sangeet Saagar 2014-15 gave no placings"):
        editor.add_row("performances", "Sangeet Saagar", "2014-15", {"team": "UH Dhun", "placement": "3"}, db_path, report)
    assert csv_path.read_text() == before


def test_rows_are_found_by_id_wherever_they_are(data):
    """Sorting the file (or adding rows above) doesn't change which row an id is."""
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    header, *rows = csv_path.read_text().splitlines()
    csv_path.write_text("\n".join([header, *reversed(rows)]) + "\n")
    b.build(db_path, report)
    rec = editor.find_row("performances", 2, "Jeena", "2017-18")
    assert rec.values["team"] == "TAMU Swaram"
    editor.edit_row("performances", 2, editor.version(rec), {**rec.values, "notes": "checked"},
                    "Jeena", "2017-18", db_path, report)
    assert editor.row_at("performances", 2)["notes"] == "checked"


def test_rejected_or_stale_edits_change_nothing(data):
    db_path, report = data.parent / "t.db", data.parent
    csv_path = data / "results" / "performances.csv"
    original = csv_path.read_bytes()
    rec = editor.find_row("performances", 2, "Jeena", "2017-18")
    with pytest.raises(editor.EditError, match="unknown team 'Nobody'"):
        editor.edit_row("performances", 2, editor.version(rec), {**rec.values, "team": "Nobody"}, "Jeena", "2017-18",
                        db_path, report)
    with pytest.raises(editor.EditError, match="changed since this page was loaded"):
        editor.edit_row("performances", 2, "0000", {**rec.values, "placement": "4"}, "Jeena", "2017-18",
                        db_path, report)
    with pytest.raises(editor.EditError, match="has no row with id 2 for Jeena 2018-19"):
        editor.edit_row("performances", 2, editor.version(rec), rec.values, "Jeena", "2018-19", db_path, report)
    assert csv_path.read_bytes() == original


def test_rows_written_with_an_alias_or_a_bare_year(data):
    """A row can name the competition by an alias (A3) and the season by its spring year (2017);
    the build reads them as All-American Awaaz 2016-17, and so does the editor."""
    db_path, report = data.parent / "t.db", data.parent
    assert editor.same_event({"competition": "A3", "season": "2017"}, "All-American Awaaz", "2016-17")
    assert editor.same_event({"competition": "all-american awaaz", "season": "2016-17"}, "All-American Awaaz", "2016-17")
    assert not editor.same_event({"competition": "A3", "season": "2018"}, "All-American Awaaz", "2016-17")
    assert not editor.same_event({"competition": "A3", "season": "16-17"}, "All-American Awaaz", "2016-17")
    row_id = int(re.search(r"^(\d+),A3,2016-17,2,", (data / "results" / "performances.csv").read_text(),
                           re.MULTILINE).group(1))
    rec = editor.find_row("performances", row_id, "All-American Awaaz", "2016-17")
    editor.edit_row("performances", row_id, editor.version(rec), {**rec.values, "notes": "checked"},
                    "All-American Awaaz", "2016-17", db_path, report)
    assert editor.find_row("performances", row_id, "All-American Awaaz", "2016-17").values["notes"] == "checked"


def test_changing_a_team_moves_its_awards_and_links(data):
    db_path, report = data.parent / "t.db", data.parent
    links = data / "results" / "links.csv"
    link_id = add_text(links, "Jeena,2017-18,CWRU Dhamakapella,video,https://v.example/a,,")
    b.build(db_path, report)

    rec = editor.find_row("performances", 1, "Jeena", "2017-18")
    result = editor.edit_row("performances", 1, editor.version(rec), {**rec.values, "team": "UH Dhun"},
                             "Jeena", "2017-18", db_path, report)
    assert result.also == ["data/results/awards.csv id 1", "data/results/awards.csv id 3",
                           f"data/results/links.csv id {link_id}"]
    assert ("1st", "UH Dhun") in performances(db_path)
    assert [t for r, t in awards_at(db_path) if r in ("Outstanding Male Solo", "Outstanding Arrangement")] == [
        "UH Dhun", "UH Dhun"]
    assert links.read_text().splitlines()[-1] == f"{link_id},Jeena,2017-18,UH Dhun,video,https://v.example/a,,"


def test_delete_row(data):
    db_path, report = data.parent / "t.db", data.parent
    rec = editor.find_row("performances", 3, "Jeena", "2017-18")
    with pytest.raises(editor.EditError, match="UMiami Tufaan has 2 awards at this event; delete those first"):
        editor.delete_row("performances", 3, editor.version(rec), "Jeena", "2017-18", db_path, report)
    for award_id in (2, 4):     # deleting one doesn't move the other
        rec = editor.find_row("awards", award_id, "Jeena", "2017-18")
        assert editor.delete_row("awards", award_id, editor.version(rec), "Jeena", "2017-18",
                                 db_path, report)["team"] == "UMiami Tufaan"
    assert "UMiami Tufaan" not in {t for _, t in awards_at(db_path)}
    rec = editor.find_row("performances", 3, "Jeena", "2017-18")
    editor.delete_row("performances", 3, editor.version(rec), "Jeena", "2017-18", db_path, report)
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
    change = editor.add_row("performances", "Jeena", "2017-18", {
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
    assert editor.undo_row("performances", change.id, "Jeena", "2017-18", db_path, report)["links"] == 2
    assert links.read_text().splitlines() == original
    assert videos(db_path, "UH Dhun") == []


def test_rejected_videos_change_nothing(data):
    db_path, report = data.parent / "t.db", data.parent
    files = [data / "results" / f for f in ("performances.csv", "links.csv")]
    before = [f.read_bytes() for f in files]
    row = {"team": "UH Dhun", "video_url": "https://youtu.be/main0000000"}
    with pytest.raises(editor.EditError, match="^the Video URL box takes one video"):
        editor.add_row("performances", "Jeena", "2017-18", {**row, "video_url": "https://youtu.be/a https://youtu.be/b"},
                       db_path, report)
    with pytest.raises(editor.EditError, match="^a video in parts has no main video"):
        editor.add_row("performances", "Jeena", "2017-18", {**row, **link_form(("part", "https://a.example", "Part 1"))},
                       db_path, report)
    with pytest.raises(editor.EditError, match="^link 1 has notes but no URL"):
        editor.add_row("performances", "Jeena", "2017-18", {**row, **link_form(("part", "", "Part 2"))}, db_path, report)
    with pytest.raises(editor.EditError, match="^link 1: kind must be one of"):
        editor.add_row("performances", "Jeena", "2017-18", {**row, **link_form(("clip", "https://a.example", ""))},
                       db_path, report)
    # The build's errors name the link as the form does.
    with pytest.raises(editor.EditError, match=r"^link 2: this video is already listed for UH Dhun at this event "
                                               r"\(the video_url in this row\)"):
        editor.add_row("performances", "Jeena", "2017-18", {**row, **link_form(
            ("alternate", "https://youtu.be/other000000", ""),
            ("alternate", "https://www.youtube.com/watch?v=main0000000", ""))}, db_path, report)
    with pytest.raises(editor.EditError, match="^link 1: an alternate needs a main video"):
        editor.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun", **link_form(
            ("alternate", "https://youtu.be/other000000", ""))}, db_path, report)
    assert [f.read_bytes() for f in files] == before


def test_edit_a_teams_links(data):
    db_path, report = data.parent / "t.db", data.parent
    links = data / "results" / "links.csv"
    change = editor.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "https://youtu.be/main0000000",
        **link_form(("video", "https://youtu.be/one00000000", ""), ("video", "https://youtu.be/two00000000", ""),
                    ("video", "https://youtu.be/three000000", ""))}, db_path, report)
    one, two, three = change.links
    rec = editor.find_row("performances", change.id, "Jeena", "2017-18")
    version = lambda n: editor.version(ids.find(links, n))

    # Change the first, remove the second, keep the third, add one.
    result = editor.edit_row("performances", change.id, editor.version(rec), {**rec.values, **link_form(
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
    assert editor.edit_row("performances", change.id, editor.version(rec), {**rec.values, **shown},
                           "Jeena", "2017-18", db_path, report) is None
    before = links.read_bytes()
    with pytest.raises(editor.EditError, match=f"link 1 \\(data/results/links.csv id {one}\\) changed since"):
        editor.edit_row("performances", change.id, editor.version(rec), {**rec.values, **link_form(
            ("video", "https://youtu.be/one00000000", "", one, "0000"))}, "Jeena", "2017-18", db_path, report)
    with pytest.raises(editor.EditError, match="^link 3: this video is already listed"):
        editor.edit_row("performances", change.id, editor.version(rec), {**rec.values, **shown, **link_form(
            ("alternate", "https://youtu.be/main0000000", "", four, version(four)), start=3)},
            "Jeena", "2017-18", db_path, report)
    assert links.read_bytes() == before


def test_deleting_a_team_deletes_its_links(data):
    db_path, report = data.parent / "t.db", data.parent
    links = data / "results" / "links.csv"
    before = links.read_text()
    change = editor.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "https://youtu.be/main0000000",
        **link_form(("alternate", "https://youtu.be/one00000000", ""))}, db_path, report)
    rec = editor.find_row("performances", change.id, "Jeena", "2017-18")
    assert editor.delete_row("performances", change.id, editor.version(rec), "Jeena", "2017-18",
                             db_path, report)["links"] == 1
    assert links.read_text() == before


def test_pages(data):
    db_path = data.parent / "t.db"
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))

    async def run():
        new_id = next_id(data / "results" / "performances.csv")
        index = await ds.client.get("/-/add-results")
        assert index.status_code == 200
        assert "Events with no results" in index.text

        page = await ds.client.get("/-/add-results/event?name=Jeena+2017-18")
        assert page.status_code == 200
        assert "TAMU Swaram" in page.text and 'name="placement"' in page.text
        assert 'value="4"' in page.text     # the next place
        # An award's team is picked from the teams at the event.
        award_teams = re.search(r'<select name="team".*?</select>', page.text, re.DOTALL).group(0)
        assert re.findall(r"<option>(.*?)</option>", award_teams) == [
            "CWRU Dhamakapella", "TAMU Swaram", "UMiami Tufaan"]
        # "Whole team" is hidden for a team category; the page knows each category's kind.
        assert '<option data-kind="team">Outstanding Arrangement</option>' in page.text
        assert '<option data-kind="individual">Outstanding Male Solo</option>' in page.text
        assert '<label class="ar-check ar-whole-team"><input type="checkbox" name="whole_team"' in page.text
        token = page.cookies["ds_csrftoken"]
        cookies = {"ds_csrftoken": token}

        form = {"csrftoken": token, "event": "Jeena 2017-18", "form": "performances",
                "placement": "4", "team": "Nobody"}
        new_team = await ds.client.post("/-/add-results/add", data=form, cookies=cookies)
        assert new_team.status_code == 200
        assert "New team: Nobody" in new_team.text and 'value="Nobody"' in new_team.text

        ok = await ds.client.post("/-/add-results/add", cookies=cookies,
                                  data={**form, "team": "UH Dhun", "source": "asa-xlsx X1"})
        assert ok.status_code == 302
        after = await ds.client.get(ok.headers["location"], cookies=cookies)
        assert "UH Dhun" in after.text and f"Undo: remove data/results/performances.csv id {new_id}" in after.text
        assert 'value="asa-xlsx X1"' in after.text      # source carried over to the next row
        assert 'value="5"' in after.text

        # Datasette is reading the rebuilt database.
        rows = (await ds.client.get("/t/event_results.json?_shape=array&event=Jeena+2017-18")).json()
        assert "UH Dhun" in {r["team"] for r in rows}

        undone = await ds.client.post("/-/add-results/undo", cookies=cookies, data={
            "csrftoken": token, "event": "Jeena 2017-18", "form": "performances", "id": str(new_id)})
        assert undone.status_code == 302
        rows = (await ds.client.get("/t/event_results.json?_shape=array&event=Jeena+2017-18")).json()
        assert "UH Dhun" not in {r["team"] for r in rows}

        # A team with its links: the event page lists every video, the edit page each link.
        assert 'name="link-1-url"' in page.text and "<template>" in page.text
        with_links = await ds.client.post("/-/add-results/add", cookies=cookies, data={
            **form, "team": "UH Dhun", "video_url": "https://youtu.be/main0000000",
            "link-1-kind": "alternate", "link-1-url": "https://youtu.be/alt00000001", "link-1-notes": "From the side",
            "link-2-kind": "alternate", "link-2-url": "", "link-2-notes": ""})
        assert with_links.status_code == 302
        after = await ds.client.get(with_links.headers["location"], cookies=cookies)
        assert ('<a href="https://youtu.be/main0000000">video</a>, '
                '<a href="https://youtu.be/alt00000001" title="From the side">alternate</a>') in after.text
        assert f"Undo: remove data/results/performances.csv id {new_id} and its 1 link" in after.text
        edit_page = await ds.client.get(f"/-/add-results/edit?event=Jeena+2017-18&form=performances&id={new_id}",
                                        cookies=cookies)
        assert 'name="link-1-url" class="ar-url" value="https://youtu.be/alt00000001"' in edit_page.text
        assert 'name="link-1-id"' in edit_page.text and 'name="link-2-url" class="ar-url" value=""' in edit_page.text
        # A rejected link keeps what was typed.
        bad = await ds.client.post("/-/add-results/add", cookies=cookies, data={
            **form, "team": "USC Asli Baat", "link-1-kind": "alternate", "link-1-url": "https://youtu.be/x0000000000"})
        assert bad.status_code == 400 and "an alternate needs a main video" in bad.text
        assert 'value="https://youtu.be/x0000000000"' in bad.text
        undone = await ds.client.post("/-/add-results/undo", cookies=cookies, data={
            "csrftoken": token, "event": "Jeena 2017-18", "form": "performances", "id": str(new_id)})
        assert undone.status_code == 302

        lineup = await ds.client.post("/-/add-results/add", cookies=cookies,
                                      data={**form, "placement": "", "team": "USC Asli Baat"})
        after = await ds.client.get(lineup.headers["location"], cookies=cookies)
        assert "USC Asli Baat" in after.text and 'name="placement" class="ar-num" value=""' in after.text

        # Editing an existing row.
        page = await ds.client.get("/-/add-results/event?name=Jeena+2017-18", cookies=cookies)
        assert "/-/add-results/edit?event=Jeena+2017-18&amp;form=awards&amp;id=1" in page.text
        edit_url = "/-/add-results/edit?event=Jeena+2017-18&form=performances&id=2"
        edit_page = await ds.client.get(edit_url, cookies=cookies)
        assert edit_page.status_code == 200
        assert 'value="TAMU Swaram"' in edit_page.text and "Jeena,2017-18,2,,TAMU Swaram" in edit_page.text
        version = re.search(r'name="version" value="(\w+)"', edit_page.text).group(1)
        fields = {"csrftoken": token, "event": "Jeena 2017-18", "form": "performances", "id": "2",
                  "version": version, "placement": "2", "team": "TAMU Swaram", "notes": "checked",
                  "source": "", "secondary_source": "asa-xlsx Jeena!C2", "action": "save"}
        saved = await ds.client.post("/-/add-results/edit", cookies=cookies, data=fields)
        assert saved.status_code == 302
        assert "Jeena,2017-18,2,,TAMU Swaram,,,,,checked,," in (data / "results" / "performances.csv").read_text()
        # The page it came from is out of date now.
        stale = await ds.client.post("/-/add-results/edit", cookies=cookies, data={**fields, "notes": "again"})
        assert stale.status_code == 400 and "changed since this page was loaded" in stale.text
        award = await ds.client.get("/-/add-results/edit?event=Jeena+2017-18&form=awards&id=1", cookies=cookies)
        assert "<option selected>CWRU Dhamakapella</option>" in award.text
        assert '<label class="ar-check ar-whole-team"><input' in award.text      # Outstanding Male Solo
        arrangement = await ds.client.get("/-/add-results/edit?event=Jeena+2017-18&form=awards&id=3",
                                          cookies=cookies)
        assert '<option data-kind="team" selected>Outstanding Arrangement</option>' in arrangement.text
        assert '<label class="ar-check ar-whole-team" hidden><input' in arrangement.text
        version = re.search(r'name="version" value="(\w+)"', award.text).group(1)
        deleted = await ds.client.post("/-/add-results/edit", cookies=cookies, data={
            "csrftoken": token, "event": "Jeena 2017-18", "form": "awards", "id": "1", "version": version,
            "action": "delete"})
        assert deleted.status_code == 302
        assert "Jeena,2017-18,Outstanding Male Solo," not in (data / "results" / "awards.csv").read_text()

        missing = await ds.client.get("/-/add-results/event?name=Nope")
        assert missing.status_code == 404

    asyncio.run(run())
    assert not re.search(r"UH Dhun", (data / "results" / "performances.csv").read_text().splitlines()[-1])


def test_rows_of_an_event_only_in_ekta(data):
    """A competition only Ekta has isn't in competitions.csv; its rows can still be edited and undone."""
    from test_build import ekta_data

    ekta_data(data)
    raw = data / "ekta" / "raw" / "org_instances.csv"
    raw.write_text(raw.read_text() + "oi_bl26,org_bl,competition,2026,aCappella,Buckeye Laya,,,,,,,,1,,,,,,,\n")
    db_path, report = data.parent / "t.db", data.parent
    b.build(db_path, report)
    change = editor.add_row("performances", "Buckeye Laya", "2025-26", {"placement": "1", "team": "UH Dhun"},
                            db_path, report)
    assert editor.same_event({"competition": "buckeye laya", "season": "2026"}, "Buckeye Laya", "2025-26")
    assert not editor.same_event({"competition": "Jeena", "season": "2025-26"}, "Buckeye Laya", "2025-26")
    rec = editor.find_row("performances", change.id, "Buckeye Laya", "2025-26")
    editor.edit_row("performances", change.id, editor.version(rec), {**rec.values, "placement": "2"},
                    "Buckeye Laya", "2025-26", db_path, report)
    assert performances(db_path, "Buckeye Laya 2025-26") == [("2nd", "UH Dhun")]
    editor.undo_row("performances", change.id, "Buckeye Laya", "2025-26", db_path, report)
    assert performances(db_path, "Buckeye Laya 2025-26") == []
