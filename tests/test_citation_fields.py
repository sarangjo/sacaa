"""A citation that names the columns it backs: "results-post [placement]"."""

import asyncio
import re
import sqlite3
from pathlib import Path

import pytest
from datasette.app import Datasette

import sacaa.build as b
from sacaa import ids

ROOT = Path(__file__).parent.parent
POST, VENUE, ORDER = "https://results.example/post", "https://venue.example", "https://youtu.be/order0000a"


def build(data: Path) -> sqlite3.Connection:
    b.build(data.parent / "t.db", data.parent)
    return sqlite3.connect(data.parent / "t.db")


def page(ds, path: str) -> str:
    response = asyncio.run(ds.client.get(path))
    assert response.status_code == 200, path
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", response.text))


@pytest.fixture
def cited(data):
    # Jeena 2017-18 is event 1; CWRU Dhamakapella (1st) is performance 1 and TAMU Swaram (2nd) is 2.
    ids.rewrite(data / "results" / "events.csv", {1: {
        "date": "2018-02-10", "address": "Austin, TX", "source": f"{POST} [date]; {VENUE} [address, date]"}})
    ids.rewrite(data / "results" / "performances.csv", {
        1: {"show_order": "4", "source": f"{POST} [placement]; {ORDER} 1:02:15 [show_order]"},
        2: {"source": f"{ORDER} 2:00 [ show_order ,show_order]"}})
    return data


def test_citations_name_the_columns_they_back(cited):
    db = build(cited)
    fields = lambda entity, entity_id: db.execute(
        "SELECT s.url, ci.locator, group_concat(cf.field) FROM citation ci JOIN source s ON s.id = ci.source_id"
        " LEFT JOIN citation_field cf ON cf.citation_id = ci.id WHERE ci.entity = ? AND ci.entity_id = ?"
        " GROUP BY ci.id ORDER BY ci.id", (entity, entity_id)).fetchall()
    assert fields("event", 1) == [(POST, None, "date"), (VENUE, None, "address,date"), (None, "Jeena!A2", None)]
    assert fields("performance", 1) == [(POST, None, "placement"), (ORDER, "1:02:15", "show_order"),
                                        (None, "Jeena!B2", None)]
    assert fields("performance", 2) == [(ORDER, "2:00", "show_order"), (None, "Jeena!C2", None)]
    # The citations view shows them; fact_sources spreads a whole-row citation over every column.
    assert db.execute("SELECT fields FROM citations WHERE entity = 'event' AND entity_id = 1"
                      " AND source_url = ?", (VENUE,)).fetchone() == ("address, date",)
    facts = db.execute("SELECT field, source_url, source_key, whole_row FROM fact_sources"
                       " WHERE entity = 'performance' AND entity_id = 1 AND field IN ('placement', 'team')"
                       " ORDER BY field, whole_row").fetchall()
    assert facts == [("placement", POST, None, 0), ("placement", None, "asa-xlsx", 1), ("team", None, "asa-xlsx", 1)]
    assert "notes" not in {f for f, in db.execute("SELECT field FROM fact_column WHERE entity = 'performance'")}

    info = (cited.parent / "info.md").read_text()
    table = info.split("## Sources by fact", 1)[1]
    assert "| Placements | 206 | 1 |" in table and "| Show orders | 1 | 1 |" in table
    assert "| Event dates | 1 | 1 |" in table and "| Event venues | 8 | 1 |" in table


@pytest.mark.parametrize("source, error", [
    ("asa-xlsx Jeena!B2 [placment]", ("names 'placment', which isn't a column of this file; the columns a "
                                      "source can back here are competition, season, placement, show_order, team")),
    ("asa-xlsx [notes]", "names 'notes', which isn't something a source backs"),
    ("asa-xlsx []", "has empty brackets"),
    ("[placement]", "has [placement] with no source before it"),
])
def test_bad_cited_columns_stop_the_build(data, source, error):
    ids.rewrite(data / "results" / "performances.csv", {1: {"source": source}})
    with pytest.raises(SystemExit, match=re.escape(error)):
        build(data)


def test_footnotes_go_next_to_the_facts_they_back(cited):
    build(cited)
    ds = Datasette([str(cited.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    event = page(ds, "/competitions/jeena/2017-18")
    # The ASA spreadsheet backs the whole event, so it's by its name; the post and the venue page
    # back the date, and the venue page the address.
    assert "Jeena 2017-18 [1] " in event
    assert "Feb 10, 2018 [2] [3] " in event
    assert "Austin, TX [3] " in event
    # The placement's source goes by the medal; the show order's by the slot in the running order.
    # A show order that isn't recorded (TAMU Swaram's) has nowhere for its source to go.
    html = asyncio.run(ds.client.get("/competitions/jeena/2017-18")).text
    urls = {n: url for n, url in re.findall(r'<li id="note-(\d+)">\s*(?:<a href="([^"]*)")?', html)}
    noted = lambda pattern: [urls[n] for n in re.findall(r'#note-(\d+)', re.search(pattern, html).group(1))]
    assert noted(r'class="medal p1">1st</span><sup class="cite">(.*?)</sup>') == [POST, ""]
    assert noted(r'class="medal p2">2nd</span><sup class="cite">(.*?)</sup>') == [""]
    assert noted(r'<td class="num">4<sup class="cite">(.*?)</sup>') == [f"{ORDER}?t=3735"]
    assert "2:00" not in event
    # A team's page doesn't show the show order, so a source for just that isn't noted there.
    assert "1:02:15" not in page(ds, "/teams/cwru-dhamakapella")


def test_a_piece_filled_from_awards_gets_the_sources_of_its_song():
    from sacaa.sets_from_awards import citations
    assert citations("results-post [people]; https://youtu.be/abc 1:00 [song, people]; asa-xlsx A3!L7",
                     "notes-post [category]") == ["https://youtu.be/abc 1:00", "asa-xlsx A3!L7"]


def test_the_editor_keeps_a_citations_columns():
    from sacaa.editor import clean_links
    assert clean_links("https://youtu.be/abc?si=XYZ 1:02 [show_order]; https://youtu.be/d?si=Q[placement]") == (
        "https://youtu.be/abc 1:02 [show_order]; https://youtu.be/d[placement]")
