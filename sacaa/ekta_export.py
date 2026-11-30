"""Export a snapshot of Ekta's teams, competitions and labels, with no personal data.

Read-only: it only runs find() queries, and each query asks for an explicit list
of public fields, so users, memberships, contact details and join codes are never
fetched. Point it at any Ekta database (local, dev or prod):

    EKTA_MONGO_URI="mongodb://..." uv run --extra ekta python -m sacaa.ekta_export

Writes data/ekta/org_instances.csv and data/ekta/labels.csv. The build picks
them up automatically.
"""

from __future__ import annotations

import argparse
import csv
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "data" / "ekta"

# The only fields ever requested from Ekta. Keep this list to public information.
OI_PROJECTION = {
    "_id": 1, "organizationId": 1, "season": 1, "orgType": 1,
    "circuitType": 1, "circuitTypes": 1, "elevated": 1, "published": 1, "labels": 1,
    "info.name": 1, "info.affiliation": 1, "info.foundedYear": 1, "info.website": 1,
    "info.location.city": 1, "info.location.state": 1, "info.location.country": 1,
}
LABEL_PROJECTION = {"_id": 1, "ownerCiid": 1, "circuitType": 1, "info.name": 1, "info.description": 1}

OI_COLUMNS = ["oiid", "organization_id", "org_type", "season", "circuits", "name", "affiliation",
              "city", "state", "country", "founded_year", "website", "elevated", "published", "label_ids"]
LABEL_COLUMNS = ["label_id", "owner_ciid", "circuit", "name", "description"]


def _s(v) -> str:
    return "" if v is None else str(v).strip()


def _flag(v) -> str:
    return "1" if v else ""


def oi_row(doc: dict) -> dict[str, str]:
    info = doc.get("info") or {}
    loc = info.get("location") or {}
    circuits = doc.get("circuitTypes") or ([doc["circuitType"]] if doc.get("circuitType") else [])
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
    args = ap.parse_args()

    uri = os.environ.get("EKTA_MONGO_URI")
    if not uri:
        raise SystemExit("Set EKTA_MONGO_URI to the Ekta MongoDB connection string.")
    import pymongo  # optional dependency: uv run --extra ekta ...

    client = pymongo.MongoClient(uri)
    db = client[args.db] if args.db else client.get_default_database()

    ois = [oi_row(d) for d in db["organizationinstances"].find({}, OI_PROJECTION)]
    ois.sort(key=lambda r: (r["org_type"], r["organization_id"], r["season"], r["oiid"]))
    labels = [label_row(d) for d in db["labels"].find({}, LABEL_PROJECTION)]
    labels.sort(key=lambda r: (r["owner_ciid"], r["name"], r["label_id"]))
    client.close()

    write_csv(args.out / "org_instances.csv", OI_COLUMNS, ois)
    write_csv(args.out / "labels.csv", LABEL_COLUMNS, labels)
    teams = sum(r["org_type"] == "team" for r in ois)
    print(f"Wrote {len(ois)} organization instances ({teams} team, {len(ois) - teams} competition) "
          f"and {len(labels)} labels to {args.out}")


if __name__ == "__main__":
    main()
