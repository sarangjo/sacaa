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
         "info": {"name": "TAMU Swaram", "affiliation": "Texas A&M University",
                  "contact": {"email": "secret@example.edu"}, "location": {"city": "College Station"}}},
        {"_id": ci, "organizationId": ObjectId(), "season": 2027, "orgType": "competition",
         "circuitTypes": ["aCappella", "bollywood"], "elevated": True, "labels": [label], "joinCode": "SECRET2",
         "info": {"name": "All-American Awaaz", "regPayment": "venmo @secret"}},
    ])
    db.labels.insert_one({"_id": label, "ownerCiid": ci, "info": {"name": "Bid", "badge": "s3://private"}})
    db.users.insert_one({"info": {"email": "user@example.edu"}})

    pymongo = pytest.importorskip("pymongo")
    monkeypatch.setattr(pymongo, "MongoClient", lambda uri: client)
    monkeypatch.setattr(mongomock.MongoClient, "get_default_database", lambda self: self["ekta"], raising=False)
    monkeypatch.setenv("EKTA_MONGO_URI", "mongodb://fake")
    monkeypatch.setattr(sys, "argv", ["ekta_export", "--out", str(tmp_path)])
    ex.main()

    text = (tmp_path / "org_instances.csv").read_text() + (tmp_path / "labels.csv").read_text()
    for private in ("SECRET", "secret@", "venmo", "user@", "s3://"):
        assert private not in text
    rows = list(csv.DictReader((tmp_path / "org_instances.csv").open()))
    comp = next(r for r in rows if r["org_type"] == "competition")
    assert comp["circuits"] == "aCappella;bollywood" and comp["elevated"] == "1"
    assert comp["label_ids"] == str(label)
