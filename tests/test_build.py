"""End-to-end tests.

Most tests build from a frozen copy of the data in tests/fixtures/data/, so editing
data/ doesn't break them; test_live_data_builds checks the real data/.
"""

import csv
import datetime as dt
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

import sacaa.build as b
from sacaa import ids

FIXTURE = Path(__file__).parent / "fixtures" / "data"

HEADER_ED = "id,competition,season,circuit_manager,designation,notes\n"


def add_rows(path: Path, *rows: str) -> int:
    """Append rows written without an id ("Jeena,2017-18,...") to a CSV, numbering them from
    the next id. Returns the first new row's id."""
    first = ids.next_id(ids.raw_records(path)[2])
    path.write_text(path.read_text() + "".join(f"{n},{row}\n" for n, row in enumerate(rows, first)))
    return first


def designations(rows: str) -> str:
    """event_designations.csv with these rows, numbered."""
    return HEADER_ED + "".join(f"{n},{row}\n" for n, row in enumerate(rows.splitlines(), 1))


@pytest.fixture
def data(tmp_path, monkeypatch):
    d = tmp_path / "data"
    shutil.copytree(FIXTURE, d)
    monkeypatch.setattr(b, "DATA", d)
    return d


def build(data: Path) -> sqlite3.Connection:
    db_path = data.parent / "t.db"
    b.build(db_path, data.parent)
    return sqlite3.connect(db_path)


def one(db, sql):
    return db.execute(sql).fetchone()[0]


def test_live_data_builds(tmp_path):
    """The real data/ builds with no errors (warnings are fine)."""
    b.build(tmp_path / "t.db", tmp_path)
    db = sqlite3.connect(tmp_path / "t.db")
    assert one(db, "SELECT count(*) FROM import_issue WHERE severity = 'error'") == 0


def test_results_import(data):
    db = build(data)
    assert one(db, "SELECT count(*) FROM event") == 79
    assert one(db, "SELECT count(*) FROM award") == 279
    assert one(db, "SELECT count(*) FROM link") == 21
    # Every award belongs to a performance listed in performances.csv.
    assert one(db, "SELECT count(*) FROM award a JOIN performance p ON p.id = a.performance_id"
                   " WHERE p.data_ref LIKE 'data/results/performances.csv id %'") == 279
    assert one(db, "SELECT count(*) FROM team") == 51
    assert one(db, "SELECT season FROM event WHERE name = 'Anahat 2005-06'") == "2005-06"
    # Seasons sort correctly as text, so views order by them directly.
    seasons = [s for s, in db.execute("SELECT season FROM results")]
    assert seasons == sorted(seasons, reverse=True)
    assert one(db, "SELECT count(*) FROM team_season") > 0
    assert one(db, "SELECT status FROM event WHERE name = 'All-American Awaaz 2019-20'") == "cancelled"
    assert {r[0] for r in db.execute("SELECT placement_label FROM results WHERE competition = 'Anahat'"
                                     " AND season = '2012-13' AND placement = 3")} == {"3rd (tie)"}
    # Results that only existed as comments in the original spreadsheet.
    assert db.execute("SELECT people, team FROM award_winners WHERE competition = 'All-American Awaaz' AND season = '2016-17'"
                      " AND category = 'Outstanding Vocal Percussionist'").fetchone() == ("Souvik Ghosh", "MIT Ohms")
    # Two songs, two teams, no names: each team gets its own song.
    assert db.execute("SELECT team, song_title FROM award_winners WHERE competition = 'Anahat' AND season = '2019-20'"
                      " AND category LIKE '%Arrangement' ORDER BY team").fetchall() == [
        ("CMU Saans", "Aaja Nachle/Please Don't Stop the Music"),
        ("USC Asli Baat", "Isn't It Lovely/Is Pal Main Hoon")]


def test_designations_per_event(data):
    (data / "event_designations.csv").write_text(designations(
        "Anahat,2022,ASA,Bid,bare year\nAnahat,2023-24,ASA,Bid,\nJeena,2018-19,ASA,Bid,\nJeena,2018-19,ASA,Bid,\n"))
    db = build(data)
    assert db.execute("SELECT designation FROM event_designations WHERE event = 'Anahat 2021-22'").fetchone() == ("Bid",)
    kinds = {r[0] for r in db.execute("SELECT kind FROM import_issue WHERE kind LIKE 'designation%'")}
    assert kinds == {"designation_no_event", "designation_duplicate"}


@pytest.mark.parametrize("rows, message", [
    ("Jeena,2018-19,ASA,Bid,\nJeena,2018-19,ASA,Non-Bid,\n", "only one per manager"),
    ("A3,2018-19,ASA,Qualifier,\n", "has no designation 'Qualifier'"),
    ("Anahatt,2018-19,ASA,Bid,\n", "unknown competition 'Anahatt'"),
    ("A3,18-19,ASA,Bid,\n", "should look like 2016-17"),
])
def test_bad_designation_rows_stop_the_build(data, rows, message):
    (data / "event_designations.csv").write_text(designations(rows))
    with pytest.raises(SystemExit, match=message):
        build(data)
    assert not (data.parent / "t.db.tmp").exists()          # failed builds clean up


def test_renaming_a_competition(data):
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("Jeena,Jeena,,", "Jeena,Jeena Nationals,,"))
    with pytest.raises(SystemExit, match="unknown competition 'Jeena'"):
        build(data)
    # Keeping the old name as an alias means no other file needs to change.
    comps.write_text(comps.read_text().replace("Jeena,Jeena Nationals,,", "Jeena,Jeena Nationals,Jeena,"))
    db = build(data)
    assert one(db, "SELECT count(*) FROM event WHERE name LIKE 'Jeena Nationals %'") == 6
    # The earlier rename (A3 -> All-American Awaaz, alias A3): the results files still say A3.
    assert one(db, "SELECT count(*) FROM event WHERE name LIKE 'All-American Awaaz %'") == 7


def test_citations(data):
    sources = data / "sources.csv"
    sources.write_text(sources.read_text() + "anahat-2013-video,video,Anahat 2013 full show,https://youtu.be/anahat13,,,,\n")
    awards = data / "results" / "awards.csv"
    row = "Jeena,2017-18,Outstanding Male Solo,Madhav Nandan,CWRU Dhamakapella,,,,,asa-xlsx Jeena!E2"
    assert row in awards.read_text()
    awards.write_text(awards.read_text().replace(row, row.replace(
        ",,asa-xlsx Jeena!E2", ",anahat-2013-video 1:02:03; https://instagram.com/p/xyz,asa-xlsx Jeena!E2")))
    db = build(data)
    cites = db.execute("SELECT role, source_key, source_url, locator FROM citations"
                       " WHERE fact = 'Jeena 2017-18: Outstanding Male Solo - CWRU Dhamakapella' ORDER BY citation_id").fetchall()
    assert cites == [("primary", "anahat-2013-video", "https://youtu.be/anahat13", "1:02:03"),
                     ("primary", None, "https://instagram.com/p/xyz", None),      # a bare URL becomes a source
                     ("secondary", "asa-xlsx", None, "Jeena!E2")]
    assert one(db, "SELECT primary_sources FROM award_winners WHERE competition = 'Jeena' AND season = '2017-18'"
                   " AND category = 'Outstanding Male Solo'") == "anahat-2013-video 1:02:03; https://instagram.com/p/xyz"
    # Every row still points back to its spreadsheet cell(s).
    assert one(db, "SELECT count(DISTINCT entity || entity_id) FROM citation WHERE role = 'secondary'") == (
        79 + 265 + 279 + 21)


def test_retrieved_dates(data):
    sources = data / "sources.csv"
    sources.write_text(sources.read_text() + "anahat-2013-video,video,Anahat 2013,https://youtu.be/anahat13,,,2026-11-14,\n")
    db = build(data)
    assert db.execute("SELECT key, retrieved, first_committed FROM source WHERE key IS NOT NULL ORDER BY id").fetchall() == [
        ("asa-xlsx", None, None), ("anahat-2013-video", "2026-11-14", None)]    # the fixture isn't in git
    for bad in ("Nov 14 2026", "2026-11-31", "2026-11"):
        sources.write_text(sources.read_text().replace(",2026-11-14,", f",{bad},"))
        with pytest.raises(SystemExit, match=r"sources.csv line 3: retrieved .* should be a date written YYYY-MM-DD"):
            build(data)
        sources.write_text(sources.read_text().replace(f",{bad},", ",2026-11-14,"))


def git(repo: Path, *args: str, day: str = "2026-01-01"):
    env = {"GIT_AUTHOR_DATE": f"{day}T12:00:00", "GIT_COMMITTER_DATE": f"{day}T12:00:00",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "PATH": os.environ["PATH"]}
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=env)


def test_first_committed_comes_from_git(tmp_path, monkeypatch):
    """The day each URL was first committed to data/: whole URLs only, not data/ekta/, nothing uncommitted."""
    repo = tmp_path / "repo"
    data = repo / "data"
    (data / "ekta").mkdir(parents=True)
    monkeypatch.setattr(b, "DATA", data)
    long_url, short_url = "https://youtu.be/abcd", "https://youtu.be/ab"
    git(repo, "init", "-q")
    (data / "events.csv").write_text(f'id,source\n1,"{long_url} 1:02; x"\n')
    (data / "ekta" / "clean.csv").write_text(f"website\n{short_url}\n")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "one", day="2026-11-02")
    (data / "events.csv").write_text(f'id,source\n1,"{long_url} 1:02; x"\n2,{short_url};{long_url}\n')
    git(repo, "commit", "-qam", "two", day="2026-11-20")
    (data / "events.csv").write_text((data / "events.csv").read_text() + "3,https://youtu.be/new\n")   # not committed
    assert b.first_committed({long_url, short_url, "https://youtu.be/new"}) == {
        long_url: "2026-11-02", short_url: "2026-11-20"}
    # A data folder outside git: no dates, no error.
    monkeypatch.setattr(b, "DATA", tmp_path / "elsewhere")
    (tmp_path / "elsewhere").mkdir()
    assert b.first_committed({long_url}) == {}


def test_unknown_source_key_stops_the_build(data):
    events = data / "results" / "events.csv"
    events.write_text(events.read_text().replace(",asa-xlsx Jeena!A2", ",asa-xlxs Jeena!A2", 1))
    with pytest.raises(SystemExit, match="'asa-xlxs' is neither a key in data/sources.csv nor a URL"):
        build(data)


