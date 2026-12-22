"""sacaa/web.py: the archive's own pages."""

import asyncio
import csv
import html
import json
import re
import sqlite3
import urllib.parse
from pathlib import Path

import pytest
from datasette.app import Datasette

import sacaa.build as b
from sacaa import ids, web

ROOT = Path(__file__).parent.parent


def test_slugs():
    assert web.slugify("Nasha at Virginia Tech") == "nasha-at-virginia-tech"
    assert web.slugify("Mehfil@UCSB") == "mehfil-ucsb"
    assert web.slugify("Sargam Café!") == "sargam-cafe"
    # A clash gets the circuit (or type), then the id.
    rows = [{"id": 1, "name": "Awaaz", "extra": "A Cappella"}, {"id": 2, "name": "Awaaz", "extra": "Fusion"},
            {"id": 3, "name": "Awaaz", "extra": "Fusion"}]
    assert web._unique_slugs(rows) == {1: "awaaz", 2: "awaaz-fusion", 3: "awaaz-3"}


@pytest.mark.parametrize("value, expected", [
    ("2017-11-11", "Nov 11, 2017"), ("2017-11", "Nov 2017"), ("spring 2017", "spring 2017"), (None, "")])
def test_nice_date(value, expected):
    assert web.nice_date(value) == expected


def test_small_helpers():
    assert web.short_url("https://www.facebook.com/events/123/?x=1") == "facebook.com/events/123"
    assert web.place("BLOOMINGTON", "IN") == "Bloomington, IN"
    assert web.place("Boston", None) == "Boston"
    assert web.at_time("https://youtu.be/abc", "1:02:15") == "https://youtu.be/abc?t=3735"
    assert web.at_time("https://www.youtube.com/watch?v=abc", "2:05") == "https://www.youtube.com/watch?v=abc&t=125"
    assert web.at_time("https://example.com/v", "2:05") == "https://example.com/v"
    assert [web.ordinal(n) for n in (1, 2, 3, 4, 11, 12, 13, 21, 22)] == [
        "1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd"]


def test_profile_links():
    row = {"website": "ucbindus.com", "email": "team@example.edu", "instagram": "busuno", "tiktok": "@bu.suno",
           "facebook": "https://www.facebook.com/busuno", "twitter": "n/a", "snapchat": "NA", "apple_music": "not-a-link",
           "youtube": "youtube.com/@busuno"}
    assert web.profile_links(row) == [
        {"label": "Website", "url": "https://ucbindus.com"},
        {"label": "Instagram", "url": "https://www.instagram.com/busuno"},
        {"label": "TikTok", "url": "https://www.tiktok.com/@bu.suno"},
        {"label": "Facebook", "url": "https://www.facebook.com/busuno"},
        {"label": "YouTube", "url": "https://youtube.com/@busuno"},
        {"label": "team@example.edu", "url": "mailto:team@example.edu"}]
    # Placeholders ("N/A", "TBD") aren't links.
    assert web.profile_links({"website": "N/A", "email": "n/a", "instagram": "TBD"}) == []


def test_footnotes_are_numbered_by_first_use():
    def c(source_id, role="primary", locator=None):
        return {"source_id": source_id, "role": role, "locator": locator, "key": f"s{source_id}", "title": None,
                "url": "https://youtu.be/v" if source_id == 2 else None, "type": None, "author": None,
                "published": None}
    notes = web.Notes()
    assert notes.cite([c(1, "secondary", "Jeena!E2"), c(2, locator="1:00")]) == [1, 2]
    # The same compilation at another cell is the same note; a video at another time is a new one.
    assert notes.cite([c(1, "secondary", "Jeena!E3"), c(2, locator="2:00"), c(2, locator="1:00")]) == [1, 3, 2]
    assert [(n["n"], n["title"], n["locator"], n["url"]) for n in notes.items] == [
        (1, "s1", None, None), (2, "youtu.be/v", "1:00", "https://youtu.be/v?t=60"),
        (3, "youtu.be/v", "2:00", "https://youtu.be/v?t=120")]


