"""Export a snapshot of Ekta's teams, competitions and labels, with no personal data.

Read-only: it only runs find() queries, and each query asks for an explicit list
of fields, so users, memberships, payment details and join codes are never
fetched. Organizations' own public contact details (email, social accounts) are.
Point it at any Ekta database (local, dev or prod):

    EKTA_MONGO_URI="mongodb://..." uv run --extra ekta python -m sacaa.ekta_export

To export only some circuits, name them by Ekta's circuit type (repeatable):

    ... python -m sacaa.ekta_export --circuit aCappella

A team is included if its circuitType matches; a competition if any of its
circuitTypes does (it keeps all its circuits). Labels come along with the
competition instances they belong to.

Writes the raw export to data/ekta/raw/ (org_instances.csv, labels.csv), then
cleans it with data/ekta/fixes.csv into data/ekta/clean/ (see sacaa.ekta_clean).
The build picks it up automatically.
"""

from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path

CIRCUIT_TYPES = ("aCappella", "bollywood", "raas", "bhangra", "classical")   # Ekta's CircuitType values
ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data" / "ekta" / "raw"

# The only fields ever requested from Ekta. Keep this list to public information about
# organizations: never payment or registration details, join codes, or anything about
# users and memberships. info.contact is the organization's own public contact.
OI_PROJECTION = {
    "_id": 1, "organizationId": 1, "season": 1, "orgType": 1,
    "circuitType": 1, "circuitTypes": 1, "elevated": 1, "published": 1, "labels": 1,
    "info.name": 1, "info.affiliation": 1, "info.foundedYear": 1, "info.website": 1,
    "info.location.city": 1, "info.location.state": 1, "info.location.country": 1,
    "info.contact.email": 1, "info.contact.facebook": 1, "info.contact.instagram": 1, "info.contact.twitter": 1,
    "info.contact.snapchat": 1, "info.contact.tiktok": 1,
    # teams
    "info.gender": 1, "info.primaryColor": 1, "info.secondaryColor": 1,
    "info.logo": 1, "circuitData.spotify": 1, "circuitData.youtube": 1, "circuitData.appleMusic": 1,
    "circuitData.soundcloud": 1, "circuitData.amazonMusic": 1,
    # competitions
    "info.date": 1, "info.venue.name": 1, "info.venue.address": 1, "info.competitionType": 1,
    "info.hostOrganization": 1, "info.livestream": 1,
}
LABEL_PROJECTION = {"_id": 1, "ownerCiid": 1, "circuitType": 1, "info.name": 1, "info.description": 1}

OI_COLUMNS = ["oiid", "organization_id", "org_type", "season", "circuits", "name", "affiliation",
              "city", "state", "country", "founded_year", "website", "elevated", "published", "label_ids",
              "gender", "primary_color", "secondary_color", "logo",
              "spotify", "youtube", "apple_music", "soundcloud", "amazon_music",
              "date", "venue", "address", "competition_type", "host", "livestream",
              "email", "facebook", "instagram", "twitter", "snapchat", "tiktok"]
LABEL_COLUMNS = ["label_id", "owner_ciid", "circuit", "name", "description"]


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def _flag(v) -> str:
    return "1" if v else ""


