"""An event's four results sources: teams_source, lineup_source, placings_source and awards_source."""

import asyncio
import re
import sqlite3
from pathlib import Path

import pytest
from datasette.app import Datasette

import sacaa.build as b
from sacaa import edits, ids

ROOT = Path(__file__).parent.parent
TEAMS, ORDER, PLACES, AWARDS = ("https://teams.example/post", "https://youtu.be/livelive000",
                                "https://results.example/post", "https://awards.example/post")


def build(data: Path) -> sqlite3.Connection:
    b.build(data.parent / "t.db", data.parent)
    return sqlite3.connect(data.parent / "t.db")


def page(ds, path: str) -> str:
    response = asyncio.run(ds.client.get(path))
    assert response.status_code == 200, path
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", response.text))


@pytest.fixture
def linked(data):
    # Jeena 2017-18 (event 1): CWRU Dhamakapella 1st (performance 1), TAMU Swaram 2nd (2), UMiami
    # Tufaan 3rd (3); awards 1-4. Performance 1 has a slot and a source of its own for its placement.
    ids.rewrite(data / "results" / "events.csv", {1: {
        "teams_source": TEAMS, "lineup_source": f"{ORDER} 0:05:00", "placings_source": f"{PLACES} p. 2",
        "awards_source": AWARDS}})
    ids.rewrite(data / "results" / "performances.csv", {
        1: {"show_order": "4", "source": "https://cwru.example/post [placement]"}})
    return data


def test_an_events_links_back_its_results(linked):
    db = build(linked)
    assert db.execute("SELECT covers, s.url, locator, role FROM citation ci JOIN source s ON s.id = ci.source_id"
                      " WHERE entity = 'event' AND entity_id = 1 AND covers IS NOT NULL ORDER BY ci.id").fetchall() == [
        ("teams", TEAMS, None, "primary"), ("lineup", ORDER, "0:05:00", "primary"),
        ("placings", PLACES, "p. 2", "primary"), ("awards", AWARDS, None, "primary")]
    # Each backs its part for every performance or award at the event, and nothing of the event itself.
    facts = lambda entity, entity_id, field: db.execute(
        "SELECT source_url, covers FROM fact_sources WHERE entity = ? AND entity_id = ? AND field = ?"
        " AND role = 'primary' ORDER BY covers IS NULL, source_url", (entity, entity_id, field)).fetchall()
    assert facts("performance", 1, "placement") == [(PLACES, "placings"), ("https://cwru.example/post", None)]
    assert facts("performance", 3, "placement") == [(PLACES, "placings")]
    assert facts("performance", 3, "show_order") == [(ORDER, "lineup")]
    # A line-up lists every team, so it backs who competed too.
    assert facts("performance", 2, "team") == facts("performance", 2, "season") == [(TEAMS, "teams"), (ORDER, "lineup")]
    assert facts("award", 4, "people") == facts("award", 4, "category") == [(AWARDS, "awards")]
    assert facts("event", 1, "date") == []
    assert db.execute("SELECT covers FROM citations WHERE source_url = ?", (AWARDS,)).fetchone() == ("awards",)

    info, issues = (linked.parent / "info.md").read_text(), (linked.parent / "issues.md").read_text()
    table = info.split("## Sources by fact", 1)[1]
    assert "| Placements | 206 | 3 |" in table and "| Show orders | 1 | 1 |" in table
    assert "| Teams that competed | " in table and "| Awards | " in table
    missing = issues.split("## Events missing a results source", 1)[1]
    assert "Jeena 2017-18 —" not in missing
    assert "- Jeena 2018-19 — teams_source, placings_source, awards_source — `data/results/events.csv id 2`" in missing


def test_a_line_up_stands_in_for_the_list_of_teams(data):
    # Jeena 2018-19 (events.csv id 2): a line-up but no list of teams, and a team that didn't place.
    ids.rewrite(data / "results" / "events.csv", {2: {"lineup_source": ORDER}})
    ids.append(data / "results" / "performances.csv",
               {"competition": "Jeena", "season": "2018-19", "show_order": "1", "team": "BU Suno"})
    db = build(data)
    perf = db.execute("SELECT p.id FROM performance p JOIN team t ON t.id = p.team_id JOIN event e ON e.id = p.event_id"
                      " WHERE t.name = 'BU Suno' AND e.season = '2018-19'").fetchone()[0]
    assert db.execute("SELECT source_url, covers FROM fact_sources WHERE entity = 'performance' AND entity_id = ?"
                      " AND field = 'team'", (perf,)).fetchall() == [(ORDER, "lineup")]
    missing = (data.parent / "issues.md").read_text().split("## Events missing a results source", 1)[1]
    assert "- Jeena 2018-19 — placings_source, awards_source — `data/results/events.csv id 2`" in missing
    # On the team's page, the line-up backs "Competed".
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    team = page(ds, "/teams/bu-suno")
    assert "youtu.be/livelive000" in team