@pytest.fixture
def pages(data):
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))

    def get(path):
        return asyncio.run(ds.client.get(path))
    return get


def text(html):
    """The page's words, without tags, on one line."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def test_home_and_directories(pages, data):
    home = pages("/")
    assert home.status_code == 200 and "<title>Home · SACAA</title>" in home.text
    assert 'href="/teams/cwru-dhamakapella"' in home.text      # a recent winner
    db = sqlite3.connect(data.parent / "t.db")
    teams = pages("/teams")
    assert teams.text.count('<a href="/teams/') == db.execute("SELECT count(*) FROM team").fetchone()[0]
    competitions = pages("/competitions")
    assert competitions.text.count('<a href="/competitions/') == db.execute("SELECT count(*) FROM competition").fetchone()[0]
    assert "Championship" in competitions.text


def test_team_page(pages):
    page = pages("/teams/cwru-dhamakapella")
    assert page.status_code == 200
    words = text(page.text)
    assert "CWRU Dhamakapella" in words and "History" in words
    # Its Jeena 2017-18 win links to the event, with its award and the source as a footnote.
    assert 'href="/competitions/jeena/2017-18"' in page.text
    assert '<span class="medal p1">1st</span>' in page.text
    assert "Outstanding Male Solo · Madhav Nandan" in words
    assert re.search(r'<sup class="cite"><a href="#note-1">\[1\]</a>', page.text)
    assert '<li id="note-1">' in page.text and "ASA Competition Results" in page.text
    # Championship results are marked.
    assert 'class="champ"' in page.text


def test_competition_pages(pages):
    jeena = pages("/competitions/jeena")
    assert jeena.status_code == 200
    assert 'href="/competitions/jeena/2017-18"' in jeena.text and "Champions" not in jeena.text
    a3 = pages("/competitions/all-american-awaaz")
    words = text(a3.text)
    assert "Champions" in words and "Titles by team" in words
    assert "TAMU Swaram: 1st ×2" in words        # 2016-17 and 2017-18


def test_event_page(pages):
    page = pages("/competitions/jeena/2017-18")
    assert page.status_code == 200
    words = text(page.text)
    assert "Jeena 2017-18" in words and "Placings" in words and "Awards" in words
    placings = page.text.split("<h2>Placings</h2>", 1)[1].split("</table>", 1)[0]
    assert re.findall(r'href="/teams/([^"]+)"', placings) == ["cwru-dhamakapella", "tamu-swaram", "umiami-tufaan"]
    assert "2018-19 →" in words      # the next season
    # The season in the breadcrumbs goes to that season's page.
    crumbs = page.text.split('<div class="crumbs">', 1)[1].split("</div>", 1)[0]
    assert crumbs.endswith('<a href="/seasons/2017-18">2017-18</a>')


def test_seasons_page(pages, data):
    db = sqlite3.connect(data.parent / "t.db")
    latest = db.execute("SELECT max(season) FROM event e WHERE status = 'held'"
                        " AND EXISTS (SELECT 1 FROM performance p WHERE p.event_id = e.id)").fetchone()[0]
    assert f"<h1>{latest} season</h1>" in pages("/seasons").text      # the latest with results
    page = pages("/seasons/2017-18")
    assert page.status_code == 200
    words = text(page.text)
    assert "2017-18 season" in words and "← 2016-17" in words and "2018-19 →" in words
    rows = re.findall(r"<tr[^>]*>.*?</tr>", page.text.split("<tbody>", 1)[1], re.DOTALL)
    held = db.execute("SELECT count(*) FROM event WHERE season = '2017-18' AND status = 'held'").fetchone()[0]
    assert len(rows) == held
    # The championship first; Jeena's top three in place order, each in its own column.
    assert "All-American Awaaz 2017-18" in rows[0] and 'class="champ"' in rows[0]
    jeena = next(r for r in rows if 'href="/competitions/jeena/2017-18"' in r)
    cells = re.findall(r"<td>(.*?)</td>", jeena, re.DOTALL)
    assert [re.findall(r'href="/teams/([^"]+)"', c) for c in cells[1:4]] == \
        [["cwru-dhamakapella"], ["tamu-swaram"], ["umiami-tufaan"]]
    # Every season with a held event is in the list, the one shown marked.
    listed = re.findall(r'href="/seasons/([^"]+)"', page.text.split('class="chips season-list"', 1)[1].split("</nav>", 1)[0])
    assert listed == [r[0] for r in db.execute(
        "SELECT DISTINCT season FROM event WHERE status = 'held' ORDER BY season DESC")]
    assert 'class="chip here" href="/seasons/2017-18"' in page.text


def test_seasons_page_links(pages, data):
    db = sqlite3.connect(data.parent / "t.db")
    db.execute("UPDATE event SET livestream = 'https://youtu.be/show', playlist = 'https://www.youtube.com/playlist?list=PL1'"
               " WHERE name = 'Jeena 2017-18'")
    event_id = db.execute("SELECT id FROM event WHERE name = 'Jeena 2017-18'").fetchone()[0]
    db.execute("INSERT INTO link (event_id, kind, url, notes) VALUES (?, 'page', 'https://example.org/r', 'Results')",
               [event_id])
    db.commit()
    jeena = next(r for r in re.findall(r"<tr[^>]*>.*?</tr>", pages("/seasons/2017-18").text, re.DOTALL)
                 if 'href="/competitions/jeena/2017-18"' in r)
    assert '<a href="https://youtu.be/show" target="_blank" rel="noopener">Livestream</a>' in jeena
    assert '<a href="https://www.youtube.com/playlist?list=PL1" target="_blank" rel="noopener">Playlist</a>' in jeena
    assert '<a href="https://example.org/r" target="_blank" rel="noopener">Results</a>' in jeena


def test_running_order(data):
    perfs = data / "results" / "performances.csv"
    ids.rewrite(perfs, {1: {"show_order": "2"}, 2: {"show_order": "1"}})
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    page = asyncio.run(ds.client.get("/competitions/jeena/2017-18"))
    section = page.text.split("<h2>Running order</h2>", 1)[1].split("</table>", 2)
    assert re.findall(r'href="/teams/([^"]+)"', section[0]) == ["tamu-swaram", "cwru-dhamakapella"]
    assert '<span class="medal p2">2nd</span>' in section[0].split("cwru")[0]     # each with its result
    assert "The order is known for 2 of the 3 teams." in text(section[1])
    # No running order recorded: no section.
    assert "Running order" not in pages_text(ds, "/competitions/jeena/2018-19")


def test_a_full_running_order_replaces_also_competed(data):
    perfs = data / "results" / "performances.csv"
    # Anahat 2011-12: 3 placed (ids 30-32) and 2 that only competed (33, 34).
    ids.rewrite(perfs, {30: {"show_order": "3"}, 31: {"show_order": "5"}, 32: {"show_order": "1"},
                        33: {"show_order": "4"}})
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    # One team without a slot: "Also competed" still lists the unplaced teams.
    assert "<h2>Also competed</h2>" in pages_text(ds, "/competitions/anahat/2011-12")

    ids.rewrite(perfs, {34: {"show_order": "2"}})
    b.build(data.parent / "t.db", data.parent)
    page = pages_text(ds, "/competitions/anahat/2011-12")
    assert "Also competed" not in page and "<h2>Placings</h2>" in page
    section = page.split("<h2>Running order</h2>", 1)[1].split("</table>", 1)[0]
    assert re.findall(r'href="/teams/([^"]+)"', section) == [
        "ucsd-sitaare", "rutgers-raag", "ucb-dil-se", "ucla-naya-zamaana", "cwru-dhamakapella"]
    # It carries the unplaced teams' videos, since nothing else lists them now.
    assert "8DSN1F1kk88" in section and "-d1izU2rQSM" in section
    assert "The order is known" not in page


def test_performance_titles_are_shown(data):
    path = data / "results" / "performances.csv"
    path.write_text(path.read_text().replace(",TAMU Swaram,,", ",TAMU Swaram,Kahaani,", 1))
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    assert "TAMU Swaram Kahaani" in text(pages_text(ds, "/competitions/jeena/2017-18"))
    assert "Jeena Kahaani" in text(pages_text(ds, "/teams/tamu-swaram"))


def test_livestreams_playlists_and_timestamps(data):
    events = data / "results" / "events.csv"
    events.write_text(events.read_text().replace("watch?v=k7jCFx5c8BM,,", "watch?v=k7jCFx5c8BM,https://www.youtube.com/playlist?list=PL1,", 1))
    ids.rewrite(data / "results" / "performances.csv", {2: {"timestamp": "12:05"}})       # TAMU Swaram
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    page = pages_text(ds, "/competitions/jeena/2017-18")
    assert '<a href="https://www.youtube.com/watch?v=k7jCFx5c8BM" target="_blank" rel="noopener">Livestream</a>' in page
    assert '<a href="https://www.youtube.com/playlist?list=PL1" target="_blank" rel="noopener">Playlist</a>' in page
    assert 'href="https://www.youtube.com/watch?v=k7jCFx5c8BM&amp;t=725"' in page and "Livestream at 12:05" in page
    assert "Livestream at 12:05" in pages_text(ds, "/teams/tamu-swaram")
    comp = pages_text(ds, "/competitions/jeena")
    assert ">Livestream</a> · <a href=\"https://www.youtube.com/playlist?list=PL1\"" in comp


def test_events_that_gave_no_placings_or_awards(data):
    ids.rewrite(data / "results" / "events.csv", {28: {"no_placings": "yes", "no_awards": "yes"}})    # Sangeet Saagar 2014-15
    ids.rewrite(data / "results" / "performances.csv", {91: {"placement": ""}, 92: {"placement": ""}})
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    event = text(pages_text(ds, "/competitions/sangeet-saagar/2014-15"))
    assert "This event gave no placings or awards." in event and "No results recorded" not in event
    assert "Teams Team Videos" in event and "MIT Ohms" in event and "Also competed" not in event
    row = text(pages_text(ds, "/competitions/sangeet-saagar")).split("2014-15", 1)[1].split("2013-14", 1)[0]
    assert "No placings" in row
    assert '<td colspan="3"><span class="muted small">No placings</span></td>' in pages_text(ds, "/seasons/2014-15")
    # Its teams are its results.
    assert "with results recorded" not in text(pages_text(ds, "/seasons/2014-15")).split("Seasons", 1)[0]


def test_sources_say_when_they_were_retrieved(data):
    """sources.csv's retrieved date, else the day the URL was first committed (git)."""
    sources = data / "sources.csv"
    sources.write_text(sources.read_text() + "jeena-post,social post,Jeena results,https://instagram.com/p/j,,,2026-11-14,\n")
    path = data / "results" / "events.csv"
    path.write_text(path.read_text().replace(",,asa-xlsx Jeena!A2", ",jeena-post; https://youtu.be/q,asa-xlsx Jeena!A2", 1))
    b.build(data.parent / "t.db", data.parent)
    db = sqlite3.connect(data.parent / "t.db")
    db.execute("UPDATE source SET first_committed = '2026-12-03' WHERE url = 'https://youtu.be/q'")
    db.execute("UPDATE source SET first_committed = '2026-12-01' WHERE key = 'jeena-post'")    # retrieved wins
    db.commit()
    db.close()
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    sources_section = text(pages_text(ds, "/competitions/jeena/2017-18")).split("Sources", 1)[1]
    assert "Jeena results · social post · retrieved Nov 14, 2026" in sources_section
    assert "youtu.be/q · retrieved Dec 3, 2026" in sources_section
    assert "ASA Competition Results · spreadsheet compilation" in sources_section    # no date known


