"""Sanitize an Ekta export before it reaches the build.

    data/ekta/raw/       the export, exactly as fetched by sacaa.ekta_export. Don't edit.
    data/ekta/fixes.csv  corrections, written by hand. Edit this.
    data/ekta/clean/     the result, written on every build (and by running this
                         module). Don't edit; change fixes.csv instead.

The clean files have one row per team (all its seasons compressed into one, using
the latest season's details), one row per competition (each detail, including the
logo, from the latest season that has it), and one row per competition season (an
event, with that season's own logo).

A competition's type is 'championship' when Ekta marks it `elevated` (a national
championship). That's a property of the competition, so every one of its seasons
must be elevated, or none: an organization with some of each stops the export and
the build, since something is wrong in Ekta.

fixes.csv has the columns action, target, field, value, notes. Targets are Ekta
IDs: an organization ID (org) or an organization instance ID (instance).

    merge  target org, value org        the target is a duplicate of value: all its
                                        instances move to value
    move   target instance, value org   the instance belongs to another org; a new ID
                                        (any text) splits it off into a new org
    drop   target instance or org       test data or junk: leave it out
    set    target instance or org,      correct one field (on an org: every instance),
           field, value                 e.g. set,<id>,name,Texas Swaram

Fixes are applied in that order (merges, moves, drops, sets). A fix whose target
isn't in the export is reported but doesn't stop anything, since the problem may
have been fixed in Ekta itself.

    uv run python -m sacaa.ekta_clean      # re-clean and list what needs attention
"""

from __future__ import annotations

import csv
import datetime as dt
import difflib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

RAW_REF = "data/ekta/raw/org_instances.csv"
FIX_REF = "data/ekta/fixes.csv"
ACTIONS = ("merge", "move", "drop", "set")
# Raw columns a 'set' fix can't change: IDs (use merge/move).
NOT_SETTABLE = {"oiid", "organization_id"}

GENDERS = {"allFemale": "all-female", "allMale": "all-male", "mixed": "mixed"}
FORMATS = {"inPerson": "in-person", "virtual": "virtual", "hybrid": "hybrid"}

CONTACT = ["email", "facebook", "instagram", "twitter", "snapchat", "tiktok"]
TEAM_DETAILS = ["affiliation", "city", "state", "country", "founded_year", "website", "gender",
                "primary_color", "secondary_color", "logo", "spotify", "youtube", "apple_music", "soundcloud",
                "amazon_music", *CONTACT, "published"]
TEAM_COLUMNS = ["organization_id", "name", "other_names", "circuit", *TEAM_DETAILS,
                "first_season", "last_season", "seasons", "latest_oiid"]
COMP_COLUMNS = ["organization_id", "name", "other_names", "circuits", "host", "affiliation", "website", "logo",
                *CONTACT,
                "type", "first_season", "last_season", "seasons", "latest_oiid"]
EVENT_COLUMNS = ["oiid", "organization_id", "competition", "season", "date", "location", "venue", "address",
                 "city", "state", "country", "host", "format", "logo"]


def norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.casefold())


def season_text(season: int) -> str:
    """Ekta numbers a season by its spring year: 2018 is 2017-18."""
    return f"{season - 1}-{season % 100:02d}"


@dataclass
class Issue:
    ref: str | None
    severity: str
    kind: str
    message: str


@dataclass
class Clean:
    teams: list[dict] = field(default_factory=list)
    competitions: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    applied: int = 0          # fixes that did something


