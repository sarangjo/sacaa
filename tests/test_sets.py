"""Songs (data/songs.csv) and the teams' season sets (data/results/set_items.csv)."""

import asyncio
import re
import sqlite3
from pathlib import Path

import pytest
from datasette.app import Datasette

import sacaa.build as b
from sacaa import edits, ids, musicbrainz, sets_from_awards

SONGS = """\
1,Tum Hi Ho,,Arijit Singh,Mithoon,Aashiqui 2,Hindi,2013,https://www.youtube.com/watch?v=Umqb9KENgmk,
2,Hymn for the Weekend,,Coldplay,,A Head Full of Dreams,English,2015,,
3,Kabira,Kabeera,Tochi Raina; Rekha Bhardwaj,Pritam,Yeh Jawaani Hai Deewani,Hindi,2013,,
4,Kabira,,,Someone Else,,,,,
5,Tujhe Dekha To,Tujhe Dekha Toh,,,,,,,
"""
# TAMU Swaram's 2017-18 performances: Jeena (2), Gathe Raho (157), Awaazein (216), All-American Awaaz (248).
SET = """\
1,TAMU Swaram,2017-18,,1,Intro,,,,,
2,TAMU Swaram,2017-18,,2,,tum hi ho; Hymn for the Weekend,A. Arranger; B. Arranger,,https://youtu.be/swaram,
3,TAMU Swaram,2017-18,,3,,Kabira (Pritam),,,,
4,Swaram,2017-18,Spring,1,,Tujhe Dekha Toh,,,,
"""


def build(data: Path) -> sqlite3.Connection:
    b.build(data.parent / "t.db", data.parent)
    return sqlite3.connect(data.parent / "t.db")


@pytest.fixture
def sets(data):
    (data / "songs.csv").write_text((data / "songs.csv").read_text() + SONGS)
    (data / "results" / "set_items.csv").write_text((data / "results" / "set_items.csv").read_text() + SET)
    ids.rewrite(data / "results" / "performances.csv", {248: {"set": "Spring"}})
    return data


def edit(path: Path, old: str, new: str):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def test_songs_and_season_sets(sets):
    db = build(sets)
    # Every performance that season has the main set, except the one marked with another.
    by_perf = dict(db.execute("SELECT p.id, ts.label FROM performance p JOIN team_set ts ON ts.id = p.set_id"))
    assert by_perf == {2: "", 157: "", 216: "", 248: "Spring"}
    assert db.execute("SELECT position, title, songs, arrangers, performed_at FROM set_lists WHERE \"set\" = ''"
                      " ORDER BY position").fetchall() == [
        (1, "Intro", None, None, "Awaazein 2017-18; Gathe Raho 2017-18; Jeena 2017-18"),
        (2, None, "Tum Hi Ho; Hymn for the Weekend", "A. Arranger; B. Arranger",
         "Awaazein 2017-18; Gathe Raho 2017-18; Jeena 2017-18"),
        (3, None, "Kabira", None, "Awaazein 2017-18; Gathe Raho 2017-18; Jeena 2017-18")]
    # Songs by title, alias, or "title (who it's by)".
    assert db.execute("SELECT song_id, team, season FROM song_arrangements WHERE song = 'Kabira'").fetchall() == [
        (3, "TAMU Swaram", "2017-18")]
    assert db.execute("SELECT songs, performed_at FROM set_lists WHERE \"set\" = 'Spring'").fetchone() == (
        "Tujhe Dekha To", "All-American Awaaz 2017-18")
    assert db.execute("SELECT a.name, sa.role FROM song_artist sa JOIN artist a ON a.id = sa.artist_id"
                      " WHERE song_id = 3 ORDER BY role, position").fetchall() == [
        ("Tochi Raina", "artist"), ("Rekha Bhardwaj", "artist"), ("Pritam", "composer")]
    assert db.execute("SELECT from_title, language, year FROM song WHERE id = 1").fetchone() == ("Aashiqui 2", "Hindi", 2013)
    assert db.execute("SELECT alias FROM song_alias WHERE song_id = 5").fetchall() == [("Tujhe Dekha Toh",)]
    assert db.execute("SELECT s.url FROM citation c JOIN source s ON s.id = c.source_id"
                      " WHERE c.entity = 'set_item' AND c.entity_id = 2").fetchall() == [("https://youtu.be/swaram",)]
    assert db.execute("SELECT alias FROM team_alias WHERE alias = 'Swaram'").fetchone()
    issues = (sets.parent / "issues.md").read_text()
    no_artist = issues.split("## Songs with no artist", 1)[1].split("\n## ", 1)[0]
    assert "- Tujhe Dekha To — `data/songs.csv id 5`" in no_artist and "Kabira" not in no_artist
    assert not db.execute("SELECT 1 FROM import_issue WHERE kind = 'set_unused'").fetchone()
    assert "| song | 5 |" in (sets.parent / "info.md").read_text()