def test_a_competition_held_somewhere_new_each_year(data):
    """No school of its own, but its events have one: the site says it travels."""
    path = data / "results" / "events.csv"
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        if row["competition"] == "Jeena":
            row.update({"2017-18": {"school": "UH", "host": "UH Dhun"}, "2018-19": {"school": "TAMU"}}.get(row["season"], {}))
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))

    listing = text(pages_text(ds, "/competitions"))
    assert "different school" not in listing                          # the row just has no subtitle
    comp = text(pages_text(ds, "/competitions/jeena"))
    assert "Hosted by a different school each year" in comp
    assert "Hosted by UH Dhun · UH" in comp and " TAMU " in comp       # each season's, in its row
    event = text(pages_text(ds, "/competitions/jeena/2017-18"))
    assert "Hosted by UH Dhun" in event and " UH " in event
    assert "Hosted by" not in text(pages_text(ds, "/competitions/anahat/2011-12"))


def test_venue_and_address(data):
    ids.rewrite(data / "results" / "events.csv",
                {1: {"venue": "Hogg Memorial Auditorium", "address": "2300 Whitis Ave, Austin, TX 78705"}})
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    event = text(pages_text(ds, "/competitions/jeena/2017-18"))
    assert "Hogg Memorial Auditorium, 2300 Whitis Ave, Austin, TX 78705" in event
    comp = pages_text(ds, "/competitions/jeena")
    assert 'Hogg Memorial Auditorium<div class="muted">2300 Whitis Ave, Austin, TX 78705</div>' in comp
    # Only an address (here, a city): shown on its own.
    assert "Chicago, IL" in text(pages_text(ds, "/competitions/all-american-awaaz/2017-18"))