@pytest.mark.parametrize("file, find, replace, message", [
    ("performances.csv", "Jeena,2017-18,1,,CWRU Dhamakapella", "Jeena,2017-18,1,,CWRU Dhamakapela", "unknown team 'CWRU Dhamakapela'"),
    ("performances.csv", "Jeena,2017-18,1,", "Jeena,2016-17,1,", "isn't in data/results/events.csv or Ekta"),
    ("performances.csv", "Jeena,2017-18,1,", "Jeena,2017-18,first,", "placement should be a whole number"),
    ("awards.csv", "Jeena,2017-18,Outstanding Male Solo,", "Jeena,2017-18,Best Male Solo,", "unknown award category"),
    ("links.csv", "Jeena,2018-19,UH Dhun,alternate,", "Jeena,2018-19,,source,", "a source isn't a link"),
    ("events.csv", "Jeena,2018-19,", "Jeena,2017-18,", "listed twice"),
    ("events.csv", "Jeena,2017-18,,,,,,,held,", "Jeena,2017-18,,,,,,,,held,", "events.csv line 2: more fields than the header"),
    ("events.csv", "Jeena,2017-18,,,,,,,held,", "Jeena,2017-18,,,,,,,postponed,", "status must be one of"),
    ("events.csv", "Jeena,2017-18,,,,,,,held,", "Jeena,2017-18,,,,,,Zoom,held,", "format must be one of"),
    ("events.csv", "Jeena,2017-18,,,,,,,held,", "Jeena,2017-18,11/19/2017,,,,,,held,", "should be written YYYY-MM-DD"),
    ("events.csv", "Jeena,2017-18,,,,,,,held,", "Jeena,2017-18,2018-02-30,,,,,,held,", "should be written YYYY-MM-DD"),
])
def test_bad_results_rows_stop_the_build(data, file, find, replace, message):
    path = data / "results" / file
    text = path.read_text()
    assert find in text
    path.write_text(text.replace(find, replace, 1))
    with pytest.raises(SystemExit, match=message):
        build(data)


# ---------------------------------------------------------------- Ekta snapshot

EKTA_OIS = """oiid,organization_id,org_type,season,circuits,name,affiliation,city,state,country,founded_year,website,elevated,published,gender,date,venue,address,competition_type,host,email,instagram
oi_hum20,org_hum,team,2020,aCappella,Hum,UT,Austin,TX,,2008,,,1,mixed,,,,,,old@example.edu,
oi_hum25,org_hum,team,2025,aCappella,Hum A Cappella,UT Austin,Austin,TX,US,,https://hum.example,,1,mixed,,,,,,hum@example.edu,@uthum
oi_dha1,org_dha1,team,2026,aCappella,Dhamakapella,CWRU,,,,,,,1,,,,,,
oi_dha2,org_dha2,team,2026,aCappella,Dhamakapella,Case Western,,,,,,,1,,,,,,
oi_new,org_new,team,2027,aCappella,Brand New Gaana,Rice,,,,,,,1,allFemale,,,,,
oi_rawu,org_rawu,team,2027,raas,UW Awaaz,UW,,,,,,,1,,,,,,
oi_swa,org_swaram,team,2027,aCappella,Texas Swaram,Texas A&M,,,,,,,1,,,,,,
oi_aaa17,org_aaa,competition,2017,aCappella,All-American Awaaz,,,,,,,1,1,,,,,,
oi_aaa18,org_aaa,competition,2018,aCappella,All-American Awaaz,,,,,,,1,1,,2018-03-04,,,inPerson,
oi_aaa27,org_aaa,competition,2027,aCappella,All-American Awaaz,,Atlanta,GA,US,,,1,1,,2/20/2027,Fox Theatre,,inPerson,ASA
oi_ana23,org_ana,competition,2023,aCappella,Anahat,UC Berkeley,Berkeley,CA,US,,https://anahat.example,,1,,2023-02-18T00:00:00.000Z,Zellerbach Hall,,inPerson,Indus,anahat@example.edu,@anahat
oi_ana27,org_ana,competition,2027,aCappella,Anahat,,,,,,,,1,,,,,virtual,
oi_meh27,org_meh,competition,2027,aCappella;bollywood,Mehfil@UCSB,,,,,,,,1,,sometime in spring,,,,
oi_jee27,org_jee,competition,2027,aCappella,Jeena A Cappella,,,,,,,,1,,,,,,
oi_raas,org_raas,competition,2027,raas,Raas All-Stars,,,,,,,1,1,,,,,,
oi_bad,org_bad,team,2027,kpop,Mystery Team,,,,,,,,1,,,,,,
oi_test,org_test,competition,2027,aCappella,Test Competition Please Ignore,,,,,,,,,,,,,,
"""
FIXES_HEADER = "action,target,field,value,notes\n"


def ekta_data(data, fixes=""):
    raw = data / "ekta" / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    (raw / "org_instances.csv").write_text(EKTA_OIS)
    (data / "ekta" / "fixes.csv").write_text(FIXES_HEADER + fixes)


def edit_ekta(data, changes: dict[str, dict]):
    """Set columns (added if new) on the raw Ekta rows of an organization or instance ID."""
    raw = data / "ekta" / "raw" / "org_instances.csv"
    with open(raw, newline="") as f:
        rows = list(csv.DictReader(f))
    columns = list(rows[0]) + sorted({c for ch in changes.values() for c in ch} - set(rows[0]))
    for row in rows:
        for target in (row["organization_id"], row["oiid"]):
            row.update(changes.get(target, {}))
    with open(raw, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=columns, restval="")
        w.writeheader()
        w.writerows(rows)


def test_teams_without_school(data):
    """A team's location is its school's: a team with no school is reported, with how to give it one."""
    ekta_data(data)
    db = build(data)
    issues = db.execute("SELECT kind, data_ref, message FROM import_issue WHERE kind LIKE '%no_school'"
                        " ORDER BY kind, message").fetchall()
    assert [(k, r, m.split(":")[0] if k.startswith("ekta") else m.split(" has")[0]) for k, r, m in issues] == [
        ("ekta_team_no_school", "data/ekta/clean/teams.csv", "Dhamakapella (3)"),
        ("ekta_team_no_school", "data/ekta/clean/teams.csv", "Texas Swaram"),
        ("team_no_school", "data/teams.csv line 8", "Ektaal A Cappella"),
        ("team_no_school", "data/teams.csv line 22", "Raagapella"),
        ("team_no_school", "data/teams.csv line 28", "Spartan Sur")]
    assert issues[1][2] == (
        "Texas Swaram: Ekta's affiliation 'Texas A&M' doesn't match a school in data/schools.csv, so the team "
        "has no school and no location. To fix, add its school to data/schools.csv (or 'Texas A&M' as an alias "
        "of it), or set its school in data/teams.csv (adding the team there if it isn't).")
    # The team table has no location of its own.
    columns = {r[1] for r in db.execute("PRAGMA table_info(team)")}
    assert not columns & {"affiliation", "city", "state", "country"}
    assert "city" not in {r[1] for r in db.execute("PRAGMA table_info(competition)")}


def test_ekta_logos(data):
    """A competition gets the logo of its latest season that has one; each event keeps its own."""
    ekta_data(data)
    edit_ekta(data, {"oi_ana23": {"logo": "https://img.example/anahat-23.png"}, "oi_ana27": {"logo": ""},
                     "org_hum": {"logo": "https://img.example/hum.png"}})
    db = build(data)
    assert one(db, "SELECT logo FROM competition WHERE name = 'Anahat'") == "https://img.example/anahat-23.png"
    assert db.execute("SELECT season, logo FROM event WHERE name LIKE 'Anahat %' AND ekta_oiid IS NOT NULL"
                      " ORDER BY season").fetchall() == [
        ("2022-23", "https://img.example/anahat-23.png"), ("2026-27", None)]
    assert one(db, "SELECT logo FROM team WHERE name = 'UT Hum'") == "https://img.example/hum.png"


