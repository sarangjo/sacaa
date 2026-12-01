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

        missing = await ds.client.get("/-/add-results/event?name=Nope")
        assert missing.status_code == 404

    asyncio.run(run())
    assert not re.search(r"UH Dhun", (data / "results" / "performances.csv").read_text().splitlines()[-1])