def pages_text(ds, path):
    return asyncio.run(ds.client.get(path)).text


def test_map_page(pages, data):
    page = pages("/map")
    assert page.status_code == 200
    points = json.loads(re.search(r"const points = (.*?);\n", page.text).group(1))
    db = sqlite3.connect(data.parent / "t.db")
    assert len(points) == db.execute("SELECT count(*) FROM map").fetchone()[0]
    assert all(p["url"].startswith(("/teams/", "/competitions/")) for p in points)
    assert all("logo" in p for p in points)
    assert "leaflet" in page.text
    assert "Click one to open its page; click a group to zoom in." in page.text
    assert "Not on the map" not in page.text and "at their schools" not in page.text
    # The legend lists only the kinds on the map (the fixture's schools have no coordinates).
    assert "Championships" not in legend(page.text)


def test_a_championship_on_the_map(data):
    (data / "venues.csv").write_text("name,aliases,latitude,longitude,notes\nHarris Theater,,41.8839,-87.6221,\n")
    ids.rewrite(data / "results" / "events.csv", {74: {"venue": "Harris Theater"}})      # A3 2017-18
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    page = pages_text(ds, "/map")
    points = json.loads(re.search(r"const points = (.*?);\n", page).group(1))
    assert [(p["name"], p["school"], p["place"], p["lat"], p["lng"], p["url"]) for p in points
            if p["kind"] == "championship"] == [
        ("All-American Awaaz", "Harris Theater", "2017-18 edition", 41.8839, -87.6221, "/competitions/all-american-awaaz")]
    assert "Championships at their latest edition's venue" in legend(page)