def test_ekta_snapshot(data):
    ekta_data(data)
    teams = data / "teams.csv"
    teams.write_text(teams.read_text().replace("TAMU Swaram,A Cappella,TAMU,Swaram; Swaram A Cappella,",
                                               "TAMU Swaram,A Cappella,TAMU,Swaram; Swaram A Cappella,org_swaram"))
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("ASA national championship,", "ASA national championship,org_aaa"))
    events = data / "results" / "events.csv"
    events.write_text(events.read_text().replace('A3,2017-18,,,"Chicago, IL",', 'A3,2017-18,2018-03-03,,"Chicago, IL",'))
    # Results for a season only Ekta has: no events.csv row needed.
    placements = data / "results" / "performances.csv"
    add_rows(placements, "Anahat,2026-27,1,,UT Hum,,,,,")
    db = build(data)
    q = lambda sql: db.execute(sql).fetchall()

    # Matched by an alias, by a pinned id; ambiguous matches are left alone and flagged.
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'UT Hum'") == "org_hum"
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'TAMU Swaram'") == "org_swaram"
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'CWRU Dhamakapella'") is None
    # Ekta-only teams are created, never reusing a SACAA name or alias in the same circuit.
    assert {r[0] for r in q("SELECT name FROM team WHERE ekta_org_id IN ('org_dha1', 'org_dha2')")} == {
        "Dhamakapella (2)", "Dhamakapella (3)"}
    assert q("SELECT c.name FROM team t JOIN circuit c ON c.id = t.circuit_id WHERE t.ekta_org_id = 'org_rawu'") == [("Raas",)]
    # A team's Ekta seasons are compressed into one record with its latest season's details;
    # SACAA's own school and Ekta's older details aren't overwritten by blanks.
    assert q("SELECT gender, website, founded_year, ekta_first_season, ekta_last_season,"
             " (SELECT short_name FROM school WHERE id = school_id) FROM team WHERE name = 'UT Hum'") == [
        ("mixed", "https://hum.example", None, "2019-20", "2024-25", "UT")]
    assert one(db, "SELECT count(*) FROM team_alias WHERE alias = 'Hum'") == 1         # older name -> alias
    # An Ekta-only team gets its school from its affiliation.
    assert q("SELECT gender, (SELECT short_name FROM school WHERE id = school_id) FROM team"
             " WHERE name = 'Brand New Gaana'") == [("all-female", "Rice")]
    assert one(db, "SELECT count(*) FROM team_season") == one(
        db, "SELECT count(DISTINCT p.team_id || '/' || e.season) FROM performance p JOIN event e ON e.id = p.event_id")

    # Competitions: spreadsheet events get linked, new seasons are created, circuits merged.
    assert one(db, "SELECT ekta_oiid FROM event WHERE name = 'Anahat 2022-23'") == "oi_ana23"
    assert one(db, "SELECT ekta_oiid FROM event WHERE name = 'All-American Awaaz 2026-27'") == "oi_aaa27"
    assert {r[0] for r in q("SELECT ci.name FROM competition_circuit cc JOIN circuit ci ON ci.id = cc.circuit_id"
                            " JOIN competition c ON c.id = cc.competition_id WHERE c.name = 'Mehfil@UCSB'")} == {
        "A Cappella", "Fusion"}
    # Ekta fills in date, venue and address, and format where events.csv is blank, and the host where
    # competitions.csv is. With no street address, the address is the city and state.
    assert q("SELECT date, venue, address, format FROM event WHERE name = 'Anahat 2022-23'") == [
        ("2023-02-18", "Zellerbach Hall", "Berkeley, CA", "in-person")]
    assert q("SELECT date, venue, address, format FROM event WHERE name = 'All-American Awaaz 2026-27'") == [
        ("2027-02-20", "Fox Theatre", "Atlanta, GA", "in-person")]
    assert q("SELECT venue, address, format FROM event WHERE name = 'Anahat 2026-27'") == [(None, None, "virtual")]
    assert q("SELECT team, placement_label FROM results WHERE competition = 'Anahat' AND season = '2026-27'") == [
        ("UT Hum", "1st")]
    assert one(db, "SELECT host FROM competition WHERE name = 'Anahat'") == "Indus"
    # Contact details: a team's from its latest season; a competition's from the latest season that has them.
    assert q("SELECT email, instagram FROM team WHERE name = 'UT Hum'") == [("hum@example.edu", "@uthum")]
    assert q("SELECT website, email, instagram FROM competition WHERE name = 'Anahat'") == [
        ("https://anahat.example", "anahat@example.edu", "@anahat")]
    # ... but events.csv wins when the two disagree.
    assert one(db, "SELECT date FROM event WHERE name = 'All-American Awaaz 2017-18'") == "2018-03-03"
    # Ekta's elevated flag isn't a designation; it makes a competition a championship.
    assert q("SELECT designation FROM event_designations WHERE event = 'All-American Awaaz 2026-27'") == [(None,)]
    assert one(db, "SELECT type FROM competition WHERE name = 'Raas All-Stars'") == "championship"   # Ekta-only, elevated
    assert one(db, "SELECT type FROM competition WHERE name = 'Jeena'") == "competition"

    issues = {(k, r) for k, r in q("SELECT kind, data_ref FROM import_issue WHERE kind LIKE 'ekta%'")}
    assert ("ekta_ambiguous", "data/teams.csv") in issues
    assert ("ekta_possible_duplicate", "ekta org org_dha2") in issues or ("ekta_possible_duplicate", "ekta org org_dha1") in issues
    assert ("ekta_event_differs", "ekta oi_aaa18") in issues
    assert ("ekta_bad_date", "ekta oi_meh27") in issues
    assert not {k for k, _ in issues if "elevated" in k}
    assert ("ekta_unknown_circuit", "ekta org org_bad") in issues
    hint = one(db, "SELECT message FROM import_issue WHERE kind = 'ekta_unmatched' AND message LIKE 'Jeena %'")
    assert "Jeena A Cappella (org_jee)" in hint
    # The cleaned snapshot is written out for review.
    clean = data / "ekta" / "clean"
    assert {f.name for f in clean.iterdir()} == {"teams.csv", "competitions.csv", "events.csv"}
    assert "org_hum" in (clean / "teams.csv").read_text()
    # An event keeps what the build uses; whether it's a championship is the competition's type.
    events_header = (clean / "events.csv").read_text().splitlines()[0].split(",")
    assert not {"livestream", "elevated", "published"} & set(events_header)
    # Anahat's host is the same every season Ekta gives one, so it's the competition's, not each event's.
    assert {r["host"] for r in csv.DictReader((clean / "events.csv").open())} == {""}
    assert not any(k == "ekta_host_varies" for k, _ in issues)
    comps = {r["name"]: r for r in csv.DictReader((clean / "competitions.csv").open())}
    assert "elevated_seasons" not in next(iter(comps.values()))
    assert (comps["All-American Awaaz"]["type"], comps["Anahat"]["type"]) == ("championship", "competition")


def test_competition_details_ours_win_over_ektas(data):
    """competitions.csv can give a competition's website and contact details. Ekta only fills in
    the columns it leaves blank, and a competition Ekta doesn't have keeps its own."""
    ekta_data(data)
    path = data / "competitions.csv"
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    ours = {"Anahat": {"website": "https://anahat.org", "facebook": "anahatcomp"},   # instagram, email: Ekta's
            "Sahana": {"instagram": "sahana.comp", "email": "sahana@example.edu"}}  # not in Ekta
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, [*rows[0], "website", "email", "facebook", "instagram"])
        w.writeheader()
        w.writerows({**r, **ours.get(r["name"], {})} for r in rows)
    db = build(data)
    q = "SELECT website, email, facebook, instagram, tiktok FROM competition WHERE name = ?"
    assert db.execute(q, ("Anahat",)).fetchone() == (
        "https://anahat.org", "anahat@example.edu", "anahatcomp", "@anahat", None)
    assert db.execute(q, ("Sahana",)).fetchone() == (None, "sahana@example.edu", None, "sahana.comp", None)


def test_ekta_labels_are_not_used(data):
    """Designations come only from data/event_designations.csv. An export from before labels
    were dropped still has them (a label_ids column and labels.csv); they're ignored, and the
    cleaned labels.csv an older build wrote is removed."""
    ekta_data(data)
    edit_ekta(data, {"oi_ana27": {"label_ids": "lab_bid"}})
    (data / "ekta" / "raw" / "labels.csv").write_text("label_id,owner_ciid,circuit,name,description\n"
                                                       "lab_bid,oi_aaa27,aCappella,Bid,\n")
    clean = data / "ekta" / "clean"
    clean.mkdir(parents=True, exist_ok=True)
    (clean / "labels.csv").write_text("label_id,owner_ciid,circuit,name,description\nlab_bid,oi_aaa27,aCappella,Bid,\n")
    db = build(data)
    assert one(db, "SELECT count(*) FROM event_designation WHERE data_ref NOT LIKE 'data/event_designations.csv %'") == 0
    assert one(db, "SELECT count(*) FROM event_designations WHERE event = 'Anahat 2026-27' AND designation IS NOT NULL") == 0
    assert one(db, "SELECT count(*) FROM import_issue WHERE kind LIKE '%label%' OR data_ref LIKE '%label%'") == 0
    assert not (clean / "labels.csv").exists()
    assert "label" not in (clean / "events.csv").read_text().splitlines()[0]


def test_ekta_mixed_elevated_stops_the_build(data):
    """Every season of a championship is elevated in Ekta; some of each means Ekta is wrong."""
    ekta_data(data)
    edit_ekta(data, {"oi_aaa18": {"elevated": ""}})
    with pytest.raises(SystemExit, match=r"(?s)but not others.*All-American Awaaz \(organization org_aaa\): "
                                         r"elevated in 2016-17, 2026-27; not in 2017-18"):
        build(data)
    # A set fix can correct it until Ekta is fixed.
    (data / "ekta" / "fixes.csv").write_text(FIXES_HEADER + "set,oi_aaa18,elevated,1,\n")
    build(data)


