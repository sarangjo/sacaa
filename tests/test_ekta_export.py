"""The Ekta export must never write personal or private fields."""

import csv
import sys

import mongomock
import pytest
from bson import ObjectId

import sacaa.ekta_export as ex


def test_export_only_public_fields(tmp_path, monkeypatch):
    client = mongomock.MongoClient()
    db = client["ekta"]
    ci, label = ObjectId(), ObjectId()
    db.organizationinstances.insert_many([
        {"organizationId": ObjectId(), "season": 2027, "orgType": "team", "circuitType": "aCappella",
         "joinCode": "SECRETCODE", "published": True,
         "circuitData": {"spotify": "https://open.spotify.com/artist/swaram"},
         "info": {"name": "TAMU Swaram", "affiliation": "Texas A&M University", "gender": "mixed",
                  "bio": "Texas A&M's South Asian a cappella team.", "primaryColor": "#500000",
                  "contact": {"email": "swaram@example.edu", "instagram": "@tamuswaram"},
                  "favorites": {"snack": "secret snack"}, "location": {"city": "College Station"}}},
        {"_id": ci, "organizationId": ObjectId(), "season": 2027, "orgType": "competition",
         "circuitTypes": ["aCappella", "bollywood"], "elevated": True, "labels": [label], "joinCode": "SECRET2",
         "circuitData": [{"soundEngineer": "secret engineer"}],
         "info": {"name": "All-American Awaaz", "regPayment": "venmo @secret", "date": "2027-03-06",
                  "contact": {"email": "info@example.org", "tiktok": "@aaa"},
                  "venue": {"name": "Fox Theatre", "address": "660 Peachtree St NE", "capacity": 4665},
                  "competitionType": "inPerson", "hostOrganization": "ASA", "regFee": "secret fee",
                  "hotelLink": "https://secret-hotel.example"}},
    ])
    db.labels.insert_one({"_id": label, "ownerCiid": ci, "info": {"name": "Bid", "badge": "s3://private"}})
    db.users.insert_one({"info": {"email": "user@example.edu"}})

    pymongo = pytest.importorskip("pymongo")
    monkeypatch.setattr(pymongo, "MongoClient", lambda uri: client)
    monkeypatch.setattr(mongomock.MongoClient, "get_default_database", lambda self: self["ekta"], raising=False)
    monkeypatch.setenv("EKTA_MONGO_URI", "mongodb://fake")
    monkeypatch.setattr(sys, "argv", ["ekta_export", "--out", str(tmp_path)])
    ex.main()

    text = (tmp_path / "org_instances.csv").read_text()
    for private in ("SECRET", "secret", "venmo", "user@", "s3://", "4665"):
        assert private not in text
    # Labels aren't fetched at all: designations come from data/event_designations.csv.
    assert [f.name for f in tmp_path.iterdir()] == ["org_instances.csv"]
    assert "label" not in text and str(label) not in text
    rows = list(csv.DictReader((tmp_path / "org_instances.csv").open()))
    comp = next(r for r in rows if r["org_type"] == "competition")
    assert comp["circuits"] == "aCappella;bollywood" and comp["elevated"] == "1"
    assert (comp["date"], comp["venue"], comp["address"], comp["competition_type"], comp["host"]) == (
        "2027-03-06", "Fox Theatre", "660 Peachtree St NE", "inPerson", "ASA")
    team = next(r for r in rows if r["org_type"] == "team")
    assert (team["gender"], team["primary_color"], team["spotify"]) == (
        "mixed", "#500000", "https://open.spotify.com/artist/swaram")
    assert "bio" not in team and "Texas A&M's South Asian" not in text     # long text is left out for now
    # Organizations' own public contact details are exported.
    assert (team["email"], team["instagram"]) == ("swaram@example.edu", "@tamuswaram")
    assert (comp["email"], comp["tiktok"]) == ("info@example.org", "@aaa")


def run_export(monkeypatch, client, out, *flags):
    pymongo = pytest.importorskip("pymongo")
    monkeypatch.setattr(pymongo, "MongoClient", lambda uri: client)
    monkeypatch.setattr(mongomock.MongoClient, "get_default_database", lambda self: self["ekta"], raising=False)
    monkeypatch.setenv("EKTA_MONGO_URI", "mongodb://fake")
    monkeypatch.setattr(sys, "argv", ["ekta_export", "--out", str(out), *flags])
    ex.main()
    return list(csv.DictReader((out / "org_instances.csv").open()))


def test_export_one_circuit(tmp_path, monkeypatch):
    client = mongomock.MongoClient()
    db = client["ekta"]
    both, fusion = ObjectId(), ObjectId()
    db.organizationinstances.insert_many([
        {"organizationId": ObjectId(), "season": 2027, "orgType": "team", "circuitType": "aCappella",
         "info": {"name": "TAMU Swaram"}},
        {"organizationId": ObjectId(), "season": 2027, "orgType": "team", "circuitType": "raas",
         "info": {"name": "UW Awaaz"}},
        {"_id": both, "organizationId": ObjectId(), "season": 2027, "orgType": "competition",
         "circuitTypes": ["bollywood", "aCappella"], "info": {"name": "Mehfil@UCSB"}},
        {"_id": fusion, "organizationId": ObjectId(), "season": 2027, "orgType": "competition",
         "circuitTypes": ["bollywood"], "info": {"name": "Bollywood Berkeley"}},
    ])

    rows = run_export(monkeypatch, client, tmp_path / "acap", "--circuit", "aCappella")
    assert {r["name"]: r["circuits"] for r in rows} == {
        "TAMU Swaram": "aCappella", "Mehfil@UCSB": "bollywood;aCappella"}   # a competition keeps all its circuits

    rows = run_export(monkeypatch, client, tmp_path / "all")
    assert len(rows) == 4

    with pytest.raises(SystemExit):
        run_export(monkeypatch, client, tmp_path / "bad", "--circuit", "acapella")


def test_export_stops_on_a_partly_elevated_competition(tmp_path, monkeypatch):
    """A championship is elevated in every season; some of each means something's wrong in Ekta."""
    client = mongomock.MongoClient()
    org = ObjectId()
    client["ekta"].organizationinstances.insert_many([
        {"organizationId": org, "season": season, "orgType": "competition", "circuitTypes": ["aCappella"],
         "elevated": elevated, "info": {"name": "All-American Awaaz"}}
        for season, elevated in ((2026, True), (2027, False))])
    with pytest.raises(SystemExit, match=rf"(?s)Export stopped; nothing was written.*All-American Awaaz "
                                         rf"\(organization {org}\): elevated in 2025-26; not in 2026-27"):
        run_export(monkeypatch, client, tmp_path / "out")
    assert not (tmp_path / "out").exists()