def legend(page):
    """The map legend's words: each kind shown, with what its color means."""
    return html.unescape(text(page.split('<div class="legend">', 1)[1].split("</div>", 1)[0])).strip()


@pytest.mark.parametrize("path", ["/teams/nobody", "/competitions/nothing", "/competitions/jeena/1999-00",
                                  "/seasons/1999-00"])
def test_unknown_pages(pages, path):
    page = pages(path)
    assert page.status_code == 404 and "No such" in page.text


def test_the_data_explorer_is_still_there(pages):
    assert pages("/t").status_code == 200
    assert pages("/t/team").status_code == 200


def test_competition_logos(pages, data):
    """A competition's logo on its pages and in the list; a season's own logo where it has one."""
    with sqlite3.connect(data.parent / "t.db") as db:
        db.execute("UPDATE competition SET logo = 'https://img.example/jeena.png' WHERE name = 'Jeena'")
        db.execute("UPDATE event SET logo = 'https://img.example/jeena-18.png' WHERE name = 'Jeena 2017-18'")
    img = '<img src="{}"'.format
    assert img("https://img.example/jeena.png") in pages("/competitions").text
    jeena = pages("/competitions/jeena").text
    assert img("https://img.example/jeena.png") in jeena and img("https://img.example/jeena-18.png") in jeena
    assert img("https://img.example/jeena-18.png") in pages("/competitions/jeena/2017-18").text
    # A season with no logo of its own shows the nearest season's (see the event_logo view).
    later = pages("/competitions/jeena/2018-19").text
    assert img("https://img.example/jeena-18.png") in later and img("https://img.example/jeena.png") not in later
    assert img("https://img.example/jeena-18.png") in pages("/seasons/2018-19").text