@pytest.mark.parametrize("org, elevated, message", [
    # Ekta elevates a competition we don't call a championship...
    ("oi_jee27", "1", (r"Jeena is type competition, but Ekta marks Jeena A Cappella \(organization org_jee\) "
                      r"elevated, a national championship")),
    # ... or doesn't elevate one we do.
    ("org_aaa", "", (r"All-American Awaaz is type championship, but Ekta doesn't mark All-American Awaaz "
                    r"\(organization org_aaa\) elevated")),
])
def test_ekta_type_must_match_ours(data, org, elevated, message):
    ekta_data(data)
    if org == "oi_jee27":       # match Jeena to its Ekta organization
        comps = data / "competitions.csv"
        rows = list(csv.DictReader(comps.open()))
        for r in rows:
            if r["name"] == "Jeena":
                r["ekta_org_id"] = "org_jee"
        with open(comps, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
    edit_ekta(data, {org: {"elevated": elevated}})
    with pytest.raises(SystemExit, match="data/competitions.csv: " + message):
        build(data)


def test_ekta_fixes(data):
    ekta_data(data, "merge,org_dha2,,org_dha1,duplicate\n"
                    "drop,org_test,,,test data\n"
                    "set,oi_meh27,date,2027-03-06,\n"
                    "move,oi_new,,org_split,belongs to its own team\n"
                    "set,org_hum,name,UT Hum A Cappella,\n"
                    "drop,oi_gone,,,already fixed in Ekta\n")
    db = build(data)
    q = lambda sql: db.execute(sql).fetchall()
    # Merged: one Dhamakapella org, so CWRU Dhamakapella now matches it.
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'CWRU Dhamakapella'") == "org_dha1"
    assert one(db, "SELECT count(*) FROM team WHERE ekta_org_id = 'org_dha2'") == 0
    kinds = {k for k, in q("SELECT kind FROM import_issue WHERE kind LIKE 'ekta%'")}
    assert "ekta_possible_duplicate" not in kinds
    assert "ekta_duplicate_season" in kinds                 # both Dhamakapella instances are 2025-26
    assert "ekta_bad_date" not in kinds
    assert ("data/ekta/fixes.csv line 7",) in q("SELECT data_ref FROM import_issue WHERE kind = 'ekta_fix_unused'")
    assert one(db, "SELECT count(*) FROM competition WHERE name LIKE 'Test Competition%'") == 0
    assert one(db, "SELECT date FROM event WHERE name = 'Mehfil@UCSB 2026-27'") == "2027-03-06"
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'Brand New Gaana'") == "org_split"
    assert one(db, "SELECT count(*) FROM team_alias WHERE alias = 'UT Hum A Cappella'") == 1


@pytest.mark.parametrize("fix, message", [
    ("rename,org_hum,,x,\n", "action must be one of"),
    ("merge,org_hum,,,\n", "needs a value"),
    ("set,oi_hum25,organization_id,org_x,\n", "can't set 'organization_id'"),
    ("set,oi_hum25,colour,red,\n", "can't set 'colour'"),
])
def test_bad_ekta_fixes(data, fix, message):
    ekta_data(data, fix)
    with pytest.raises(SystemExit, match=message):
        build(data)


def test_event_dates(data):
    events = data / "results" / "events.csv"
    text = events.read_text()
    text = text.replace("Jeena,2017-18,,,,,,,held,", "Jeena,2017-18,2018-02-17,,,,,,held,", 1)
    text = text.replace("Jeena,2018-19,,,,,,,held,", "Jeena,2018-19,2081-02-16,,,,,,held,", 1)   # typo'd year
    events.write_text(text)
    db = build(data)
    assert one(db, "SELECT date FROM event WHERE name = 'Jeena 2017-18'") == "2018-02-17"
    assert db.execute("SELECT kind FROM import_issue WHERE message LIKE 'Jeena 2018-19:%'").fetchall() == [
        ("date_outside_season",)]


def test_report_lists_held_events_with_no_date(data):
    build(data)
    report = (data.parent / "issues.md").read_text()
    section = report.split("## Events with no date", 1)[1].split("\n## ", 1)[0]
    assert "- Anahat 2005-06 — `data/results/events.csv id 7`" in section
    # A cancelled event has no date to find.
    assert "All-American Awaaz 2019-20" not in section


def test_report_lists_events_with_no_results_once_they_have_happened(data, monkeypatch):
    add_rows(data / "results" / "events.csv",
             "Jeena,2023-24,2024-02-03,,,,,,held,,,,",      # dated, past
             "Jeena,2024-25,,,,,,,held,,,,",                # undated, an earlier season
             "Jeena,2025-26,2026-12-03,,,,,,held,,,,",      # yesterday
             "Jeena,2026-27,2027-02-06,,,,,,held,,,,",      # dated, still to come
             "Gathe Raho,2026-27,,,,,,,held,,,,")           # undated, this season

    def no_results(today):
        monkeypatch.setattr(b, "today", lambda: today)
        db = build(data)
        section = (data.parent / "issues.md").read_text().split("## Events with no results", 1)[1].split("\n## ", 1)[0]
        listed = [line[2:] for line in section.splitlines() if line.startswith("- ")]
        # Each says where to add its results: its events.csv row (or "Ekta only").
        for line in listed:
            name, _, ref = line.partition(" — ")
            data_ref = db.execute("SELECT data_ref FROM event WHERE name = ?", (name,)).fetchone()[0]
            assert ref == f"`{data_ref}`"
        assert not one(db, "SELECT count(*) FROM import_issue WHERE kind = 'no_results'")    # listed once, here
        return [line.partition(" — ")[0] for line in listed]

    already = ["Yaadein 2014-15", "Yaadein 2015-16"]       # in the fixture, undated
    assert no_results(dt.date(2026, 12, 4)) == ["Jeena 2023-24", "Jeena 2024-25", "Jeena 2025-26", *already]
    assert b.happened_params() == {"today": "2026-12-04", "season": "2026-27"}
    assert no_results(dt.date(2027, 7, 1)) == ["Gathe Raho 2026-27", "Jeena 2023-24", "Jeena 2024-25",
                                               "Jeena 2025-26", "Jeena 2026-27", *already]


def test_report_lists_awards_given_for_a_song_with_no_song(data):
    def listed():
        build(data)
        section = (data.parent / "issues.md").read_text().split("## Awards with no song", 1)[1].split("\n## ", 1)[0]
        return [line[2:] for line in section.splitlines() if line.startswith("- ")]

    before = listed()
    # Jeena 2017-18: the solos (ids 1, 2) have no song; the arrangement (3) has one and the
    # vocal percussionist (4) isn't given for a song.
    assert ("Jeena 2017-18 — Outstanding Male Solo (CWRU Dhamakapella), `data/results/awards.csv id 1`; "
            "Outstanding Female Solo (UMiami Tufaan), `data/results/awards.csv id 2`") in before
    assert "Jeena 2020-21 — Outstanding Arrangement (UMD Anokha), `data/results/awards.csv id 15`" in before
    assert before.index(next(x for x in before if x.startswith("Jeena 2020-21"))) < before.index(
        next(x for x in before if x.startswith("Jeena 2017-18")))      # newest first
    assert not any("Vocal Percussionist" in x or "Visual Performance" in x for x in before)
    ids.rewrite(data / "results" / "awards.csv", {1: {"song": "Man Mandira"}, 2: {"song": "Man Mandira"}})
    assert not any(x.startswith("Jeena 2017-18") for x in listed())


def test_has_song_is_yes_or_blank(data):
    path = data / "award_categories.csv"
    path.write_text(path.read_text().replace("Outstanding Male Solo,individual,,yes", "Outstanding Male Solo,individual,,1"))
    with pytest.raises(SystemExit, match="line 2: has_song should be 'yes' or blank"):
        build(data)


def test_report_lists_full_line_ups_without_a_complete_show_order(data):
    def listed():
        build(data)
        section = (data.parent / "issues.md").read_text().split(
            "## Full line-ups without a complete show order", 1)[1].split("\n## ", 1)[0]
        return [line[2:] for line in section.splitlines() if line.startswith("- ")]

    perfs = data / "results" / "performances.csv"
    # Anahat 2011-12 lists 3 placed teams (ids 30-32) and 2 more (33, 34); Jeena 2017-18 only its placings.
    ids.rewrite(perfs, {30: {"show_order": "1"}, 31: {"show_order": "2"}, 1: {"show_order": "1"}})
    before = listed()
    assert "Anahat 2011-12 — show order for 2 of 5 teams" in before
    assert "Anahat 2012-13 — show order for 0 of 5 teams" in before        # none recorded yet
    assert not any(line.startswith("Jeena 2017-18") for line in before)    # placings only: not a full line-up
    ids.rewrite(perfs, {32: {"show_order": "3"}, 33: {"show_order": "4"}, 34: {"show_order": "5"}})
    assert listed() == [line for line in before if not line.startswith("Anahat 2011-12")]


def test_placeholder_values(data):
    """'NA', 'TBD' and the like, in our CSVs or Ekta's, are reported where they are."""
    ekta_data(data)
    edit_ekta(data, {"org_hum": {"twitter": "NA"}})
    performances = data / "results" / "performances.csv"
    row = "Jeena,2017-18,1,,CWRU Dhamakapella,,,,,,"
    assert row in performances.read_text()
    performances.write_text(performances.read_text().replace(row, "Jeena,2017-18,1,,CWRU Dhamakapella,,,,,n/a,", 1))
    teams = data / "teams.csv"       # ekta_org_id = none is meant, not a placeholder
    assert "CWRU Dhamakapella,A Cappella,CWRU,Dhamakapella,\n" in teams.read_text()
    teams.write_text(teams.read_text().replace("CWRU Dhamakapella,A Cappella,CWRU,Dhamakapella,\n",
                                               "CWRU Dhamakapella,A Cappella,CWRU,Dhamakapella,none\n", 1))
    db = build(data)
    issues = db.execute("SELECT data_ref, message FROM import_issue WHERE kind = 'placeholder_value'"
                        " ORDER BY data_ref").fetchall()
    assert len(issues) == 2
    (ekta_ref, ekta_msg), (ours_ref, ours_msg) = issues
    assert ekta_ref.startswith("data/ekta/clean/teams.csv line ")
    assert ekta_msg == ("Ekta has 'NA' as Hum A Cappella's twitter, which looks like a placeholder; add "
                        "`set,org_hum,twitter,,` to data/ekta/fixes.csv to blank it, or correct it in Ekta.")
    assert ours_ref == "data/results/performances.csv id 1"
    assert ours_msg == "notes is 'n/a', which looks like a placeholder; leave it blank when there's nothing to put."


def test_whole_team_award(data):
    awards = data / "results" / "awards.csv"
    row = "Gathe Raho,2013-14,Outstanding Male Solo,,CMU Deewane,,"
    assert row in awards.read_text()
    awards.write_text(awards.read_text().replace(row, "Gathe Raho,2013-14,Outstanding Male Solo,,CMU Deewane,yes,"))
    db = build(data)
    assert db.execute("SELECT people, team FROM award_winners WHERE competition = 'Gathe Raho' AND season = '2013-14'"
                      " AND category = 'Outstanding Male Solo'").fetchone() == ("(whole team)", "CMU Deewane")
    # Not reported as a missing winner name.
    assert one(db, "SELECT count(*) FROM import_issue WHERE kind = 'award_missing_person'"
                   " AND data_ref = 'data/results/awards.csv id 133'") == 0


def test_a_persons_awards_for_different_teams(data):
    awards = data / "results" / "awards.csv"
    issues = lambda db: db.execute("SELECT severity, kind, message FROM import_issue"
                                   " WHERE kind LIKE 'person_awards%'").fetchall()
    assert issues(build(data)) == []
    # At another event: maybe they moved, so only noted.
    later = "Jeena,2018-19,Outstanding Male Solo,Keshav Kalathoor,UGA Kalakaar,"
    assert later in awards.read_text()
    awards.write_text(awards.read_text().replace(later, later.replace("Keshav Kalathoor", "Madhav Nandan")))
    assert issues(build(data)) == [(
        "info", "person_awards_several_teams",
        ("Madhav Nandan has awards for 2 teams: CWRU Dhamakapella (Yaadein 2016-17, data/results/awards.csv id 248); "
        "UGA Kalakaar (Jeena 2018-19, data/results/awards.csv id 5). Fine if they moved or sang with more than "
        "one team; otherwise check the team on each award."))]
    # At the same event: almost certainly a mistake.
    same = "Jeena,2017-18,Outstanding Female Solo,Elle Knowlton,UMiami Tufaan,"
    awards.write_text(awards.read_text().replace(same, same.replace("Elle Knowlton", "Madhav Nandan")))
    assert issues(build(data)) == [(
        "warning", "person_awards_two_teams_one_event",
        ("Madhav Nandan has awards for different teams at Jeena 2017-18: CWRU Dhamakapella "
        "(data/results/awards.csv id 1); UMiami Tufaan (data/results/awards.csv id 2). "
        "Check the team on each award, or whether these are two people with the same name."))]


MALE_SOLO = "Gathe Raho,2013-14,Outstanding Male Solo,,CMU Deewane,,"
ARRANGEMENT = "Jeena,2018-19,Outstanding Arrangement,,UMD Anokha,,"


@pytest.mark.parametrize("row, replacement, message", [
    (MALE_SOLO, "Gathe Raho,2013-14,Outstanding Male Solo,Someone,CMU Deewane,yes,", "a whole_team award has no people"),
    (MALE_SOLO, "Gathe Raho,2013-14,Outstanding Male Solo,,CMU Deewane,true,", "should be 'yes' or blank"),
    (ARRANGEMENT, "Jeena,2018-19,Outstanding Arrangement,,UMD Anokha,yes,",
     "Outstanding Arrangement is a team award .* leave whole_team blank"),
])
def test_bad_whole_team_rows(data, row, replacement, message):
    awards = data / "results" / "awards.csv"
    assert row in awards.read_text()
    awards.write_text(awards.read_text().replace(row, replacement, 1))
    with pytest.raises(SystemExit, match=message):
        build(data)


def test_competition_school_and_host(data):
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("Anahat,Anahat,,,A Cappella,,,", "Anahat,Anahat,,,A Cappella,UC Berkeley,Indus,"))
    db = build(data)
    # The competition and the team share one school record.
    assert db.execute("SELECT c.host, c.school_id = t.school_id FROM competition c, team t"
                      " WHERE c.name = 'Anahat' AND t.name = 'UCB Dil Se'").fetchone() == ("Indus", 1)