def read(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        # A row with more fields than the header has its extras under the key None; ignore them.
        return [{k: (v or "").strip() for k, v in row.items() if k is not None} for row in csv.DictReader(f)]


def write(path: Path, columns: list[str], rows: list[dict]):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def parse_date(value: str) -> str | None:
    """Ekta dates are free text. Returns YYYY-MM-DD, or None if unreadable."""
    if not value:
        return ""
    if m := re.match(r"(\d{4}-\d{2}-\d{2})([T ]|$)", value):
        value = m.group(1)
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m/%d/%y", "%B %d, %Y", "%b %d, %Y", "%B %d %Y", "%b %d %Y"):
        try:
            return dt.datetime.strptime(value, fmt).date().isoformat()
        except ValueError:
            pass
    return None


# ---------------------------------------------------------------- championships


def mixed_elevated(instances) -> list[str]:
    """Organizations with some instances elevated and some not, one line each. Ekta elevates
    a national championship, which every season of it is, so each one is a mistake in Ekta.
    Used by the export (on what it fetched) and by clean (after fixes)."""
    by_org: dict[str, list[dict]] = defaultdict(list)
    for i in instances:
        by_org[i["organization_id"]].append(i)
    out = []
    for org, insts in sorted(by_org.items()):
        flags = {i["elevated"] == "1" for i in insts}
        if len(flags) == 2:
            insts = sorted(insts, key=lambda i: (i["season"], i["oiid"]))
            seasons = {True: [], False: []}
            for i in insts:
                seasons[i["elevated"] == "1"].append(
                    season_text(int(i["season"])) if i["season"].isdigit() else i["season"] or "?")
            name = next((i["name"] for i in reversed(insts) if i["name"]), org)
            out.append(f"{name} (organization {org}): elevated in {', '.join(seasons[True])}; "
                       f"not in {', '.join(seasons[False])}")
    return out


ELEVATED_RULE = ("Ekta marks some seasons of a competition elevated (a national championship) but not others. "
                 "A championship is elevated in every season, so fix this in Ekta.")


# ---------------------------------------------------------------- fixes


def apply_fixes(instances: dict[str, dict], fixes: list[tuple[str, dict]], out: Clean):
    """instances: oiid -> raw row, changed in place."""
    def orgs() -> dict[str, list[str]]:
        by_org = defaultdict(list)
        for oiid, row in instances.items():
            by_org[row["organization_id"]].append(oiid)
        return by_org

    columns = set(next(iter(instances.values()))) if instances else set()
    for where, fix in fixes:
        if fix["action"] not in ACTIONS:
            raise SystemExit(f"{where}: action must be one of {', '.join(ACTIONS)}")
        if not fix["target"]:
            raise SystemExit(f"{where}: target is blank")
        if fix["action"] in ("merge", "move") and not fix["value"]:
            raise SystemExit(f"{where}: {fix['action']} needs a value (the organization ID to move to)")
        if fix["action"] == "set" and (fix["field"] in NOT_SETTABLE or fix["field"] not in columns):
            raise SystemExit(f"{where}: can't set {fix['field']!r}; use one of "
                             f"{', '.join(sorted(columns - NOT_SETTABLE))}")

    def missing(where, fix, what):
        out.issues.append(Issue(where, "warning", "ekta_fix_unused",
                                f"{fix['action']} {fix['target']}: no {what} with that ID in the export "
                                "(fixed in Ekta already, or a typo?)."))

    for action in ACTIONS:
        for where, fix in fixes:
            if fix["action"] != action:
                continue
            target, by_org = fix["target"], orgs()
            if action == "merge":
                if target not in by_org:
                    missing(where, fix, "organization")
                    continue
                for oiid in by_org[target]:
                    instances[oiid]["organization_id"] = fix["value"]
            elif action == "move":
                if target not in instances:
                    missing(where, fix, "instance")
                    continue
                instances[target]["organization_id"] = fix["value"]
            elif action == "drop":
                ids = [target] if target in instances else by_org.get(target, [])
                if not ids:
                    missing(where, fix, "instance or organization")
                    continue
                for oiid in ids:
                    del instances[oiid]
            else:
                ids = [target] if target in instances else by_org.get(target, [])
                if not ids:
                    missing(where, fix, "instance or organization")
                    continue
                for oiid in ids:
                    instances[oiid][fix["field"]] = fix["value"]
            out.applied += 1


# ---------------------------------------------------------------- checks


def find_duplicates(by_org: dict[str, list[dict]], out: Clean):
    """Organizations of the same type and circuit that share a name are probably
    one organization split in two (or an instance linked to the wrong one)."""
    groups: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for org, insts in by_org.items():
        for i in insts:
            for c in i["circuits"].split(";"):
                if i["name"]:
                    groups[(i["org_type"], c, norm(i["name"]))].add(org)

    def describe(org):
        insts = by_org[org]
        names = " / ".join(dict.fromkeys(i["name"] for i in reversed(insts) if i["name"]))
        seasons = ", ".join(season_text(int(i["season"])) for i in insts)
        return f"{org} ({names}; {seasons})"

    seen = set()
    for (org_type, _, _), orgs in sorted(groups.items()):
        if len(orgs) < 2 or frozenset(orgs) in seen:
            continue
        seen.add(frozenset(orgs))
        # Suggest keeping the organization with the latest season.
        ordered = sorted(orgs, key=lambda o: (max(int(i["season"]) for i in by_org[o]), o), reverse=True)
        keep, others = ordered[0], ordered[1:]
        seasons = [int(i["season"]) for o in orgs for i in by_org[o]]
        overlap = len(seasons) != len(set(seasons))
        out.issues.append(Issue(
            f"ekta org {keep}", "warning", "ekta_possible_duplicate",
            f"These Ekta {org_type}s share a name: " + "; ".join(describe(o) for o in ordered) + ". "
            + ("Some seasons overlap, so check whether they're really the same before merging. " if overlap else "")
            + "If they're one organization, add to data/ekta/fixes.csv: "
            + " ".join(f"`merge,{o},,{keep},`" for o in others)))

    # Near misses ("Jeena" / "Jeena A Cappella" are left to the build's matching hints).
    names = {}
    for org, insts in by_org.items():
        i = insts[-1]
        if i["name"]:
            names.setdefault((i["org_type"], i["circuits"].split(";")[0]), {})[norm(i["name"])] = org
    for (org_type, _), keyed in sorted(names.items()):
        ks = sorted(keyed)
        for a_i, a in enumerate(ks):
            for b in ks[a_i + 1:]:
                if keyed[a] != keyed[b] and difflib.SequenceMatcher(None, a, b).ratio() >= 0.9:
                    out.issues.append(Issue(
                        f"ekta org {keyed[a]}", "info", "ekta_similar_names",
                        f"Ekta {org_type}s {describe(keyed[a])} and {describe(keyed[b])} have similar names; "
                        "merge them in data/ekta/fixes.csv if they're the same."))


def pick_one_per_season(org: str, insts: list[dict], out: Clean) -> list[dict]:
    """One instance per season: if there are several, keep the most recently
    created (highest ID) and report the rest."""
    by_season = defaultdict(list)
    for i in insts:
        by_season[int(i["season"])].append(i)
    kept = []
    for season, group in sorted(by_season.items()):
        group.sort(key=lambda i: i["oiid"])
        kept.append(group[-1])
        if len(group) > 1:
            name = group[-1]["name"] or org
            out.issues.append(Issue(
                f"ekta org {org}", "warning", "ekta_duplicate_season",
                f"{name} has {len(group)} Ekta instances for {season_text(season)}: "
                + ", ".join(f"{i['oiid']} ({i['name']})" for i in group)
                + f". Kept {group[-1]['oiid']}; drop or move the others in data/ekta/fixes.csv."))
    return kept


# ---------------------------------------------------------------- main


def clean(data: Path, write_files: bool = True) -> Clean | None:
    """Read data/ekta/raw + fixes.csv, return the cleaned snapshot, and write it
    to data/ekta/clean/. None if there's no export."""
    raw_dir = data / "ekta" / "raw"
    if not (raw_dir / "org_instances.csv").exists():
        return None
    out = Clean()
    instances: dict[str, dict] = {}
    for n, row in enumerate(read(raw_dir / "org_instances.csv"), start=2):
        where = f"{RAW_REF} line {n}"
        if row["org_type"] not in ("team", "competition") or not row["season"].isdigit() or not row["oiid"]:
            out.issues.append(Issue(where, "warning", "ekta_bad_row",
                                    f"Unreadable Ekta row for {row.get('name')!r}; skipped."))
            continue
        instances[row["oiid"]] = row
    fixes = [(f"{FIX_REF} line {n}", r) for n, r in enumerate(read(data / "ekta" / "fixes.csv"), start=2)
             if any(r.values())]
    apply_fixes(instances, fixes, out)
    if mixed := mixed_elevated(instances.values()):
        raise SystemExit(f"{RAW_REF}: {ELEVATED_RULE} (Or, for now, correct `elevated` with a set fix in "
                         f"{FIX_REF}.)\n  " + "\n  ".join(mixed))

    by_org: dict[str, list[dict]] = defaultdict(list)
    for row in instances.values():
        if not row["season"].isdigit():
            out.issues.append(Issue(f"ekta {row['oiid']}", "warning", "ekta_bad_row",
                                    f"Season {row['season']!r} of {row['name']!r} isn't a year; skipped."))
            continue
        by_org[row["organization_id"]].append(row)
    for insts in by_org.values():
        insts.sort(key=lambda i: (int(i["season"]), i["oiid"]))
    find_duplicates(by_org, out)

    for org, insts in sorted(by_org.items()):
        types = {i["org_type"] for i in insts}
        if len(types) > 1:
            out.issues.append(Issue(f"ekta org {org}", "warning", "ekta_mixed_types",
                                    f"Ekta organization {org} has both team and competition instances; "
                                    f"used the latest ({insts[-1]['org_type']}) and skipped the others."))
            insts = [i for i in insts if i["org_type"] == insts[-1]["org_type"]]
        insts = pick_one_per_season(org, insts, out)
        latest = insts[-1]
        names = list(dict.fromkeys(i["name"] for i in reversed(insts) if i["name"]))   # newest first
        seasons = [season_text(int(i["season"])) for i in insts]
        common = {"organization_id": org, "name": names[0] if names else "",
                  "other_names": "; ".join(names[1:]), "first_season": seasons[0], "last_season": seasons[-1],
                  "seasons": "; ".join(seasons), "latest_oiid": latest["oiid"]}
        if latest["org_type"] == "team":
            team = {**common, "circuit": latest["circuits"].split(";")[0],
                    **{k: latest.get(k, "") for k in TEAM_DETAILS}}
            team["gender"] = GENDERS.get(team["gender"], team["gender"])
            out.teams.append(team)
            continue
        circuits = list(dict.fromkeys(c for i in insts for c in i["circuits"].split(";") if c))
        # A competition's next season is often a placeholder, so each detail comes from
        # the latest season that has it.
        recent = {col: next((i[col] for i in reversed(insts) if i.get(col)), "")
                  for col in ("host", "affiliation", "website", "logo", *CONTACT)}
        # A host that changes from season to season (a competition that travels) goes on each
        # event instead, and the competition has none. Seasons that leave it blank don't count.
        hosts = {season_text(int(i["season"])): i["host"].strip() for i in insts if i.get("host", "").strip()}
        host_varies = len({norm(h) for h in hosts.values()}) > 1
        if host_varies:
            recent["host"] = ""
            out.issues.append(Issue(f"ekta org {org}", "info", "ekta_host_varies",
                                    f"{common['name']} (organization {org}): Ekta's host changes from season to "
                                    f"season ({'; '.join(f'{s}: {h}' for s, h in hosts.items())}), so each event "
                                    "takes its own season's host and the competition has none. Check that's right."))
        out.competitions.append({
            **common, "circuits": ";".join(circuits), **recent,
            "type": "championship" if any(i["elevated"] == "1" for i in insts) else "competition"})
        for i in insts:
            date = parse_date(i.get("date", ""))
            season = int(i["season"])
            if date is None:
                out.issues.append(Issue(f"ekta {i['oiid']}", "warning", "ekta_bad_date",
                                        f"{i['name']} {season_text(season)}: can't read the date {i['date']!r}; "
                                        "left blank. Correct it with a set fix."))
                date = ""
            elif date and not dt.date(season - 1, 7, 1) <= dt.date.fromisoformat(date) <= dt.date(season, 6, 30):
                out.issues.append(Issue(f"ekta {i['oiid']}", "warning", "ekta_date_outside_season",
                                        f"{i['name']} {season_text(season)}: date {date} is outside that season. "
                                        "The season or the date may be wrong in Ekta."))
            place = ", ".join(p for p in (i.get("city", ""), i.get("state", "")) if p)
            if i.get("country") and i["country"].upper() not in ("US", "USA", "UNITED STATES"):
                place = ", ".join(p for p in (place, i["country"]) if p)
            location = ", ".join(p for p in (i.get("venue", ""), i.get("address", "") or place) if p)
            out.events.append({
                "oiid": i["oiid"], "organization_id": org, "competition": i["name"] or common["name"],
                "season": season_text(season), "date": date, "location": location,
                "venue": i.get("venue", ""), "address": i.get("address", ""), "city": i.get("city", ""),
                "state": i.get("state", ""), "country": i.get("country", ""),
                "host": i.get("host", "").strip() if host_varies else "",
                "format": FORMATS.get(i.get("competition_type", ""), i.get("competition_type", "")),
                "logo": i.get("logo", "")})

    out.teams.sort(key=lambda r: (r["circuit"], r["name"].casefold(), r["organization_id"]))
    out.competitions.sort(key=lambda r: (r["name"].casefold(), r["organization_id"]))
    out.events.sort(key=lambda r: (r["competition"].casefold(), r["season"], r["oiid"]))

    if write_files:
        clean_dir = data / "ekta" / "clean"
        write(clean_dir / "teams.csv", TEAM_COLUMNS, out.teams)
        write(clean_dir / "competitions.csv", COMP_COLUMNS, out.competitions)
        write(clean_dir / "events.csv", EVENT_COLUMNS, out.events)
        # Ekta's labels aren't used (designations come from data/event_designations.csv); an
        # older clean run left them here.
        (clean_dir / "labels.csv").unlink(missing_ok=True)
    return out


def main():
    from .build import DATA
    out = clean(DATA)
    if out is None:
        raise SystemExit("No export in data/ekta/raw/; run sacaa.ekta_export first.")
    print(f"{len(out.teams)} teams, {len(out.competitions)} competitions, {len(out.events)} events "
          f"written to data/ekta/clean/ ({out.applied} fixes applied)")
    order = {"error": 0, "warning": 1, "info": 2}
    for i in sorted(out.issues, key=lambda i: (order[i.severity], i.kind)):
        print(f"[{i.severity}] {i.kind} {i.ref or ''}: {i.message}")


if __name__ == "__main__":
    from sacaa.ekta_clean import main as _main
    _main()