def test_map_logos(pages, data):
    """Map popups show the team's or competition's logo."""
    with sqlite3.connect(data.parent / "t.db") as db:
        school = "(SELECT school_id FROM team WHERE name = 'CWRU Dhamakapella')"
        db.execute(f"UPDATE school SET latitude = 41.5, longitude = -81.6 WHERE id = {school}")
        db.execute(f"UPDATE competition SET school_id = {school}, logo = 'https://img.example/jeena.png'"
                   " WHERE name = 'Jeena'")
        db.execute("UPDATE team SET logo = 'https://img.example/cwru.png' WHERE name = 'CWRU Dhamakapella'")
    points = json.loads(re.search(r"const points = (.*?);\n", pages("/map").text).group(1))
    logos = {p["name"]: p["logo"] for p in points}
    assert logos["CWRU Dhamakapella"] == "https://img.example/cwru.png"
    assert logos["Jeena"] == "https://img.example/jeena.png"


def _append_csv(path: Path, row: dict):
    with path.open(newline="", encoding="utf-8") as f:
        header = next(csv.reader(f))
    if "id" in header:
        ids.append(path, row)
    else:
        with path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, header).writerow(row)


@pytest.fixture
def circuits(data):
    """The fixture (all A Cappella) plus a Classical team at a Classical and Fusion competition."""
    _append_csv(data / "teams.csv", {"name": "UTD Natya", "circuit": "Classical", "school": "UTD"})
    _append_csv(data / "competitions.csv", {"sheet": "Iktara", "name": "Iktara", "circuit": "Classical;Fusion"})
    _append_csv(data / "results" / "events.csv", {"competition": "Iktara", "season": "2023-24", "status": "held"})
    _append_csv(data / "results" / "performances.csv",
                {"competition": "Iktara", "season": "2023-24", "placement": "1", "team": "UTD Natya"})
    b.build(data.parent / "t.db", data.parent)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))

    def get(path, chosen=None):
        return asyncio.run(ds.client.get(path, cookies={web.CIRCUIT_COOKIE: chosen} if chosen else {}))
    return get


