"""The add-results editor (sacaa/editor.py): CSV changes and the Datasette pages."""

import asyncio
import re
import shutil
import sqlite3
from pathlib import Path

import pytest
from datasette.app import Datasette

import sacaa.build as b
from sacaa import editor

ROOT = Path(__file__).parent.parent
FIXTURE = Path(__file__).parent / "fixtures" / "data"


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    shutil.copytree(FIXTURE, d)
    monkeypatch.setattr(b, "DATA", d)
    monkeypatch.setattr(b, "DEFAULT_REPORT", tmp_path / "report.md")
    b.build(tmp_path / "t.db", tmp_path / "report.md")
    return d


def performances(db_path, event="Jeena 2017-18"):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT result, team FROM event_results WHERE event = ? AND section != 'award'",
                          (event,)).fetchall()


def test_add_and_undo(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    csv_path = data / "results" / "performances.csv"
    original = csv_path.read_bytes()
    line = len(csv_path.read_text().splitlines()) + 1

    change = editor.add_row("performances", "Jeena", "2017-18",
                            {"placement": "4", "team": "Dhun A Cappella", "notes": "a, b", "ignored": "x"},
                            db_path, report)
    assert change.line == line
    assert csv_path.read_text().endswith('\nJeena,2017-18,4,Dhun A Cappella,,"a, b",,\n')
    assert ("4th", "UH Dhun") in performances(db_path)

    removed = editor.undo_row("performances", line, "Jeena", "2017-18", db_path, report)
    assert removed["team"] == "Dhun A Cappella"
    assert csv_path.read_bytes() == original
    assert ("4th", "UH Dhun") not in performances(db_path)


@pytest.mark.parametrize("url, cleaned", [
    ("https://youtu.be/abc123?si=XyZ_09-a", "https://youtu.be/abc123"),
    ("https://youtu.be/abc123?si=XyZ&t=95", "https://youtu.be/abc123?t=95"),
    ("https://www.youtube.com/watch?v=abc123&si=XyZ", "https://www.youtube.com/watch?v=abc123"),
    ("https://youtu.be/abc123?t=95", "https://youtu.be/abc123?t=95"),             # nothing to drop
    ("https://example.com/page?si=keep", "https://example.com/page?si=keep"),   # not YouTube
])
def test_strip_share_id(url, cleaned):
    assert editor.strip_share_id(url) == cleaned


def test_share_ids_are_dropped_when_a_row_is_saved(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    change = editor.add_row("performances", "Jeena", "2017-18", {
        "team": "UH Dhun", "video_url": "https://youtu.be/abc123?si=XyZ",
        "source": "https://youtu.be/full?si=Q 1:02:15; asa-xlsx Jeena!B2"}, db_path, report)
    row = editor.row_at("performances", change.line)
    assert row["video_url"] == "https://youtu.be/abc123"
    assert row["source"] == "https://youtu.be/full 1:02:15; asa-xlsx Jeena!B2"
    rec = editor.find_row("performances", change.line, "Jeena", "2017-18")
    editor.edit_row("performances", change.line, rec.version, {**rec.values, "video_url": "https://youtu.be/new?si=R"},
                    "Jeena", "2017-18", db_path, report)
    assert editor.row_at("performances", change.line)["video_url"] == "https://youtu.be/new"


def test_lineup_rows_keep_the_place_blank(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    change = editor.add_row("performances", "Jeena", "2017-18", {"team": "UH Dhun"}, db_path, report)
    assert ("competed", "UH Dhun") in performances(db_path)
    assert editor.row_at("performances", change.line)["placement"] == ""


def test_rejected_row_changes_nothing(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    csv_path = data / "results" / "performances.csv"
    original, before = csv_path.read_bytes(), performances(db_path)

    with pytest.raises(editor.EditError, match="^unknown team 'Nobody'"):
        editor.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "Nobody"}, db_path, report)
    with pytest.raises(editor.EditError, match="already listed"):
        editor.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "TAMU Swaram"},
                       db_path, report)
    with pytest.raises(editor.EditError, match="needs a team"):
        editor.add_row("performances", "Jeena", "2017-18", {"placement": "4"}, db_path, report)
    assert csv_path.read_bytes() == original
    assert performances(db_path) == before