def test_a_list_of_teams_beside_a_line_up_is_not_a_to_do(data):
    """With a line-up, an event doesn't need a list of teams, but one given anyway still backs teams
    that are recorded: no "no teams are recorded yet" note."""
    ids.rewrite(data / "results" / "events.csv", {2: {"teams_source": TEAMS, "lineup_source": ORDER}})
    ids.append(data / "results" / "performances.csv",
               {"competition": "Jeena", "season": "2018-19", "show_order": "1", "team": "BU Suno"})
    db = build(data)
    assert db.execute("SELECT message FROM import_issue WHERE kind = 'event_link_without_results'"
                      " AND data_ref = 'data/results/events.csv id 2'").fetchall() == []


def test_a_link_for_results_not_recorded_yet_is_a_to_do(data):
    # Yaadein 2014-15 (events.csv id 69) has no teams yet.
    ids.rewrite(data / "results" / "events.csv", {69: {"placings_source": PLACES}})
    db = build(data)
    assert db.execute("SELECT severity, data_ref, message FROM import_issue WHERE kind = 'event_link_without_results'"
                      ).fetchall() == [("info", "data/results/events.csv id 69", ("Yaadein 2014-15: placings_source is "
                                        "given, but no placings are recorded yet; add them from it."))]


@pytest.mark.parametrize("event, values, error", [
    (1, {"placings_source": f"{PLACES}; https://other.example"}, ("placings_source holds one source, the one that "
                                                                 "gives the event's placings")),
    (1, {"awards_source": f"{AWARDS} [people]"}, "awards_source backs the event's awards already, so it takes no"),
    (1, {"teams_source": "no-such-key"}, "teams_source 'no-such-key' is neither a key in data/sources.csv nor a URL"),
    (76, {"lineup_source": ORDER}, ("All-American Awaaz 2019-20 was cancelled, so it has no line-up; leave "
                                   "lineup_source blank")),
    (28, {"no_awards": "yes", "awards_source": AWARDS}, ("Sangeet Saagar 2014-15 gave no awards (no_awards in "
                                                        "data/results/events.csv), so leave awards_source blank")),
])
def test_bad_event_links_stop_the_build(data, event, values, error):
    ids.rewrite(data / "results" / "events.csv", {event: values})
    with pytest.raises(SystemExit, match=re.escape(error)):
        build(data)