def test_a_set_no_performance_names(sets):
    perfs = sets / "results" / "performances.csv"
    ids.rewrite(perfs, {248: {"set": ""}})
    db = build(sets)
    assert db.execute("SELECT data_ref, message FROM import_issue WHERE kind = 'set_unused'").fetchall() == [
        ("data/results/set_items.csv id 4", ("TAMU Swaram 2017-18: no performance has the set 'Spring'; name it in "
         "the set column of the performances.csv rows that performed it."))]
    # Only labelled sets: blank is the only one, and is ambiguous with two.
    edit(sets / "results" / "set_items.csv", "2017-18,,1,Intro", "2017-18,Fall,1,Intro")
    for n in (2, 3):
        ids.rewrite(sets / "results" / "set_items.csv", {n: {"set": "Fall"}})
    with pytest.raises(SystemExit, match=r"performances.csv id 2: TAMU Swaram has 2 sets in 2017-18 \('Fall', "
                                         r"'Spring'\) and none is unlabelled; say which"):
        build(sets)
    ids.rewrite(sets / "results" / "set_items.csv", {4: None})
    assert dict(build(sets).execute("SELECT id, set_id IS NOT NULL FROM performance WHERE id IN (2, 248)")) == {
        2: 1, 248: 1}
    # none: a performance with none of them.
    ids.rewrite(perfs, {248: {"set": "none"}})
    db = build(sets)
    assert db.execute("SELECT set_id FROM performance WHERE id = 248").fetchone() == (None,)
    assert not db.execute("SELECT 1 FROM import_issue WHERE kind = 'placeholder_value'"
                          " AND data_ref LIKE '%performances.csv%'").fetchone()


@pytest.mark.parametrize("file, old, new, message", [
    ("set", "Kabira (Pritam)", "Kabira", (r"set_items.csv id 3: more than one song in data/songs.csv is called "
                                         r"'Kabira' \(ids 3, 4\); say who it's by")),
    ("set", "Kabira (Pritam)", "Kabira (Coldplay)", ("set_items.csv id 3: no song called 'Kabira' in data/songs.csv "
                                                    r"is by Coldplay")),
    ("set", "Kabira (Pritam)", "Chaiyya Chaiyya", ("set_items.csv id 3: song 'Chaiyya Chaiyya' isn't in "
                                                  "data/songs.csv; add a row for it")),
    ("set", "TAMU Swaram,2017-18,,3", "TAMU Swarm,2017-18,,3", "set_items.csv id 3: unknown team 'TAMU Swarm'"),
    ("set", "TAMU Swaram,2017-18,,3", "TAMU Swaram,2005-06,,3",
     "set_items.csv id 3: TAMU Swaram has no performance in 2005-06 in data/results/performances.csv"),
    ("set", "2017-18,,3,", "2017-18,,2,", ("set_items.csv id 3: position 2 is already "
                                          "data/results/set_items.csv id 2 in this set")),
    ("set", "2017-18,,3,", "2017-18,,third,", "set_items.csv id 3: position should be a whole number"),
    ("set", "2017-18,,3,,Kabira (Pritam)", "2017-18,,3,,", "set_items.csv id 3: give its songs, or a title"),
    ("set", "2017-18,Spring,", "2017-18,None,", "set_items.csv id 4: 'none' is for the set column of performances.csv"),
    ("perf", None, "Fall", (r"performances.csv id 248: set 'Fall' isn't one of TAMU Swaram's 2017-18 sets in "
                           r"data/results/set_items.csv \(the unlabelled one, 'Spring'\)")),
    ("songs", "4,Kabira,,,Someone Else", "4,kabira,,,Pritam; Tochi Raina; Rekha Bhardwaj",
     "songs.csv id 4: kabira is already data/songs.csv id 3, by the same artists and composers"),
    ("songs", "Hindi,2013,,", "Hindi,'13,,", "songs.csv id 3: year \"'13\" should be four digits"),
    ("songs", "Hindi,2013,https://www.youtube.com/watch?v=Umqb9KENgmk", "Hindi,2013,youtube",
     "songs.csv id 1: url should be one link"),
])
def test_bad_set_rows_stop_the_build(sets, file, old, new, message):
    if file == "perf":
        ids.rewrite(sets / "results" / "performances.csv", {248: {"set": new}})
    else:
        edit(sets / ("songs.csv" if file == "songs" else "results/set_items.csv"), old, new)
    with pytest.raises(SystemExit, match=message):
        build(sets)