def set_event(data, event: str, **values):
    """Set columns on one events.csv row, picked by "Competition season"."""
    path = data / "results" / "events.csv"
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    for row in rows:
        if f"{row['competition']},{row['season']}" == event:
            row.update(values)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def test_event_school_and_host(data):
    """A season held somewhere else has its own school and host; the others take the competition's."""
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("Anahat,Anahat,,,A Cappella,,,", "Anahat,Anahat,,,A Cappella,UC Berkeley,Indus,"))
    set_event(data, "Anahat,2011-12", school="UCLA", host="UCLA Naya Zamaana")
    set_event(data, "Anahat,2012-13", host="Indus")                      # the competition's already
    db = build(data)
    host = lambda event: db.execute("SELECT school, host, school_from, host_from FROM event_host WHERE event = ?",
                                    (event,)).fetchone()
    assert host("Anahat 2011-12") == ("UCLA", "UCLA Naya Zamaana", "event", "event")
    assert host("Anahat 2013-14") == ("UC Berkeley", "Indus", "competition", "competition")
    assert host("Jeena 2017-18") == (None, None, None, None)
    assert db.execute("SELECT school_id, host FROM event WHERE name = 'Anahat 2013-14'").fetchone() == (None, None)
    assert db.execute("SELECT data_ref, message FROM import_issue WHERE kind = 'event_same_as_competition'"
                      ).fetchall() == [("data/results/events.csv id 14", ("Anahat 2012-13: the host given here is the "
                                        "competition's own already; leave it blank in events.csv (it's only for a "
                                        "season held somewhere else, or by someone else)."))]

    # The report lists held events with no school either way, by competition.
    section = (data.parent / "issues.md").read_text().split("## Events with no school", 1)[1].split("\n## ", 1)[0]
    listed = [line[2:] for line in section.splitlines() if line.startswith("- ")]
    assert not any(line.startswith("Anahat:") for line in listed)
    assert any(line.startswith("Jeena: 2017-18, 2018-19, ") for line in listed)
    assert not any(line.startswith("All-American Awaaz:") for line in listed)     # a championship, placed by venue

    set_event(data, "Anahat,2011-12", school="Westwood U")
    with pytest.raises(SystemExit, match=r"events.csv id 13: unknown school 'Westwood U'; add it to data/schools.csv"):
        build(data)


def write_venues(data, *rows):
    (data / "venues.csv").write_text("name,aliases,latitude,longitude,notes\n" + "".join(r + "\n" for r in rows))


def test_venues(data):
    """Events link to venues.csv by venue name or alias; a championship is pinned at its latest venue."""
    write_venues(data, "Harris Theater,Harris Theatre,41.8839,-87.6221,",
                 "Baruch Performing Arts Center,,40.7404,-73.9836,",
                 "Cramton Auditorium,,,,position not known yet",
                 "Englert Theatre,The Englert Theater,41.6603,-91.5313,")
    set_event(data, "A3,2016-17", venue="Baruch Performing Arts Center")
    set_event(data, "A3,2017-18", venue="harris theatre")                     # an alias, spelled loosely
    set_event(data, "A3,2018-19", venue="Cramton Auditorium")
    set_event(data, "A3,2021-22", venue="Lila Cockrell Theatre")
    db = build(data)
    venue = lambda event: db.execute("SELECT v.name FROM event e LEFT JOIN venue v ON v.id = e.venue_id"
                                     " WHERE e.name = ?", (event,)).fetchone()[0]
    assert venue("All-American Awaaz 2017-18") == "Harris Theater"
    assert venue("All-American Awaaz 2021-22") is None
    assert db.execute("SELECT alias FROM venue_alias ORDER BY alias").fetchall() == [
        ("Harris Theatre",), ("The Englert Theater",)]
    # The latest edition at a venue with a position: 2018-19 (Cramton) and 2021-22 (not listed) have none.
    assert db.execute("SELECT name, school, venue, edition, latitude, longitude FROM map"
                      " WHERE kind = 'championship'").fetchall() == [
        ("All-American Awaaz", None, "Harris Theater", "2017-18", 41.8839, -87.6221)]
    assert db.execute("SELECT data_ref, message FROM import_issue WHERE kind = 'venue_unused'").fetchall() == [
        ("data/venues.csv line 5", ("No event's venue is 'Englert Theatre' or one of its aliases. Check its "
         "spelling against the venue in data/results/events.csv or Ekta, or add that spelling to its aliases."))]
    section = (data.parent / "issues.md").read_text().split(
        "## Championship editions without a mapped venue", 1)[1].split("\n## ", 1)[0]
    listed = [line[2:] for line in section.splitlines() if line.startswith("- ")]
    assert "All-American Awaaz 2018-19 — venue 'Cramton Auditorium' has no latitude and longitude in data/venues.csv" in listed
    assert "All-American Awaaz 2021-22 — venue 'Lila Cockrell Theatre' isn't in data/venues.csv" in listed
    assert "All-American Awaaz 2022-23 — no venue given" in listed
    assert not any(line.startswith(("All-American Awaaz 2016-17", "All-American Awaaz 2017-18",
                                    "All-American Awaaz 2019-20")) for line in listed)     # mapped; cancelled


@pytest.mark.parametrize("rows, error", [
    (["Herbst Theatre,,37.7794,-122.4209,", "Herbst Theater,herbst theatre,,,"],
     r"line 3: 'herbst theatre' is already the name or an alias of 'Herbst Theatre' \(data/venues.csv line 2\)"),
    (["Herbst Theatre,,37.7794,,"], "line 2: give both latitude and longitude, or neither"),
    (["Herbst Theatre,,north,-122.4,"], "line 2: 'north' isn't a valid latitude"),
    ([",Herbst,1,2,"], "line 2: name is blank"),
])
def test_bad_venues(data, rows, error):
    write_venues(data, *rows)
    with pytest.raises(SystemExit, match=f"data/venues.csv {error}"):
        build(data)


def test_a_traveling_competition_is_mapped_at_its_latest_school(data):
    set_event(data, "Jeena,2017-18", school="UH")
    set_event(data, "Jeena,2018-19", school="TAMU", host="TAMU Swaram")
    build(data)
    db = sqlite3.connect(data.parent / "t.db")
    db.execute("UPDATE school SET latitude = 30.6, longitude = -96.3")     # the fixture's schools have no position
    assert db.execute("SELECT school FROM map WHERE name = 'Jeena'").fetchone() == ("TAMU",)
    # A competition with a school of its own stays there, whatever its events say.
    db.execute("UPDATE competition SET school_id = (SELECT id FROM school WHERE short_name = 'UT') WHERE name = 'Jeena'")
    assert db.execute("SELECT school FROM map WHERE name = 'Jeena'").fetchone() == ("UT",)


def test_ekta_host_that_changes_goes_on_each_event(data):
    ekta_data(data)
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("ASA national championship,", "ASA national championship,org_aaa"))
    edit_ekta(data, {"oi_aaa18": {"host": "Emory ASA"}, "oi_aaa17": {"host": ""}})     # 2027-28's is ASA
    db = build(data)
    clean = {r["oiid"]: r["host"] for r in csv.DictReader((data / "ekta" / "clean" / "events.csv").open())}
    assert (clean["oi_aaa17"], clean["oi_aaa18"], clean["oi_aaa27"]) == ("", "Emory ASA", "ASA")
    assert one(db, "SELECT host FROM competition WHERE name = 'All-American Awaaz'") is None
    assert one(db, "SELECT host FROM event WHERE name = 'All-American Awaaz 2017-18'") == "Emory ASA"
    assert one(db, "SELECT host FROM event WHERE name = 'All-American Awaaz 2016-17'") is None
    assert db.execute("SELECT data_ref, severity, message FROM import_issue WHERE kind = 'ekta_host_varies'"
                      ).fetchall() == [("ekta org org_aaa", "info", (
                          "All-American Awaaz (organization org_aaa): Ekta's host changes from season to season "
                          "(2017-18: Emory ASA; 2026-27: ASA), so each event takes its own season's host and the "
                          "competition has none. Check that's right."))]
    # events.csv still wins over Ekta.
    set_event(data, "A3,2017-18", host="Georgia Tech ASA")
    db = build(data)
    assert one(db, "SELECT host FROM event WHERE name = 'All-American Awaaz 2017-18'") == "Georgia Tech ASA"


def test_team_circuits(data):
    """A team is in its teams.csv circuit, and only found by results in that circuit."""
    teams = data / "teams.csv"
    teams.write_text(teams.read_text() + "UTD Natya,Classical,UTD,Natya,\nBU Suno,Classical,BU,,\n")
    db = build(data)
    assert db.execute("SELECT t.name, ci.name FROM team t JOIN circuit ci ON ci.id = t.circuit_id"
                      " WHERE t.name IN ('BU Suno', 'UTD Natya') ORDER BY 1, 2").fetchall() == [
        ("BU Suno", "A Cappella"), ("BU Suno", "Classical"), ("UTD Natya", "Classical")]   # same name, two circuits
    ids.append(data / "results" / "performances.csv", {"competition": "Jeena", "season": "2017-18", "team": "Natya"})
    with pytest.raises(SystemExit, match="unknown team 'Natya'"):     # Jeena is an a cappella competition
        build(data)


@pytest.mark.parametrize("replace, error", [
    ("BU Suno,,BU,", "line 2: circuit is blank"),
    ("BU Suno,Acapella,BU,", r"line 2: unknown circuit 'Acapella' \(see data/circuits.csv\)"),
    ("BU Suno,A Cappella,BU,,\nSuno,A Cappella,BU,BU Suno",
     "line 3: 'BU Suno' is already the name or an alias of another A Cappella team"),
    ("BU Suno,A Cappella,BU,,\nBU Suno,A Cappella,,",      # the very same name: no crash in the database
     "line 3: 'BU Suno' is already the name or an alias of another A Cappella team"),
])
def test_bad_team_rows(data, replace, error):
    teams = data / "teams.csv"
    assert teams.read_text().splitlines()[1].startswith("BU Suno,A Cappella,BU,")
    teams.write_text(teams.read_text().replace("BU Suno,A Cappella,BU,", replace, 1))
    with pytest.raises(SystemExit, match=f"data/teams.csv {error}"):
        build(data)


@pytest.mark.parametrize("file, find, replace", [
    ("competitions.csv", "Anahat,Anahat,,,A Cappella,,,", "Anahat,Anahat,,,A Cappella,Berkeley,,"),
    ("teams.csv", "BU Suno,A Cappella,BU,", "BU Suno,A Cappella,Boston U,"),
])
def test_unknown_school_stops_the_build(data, file, find, replace):
    path = data / file
    assert find in path.read_text()
    path.write_text(path.read_text().replace(find, replace, 1))
    with pytest.raises(SystemExit, match="unknown school .*add it to data/schools.csv"):
        build(data)


def test_event_format(data):
    events = data / "results" / "events.csv"
    text = events.read_text()
    assert "A3,2020-21,,,Virtual,,,,held," in text
    text = text.replace("A3,2020-21,,,Virtual,,,,held,", "A3,2020-21,,,,,,virtual,held,")
    text = text.replace("Jeena,2017-18,,,,,,,held,", "Jeena,2017-18,,,Houston,,,virtual,held,", 1)
    events.write_text(text)
    db = build(data)
    assert db.execute("SELECT format, venue, address FROM event WHERE name = 'All-American Awaaz 2020-21'"
                      ).fetchone() == ("virtual", None, None)
    assert db.execute("SELECT kind FROM import_issue WHERE kind = 'virtual_with_location'").fetchall() == [
        ("virtual_with_location",)]