def test_the_circuits_being_looked_at(circuits):
    links = lambda page, kind: set(re.findall(rf'<a href="/{kind}/([^"/]+)"', page.text))
    # A Cappella by default: the list pages show only it, and say so.
    teams = circuits("/teams")
    assert "cwru-dhamakapella" in links(teams, "teams") and "utd-natya" not in links(teams, "teams")
    assert "Showing A Cappella only." in teams.text
    assert "iktara" not in links(circuits("/competitions"), "competitions")
    assert "Iktara" not in circuits("/seasons/2023-24").text
    # Another circuit, or more than one.
    assert links(circuits("/teams", "classical"), "teams") == {"utd-natya"}
    both = circuits("/teams", "a-cappella+classical")
    assert {"utd-natya", "cwru-dhamakapella"} <= links(both, "teams")
    assert "Showing A Cappella + Classical only." in both.text
    every = circuits("/teams", "all")
    assert links(every, "teams") == links(both, "teams") and "Showing" not in every.text
    # Fusion has no teams of its own: its teams are the ones that competed at its competitions.
    assert links(circuits("/teams", "fusion"), "teams") == {"utd-natya"}
    assert "iktara" in links(circuits("/competitions", "fusion"), "competitions")
    # The home page's counts are the circuits'.
    counts = lambda page: {k: int(v) for v, k in re.findall(r"<b>(\d+)</b>(\w+)", page.text)}
    assert counts(circuits("/", "classical")) == {"teams": 1, "competitions": 1, "events": 1, "performances": 1,
                                                  "awards": 0}
    assert counts(circuits("/"))["teams"] == counts(circuits("/", "all"))["teams"] - 1
    # Unknown or empty circuits fall back to A Cappella; one without data can't be picked.
    assert "Showing A Cappella only." in circuits("/teams", "nonsense").text
    assert "Showing A Cappella only." in circuits("/teams", "bhangra").text
    assert re.search(r'value="bhangra"\s*disabled', circuits("/").text)


def test_pages_outside_the_circuits_say_so(circuits):
    page = circuits("/teams/utd-natya")
    assert page.status_code == 200 and "Iktara" in page.text       # shown in full
    note = html.unescape(re.search(r'circuit-note outside">(.*?)</p>', page.text, re.DOTALL).group(1))
    assert "This is a Classical team, outside the circuits you're looking at (A Cappella)." in " ".join(note.split())
    assert 'href="/circuits?c=classical&next=/teams/utd-natya">Look at Classical</a>' in note.replace("%2F", "/")
    assert 'href="/circuits?c=a-cappella&c=classical&next=/teams/utd-natya">Add Classical</a>' in note.replace("%2F", "/")
    assert "circuit-note outside" not in circuits("/teams/utd-natya", "fusion").text
    assert "circuit-note outside" not in circuits("/teams/cwru-dhamakapella").text
    event = circuits("/competitions/iktara/2023-24")
    assert "This is in Classical + Fusion, outside" in " ".join(event.text.split()) and "UTD Natya" in event.text
    assert "circuit-note outside" not in circuits("/competitions/iktara/2023-24", "classical").text


def test_picking_circuits(circuits):
    r = circuits("/circuits?c=classical&c=fusion&next=/competitions")
    assert r.status_code == 302 and r.headers["location"] == "/competitions"
    assert f"{web.CIRCUIT_COOKIE}=classical+fusion;" in r.headers["set-cookie"]
    assert f"{web.CIRCUIT_COOKIE}=all;" in circuits("/circuits?c=all&next=/").headers["set-cookie"]
    # Only back to this site.
    for elsewhere in ("//evil.example/", "https://evil.example/", "teams"):
        assert circuits(f"/circuits?c=all&next={urllib.parse.quote(elsewhere)}").headers["location"] == "/"
    # A shared link with ?circuit= shows those circuits and makes them the reader's choice.
    r = circuits("/teams?circuit=classical")
    assert "Showing Classical only." in r.text and f"{web.CIRCUIT_COOKIE}=classical;" in r.headers["set-cookie"]
    assert "set-cookie" not in circuits("/teams").headers
    # The menu: every circuit, the chosen ones ticked, and coming back to this page without ?circuit=.
    menu = re.search(r'<details class="circuits">.*?</details>', circuits("/teams?circuit=classical&x=1").text, re.DOTALL).group(0)
    assert re.search(r'value="classical"\s*checked', menu) and not re.search(r'value="a-cappella"\s*checked', menu)
    assert 'name="next" value="/teams?x=1"' in menu