def test_event_links_are_footnotes_by_their_headings(linked):
    build(linked)
    ds = Datasette([str(linked.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    html = asyncio.run(ds.client.get("/competitions/jeena/2017-18")).text
    urls = {n: url for n, url in re.findall(r'<li id="note-(\d+)">\s*(?:<a href="([^"]*)")?', html)}
    noted = lambda pattern: [urls[n] for n in re.findall(r"#note-(\d+)", re.search(pattern, html).group(1))]
    # Only some teams have a slot, so the placings table lists the teams: its heading has both.
    assert noted(r"<h2>Placings(.*?)</h2>") == [PLACES, TEAMS]
    assert noted(r"<h2>Running order(.*?)</h2>") == [f"{ORDER}?t=300"]
    assert noted(r"<h2>Awards(.*?)</h2>") == [AWARDS]
    # Not repeated by each row: a medal has only its own sources.
    assert noted(r'class="medal p1">1st</span><sup class="cite">(.*?)</sup>') == ["https://cwru.example/post", ""]
    assert "p. 2" in page(ds, "/competitions/jeena/2017-18")
    # A team's page has no headings for the event, so its medal and awards carry the links.
    team = asyncio.run(ds.client.get("/teams/tamu-swaram")).text
    turls = {n: url for n, url in re.findall(r'<li id="note-(\d+)">\s*(?:<a href="([^"]*)")?', team)}
    medal = re.search(r'class="medal p2">2nd</span><sup class="cite">((?:(?!</sup>).)*)</sup></td>\s*'
                      r'<td><a href="/competitions/jeena/2017-18"', team).group(1)
    assert [turls[n] for n in re.findall(r"#note-(\d+)", medal)] == [PLACES, ""]
    cwru = asyncio.run(ds.client.get("/teams/cwru-dhamakapella")).text
    assert f'href="{AWARDS}"' in cwru          # its awards there


def test_one_post_for_teams_and_placings_is_one_note(data):
    ids.rewrite(data / "results" / "events.csv", {1: {"teams_source": PLACES, "placings_source": PLACES}})
    build(data)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    html = asyncio.run(ds.client.get("/competitions/jeena/2017-18")).text
    assert len(re.findall(r"#note-", re.search(r"<h2>Placings(.*?)</h2>", html).group(1))) == 1


REF = "data/results/events.csv id 1"           # Jeena 2017-18, whose livestream is k7jCFx5c8BM


def test_the_editor_saves_an_events_links(data):
    db_path, reports, events = data.parent / "t.db", data.parent, data / "results" / "events.csv"
    before = events.read_text()
    row = edits.event_row(REF)
    # The results announced in the livestream.
    row["placings_source"] = f"{ORDER}?si=abc 2:41:10"
    assert edits.save_event("Jeena", "2017-18", REF, row, db_path, reports) == []
    assert ids.find(events, 1).values["placings_source"] == f"{ORDER} 2:41:10"     # YouTube's share id stripped
    assert edits.event_row(REF)["placings_source"] == f"{ORDER} 2:41:10"
    # The rest of the file, and the rest of the row, are as they were.
    assert [line for line in events.read_text().splitlines() if not line.startswith("1,")] == [
        line for line in before.splitlines() if not line.startswith("1,")]
    assert edits.save_event("Jeena", "2017-18", REF, edits.event_row(REF), db_path, reports) is None
    # A rejected source puts the file back.
    text = events.read_text()
    with pytest.raises(edits.EditError, match="^awards_source holds one source"):
        edits.save_event("Jeena", "2017-18", REF, {**edits.event_row(REF), "awards_source": "a; b"}, db_path, reports)
    assert events.read_text() == text
    # An event that has no row yet (one from Ekta) gets one, with just what was typed.
    new = edits.save_event("Jeena", "2030-31", "ekta 123", {"placings_source": PLACES}, db_path, reports)
    assert ("info", "Jeena 2030-31: placings_source is given, but no placings are recorded yet; add them from it."
            ) in new
    last = ids.raw_records(events)[2][-1].values
    assert (last["competition"], last["season"], last["placings_source"], last["date"]) == (
        "Jeena", "2030-31", PLACES, "")


def test_the_editor_saves_an_events_livestream_and_playlist(data):
    db_path, reports, events = data.parent / "t.db", data.parent, data / "results" / "events.csv"
    row = edits.event_row(REF)
    assert row["livestream"] == "https://www.youtube.com/watch?v=k7jCFx5c8BM" and row["playlist"] == ""
    playlist = "https://www.youtube.com/playlist?list=PLjeena2017"
    assert edits.save_event("Jeena", "2017-18", REF, {
        **row, "livestream": "https://youtu.be/newlive0000?si=abc", "playlist": playlist}, db_path, reports) == []
    assert (ids.find(events, 1).values["livestream"], ids.find(events, 1).values["playlist"]) == (
        "https://youtu.be/newlive0000", playlist)
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT livestream, playlist FROM event WHERE id = 1").fetchone() == (
        "https://youtu.be/newlive0000", playlist)
    # The build's checks hold: a single video isn't a playlist, and the file is put back.
    text = events.read_text()
    with pytest.raises(edits.EditError, match="^playlist is a single YouTube video"):
        edits.save_event("Jeena", "2017-18", REF, {**edits.event_row(REF), "playlist": "https://youtu.be/oneset00000"},
                         db_path, reports)
    assert events.read_text() == text
    # Clearing the livestream clears it.
    edits.save_event("Jeena", "2017-18", REF, {**edits.event_row(REF), "livestream": ""}, db_path, reports)
    assert ids.find(events, 1).values["livestream"] == ""


def test_the_editors_event_page_has_the_details_form(linked, client):
    build(linked)
    html = client.get("/competitions/jeena/2017-18").text
    assert 'action="/competitions/jeena/2017-18/details"' in html
    assert f'name="placings_source" class="src" value="{PLACES} p. 2"' in html and "Line-up (running order)" in html
    assert "4 of 4 results sources" in html
    assert ('name="livestream" value="https://www.youtube.com/watch?v=k7jCFx5c8BM"' in html
            and 'href="https://www.youtube.com/watch?v=k7jCFx5c8BM" target="_blank" rel="noopener">open</a>' in html)
    assert 'name="playlist" value=""' in html


def test_saving_an_events_details_through_the_form(data, client):
    events = data / "results" / "events.csv"
    base = "/competitions/jeena/2017-18"
    before = events.read_text()
    page = client.get(base).text
    version = re.search(r'name="version" value="(\w+)"', page).group(1)
    row = {**edits.event_row(REF), "version": version}
    post = lambda **fields: client.post(base + "/details", data={**row, **fields}, follow_redirects=False)
    # A rejected save shows the error and what was typed, with the details open.
    bad = post(livestream="https://www.youtube.com/playlist?list=PLx")
    assert bad.status_code == 400 and "livestream is a YouTube playlist; put it in playlist" in bad.text
    assert 'name="livestream" value="https://www.youtube.com/playlist?list=PLx"' in bad.text
    assert '<details class="card" id="details" open>' in bad.text
    assert events.read_text() == before
    # It has awards, so it can't be marked as giving none.
    flagged = post(no_awards="yes")
    assert flagged.status_code == 400 and "Jeena 2017-18 gave no awards (no_awards in" in flagged.text
    # A good one is saved: the date, venue and format too.
    good = post(livestream="https://youtu.be/newlive0000", date="2018-02-10", venue="Bass Concert Hall",
                format="in-person")
    assert good.status_code == 303
    rec = ids.find(events, 1).values
    assert (rec["livestream"], rec["date"], rec["venue"], rec["format"], rec["no_awards"], rec["status"]) == (
        "https://youtu.be/newlive0000", "2018-02-10", "Bass Concert Hall", "in-person", "", "held")
    assert "Saved the event&#39;s details (data/results/events.csv id 1)." in client.get(base).text
    # The page it came from is out of date now.
    stale = post(notes="again")
    assert stale.status_code == 400 and "changed since this page was loaded" in stale.text