def test_ekta_fills_venue_and_address_as_a_pair(data):
    """Ekta's venue and address only fill an event whose events.csv row gives neither, and isn't virtual."""
    ekta_data(data)
    edit_ekta(data, {"oi_aaa18": {"venue": "Harris Theater", "address": "205 E Randolph St, Chicago, IL 60601"},
                     "oi_aaa17": {"venue": "Baruch Performing Arts Center", "address": "55 Lexington Ave"}})
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("ASA national championship,", "ASA national championship,org_aaa"))
    set_event(data, "A3,2016-17", venue="", address="")              # gives neither: Ekta's pair fills it
    set_event(data, "A3,2017-18", venue="Auditorium Theatre", address="")    # a venue of its own: kept, alone
    db = build(data)
    pair = lambda event: db.execute("SELECT venue, address FROM event WHERE name = ?", (event,)).fetchone()
    assert pair("All-American Awaaz 2016-17") == ("Baruch Performing Arts Center", "55 Lexington Ave")
    assert pair("All-American Awaaz 2017-18") == ("Auditorium Theatre", None)
    # Virtual in events.csv: Ekta's venue isn't filled in, whatever Ekta's own format.
    set_event(data, "A3,2016-17", format="virtual")
    db = build(data)
    pair = lambda event: db.execute("SELECT venue, address FROM event WHERE name = ?", (event,)).fetchone()
    assert pair("All-American Awaaz 2016-17") == (None, None)
    header = (data / "ekta" / "clean" / "events.csv").read_text().splitlines()[0].split(",")
    assert "location" not in header and {"venue", "address"} <= set(header)


def test_championship_tallies_are_separate(data):
    db = build(data)
    assert one(db, "SELECT type FROM competition WHERE name = 'All-American Awaaz'") == "championship"
    assert one(db, "SELECT type FROM competition WHERE name = 'Anahat'") == "competition"
    # Every placement counts toward exactly one of the two tallies.
    for kind in ("competition", "championship"):
        for n, place in ((1, "1st"), (2, "2nd"), (3, "3rd")):
            assert one(db, f"SELECT sum({kind}_{place}) FROM team_summary") == one(
                db, f"SELECT count(*) FROM results WHERE type = '{kind}' AND placement = {n}")
        assert one(db, f"SELECT sum({kind}_awards) FROM team_summary") == one(
            db, f"SELECT count(*) FROM award_winners WHERE type = '{kind}' AND team IS NOT NULL")
    assert one(db, "SELECT sum(championship_1st) FROM team_summary") > 0
    assert one(db, "SELECT count(*) FROM import_issue WHERE kind LIKE '%championship%'") == 0


def test_bad_competition_type(data):
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("A3,championship,", "A3,national,"))
    with pytest.raises(SystemExit, match="type must be 'competition' or 'championship'"):
        build(data)


def test_school_coordinates_and_map(data):
    schools = data / "schools.csv"
    text = schools.read_text().replace("short_name,name,notes", "short_name,name,city,state,latitude,longitude,notes")
    text = "\n".join(line + ",,,," if line and not line.startswith("short_name") else line
                     for line in text.split("\n"))
    text = text.replace("UT,,,,,,", "UT,,Austin,TX,30.2849,-97.7341,")
    schools.write_text(text)
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace("Jeena,Jeena,,,A Cappella,,", "Jeena,Jeena,,,A Cappella,UT,"))
    db = build(data)
    rows = db.execute("SELECT kind, name, school, latitude FROM map ORDER BY kind, name").fetchall()
    assert ("competition", "Jeena", "UT", 30.2849) in rows
    assert {r[2] for r in rows} == {"UT"}                   # schools without coordinates aren't mapped
    assert {r[0] for r in rows} == {"competition", "team"}

    schools.write_text(text.replace("30.2849,-97.7341", "30.2849,"))
    with pytest.raises(SystemExit, match="both latitude and longitude"):
        build(data)
    schools.write_text(text.replace("30.2849,-97.7341", "302.849,-97.7341"))
    with pytest.raises(SystemExit, match="isn't a valid latitude"):
        build(data)


def test_event_results(data):
    db = build(data)
    rows = db.execute("SELECT section, result, team, people, song FROM event_results"
                      " WHERE competition = 'Anahat' AND season = '2019-20'").fetchall()
    # Placings first, in order, then the other teams that competed, then every award.
    assert [r[:3] for r in rows[:3]] == [("placement", "1st", "UTD Dhunki"), ("placement", "2nd", "TAMU Swaram"),
                                         ("placement", "3rd", "CMU Saans")]
    order = {"placement": 0, "competed": 1, "award": 2}
    assert [order[r[0]] for r in rows] == sorted(order[r[0]] for r in rows)
    assert sum(r[0] == "award" for r in rows) == one(
        db, "SELECT count(*) FROM award a JOIN performance p ON p.id = a.performance_id"
            " JOIN event e ON e.id = p.event_id WHERE e.name = 'Anahat 2019-20'")
    assert ("award", "Outstanding Arrangement", "CMU Saans", None, "Aaja Nachle/Please Don't Stop the Music") in rows
    # Every performance and award appears exactly once.
    assert one(db, "SELECT count(*) FROM event_results") == one(
        db, "SELECT (SELECT count(*) FROM performance) + (SELECT count(*) FROM award)")


def test_show_order(data):
    perfs = data / "results" / "performances.csv"
    ids.rewrite(perfs, {1: {"show_order": "3"}, 2: {"show_order": "1"}})       # Jeena 2017-18
    db = build(data)
    assert db.execute("SELECT team, show_order FROM event_results WHERE event = 'Jeena 2017-18'"
                      " AND section != 'award' ORDER BY team").fetchall() == [
        ("CWRU Dhamakapella", 3), ("TAMU Swaram", 1), ("UMiami Tufaan", None)]
    assert db.execute("SELECT DISTINCT show_order FROM event_results WHERE section = 'award'").fetchall() == [(None,)]
    assert one(db, "SELECT show_order FROM team_history WHERE team = 'TAMU Swaram' AND event = 'Jeena 2017-18'"
                   " AND section != 'award'") == 1
    # Known for some teams only: noted, so it can be finished.
    assert db.execute("SELECT message FROM import_issue WHERE kind = 'show_order_partial'").fetchall() == [
        ("Jeena 2017-18: show order is recorded for 2 of its 3 teams.",)]
    ids.rewrite(perfs, {3: {"show_order": "2"}})
    db = build(data)
    assert one(db, "SELECT count(*) FROM import_issue WHERE kind = 'show_order_partial'") == 0


@pytest.mark.parametrize("value, error", [
    ("first", "show_order should be a whole number"),
    ("0", "show_order should be a whole number"),
    ("1", r"show_order 1 is already TAMU Swaram's slot at this event \(data/results/performances.csv id 2\)"),
])
def test_bad_show_order(data, value, error):
    perfs = data / "results" / "performances.csv"
    ids.rewrite(perfs, {2: {"show_order": "1"}, 3: {"show_order": value}})
    with pytest.raises(SystemExit, match=f"performances.csv id 3: {error}"):
        build(data)


def test_lineups_and_videos(data):
    perfs, links = data / "results" / "performances.csv", data / "results" / "links.csv"
    # A blank placement: the team competed but didn't place.
    add_rows(perfs, "Jeena,2017-18,,,Dhun A Cappella,,,https://v.example/main,,,")
    add_rows(links, "Jeena,2017-18,UH Dhun,alternate,https://v.example/alt,From the side,",
             "Jeena,2017-18,,event page,https://example.com/jeena,,")
    db = build(data)
    rows = db.execute("SELECT section, result, team, video_url, more_videos FROM event_results"
                      " WHERE event = 'Jeena 2017-18' AND section != 'award'").fetchall()
    assert rows == [
        ("placement", "1st", "CWRU Dhamakapella", None, None),
        ("placement", "2nd", "TAMU Swaram", None, None),
        ("placement", "3rd", "UMiami Tufaan", None, None),
        ("competed", "competed", "UH Dhun", "https://v.example/main", 1),
    ]
    assert one(db, "SELECT count(*) FROM performance p JOIN event e ON e.id = p.event_id"
                   " WHERE e.name = 'Jeena 2017-18' AND p.placement_label IS NOT NULL") == 3
    assert ("2017-18", "Jeena", "competed") in db.execute(
        "SELECT season, competition, result FROM team_history WHERE team = 'UH Dhun'").fetchall()
    # Every link with a team belongs to that team's performance.
    assert one(db, "SELECT count(*) FROM link WHERE (team_id IS NULL) != (performance_id IS NULL)") == 0
    assert db.execute("SELECT kind, url, notes FROM performance_videos"
                      " WHERE event = 'Jeena 2017-18' AND team = 'UH Dhun'").fetchall() == [
        ("main", "https://v.example/main", None), ("alternate", "https://v.example/alt", "From the side")]
    # A video in several parts stays in order; event pages aren't a performance's video.
    # A video in parts has no main video: every part is a link.
    assert db.execute("SELECT kind, notes FROM performance_videos WHERE event = 'Anahat 2011-12'"
                      " AND team = 'UCB Dil Se'").fetchall() == [
        ("part", "Part 1"), ("part", "Part 2"), ("part", "Part 3"), ("part", "Part 4")]
    assert one(db, "SELECT count(*) FROM performance_videos WHERE kind = 'event page'") == 0
    # The report counts performances listed in performances.csv, placed or not.
    assert "| Performances | 266 |" in (data.parent / "info.md").read_text()

    add_rows(perfs, "Jeena,2017-18,,,TAMU Swaram,,,,,")
    with pytest.raises(SystemExit, match="TAMU Swaram is already listed at this event"):
        build(data)


@pytest.mark.parametrize("file, row, message", [
    # An award or a team's link needs the team's performances.csv row; nothing makes one up.
    ("awards.csv", "Jeena,2017-18,Outstanding Male Solo,,USC Asli Baat,,,,,",
     "USC Asli Baat isn't in data/results/performances.csv for Jeena 2017-18"),
    ("links.csv", "Jeena,2017-18,USC Asli Baat,video,https://v.example/asli,,",
     "USC Asli Baat isn't in data/results/performances.csv for Jeena 2017-18"),
    ("awards.csv", "Jeena,2017-18,Outstanding Male Solo,Someone,,,,,,", "team is blank"),
])
def test_awards_and_links_need_a_performance(data, file, row, message):
    add_rows(data / "results" / file, row)
    with pytest.raises(SystemExit, match=message):
        build(data)