# ---------------------------------------------------------------- the site

ROOT = Path(__file__).parent.parent


def page(ds, path: str) -> str:
    response = asyncio.run(ds.client.get(path))
    assert response.status_code == 200, path
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", response.text))


def test_set_lists_on_the_site(sets):
    build(sets)
    ds = Datasette([str(sets.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    event = page(ds, "/competitions/jeena/2017-18")
    assert ("Sets TS TAMU Swaram [2] Intro Tum Hi Ho (Arijit Singh) / Hymn for the Weekend (Coldplay) · arr. "
            "A. Arranger, B. Arranger Kabira (Tochi Raina, Rekha Bhardwaj)") in event
    assert "The team's 2017-18 set, also performed at Awaazein , Gathe Raho ." in event      # not at AAA: Spring
    html = asyncio.run(ds.client.get("/competitions/jeena/2017-18")).text
    assert 'href="/songs/tum-hi-ho"' in html and 'href="/songs/kabira"' in html
    team = page(ds, "/teams/tamu-swaram")
    assert "Set [2] · performed at Awaazein , Gathe Raho , Jeena Intro Tum Hi Ho" in team
    assert "Spring set · performed at All-American Awaaz Tujhe Dekha To" in team
    songs = page(ds, "/songs")
    assert "5 songs in the teams' sets" in songs and "Tum Hi Ho Arijit Singh Aashiqui 2 (2013) 1 1" in songs
    # A title two songs share: the second is told apart by who it's by.
    kabira = page(ds, "/songs/kabira")
    assert "Tochi Raina, Rekha Bhardwaj Music by Pritam From Yeh Jawaani Hai Deewani (2013) Hindi" in kabira
    assert "Also written Kabeera" in kabira and "TAMU Swaram" in kabira
    assert "No team's set has it yet." in page(ds, "/songs/kabira-someone-else")
    assert 'href="https://www.youtube.com/watch?v=Umqb9KENgmk"' in asyncio.run(ds.client.get("/songs/tum-hi-ho")).text
    assert asyncio.run(ds.client.get("/songs/nope")).status_code == 404


# ---------------------------------------------------------------- the editor


def test_adding_a_piece_with_new_songs(sets):
    db_path, reports = sets.parent / "t.db", sets.parent
    build(sets)
    items, songs = sets / "results" / "set_items.csv", sets / "songs.csv"
    before = items.read_text(), songs.read_text()
    piece = {"song-1": "Tum Hi Ho", "song-2": "Chaiyya Chaiyya; Dil Se", "song-3": "", "arrangers": "C. Arranger"}
    with pytest.raises(edits.NewSongs, match="'Chaiyya Chaiyya', 'Dil Se' aren't in data/songs.csv yet") as e:
        edits.add_set_item("TAMU Swaram", "2017-18", piece, db_path, reports)
    assert e.value.titles == ["Chaiyya Chaiyya", "Dil Se"] and (items.read_text(), songs.read_text()) == before
    # Confirming one isn't enough.
    confirm = {**piece, "add_songs": "1", "new_song-1-title": "Chaiyya Chaiyya", "new_song-1-composers": "A. R. Rahman"}
    with pytest.raises(edits.NewSongs, match="'Dil Se' isn't in"):
        edits.add_set_item("TAMU Swaram", "2017-18", confirm, db_path, reports)
    confirm |= {"new_song-2-title": "Dil Se", "new_song-2-year": "1998"}
    added = edits.add_set_item("TAMU Swaram", "2017-18", confirm, db_path, reports)
    assert added.songs == [6, 7]
    assert songs.read_text().endswith("6,Chaiyya Chaiyya,,,A. R. Rahman,,,,,,\n7,Dil Se,,,,,,1998,,,\n")
    # No position: its place in the set isn't known.
    assert items.read_text().endswith(f"{added.id},TAMU Swaram,2017-18,,,,Tum Hi Ho; Chaiyya Chaiyya; Dil Se,"
                                      "C. Arranger,,,\n")
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT position, songs FROM set_lists WHERE set_item_id = ?", (added.id,)).fetchone() == (
        None, "Tum Hi Ho; Chaiyya Chaiyya; Dil Se")
    ds = Datasette([str(db_path)], plugins_dir=str(ROOT / "plugins"))
    team = page(ds, "/teams/tamu-swaram")       # after the numbered pieces, unnumbered
    assert "Kabira (Tochi Raina, Rekha Bhardwaj) Tum Hi Ho (Arijit Singh) / Chaiyya Chaiyya (A. R. Rahman) / Dil Se · arr. " \
           "C. Arranger Order not known for the last 1." in team
    # A piece the build rejects leaves nothing behind, new songs included.
    before = items.read_text(), songs.read_text()
    bad = {"song-1": "Rang De", "position": "1", "add_songs": "1", "new_song-1-title": "Rang De"}
    with pytest.raises(edits.EditError, match="position 1 is already data/results/set_items.csv id 1"):
        edits.add_set_item("TAMU Swaram", "2017-18", bad, db_path, reports)
    assert (items.read_text(), songs.read_text()) == before
    with pytest.raises(edits.EditError, match="give the piece's songs, or a title"):
        edits.add_set_item("TAMU Swaram", "2017-18", {"song-1": ""}, db_path, reports)


def test_editing_and_deleting_pieces(sets):
    db_path, reports = sets.parent / "t.db", sets.parent
    build(sets)
    items = sets / "results" / "set_items.csv"
    rec = ids.find(items, 3)
    seen = edits.version(rec)
    values = {**rec.values, "title": "Kabira medley", "song-1": "Kabira (Pritam)", "song-2": "Tum Hi Ho"}
    assert edits.edit_set_item(3, seen, "TAMU Swaram", "2017-18", values, db_path, reports)
    assert ids.find(items, 3).text.rstrip() == "3,TAMU Swaram,2017-18,,3,Kabira medley,Kabira (Pritam); Tum Hi Ho,,,,"
    # Unchanged since the page was loaded, and one of this team's pieces that season.
    with pytest.raises(edits.EditError, match="changed since this page was loaded"):
        edits.edit_set_item(3, seen, "TAMU Swaram", "2017-18", values, db_path, reports)
    seen = edits.version(ids.find(items, 3))
    with pytest.raises(edits.EditError, match="no piece with id 3 in UH Dhun's 2017-18 sets"):
        edits.delete_set_item(3, seen, "UH Dhun", "2017-18", db_path, reports)
    assert edits.edit_set_item(3, seen, "TAMU Swaram", "2017-18", {**values, "song-1": "Kabira (Pritam)",
                                                                          "song-2": "Tum Hi Ho"},
                                     db_path, reports) is None
    edits.delete_set_item(3, seen, "TAMU Swaram", "2017-18", db_path, reports)
    assert ids.find(items, 3) is None
    assert sqlite3.connect(db_path).execute("SELECT count(*) FROM set_item WHERE set_id = (SELECT set_id FROM"
                                            " set_item WHERE id = 1)").fetchone() == (2,)


def test_the_set_page(sets, client):
    build(sets)
    event = client.get("/competitions/jeena/2017-18").text
    assert 'href="/teams/tamu-swaram/2017-18">Set list</a>' in event
    html = client.get("/teams/tamu-swaram/2017-18").text
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    assert "Jeena 2017-18 : main set" in text and "All-American Awaaz 2017-18 : Spring set" in text
    assert "Main set" in text and "Spring set" in text and "Tum Hi Ho; Hymn for the Weekend" in text
    assert 'name="position" class="num" value="4"' in html          # after the main set's last piece
    assert '<option value="Kabira (Tochi Raina)">' in html and '<option value="Kabira (Someone Else)">' in html
    edit = client.get("/teams/tamu-swaram/2017-18?edit=2").text
    assert "Edit piece" in edit and 'name="song-1" class="wide" list="songs" value="tum hi ho"' in edit
    assert client.get("/teams/nobody/2017-18").status_code == 404
    # Through the form: a piece with a new song asks for its details, then adds both.
    asked = client.post("/teams/tamu-swaram/2017-18", data={"action": "add", "position": "", "song-1": "Dil Se"})
    assert asked.status_code == 400 and "&#39;Dil Se&#39; isn&#39;t in data/songs.csv yet" in asked.text
    assert 'name="new_song-1-title" class="wide" value="Dil Se" readonly' in asked.text
    added = client.post("/teams/tamu-swaram/2017-18", data={
        "action": "add", "position": "", "song-1": "Dil Se", "add_songs": "1", "new_song-1-title": "Dil Se",
        "new_song-1-artists": "Sukhwinder Singh"}, follow_redirects=False)
    assert added.status_code == 303 and "?added=" in added.headers["location"]
    page = client.get(added.headers["location"]).text
    assert re.search(r"Added data/results/set_items.csv id \d+, with 1 new song in data/songs.csv \(id \d+\)\.", page)
    assert "<td>Dil Se</td>" in page


def test_sets_from_awards(data):
    db_path, reports = data.parent / "t.db", data.parent
    # Already in a set: all of a piece (nothing to add), or part of one (to check by hand).
    (data / "songs.csv").write_text((data / "songs.csv").read_text() + "1,Kalaavathi,,,,,,,,,\n2,Girls Like To Swing,,,,,,,,,\n")
    (data / "results" / "set_items.csv").write_text((data / "results" / "set_items.csv").read_text()
                                                     + "1,UCLA Naya Zamaana,2022-23,,1,,Kalaavathi,,,,\n"
                                                     + "2,UT Hum,2022-23,,1,,Girls Like To Swing,,,,\n")
    plan = sets_from_awards.plan(build(data))
    # A solo and an arrangement of the same song are one piece, with the arranger and both sources.
    [dil_se] = plan.pieces[("UCB Dil Se", "2019-20")]
    assert (dil_se.songs, dil_se.arrangers, dil_se.secondary) == (
        ["Ilallah"], ["Shaan Patel"], ["asa-xlsx Jeena!M4", "asa-xlsx Jeena!I4"])     # the arrangement first
    # The same song at two competitions; the piece already in the set adds nothing.
    assert [p.songs for p in plan.pieces[("UCLA Naya Zamaana", "2022-23")]] == [["Plastic Off the Sofa"]]
    assert plan.pieces[("UCLA Naya Zamaana", "2022-23")][0].awards == [
        "Outstanding Soloist in a Non-South Asian Song at Anahat 2022-23",
        "Outstanding Soloist in a Non-South Asian Song at USC Mehfil 2022-23"]
    # A mashup, in either spelling; a lone song from it joins it.
    [kranti] = plan.pieces[("JHU Kranti", "2017-18")]
    assert kranti.songs == ["Channa Mereya", "Kabira"]
    [fool] = plan.pieces[("CWRU Dhamakapella", "2018-19")]
    assert fool.songs == ["Fool For You", "Soch Na Sake", "Judaai"] and fool.arrangers == ["Shaunak Roy"]
    assert sets_from_awards.split_songs("Apsara Ali X Unholy") == ["Apsara Ali", "Unholy"]
    # Part of a piece already there: listed, not added.
    assert [p.songs for p in plan.pieces[("UT Hum", "2022-23")]] == [["Show Me How You Burlesque"]]
    assert any(line.startswith("UT Hum 2022-23: 'Girls like to Swing x Show me how you burlesque'")
               and "partly matches a piece already in" in line for line in plan.check)
    assert "Kalaavathi" not in plan.songs and "Ilallah" in plan.songs

    song_ids, item_ids = sets_from_awards.write(plan, db_path, reports)
    assert len(song_ids) == len(plan.songs) and len(item_ids) == sum(len(v) for v in plan.pieces.values())
    db = sqlite3.connect(db_path)
    assert db.execute("SELECT position, songs, arrangers FROM set_lists WHERE team = 'UCB Dil Se'"
                      " AND season = '2019-20'").fetchall() == [(None, "Ilallah", "Shaan Patel")]
    # Running it again adds nothing.
    again = sets_from_awards.plan(db)
    assert not again.pieces and not again.songs


def test_look_alike_titles():
    assert sets_from_awards.look_alike(["Silsila Ye Chahat Ka", "Silsila Ye Chaahat", "Writing's on the Wall",
                                        "Writings on the Wall", "Bhare Naina", "Sapnon Se Bhare Naina", "Creep",
                                        "Crazy"]) == [
        ("Silsila Ye Chahat Ka", "Silsila Ye Chaahat"), ("Writing's on the Wall", "Writings on the Wall"),
        ("Bhare Naina", "Sapnon Se Bhare Naina")]


# ---------------------------------------------------------------- MusicBrainz

RECORDING = "11111111-2222-3333-4444-555555555555"
WORK = "99999999-8888-7777-6666-555555555555"


class FakeMusicBrainz:
    def __init__(self):
        self.asked = []

    def __call__(self, path, params):
        self.asked.append((path, params))
        if path == "recording":
            return {"recordings": [{"id": RECORDING, "score": 100, "title": "Tum Hi Ho",
                                    "artist-credit": [{"name": "Arijit Singh", "joinphrase": ""}],
                                    "first-release-date": "2013-03-10",
                                    "releases": [{"title": "Aashiqui 2", "date": "2013-03-10"},
                                                 {"title": "Romantic Hits", "date": "2015"}]}]}
        if path == f"recording/{RECORDING}":
            return {"id": RECORDING, "title": "Tum Hi Ho", "first-release-date": "2013-03-10",
                    "artist-credit": [{"name": "Arijit Singh", "joinphrase": ""}],
                    "releases": [{"title": "Romantic Hits", "date": "2015"}, {"title": "Aashiqui 2", "date": "2013-03-10"}],
                    "relations": [{"type": "performance", "target-type": "work", "work": {"id": WORK}}]}
        if path == f"work/{WORK}":
            return {"relations": [{"type": "composer", "artist": {"name": "Mithoon"}},
                                  {"type": "lyricist", "artist": {"name": "Mithoon"}}]}
        raise AssertionError(path)


def test_musicbrainz_search_and_fill(data):
    songs = data / "songs.csv"
    songs.write_text(songs.read_text() + "1,Tum Hi Ho,,,,,,,,,\n2,Kabira,,Tochi Raina,,,,,,,\n")
    get = FakeMusicBrainz()
    musicbrainz.main(["search", "--song", "2"], get=get, data=data, reports=data.parent)
    assert get.asked == [("recording", {"query": 'recording:"Kabira" AND (artist:"Tochi Raina")', "limit": "5"})]
    report = (data.parent / "musicbrainz.md").read_text()
    assert "## Kabira (Tochi Raina) — `data/songs.csv id 2`" in report
    assert f"| [`{RECORDING}`](https://musicbrainz.org/recording/{RECORDING}) | Tum Hi Ho | Arijit Singh | " \
           "Aashiqui 2 | 2013 | 100 |" in report
    assert musicbrainz.quote('AC/DC: "Live"') == '"AC\\/DC\\: \\"Live\\""'

    # Filling in: only blank columns, only matched songs.
    ids.rewrite(songs, {1: {"musicbrainz": RECORDING, "year": "2014"}})
    musicbrainz.main(["fill"], get=get, data=data)
    assert "Aashiqui 2" not in songs.read_text()             # not written without --write
    musicbrainz.main(["fill", "--write"], get=get, data=data)
    assert ids.find(songs, 1).text.rstrip() == f"1,Tum Hi Ho,,Arijit Singh,Mithoon,Aashiqui 2,,2014,,{RECORDING},"
    assert build(data).execute("SELECT musicbrainz FROM song WHERE id = 1").fetchone() == (RECORDING,)
    ids.rewrite(songs, {2: {"musicbrainz": RECORDING}})
    with pytest.raises(SystemExit, match=f"songs.csv id 2: musicbrainz {RECORDING} is already data/songs.csv id 1's"):
        build(data)
    ids.rewrite(songs, {2: {"musicbrainz": "abc"}})
    with pytest.raises(SystemExit, match="musicbrainz 'abc' isn't a MusicBrainz id"):
        musicbrainz.main(["fill"], get=get, data=data)


# ---------------------------------------------------------------- awards linked to set pieces


def test_awards_are_linked_to_set_pieces(data):
    # UT Hum at Sangeet Saagar 2022-23: an arrangement of "Girls like to Swing x Show me how you burlesque"
    # (awards.csv id 111) and a solo in "Show Me How You Burlesque" (id 110).
    (data / "songs.csv").write_text((data / "songs.csv").read_text()
                                    + "1,Girls Like To Swing,,,,,,,,,\n2,Show Me How You Burlesque,Burlesque,,,,,,,,\n"
                                    + "3,Creep,,Radiohead,,,,,,,\n")
    items = data / "results" / "set_items.csv"
    items.write_text(items.read_text() + "1,UT Hum,2022-23,,1,,Girls Like To Swing; Burlesque,,,,\n"
                                         "2,UT Hum,2021-22,,1,Finale,,,,,\n")
    db = build(data)
    assert dict(db.execute("SELECT id, set_item_id FROM award WHERE id IN (110, 111)")) == {110: 1, 111: 1}
    assert db.execute("SELECT awards FROM set_lists WHERE set_item_id = 1").fetchone() == (
        ("Outstanding Soloist in a Non-South Asian Song at Sangeet Saagar 2022-23; "
        "Outstanding Arrangement at Sangeet Saagar 2022-23"),)
    issues = dict(db.execute("SELECT data_ref, message FROM import_issue WHERE kind = 'award_song_unlinked'"))
    # A set without the song (UT Hum's 2021-22 Creep solo), and a performance with no set.
    assert issues["data/results/awards.csv id 106"] == (
        "UT Hum at Sangeet Saagar 2021-22: the award's song 'Creep' isn't in the team's 2021-22 set "
        "(data/results/set_items.csv); add it there, or check how one or the other spells it.")
    assert issues["data/results/awards.csv id 9"].startswith(
        "UCB Dil Se at Jeena 2019-20: no set is recorded for this performance, so the award's song 'Ilallah'")
    # In two pieces: not linked to either.
    items.write_text(items.read_text() + "3,UT Hum,2022-23,,2,,Show Me How You Burlesque,,,,\n")
    db = build(data)
    assert dict(db.execute("SELECT id, set_item_id FROM award WHERE id IN (110, 111)")) == {110: None, 111: 1}
    assert "is in more than one piece of the team's 2022-23 set (data/results/set_items.csv ids 1, 3)" in \
        db.execute("SELECT message FROM import_issue WHERE data_ref = 'data/results/awards.csv id 110'").fetchone()[0]

    # On the site: the award's songs link to their pages, and the piece lists its awards.
    ids.rewrite(items, {3: None})
    build(data)
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))
    html = asyncio.run(ds.client.get("/competitions/sangeet-saagar/2022-23")).text
    assert ('<i><a href="/songs/girls-like-to-swing">Girls like to Swing</a> x '
            '<a href="/songs/show-me-how-you-burlesque">Show me how you burlesque</a></i>') in html
    team = page(ds, "/teams/ut-hum")
    assert ("Girls Like To Swing / Show Me How You Burlesque Outstanding Soloist in a Non-South Asian Song · "
            "Shreya Sunkari · Sangeet Saagar Outstanding Arrangement · Sangeet Saagar") in team