def oi_row(doc: dict) -> dict[str, str]:
    info = doc.get("info") or {}
    loc = info.get("location") or {}
    circuits = doc.get("circuitTypes") or ([doc["circuitType"]] if doc.get("circuitType") else [])
    venue = info.get("venue") or {}
    contact = info.get("contact") or {}
    music = doc.get("circuitData") if isinstance(doc.get("circuitData"), dict) else {}   # a list for competitions
    return {
        "oiid": _s(doc.get("_id")),
        "organization_id": _s(doc.get("organizationId")),
        "org_type": _s(doc.get("orgType")),
        "season": _s(doc.get("season")),
        "circuits": ";".join(_s(c) for c in circuits),
        "name": _s(info.get("name")),
        "affiliation": _s(info.get("affiliation")),
        "city": _s(loc.get("city")),
        "state": _s(loc.get("state")),
        "country": _s(loc.get("country")),
        "founded_year": _s(info.get("foundedYear")),
        "website": _s(info.get("website")),
        "elevated": _flag(doc.get("elevated")),
        "published": _flag(doc.get("published")),
        "label_ids": ";".join(_s(x) for x in doc.get("labels") or []),
        "gender": _s(info.get("gender")),
        "primary_color": _s(info.get("primaryColor")),
        "secondary_color": _s(info.get("secondaryColor")),
        "logo": _s(info.get("logo")),
        "spotify": _s(music.get("spotify")),
        "youtube": _s(music.get("youtube")),
        "apple_music": _s(music.get("appleMusic")),
        "soundcloud": _s(music.get("soundcloud")),
        "amazon_music": _s(music.get("amazonMusic")),
        "date": _s(info.get("date")),
        "venue": _s(venue.get("name")),
        "address": _s(venue.get("address")),
        "competition_type": _s(info.get("competitionType")),
        "host": _s(info.get("hostOrganization")),
        "livestream": _s(info.get("livestream")),
        **{k: _s(contact.get(k)) for k in ("email", "facebook", "instagram", "twitter", "snapchat", "tiktok")},
    }


def label_row(doc: dict) -> dict[str, str]:
    info = doc.get("info") or {}
    return {
        "label_id": _s(doc.get("_id")),
        "owner_ciid": _s(doc.get("ownerCiid")),
        "circuit": _s(doc.get("circuitType")),
        "name": _s(info.get("name")),
        "description": _s(info.get("description")),
    }


def write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--db", help="database name, if the URI doesn't include one")
    ap.add_argument("--circuit", action="append", choices=CIRCUIT_TYPES, metavar="CIRCUIT",
                    help=f"only export this circuit ({', '.join(CIRCUIT_TYPES)}); repeat for several. "
                         "Default: all circuits")
    args = ap.parse_args()

    uri = os.environ.get("EKTA_MONGO_URI")
    if not uri:
        raise SystemExit("Set EKTA_MONGO_URI to the Ekta MongoDB connection string.")
    import pymongo  # optional dependency: uv run --extra ekta ...

    client = pymongo.MongoClient(uri)
    db = client[args.db] if args.db else client.get_default_database()

    query = {}
    if args.circuit:
        # Teams have one circuitType; competitions have a list, circuitTypes.
        query = {"$or": [{"circuitType": {"$in": args.circuit}}, {"circuitTypes": {"$in": args.circuit}}]}
    ois = [oi_row(d) for d in db["organizationinstances"].find(query, OI_PROJECTION)]
    ois.sort(key=lambda r: (r["org_type"], r["organization_id"], r["season"], r["oiid"]))
    labels = [label_row(d) for d in db["labels"].find({}, LABEL_PROJECTION)]
    if args.circuit:
        exported = {r["oiid"] for r in ois}
        labels = [r for r in labels if r["owner_ciid"] in exported]
    labels.sort(key=lambda r: (r["owner_ciid"], r["name"], r["label_id"]))
    client.close()

    write_csv(args.out / "org_instances.csv", OI_COLUMNS, ois)
    write_csv(args.out / "labels.csv", LABEL_COLUMNS, labels)
    teams = sum(r["org_type"] == "team" for r in ois)
    print(f"Wrote {len(ois)} organization instances ({teams} team, {len(ois) - teams} competition) "
          f"and {len(labels)} labels to {args.out}"
          + (f" (circuits: {', '.join(args.circuit)})" if args.circuit else ""))
    if args.out.resolve() == DEFAULT_OUT.resolve():
        from . import ekta_clean
        ekta_clean.main()


if __name__ == "__main__":
    main()