def test_awards_have_no_video_column(data):
    """A team's video goes on its performance, so an award video column is refused, not ignored."""
    awards = data / "results" / "awards.csv"
    header, first, *rest = awards.read_text().splitlines()
    awards.write_text("\n".join([header + ",video_url", first + ",https://v.example/x", *rest]) + "\n")
    with pytest.raises(SystemExit, match="awards.csv id 1: awards.csv has no video_url column"):
        build(data)


def test_award_rows_show_the_performance(data):
    db = build(data)
    # The award's event, team and video come from its performance.
    assert db.execute("SELECT a.team, a.video_url, a.competition, a.season FROM award_winners a"
                      " JOIN performance p ON p.id = a.performance_id"
                      " WHERE a.competition = 'Anahat' AND a.season = '2011-12' AND a.team = 'Rutgers RAAG'").fetchone() == (
        "Rutgers RAAG", "https://www.youtube.com/watch?v=8DSN1F1kk88", "Anahat", "2011-12")


def test_event_summary(data):
    db = build(data)
    # One row per event, cancelled ones included.
    assert one(db, "SELECT count(*) FROM event_summary") == one(db, "SELECT count(*) FROM event")
    assert db.execute("SELECT status, participations FROM event_summary"
                      " WHERE event = 'All-American Awaaz 2019-20'").fetchone() == ("cancelled", 0)
    # The counts add up to the rows behind them.
    assert db.execute("SELECT sum(participations), sum(placed), sum(awards) FROM event_summary").fetchone() == (
        one(db, "SELECT count(*) FROM performance"),
        one(db, "SELECT count(*) FROM performance WHERE placement IS NOT NULL"),
        one(db, "SELECT count(*) FROM award"))
    row = db.execute("SELECT participations, placed FROM event_summary WHERE event = 'Anahat 2011-12'").fetchone()
    assert row == (one(db, "SELECT count(*) FROM event_results WHERE event = 'Anahat 2011-12' AND section != 'award'"),
                   one(db, "SELECT count(*) FROM event_results WHERE event = 'Anahat 2011-12' AND section = 'placement'"))


def test_team_history(data):
    db = build(data)
    rows = db.execute("SELECT season, competition, type, section, result FROM team_history"
                      " WHERE team = 'UTD Dhunki'").fetchall()
    # Every placing, other event competed at and team award, once each.
    assert sum(r[3] == "placement" for r in rows) == one(db, "SELECT count(*) FROM results WHERE team = 'UTD Dhunki'")
    assert sum(r[3] in ("placement", "competed") for r in rows) == one(
        db, "SELECT count(*) FROM performance p JOIN team t ON t.id = p.team_id WHERE t.name = 'UTD Dhunki'")
    assert sum(r[3] == "award" for r in rows) == one(db, "SELECT count(*) FROM award_winners WHERE team = 'UTD Dhunki'")
    # Oldest first; within a season, the championship comes last.
    seasons = [r[0] for r in rows]
    assert seasons == sorted(seasons)
    s2122 = [r[1] for r in rows if r[0] == "2021-22"]
    assert s2122[-1] == "All-American Awaaz" and s2122[0] != "All-American Awaaz"
    assert one(db, "SELECT count(*) FROM team_history WHERE team IS NULL") == 0


def test_ekta_matches_by_school(data):
    """Ekta often leaves the school out of team names; the school links them instead."""
    raw = data / "ekta" / "raw"
    raw.mkdir(parents=True)
    (raw / "org_instances.csv").write_text(
        "oiid,organization_id,org_type,season,circuits,name,affiliation,elevated,published\n"
        "oi_dil,org_dil,team,2025,aCappella,Dil Se,UC Berkeley,,1\n"
        "oi_ano,org_ano,team,2025,aCappella,Anokha A Cappella,University of Maryland,,1\n"
        "oi_asli,org_asli,team,2025,aCappella,Asli Baat,UCLA,,1\n")          # right name, wrong school
    schools = data / "schools.csv"
    schools.write_text(schools.read_text().replace("\nUMD,,", "\nUMD,\"University of Maryland, College Park\","))
    db = build(data)
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'UCB Dil Se'") == "org_dil"
    # "University of Maryland" is the start of exactly one school's full name; "A Cappella" is ignored.
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'UMD Anokha'") == "org_ano"
    assert one(db, "SELECT ekta_org_id FROM team WHERE name = 'USC Asli Baat'") is None
    assert one(db, "SELECT count(*) FROM import_issue WHERE kind = 'ekta_matched_by_school'") == 2
    # They're for information: listed in info.md, not issues.md.
    info, issues = (data.parent / "info.md").read_text(), (data.parent / "issues.md").read_text()
    matches = info.split("## Ekta matches to confirm", 1)[1].split("\n## ", 1)[0]
    assert "### `ekta_matched_by_school`" in matches and "UCB Dil Se was linked to Ekta team Dil Se" in matches
    assert "ekta_matched_by_school" not in issues


def test_reports(data):
    """info.md: row counts, Ekta matches to confirm, primary sources. issues.md: everything to fix."""
    build(data)
    info, issues = (data.parent / "info.md").read_text(), (data.parent / "issues.md").read_text()
    heads = lambda text: [line for line in text.splitlines() if line.startswith("## ")]
    assert "| performance |" in info and "| performance |" not in issues
    assert heads(info) == ["## Ekta matches to confirm", "## Primary sources", "## Sources by fact"]
    assert "## Ekta matches to confirm\n\nTeams linked" in info and "- (none)" in info     # none in the fixture
    assert heads(issues) == ["## Issues by kind", "## Events with no results", "## Events with no date",
                             "## Events with performances but no awards", "## Awards with no song",
                             "## Events with no school",
                             "## Championship editions without a mapped venue", "## Songs with no artist",
                             "## Full line-ups without a complete show order",
                             "## Events missing a results source"]
    # "Events with no school" is left out when every competition has a school (a championship needs none).
    comps = data / "competitions.csv"
    comps.write_text(comps.read_text().replace(",,A Cappella,,,", ",,A Cappella,UCLA,,"))
    build(data)
    issues = (data.parent / "issues.md").read_text()
    assert "## Events with no school" not in heads(issues) and "## Events with no date" in heads(issues)


def test_event_logo(data):
    """An event with no logo shows the nearest season's (the older on a tie), else the competition's."""
    db = build(data)
    for season, logo in (("2011-12", "L11"), ("2015-16", "L15"), ("2019-20", "L19")):
        db.execute("UPDATE event SET logo = ? WHERE name = ?", (logo, f"Anahat {season}"))
    db.execute("UPDATE competition SET logo = 'C' WHERE name IN ('Anahat', 'Jeena')")
    logo = lambda event: db.execute("SELECT logo, logo_season, logo_from FROM event_logo WHERE event = ?",
                                    (event,)).fetchone()
    assert logo("Anahat 2005-06") == ("L11", "2011-12", "nearest season")     # older than the oldest with one
    assert logo("Anahat 2011-12") == ("L11", "2011-12", "event")
    assert logo("Anahat 2013-14") == ("L11", "2011-12", "nearest season")     # two seasons from each: the older
    assert logo("Anahat 2014-15") == ("L15", "2015-16", "nearest season")
    assert logo("Anahat 2022-23") == ("L19", "2019-20", "nearest season")     # newer than the newest
    assert logo("Jeena 2017-18") == ("C", None, "competition")                # no season has one
    assert logo("Awaazein 2016-17") == (None, None, None)


def test_school_aliases(data):
    schools = data / "schools.csv"
    text = schools.read_text().replace("short_name,name,notes", "short_name,name,notes,aliases")
    text = "\n".join(line + "," if line and not line.startswith("short_name") else line for line in text.split("\n"))
    text = text.replace("\nUCI,,,", "\nUCI,,,UC Irvine; Irvine")
    schools.write_text(text)
    # An alias works wherever a short name does...
    teams = data / "teams.csv"
    teams.write_text(teams.read_text().replace("\nUCI Andaaz,A Cappella,UCI,", "\nUCI Andaaz,A Cappella,UC Irvine,"))
    # ... and Ekta affiliations are matched against it.
    raw = data / "ekta" / "raw"
    raw.mkdir(parents=True)
    (raw / "org_instances.csv").write_text(
        "oiid,organization_id,org_type,season,circuits,name,affiliation,elevated,published\n"
        "oi_ii,org_ii,competition,2025,aCappella,Irvine Ilahi,UC Irvine,,1\n")
    db = build(data)
    assert one(db, "SELECT s.short_name FROM team t JOIN school s ON s.id = t.school_id WHERE t.name = 'UCI Andaaz'") == "UCI"
    assert one(db, "SELECT s.short_name FROM competition c JOIN school s ON s.id = c.school_id"
                   " WHERE c.name = 'Irvine Ilahi'") == "UCI"
    assert one(db, "SELECT count(*) FROM school_alias") == 2

    schools.write_text(text.replace("UC Irvine; Irvine", "UC Irvine; UCLA"))   # another school's short name
    with pytest.raises(SystemExit, match="alias 'UCLA' is already a short name or alias of another school"):
        build(data)




@pytest.mark.parametrize("video, error", [
    ("https://youtu.be/a; https://youtu.be/b",
     ("video_url holds 2 links; it takes one, the main video; add each of the others to data/results/links.csv")),
    ("https://youtu.be/a https://youtu.be/b", "video_url holds 2 links"),
    ("TBD", r"video_url should be a single link \(https://...\)"),
])
def test_a_performance_has_one_main_video(data, video, error):
    line = add_rows(data / "results" / "performances.csv", f'Jeena,2017-18,,,UH Dhun,,,"{video}",,,')
    with pytest.raises(SystemExit, match=f"performances.csv id {line}: {error}"):
        build(data)


def test_an_event_has_one_main_video(data):
    events = data / "results" / "events.csv"
    events.write_text(events.read_text().replace("watch?v=k7jCFx5c8BM,", "watch?v=k7jCFx5c8BM; https://youtu.be/b,", 1))
    with pytest.raises(SystemExit, match="events.csv id 1: livestream holds 2 links; it takes one, the whole show"):
        build(data)


def test_an_events_livestream_and_playlist(data):
    events = data / "results" / "events.csv"
    original = events.read_text()
    events.write_text(original.replace("watch?v=k7jCFx5c8BM,,", "watch?v=k7jCFx5c8BM,https://www.youtube.com/playlist?list=PL1,", 1))
    db = build(data)
    assert db.execute("SELECT livestream, playlist FROM event WHERE name = 'Jeena 2017-18'").fetchone() == (
        "https://www.youtube.com/watch?v=k7jCFx5c8BM", "https://www.youtube.com/playlist?list=PL1")
    # Each in its own column.
    for old, new, error in (
            ("watch?v=k7jCFx5c8BM,,", "watch?v=k7jCFx5c8BM,https://youtu.be/abcdefghijk,", "playlist is a single YouTube video"),
            ("https://www.youtube.com/watch?v=k7jCFx5c8BM,", "https://www.youtube.com/playlist?list=PL1,", "livestream is a YouTube playlist")):
        events.write_text(original.replace(old, new, 1))
        with pytest.raises(SystemExit, match=f"events.csv id 1: {error}"):
            build(data)
    # The old column is gone, not ignored.
    events.write_text(original.replace(",livestream,playlist,", ",video_url,playlist,", 1))
    with pytest.raises(SystemExit, match="events.csv id 1: events.csv has no video_url column now"):
        build(data)