def test_new_issues_are_reported(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    change = editor.add_row("awards", "Jeena", "2017-18",
                            {"category": "Outstanding Male Solo", "team": "TAMU Swaram"}, db_path, report)
    assert change.new_issues == [("info", "Outstanding Male Solo: no winner name recorded.")]


def test_awards_go_to_teams_at_the_event(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    awards = data / "results" / "awards.csv"
    original = awards.read_bytes()
    with pytest.raises(editor.EditError, match="^UH Dhun isn't in data/results/performances.csv for Jeena 2017-18"):
        editor.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Male Solo", "team": "UH Dhun"},
                       db_path, report)
    with pytest.raises(editor.EditError, match="needs a team"):
        editor.add_row("awards", "Jeena", "2017-18", {"category": "Outstanding Male Solo"}, db_path, report)
    assert awards.read_bytes() == original


def test_undo_refuses_a_row_it_did_not_just_add(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    change = editor.add_row("performances", "Jeena", "2017-18", {"placement": "4", "team": "UH Dhun"},
                            db_path, report)
    with pytest.raises(editor.EditError, match="no longer the last row"):
        editor.undo_row("performances", change.line - 1, "Jeena", "2017-18", db_path, report)
    with pytest.raises(editor.EditError, match="no longer the last row"):
        editor.undo_row("performances", change.line, "Jeena", "2018-19", db_path, report)


def awards_at(db_path, event="Jeena 2017-18"):
    with sqlite3.connect(db_path) as db:
        return db.execute("SELECT result, team FROM event_results WHERE event = ? AND section = 'award'"
                          " ORDER BY data_ref", (event,)).fetchall()


def test_edit_row(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    csv_path = data / "results" / "performances.csv"
    before = csv_path.read_text().splitlines()
    rec = editor.find_row("performances", 3, "Jeena", "2017-18")
    assert rec.values["team"] == "TAMU Swaram"

    values = {**rec.values, "placement": "4", "notes": "moved, per the results post"}
    assert editor.edit_row("performances", 3, rec.version, values, "Jeena", "2017-18", db_path, report).also == []
    after = csv_path.read_text().splitlines()
    assert after[2] == 'Jeena,2017-18,4,TAMU Swaram,,"moved, per the results post",,asa-xlsx Jeena!C2'
    assert after[:2] + after[3:] == before[:2] + before[3:]      # no other line touched
    assert ("4th", "TAMU Swaram") in performances(db_path)

    # Saving what's already there changes nothing.
    rec = editor.find_row("performances", 3, "Jeena", "2017-18")
    assert editor.edit_row("performances", 3, rec.version, rec.values, "Jeena", "2017-18", db_path, report) is None


def test_rejected_or_stale_edits_change_nothing(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    csv_path = data / "results" / "performances.csv"
    original = csv_path.read_bytes()
    rec = editor.find_row("performances", 3, "Jeena", "2017-18")
    with pytest.raises(editor.EditError, match="unknown team 'Nobody'"):
        editor.edit_row("performances", 3, rec.version, {**rec.values, "team": "Nobody"}, "Jeena", "2017-18",
                        db_path, report)
    with pytest.raises(editor.EditError, match="changed since this page was loaded"):
        editor.edit_row("performances", 3, "0000", {**rec.values, "placement": "4"}, "Jeena", "2017-18",
                        db_path, report)
    with pytest.raises(editor.EditError, match="isn't a row for Jeena 2018-19"):
        editor.edit_row("performances", 3, rec.version, rec.values, "Jeena", "2018-19", db_path, report)
    assert csv_path.read_bytes() == original


def test_rows_written_with_an_alias_or_a_bare_year(data):
    """A row can name the competition by an alias (A3) and the season by its spring year (2017);
    the build reads them as All-American Awaaz 2016-17, and so does the editor."""
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    assert editor.same_event({"competition": "A3", "season": "2017"}, "All-American Awaaz", "2016-17")
    assert editor.same_event({"competition": "all-american awaaz", "season": "2016-17"}, "All-American Awaaz", "2016-17")
    assert not editor.same_event({"competition": "A3", "season": "2018"}, "All-American Awaaz", "2016-17")
    assert not editor.same_event({"competition": "A3", "season": "16-17"}, "All-American Awaaz", "2016-17")
    line = next(n for n, row in enumerate((data / "results" / "performances.csv").read_text().splitlines(), start=1)
                if row.startswith("A3,2016-17,2,"))
    rec = editor.find_row("performances", line, "All-American Awaaz", "2016-17")
    editor.edit_row("performances", line, rec.version, {**rec.values, "notes": "checked"},
                    "All-American Awaaz", "2016-17", db_path, report)
    assert editor.find_row("performances", line, "All-American Awaaz", "2016-17").values["notes"] == "checked"


def test_changing_a_team_moves_its_awards_and_links(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    links = data / "results" / "links.csv"
    links.write_text(links.read_text() + "Jeena,2017-18,CWRU Dhamakapella,alternate,https://v.example/a,,\n")
    b.build(db_path, report)
    link_line = len(links.read_text().splitlines())

    rec = editor.find_row("performances", 2, "Jeena", "2017-18")
    result = editor.edit_row("performances", 2, rec.version, {**rec.values, "team": "UH Dhun"},
                             "Jeena", "2017-18", db_path, report)
    assert result.also == ["data/results/awards.csv line 2", "data/results/awards.csv line 4",
                           f"data/results/links.csv line {link_line}"]
    assert ("1st", "UH Dhun") in performances(db_path)
    assert [t for r, t in awards_at(db_path) if r in ("Outstanding Male Solo", "Outstanding Arrangement")] == [
        "UH Dhun", "UH Dhun"]
    assert links.read_text().splitlines()[-1] == "Jeena,2017-18,UH Dhun,alternate,https://v.example/a,,"


def test_delete_row(data):
    db_path, report = data.parent / "t.db", data.parent / "report.md"
    rec = editor.find_row("performances", 4, "Jeena", "2017-18")
    with pytest.raises(editor.EditError, match="UMiami Tufaan has 2 awards at this event; delete those first"):
        editor.delete_row("performances", 4, rec.version, "Jeena", "2017-18", db_path, report)
    for line in (5, 3):         # the later one first, so the other keeps its line
        rec = editor.find_row("awards", line, "Jeena", "2017-18")
        assert editor.delete_row("awards", line, rec.version, "Jeena", "2017-18", db_path, report)["team"] == \
            "UMiami Tufaan"
    assert "UMiami Tufaan" not in {t for _, t in awards_at(db_path)}
    rec = editor.find_row("performances", 4, "Jeena", "2017-18")
    editor.delete_row("performances", 4, rec.version, "Jeena", "2017-18", db_path, report)
    assert performances(db_path) == [("1st", "CWRU Dhamakapella"), ("2nd", "TAMU Swaram")]


def test_pages(data):
    db_path = data.parent / "t.db"
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))

    async def run():
        line = len((data / "results" / "performances.csv").read_text().splitlines()) + 1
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
        token = page.cookies["ds_csrftoken"]
        cookies = {"ds_csrftoken": token}

        form = {"csrftoken": token, "event": "Jeena 2017-18", "form": "performances",
                "placement": "4", "team": "Nobody"}
        bad = await ds.client.post("/-/add-results/add", data=form, cookies=cookies)
        assert bad.status_code == 400
        assert "unknown team" in bad.text and 'value="Nobody"' in bad.text

        ok = await ds.client.post("/-/add-results/add", cookies=cookies,
                                  data={**form, "team": "UH Dhun", "source": "asa-xlsx X1"})
        assert ok.status_code == 302
        after = await ds.client.get(ok.headers["location"], cookies=cookies)
        assert "UH Dhun" in after.text and f"Undo: remove line {line}" in after.text
        assert 'value="asa-xlsx X1"' in after.text      # source carried over to the next row
        assert 'value="5"' in after.text

        # Datasette is reading the rebuilt database.
        rows = (await ds.client.get("/t/event_results.json?_shape=array&event=Jeena+2017-18")).json()
        assert "UH Dhun" in {r["team"] for r in rows}

        undone = await ds.client.post("/-/add-results/undo", cookies=cookies, data={
            "csrftoken": token, "event": "Jeena 2017-18", "form": "performances", "line": str(line)})
        assert undone.status_code == 302
        rows = (await ds.client.get("/t/event_results.json?_shape=array&event=Jeena+2017-18")).json()
        assert "UH Dhun" not in {r["team"] for r in rows}

        lineup = await ds.client.post("/-/add-results/add", cookies=cookies,
                                      data={**form, "placement": "", "team": "USC Asli Baat"})
        after = await ds.client.get(lineup.headers["location"], cookies=cookies)
        assert "USC Asli Baat" in after.text and 'name="placement" class="ar-num" value=""' in after.text

        # Editing an existing row.
        page = await ds.client.get("/-/add-results/event?name=Jeena+2017-18", cookies=cookies)
        assert "/-/add-results/edit?event=Jeena+2017-18&amp;form=awards&amp;line=2" in page.text
        edit_url = "/-/add-results/edit?event=Jeena+2017-18&form=performances&line=3"
        edit_page = await ds.client.get(edit_url, cookies=cookies)
        assert edit_page.status_code == 200
        assert 'value="TAMU Swaram"' in edit_page.text and "Jeena,2017-18,2,TAMU Swaram" in edit_page.text
        version = re.search(r'name="version" value="(\w+)"', edit_page.text).group(1)
        fields = {"csrftoken": token, "event": "Jeena 2017-18", "form": "performances", "line": "3",
                  "version": version, "placement": "2", "team": "TAMU Swaram", "notes": "checked",
                  "source": "", "secondary_source": "asa-xlsx Jeena!C2", "action": "save"}
        saved = await ds.client.post("/-/add-results/edit", cookies=cookies, data=fields)
        assert saved.status_code == 302
        assert "Jeena,2017-18,2,TAMU Swaram,,checked,," in (data / "results" / "performances.csv").read_text()
        # The page it came from is out of date now.
        stale = await ds.client.post("/-/add-results/edit", cookies=cookies, data={**fields, "notes": "again"})
        assert stale.status_code == 400 and "changed since this page was loaded" in stale.text
        award = await ds.client.get("/-/add-results/edit?event=Jeena+2017-18&form=awards&line=2", cookies=cookies)
        assert "<option selected>CWRU Dhamakapella</option>" in award.text
        version = re.search(r'name="version" value="(\w+)"', award.text).group(1)
        deleted = await ds.client.post("/-/add-results/edit", cookies=cookies, data={
            "csrftoken": token, "event": "Jeena 2017-18", "form": "awards", "line": "2", "version": version,
            "action": "delete"})
        assert deleted.status_code == 302
        assert "Jeena,2017-18,Outstanding Male Solo," not in (data / "results" / "awards.csv").read_text()

        missing = await ds.client.get("/-/add-results/event?name=Nope")
        assert missing.status_code == 404

    asyncio.run(run())
    assert not re.search(r"UH Dhun", (data / "results" / "performances.csv").read_text().splitlines()[-1])