def test_a_sets_timestamp_in_the_livestream(data):
    perfs = data / "results" / "performances.csv"
    ids.rewrite(perfs, {1: {"timestamp": "1:02:15"}, 2: {"timestamp": "12:05"}})      # Jeena 2017-18
    db = build(data)
    assert db.execute("SELECT timestamp, livestream_url FROM performance WHERE id = 1").fetchone() == (
        "1:02:15", "https://www.youtube.com/watch?v=k7jCFx5c8BM&t=3735")
    assert db.execute("SELECT kind, url, notes FROM performance_videos WHERE performance_id = 2").fetchall() == [
        ("livestream", "https://www.youtube.com/watch?v=k7jCFx5c8BM&t=725", "at 12:05")]
    ids.rewrite(perfs, {1: {"timestamp": "62m15s"}})
    with pytest.raises(SystemExit, match="performances.csv id 1: timestamp '62m15s' should be a time in the "
                                         "event's livestream, like 1:02:15"):
        build(data)
    ids.rewrite(perfs, {1: {"timestamp": "1:02:15"}})
    events = data / "results" / "events.csv"
    events.write_text(events.read_text().replace("https://www.youtube.com/watch?v=k7jCFx5c8BM,", ",", 1))
    with pytest.raises(SystemExit, match="performances.csv id 1: timestamp 1:02:15 is a time in Jeena 2017-18's "
                                         "livestream, and it has none"):
        build(data)


def test_a_sets_timestamp_in_a_part_of_the_livestream(data):
    """A livestream in parts (part rows, team blank): a set's timestamp names the part it's in."""
    perfs, events = data / "results" / "performances.csv", data / "results" / "events.csv"
    events.write_text(events.read_text().replace("https://www.youtube.com/watch?v=k7jCFx5c8BM,", ",", 1))   # Jeena 2017-18
    add_rows(data / "results" / "links.csv", "Jeena,2017-18,,part,https://youtu.be/part1part1x,Part 1,",
             "Jeena,2017-18,,part,https://youtu.be/part2part2x,Part 2,")
    ids.rewrite(perfs, {1: {"timestamp": "part 2 1:02:15"}, 2: {"timestamp": "Part 1 12:05"}})
    db = build(data)
    assert db.execute("SELECT timestamp, livestream_part, livestream_url FROM performance WHERE id = 1").fetchone() == (
        "1:02:15", "Part 2", "https://youtu.be/part2part2x?t=3735")      # the part as its link names it
    assert db.execute("SELECT kind, url, notes FROM performance_videos WHERE performance_id = 2").fetchall() == [
        ("livestream", "https://youtu.be/part1part1x?t=725", "Part 1 at 12:05")]
    # A part it doesn't have, and a plain time with nothing to be a time in.
    ids.rewrite(perfs, {1: {"timestamp": "Part 3 1:02:15"}})
    with pytest.raises(SystemExit, match=r"performances.csv id 1: timestamp Part 3 1:02:15 is in a part of Jeena "
                                         r"2017-18's livestream called 'Part 3', and it has no part called that "
                                         r"\(its parts: Part 1, Part 2\)"):
        build(data)
    ids.rewrite(perfs, {1: {"timestamp": "1:02:15"}})
    with pytest.raises(SystemExit, match="performances.csv id 1: timestamp 1:02:15 is a time in Jeena 2017-18's "
                                         "livestream, and it has none; .* name the part: Part 2 1:02:15"):
        build(data)
    # An event whose livestream is one video takes just the time.
    ids.rewrite(perfs, {1: {"timestamp": ""}, 2: {"timestamp": ""}})
    ids.rewrite(perfs, {next(r.id for r in ids.raw_records(perfs)[2]
                             if (r.values["competition"], r.values["season"]) == ("Jeena", "2018-19")):
                        {"timestamp": "Part 1 5:00"}})
    with pytest.raises(SystemExit, match="timestamp Part 1 5:00 names a part of Jeena 2018-19's livestream, but "
                                         "it's one video .*; write just the time, 5:00"):
        build(data)


def test_an_events_first_livestream_goes_in_events_csv(data):
    events = data / "results" / "events.csv"
    events.write_text(events.read_text().replace("https://www.youtube.com/watch?v=k7jCFx5c8BM,", ",", 1))
    line = add_rows(data / "results" / "links.csv", "Jeena,2017-18,,livestream,https://youtu.be/day1day1day,,")
    with pytest.raises(SystemExit, match=f"links.csv id {line}: this event has no livestream yet; put it in the "
                                         "livestream column"):
        build(data)
    # Once it has one, another (a second day's) is a link.
    events.write_text(events.read_text().replace("2017-18,,,,,,,held,,,,", "2017-18,,,,,,,held,,,https://youtu.be/k7jCFx5c8BM,", 1))
    build(data)


def test_events_that_gave_no_placings_or_awards(data):
    events, perfs = data / "results" / "events.csv", data / "results" / "performances.csv"
    # Sangeet Saagar 2014-15 (events.csv id 28): MIT Ohms 1st, CWRU Dhamakapella 2nd, no awards.
    ids.rewrite(events, {28: {"no_placings": "yes", "no_awards": "yes"}})
    ids.rewrite(perfs, {91: {"placement": ""}, 92: {"placement": ""}})
    db = build(data)
    assert db.execute("SELECT no_placings, no_awards FROM event WHERE id = 28").fetchone() == (1, 1)
    assert db.execute("SELECT no_placings, no_awards FROM event WHERE id = 29").fetchone() == (0, 0)
    # It gave none, so it isn't a gap to fill.
    gaps = (data.parent / "issues.md").read_text().split("## Events with performances but no awards", 1)[1]
    gaps = gaps.split("\n## ", 1)[0]
    assert "Sangeet Saagar 2015-16" in gaps and "Sangeet Saagar 2014-15" not in gaps
    # A placement or award at such an event is a mistake in one or the other.
    ids.rewrite(perfs, {91: {"placement": "1"}})
    with pytest.raises(SystemExit, match="performances.csv id 91: Sangeet Saagar 2014-15 gave no placings "
                                         r"\(no_placings in data/results/events.csv\), so leave placement blank"):
        build(data)
    ids.rewrite(events, {28: {"no_placings": ""}, 1: {"no_awards": "yes"}})
    awards = data / "results" / "awards.csv"
    jeena_award = next(r.id for r in ids.raw_records(awards)[2]
                       if (r.values["competition"], r.values["season"]) == ("Jeena", "2017-18"))
    with pytest.raises(SystemExit, match=f"awards.csv id {jeena_award}: Jeena 2017-18 gave no awards"):
        build(data)
    ids.rewrite(events, {1: {"no_awards": "y"}})
    with pytest.raises(SystemExit, match="events.csv id 1: no_awards should be 'yes' or blank"):
        build(data)
    ids.rewrite(events, {1: {"no_awards": "yes", "status": "cancelled"}})
    with pytest.raises(SystemExit, match="events.csv id 1: Jeena 2017-18 was cancelled, so it has no results anyway"):
        build(data)


def test_a_link_holds_one_url(data):
    line = add_rows(data / "results" / "links.csv", "Jeena,2017-18,,livestream,https://a.example/1 https://a.example/2,,")
    with pytest.raises(SystemExit, match=f"links.csv id {line}: url holds 2 links; it takes one, so give each"):
        build(data)


def test_a_link_kind_is_one_of_the_list(data):
    line = add_rows(data / "results" / "links.csv", "Jeena,2017-18,,highlight,https://a.example/1,,")
    with pytest.raises(SystemExit, match=f"links.csv id {line}: kind must be one of alternate, part, video, "
                                         "livestream, event page"):
        build(data)


@pytest.mark.parametrize("link", [
    "https://www.youtube.com/watch?v=abcdefghijk&t=30",      # the main video, written another way
    "https://youtu.be/second00000",                          # the same link twice
])
def test_a_video_is_listed_once(data, link):
    add_rows(data / "results" / "performances.csv", "Jeena,2017-18,,,UH Dhun,,,https://youtu.be/abcdefghijk,,,")
    line = add_rows(data / "results" / "links.csv", "Jeena,2017-18,UH Dhun,alternate,https://youtu.be/second00000,,",
                     f"Jeena,2017-18,UH Dhun,alternate,{link},,") + 1
    with pytest.raises(SystemExit, match=f"links.csv id {line}: this video is already listed for UH Dhun at "
                                         "this event"):
        build(data)


def test_a_video_on_the_event_is_listed_once(data):
    line = add_rows(data / "results" / "links.csv", "Jeena,2017-18,,livestream,https://youtu.be/k7jCFx5c8BM,,")
    with pytest.raises(SystemExit, match=rf"links.csv id {line}: this video is already listed for this event "
                                         r"\(the livestream in data/results/events.csv id 1\)"):
        build(data)


def test_an_alternate_needs_a_main_video(data):
    add_rows(data / "results" / "performances.csv", "Jeena,2017-18,,,UH Dhun,,,,,,")
    links = data / "results" / "links.csv"
    line = add_rows(links, "Jeena,2017-18,UH Dhun,alternate,https://youtu.be/second00000,,")
    with pytest.raises(SystemExit, match=f"links.csv id {line}: an alternate needs a main video, and UH Dhun at "
                                         "this event has none"):
        build(data)
    # A plain video doesn't.
    links.write_text(links.read_text().replace("UH Dhun,alternate,", "UH Dhun,video,"))
    build(data)


def test_a_video_in_parts_has_no_main_video(data):
    perfs = data / "results" / "performances.csv"
    perf = add_rows(perfs, "Jeena,2017-18,,,UH Dhun,,,https://youtu.be/main0000000,,,")
    line = add_rows(data / "results" / "links.csv", "Jeena,2017-18,UH Dhun,part,https://youtu.be/part0000001,Part 1,",
                     "Jeena,2017-18,UH Dhun,part,https://youtu.be/part0000002,Part 2,")
    with pytest.raises(SystemExit, match=rf"links.csv id {line}: a video in parts has no main video, but UH Dhun "
                                         rf"at this event has one \(the video_url in data/results/performances.csv "
                                         rf"id {perf}\); list every part here"):
        build(data)
    perfs.write_text(perfs.read_text().replace("UH Dhun,,,https://youtu.be/main0000000,", "UH Dhun,,,,"))
    db = build(data)
    assert db.execute("SELECT kind, notes FROM performance_videos WHERE event = 'Jeena 2017-18'"
                      " AND team = 'UH Dhun'").fetchall() == [("part", "Part 1"), ("part", "Part 2")]
