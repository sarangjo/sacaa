"""Bring the cleaned Ekta snapshot into the build.

sacaa.ekta_clean turns the raw export (data/ekta/raw/) plus hand-written
corrections (data/ekta/fixes.csv) into one record per team, per competition and
per competition season (data/ekta/clean/). This module merges those into SACAA:

- Teams and competitions are matched to Ekta organizations by name: any name an
  organization has used in any season, against SACAA's names and aliases. Set
  ekta_org_id in data/teams.csv or data/competitions.csv to pin a match, or to
  'none' to say a team or competition isn't in Ekta. A team with no exact match
  is linked to an Ekta team at the same school when one name ends with the other
  ("UCB Dil Se" / "Dil Se"), and reported as ekta_matched_by_school.
- Ekta organizations with no SACAA match become new teams and competitions. A
  competition's type comes from the cleaned file: 'championship' when Ekta marks it
  `elevated` (in every season; ekta_clean checks that). A competition in both must
  have the same type in data/competitions.csv and in Ekta, or the build stops.
- A team gets the details of its latest Ekta season (gender, colors, music
  links, contact details, ...); Ekta's other names become aliases. Its school,
  and so its location, is filled from the affiliation when that names a school
  in schools.csv; a team that matches none is reported as ekta_team_no_school.
  A competition gets its website, logo and contact details.
- Each competition season becomes an event, linked by ekta_oiid. Ekta fills in
  the date, venue and address (as a pair: only when events.csv gives neither) and
  format where data/results/events.csv leaves them blank.
- Designations come only from data/event_designations.csv; Ekta's labels
  aren't used.

Everything here runs only if data/ekta/raw/org_instances.csv exists.
"""

from __future__ import annotations

import difflib
from collections import defaultdict
from dataclasses import dataclass, field

from . import build as B
from . import ekta_clean
from .build import COMPETITION_DETAILS, Ctx, key

REF = "data/ekta/clean"


@dataclass
class Org:
    org_id: str
    org_type: str
    names: list[str]             # newest first
    circuit_ids: list[int]
    row: dict                    # the clean row


@dataclass
class EktaEvent:
    oiid: str
    org_id: str
    season: str                  # "2017-18"
    start_year: int
    circuit_ids: list[int]
    row: dict


@dataclass
class Snapshot:
    teams: dict[str, Org]
    competitions: dict[str, Org]
    events: list[EktaEvent]
    orgs: dict[str, Org] = field(default_factory=dict)

    def __post_init__(self):
        self.orgs = {**self.teams, **self.competitions}


def load(ctx: Ctx) -> Snapshot | None:
    clean = ekta_clean.clean(B.DATA)
    if clean is None:
        return None
    for i in clean.issues:
        ctx.issue(i.ref, i.severity, i.kind, i.message)

    def circuits(text, what, ref) -> list[int] | None:
        codes = [c for c in text.split(";") if c]
        unknown = [c for c in codes if c not in ctx.circuit_by_ekta]
        if unknown or not codes:
            ctx.issue(ref, "warning", "ekta_unknown_circuit",
                      f"Ekta {what} has circuit(s) {unknown or '(none)'} not in the ekta_circuit column of "
                      "data/circuits.csv; skipped.")
            return None
        return [ctx.circuit_by_ekta[c] for c in codes]

    def org(row, org_type, circuit_col) -> Org | None:
        ids = circuits(row[circuit_col], f"{org_type} {row['name']!r}", f"ekta org {row['organization_id']}")
        if ids is None:
            return None
        names = [row["name"], *(n.strip() for n in row["other_names"].split(";"))]
        return Org(row["organization_id"], org_type, [n for n in names if n], ids, row)

    teams = {o.org_id: o for r in clean.teams if (o := org(r, "team", "circuit"))}
    comps = {o.org_id: o for r in clean.competitions if (o := org(r, "competition", "circuits"))}
    events = []
    for r in clean.events:
        if (comp := comps.get(r["organization_id"])) is not None:
            events.append(EktaEvent(r["oiid"], comp.org_id, r["season"], int(r["season"][:4]),
                                    comp.circuit_ids, r))
    return Snapshot(teams, comps, events)


# ---------------------------------------------------------------- identities


def link_identities(ctx: Ctx, snap: Snapshot):
    """Match SACAA teams/competitions to Ekta organizations; create the rest."""
    ctx.team_by_org, ctx.comp_by_org = {}, {}

    # --- teams: SACAA names/aliases are already in ctx.team_by_key as (circuit, key)
    candidates: dict[tuple[int, str], set[str]] = defaultdict(set)
    for o in snap.teams.values():
        for n in o.names:
            candidates[(o.circuit_ids[0], key(n))].add(o.org_id)
    keys_by_team: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for k, team_id in ctx.team_by_key.items():
        keys_by_team[team_id].append(k)

    # Pass 1: pinned IDs and exact name matches. Pass 2, for the rest: the same school
    # and a name that ends with the other ("UCB Dil Se" / "Dil Se", or "Raagapella" /
    # "Stanford Raagapella"), since Ekta often leaves the school out of team names.
    deferred = []
    for team_id in sorted(ctx.curated_team_ids):
        name = ctx.team_names[team_id]
        circuit_id = ctx.db.execute("SELECT circuit_id FROM team WHERE id = ?", (team_id,)).fetchone()[0]
        same_circuit = {o: v for o, v in snap.teams.items() if v.circuit_ids[0] == circuit_id}
        found = {o for k in keys_by_team[team_id] for o in candidates.get(k, ()) if o not in ctx.team_by_org}
        if not found and not ctx.ekta_override.get(("team", team_id)):
            deferred.append((team_id, name, same_circuit))
            continue
        org = _match(ctx, "team", team_id, name, same_circuit, found)
        if org:
            _link_team(ctx, team_id, snap.teams[org])
    for team_id, name, same_circuit in deferred:
        found = _same_school(ctx, team_id, keys_by_team[team_id], same_circuit)
        org = _match(ctx, "team", team_id, name, same_circuit, found)
        if org:
            if found:
                ctx.issue("data/teams.csv", "info", "ekta_matched_by_school",
                          f"{name} was linked to Ekta team {' / '.join(snap.teams[org].names)} ({org}) because "
                          "they're at the same school and one name ends with the other. If that's wrong, set "
                          "ekta_org_id to the right ID, or to 'none'.")
            _link_team(ctx, team_id, snap.teams[org])

    for org_id, o in snap.teams.items():
        if org_id in ctx.team_by_org:
            continue
        circuit_id = o.circuit_ids[0]
        name = _free_name(ctx, "team", o.names[0] if o.names else f"Ekta team {org_id}", circuit_id)
        team_id = ctx.db.execute(
            "INSERT INTO team (name, circuit_id) VALUES (?, ?)", (name, circuit_id)).lastrowid
        ctx.team_names[team_id] = name
        _link_team(ctx, team_id, o)

    # --- competitions
    comp_candidates: dict[str, set[str]] = defaultdict(set)
    for o in snap.competitions.values():
        for n in o.names:
            comp_candidates[key(n)].add(o.org_id)
    for name, (comp_id, _) in list(ctx.competition_by_name.items()):
        found = {o for n in [name, *ctx.competition_aliases.get(comp_id, [])] for o in comp_candidates.get(key(n), ())}
        org = _match(ctx, "competition", comp_id, name, snap.competitions, found)
        if org:
            _link_competition(ctx, name, comp_id, snap.competitions[org])

    for org_id, o in snap.competitions.items():
        if org_id in ctx.comp_by_org:
            continue
        name = _free_name(ctx, "competition", o.names[0] if o.names else f"Ekta competition {org_id}")
        comp_id = ctx.db.execute("INSERT INTO competition (name, type) VALUES (?, ?)",
                                 (name, o.row["type"])).lastrowid
        ctx.competition_by_name[name] = (comp_id, ())
        ctx.competition_keys.setdefault(key(name), name)
        _link_competition(ctx, name, comp_id, o)


def _suffix_key(name: str) -> str:
    """A name's matching key, without a trailing 'A Cappella' ("Andaaz A Cappella" -> andaaz)."""
    k = key(name)
    for suffix in (" a cappella", " acappella"):
        if k.endswith(suffix) and len(k) > len(suffix):
            return k[:-len(suffix)]
    return k


def _same_school(ctx, team_id, team_keys, orgs: dict[str, Org]) -> set[str]:
    """Ekta teams at this team's school whose name ends with one of its names (whole
    words: "dil se" ends "ucb dil se", but "taal" doesn't end "ektaal"), or the reverse."""
    school_id = ctx.db.execute("SELECT school_id FROM team WHERE id = ?", (team_id,)).fetchone()[0]
    if school_id is None:
        return set()
    mine = {_suffix_key(k) for _, k in team_keys}
    found = set()
    for org_id, o in orgs.items():
        if org_id in ctx.team_by_org or _school(ctx, o.row["affiliation"]) != school_id:
            continue
        theirs = {_suffix_key(n) for n in o.names}
        if any(len(min(a, b, key=len)) >= 4 and (a.endswith(" " + b) or b.endswith(" " + a))
               for a in mine for b in theirs):
            found.add(org_id)
    return found


def _match(ctx, kind, sacaa_id, name, orgs: dict[str, Org], found: set[str]) -> str | None:
    """Pick the Ekta org for a SACAA record, honoring a pinned ekta_org_id."""
    file = "data/teams.csv" if kind == "team" else "data/competitions.csv"
    pinned = ctx.ekta_override.get((kind, sacaa_id), "")
    if pinned.lower() == "none":
        return None
    if pinned:
        if pinned not in orgs:
            ctx.issue(file, "warning", "ekta_pinned_missing",
                      f"{name}: ekta_org_id {pinned} is not a {kind} in the Ekta snapshot "
                      "(or it was merged into another in data/ekta/fixes.csv).")
            return None
        return pinned
    taken = ctx.team_by_org if kind == "team" else ctx.comp_by_org
    found = {o for o in found if o not in taken}
    if len(found) == 1:
        return found.pop()
    if len(found) > 1:
        options = "; ".join(f"{o} ({' / '.join(orgs[o].names)})" for o in sorted(found))
        ctx.issue(file, "warning", "ekta_ambiguous",
                  f"{name} matches several Ekta {kind}s; set ekta_org_id to pick one, or merge them in "
                  f"data/ekta/fixes.csv if they're duplicates: {options}")
        return None
    # No exact match: suggest close names so the ekta_org_id is easy to fill in.
    all_names = {n: o for o, org in orgs.items() if o not in taken for n in org.names}
    contains = [n for n in all_names if key(name) in key(n) or key(n) in key(name)]
    close = list(dict.fromkeys(contains + difflib.get_close_matches(name, all_names, n=3, cutoff=0.6)))[:3]
    hint = ("; close Ekta names: " + ", ".join(f"{n} ({all_names[n]})" for n in close)) if close else ""
    ctx.issue(file, "info", "ekta_unmatched",
              f"{name} has no Ekta {kind} with the same name{hint}. "
              "Set ekta_org_id to link it, or to 'none' to silence this.")
    return None


def _free_name(ctx, kind, name, circuit_id=None) -> str:
    """Ekta names can collide with SACAA ones; keep SACAA's and suffix the newcomer."""
    def taken(n):
        if kind == "team":   # an existing team's name or one of its aliases
            return (circuit_id, key(n)) in ctx.team_by_key or ctx.db.execute(
                "SELECT 1 FROM team WHERE name = ? AND circuit_id = ?", (n, circuit_id)).fetchone()
        return n in ctx.competition_by_name or key(n) in ctx.competition_keys
    if not taken(name):
        return name
    n = 2
    while taken(f"{name} ({n})"):
        n += 1
    ctx.issue(f"{REF}/{kind}s.csv", "warning", "ekta_name_collision",
              f"Ekta {kind} {name!r} has the same name (or alias) as a different SACAA {kind}; "
              f"imported as {name + f' ({n})'!r}. Link them with ekta_org_id if they're the same.")
    return f"{name} ({n})"


def _school(ctx, text: str) -> int | None:
    """The school an Ekta affiliation names: a schools.csv short name, full name or
    alias, or failing that, the one school whose full name starts with it or the reverse
    ("University of Maryland" -> "University of Maryland, College Park";
    "Rutgers University - New Brunswick" -> "Rutgers University")."""
    if not text:
        return None
    if not hasattr(ctx, "school_by_any_name"):
        ctx.school_by_any_name, ctx.school_full_names = {}, {}
        for school_id, short, full in ctx.db.execute("SELECT id, short_name, name FROM school"):
            for n in (short, full):
                if n:
                    ctx.school_by_any_name.setdefault(key(n), school_id)
            if full:
                ctx.school_full_names[key(full)] = school_id
        for alias, school_id in ctx.db.execute("SELECT alias, school_id FROM school_alias"):
            ctx.school_by_any_name.setdefault(key(alias), school_id)
    k = key(text)
    if k in ctx.school_by_any_name:
        return ctx.school_by_any_name[k]
    close = {sid for full, sid in ctx.school_full_names.items()
             if len(k) >= 8 and (full.startswith(k) or k.startswith(full))}
    return close.pop() if len(close) == 1 else None


def _year(text: str) -> int | None:
    return int(text) if text.isdigit() and 1900 <= int(text) <= 2100 else None


def _link_team(ctx, team_id, o: Org):
    ctx.team_by_org[o.org_id] = team_id
    r = o.row
    # Ekta's details fill the team; what SACAA's own files say (school, founded year) wins.
    # Its location is its school's, so Ekta's city and state aren't kept; the affiliation is kept
    # only to explain a team that matches no school (build.teams_without_school).
    ctx.ekta_affiliation[team_id] = r["affiliation"]
    ctx.db.execute(
        "UPDATE team SET ekta_org_id = ?, school_id = coalesce(school_id, ?),"
        " founded_year = coalesce(founded_year, ?), gender = ?, website = ?,"
        " logo = ?, primary_color = ?, secondary_color = ?, spotify = ?, youtube = ?,"
        " apple_music = ?, soundcloud = ?, amazon_music = ?, email = ?, facebook = ?, instagram = ?,"
        " twitter = ?, snapchat = ?, tiktok = ?, ekta_first_season = ?, ekta_last_season = ?"
        " WHERE id = ?",
        (o.org_id, _school(ctx, r["affiliation"]), _year(r["founded_year"]),
         r["gender"] if r["gender"] in ("all-female", "all-male", "mixed") else None,
         *(r[c] or None for c in ("website", "logo", "primary_color", "secondary_color",
                                  "spotify", "youtube", "apple_music", "soundcloud", "amazon_music",
                                  *ekta_clean.CONTACT, "first_season", "last_season")),
         team_id))
    # Ekta's names become aliases, so the results files can use them too.
    for n in o.names:
        k = (o.circuit_ids[0], key(n))
        if ctx.team_by_key.setdefault(k, team_id) == team_id:
            ctx.remember_alias(n, team_id)


def _link_competition(ctx, name, comp_id, o: Org):
    ours = ctx.db.execute("SELECT type FROM competition WHERE id = ?", (comp_id,)).fetchone()[0]
    if ours != o.row["type"]:
        ekta = (f"Ekta marks {o.names[0] if o.names else o.org_id} (organization {o.org_id}) elevated, a national "
                "championship" if o.row["type"] == "championship" else
                f"Ekta doesn't mark {o.names[0] if o.names else o.org_id} (organization {o.org_id}) elevated")
        raise SystemExit(f"data/competitions.csv: {name} is type {ours}, but {ekta}. Set its type in "
                         "data/competitions.csv or fix it in Ekta; if they're different competitions, set "
                         "ekta_org_id to the right organization (or none).")
    ctx.comp_by_org[o.org_id] = comp_id
    # competitions.csv wins: Ekta only fills in what it leaves blank, one column at a time.
    ctx.db.execute("UPDATE competition SET ekta_org_id = ?, host = coalesce(host, ?),"
                   " school_id = coalesce(school_id, ?), "
                   + ", ".join(f"{c} = coalesce({c}, ?)" for c in COMPETITION_DETAILS) + " WHERE id = ?",
                   (o.org_id, o.row["host"] or None, _school(ctx, o.row["affiliation"]),
                    *(o.row.get(c) or None for c in COMPETITION_DETAILS), comp_id))
    _, circuit_ids = ctx.competition_by_name[name]
    for c in o.circuit_ids:
        if c not in circuit_ids:
            ctx.db.execute("INSERT INTO competition_circuit VALUES (?, ?)", (comp_id, c))
    ctx.competition_by_name[name] = (comp_id, tuple(dict.fromkeys([*circuit_ids, *o.circuit_ids])))


# ---------------------------------------------------------------- events


def link_events(ctx: Ctx, snap: Snapshot):
    """Turn Ekta competition seasons into events (after the results are loaded).
    Ekta fills in what data/results/events.csv leaves blank; where both give a
    date or format and they differ, events.csv wins and the difference is reported."""
    db = ctx.db
    comp_names = {cid: n for n, (cid, _) in ctx.competition_by_name.items()}
    ctx.event_by_oiid = {}
    for e in snap.events:
        comp_id = ctx.comp_by_org.get(e.org_id)
        if comp_id is None:
            continue
        r = e.row
        date, fmt = r["date"] or None, r["format"] or None
        # With no street address, the address is Ekta's city and state (and country outside the US).
        place = [r.get("city", ""), r.get("state", "")]
        if r.get("country") and r["country"].upper() not in ("US", "USA", "UNITED STATES"):
            place.append(r["country"])
        venue = r.get("venue", "").strip() or None
        address = r.get("address", "").strip() or ", ".join(p for p in place if p) or None
        host = r.get("host") or None      # only set when Ekta's host changes from season to season
        if fmt not in (None, "in-person", "virtual", "hybrid"):
            ctx.issue(f"ekta {e.oiid}", "warning", "ekta_bad_format",
                      f"{comp_names[comp_id]} {e.season}: unknown competition type {fmt!r}; left blank.")
            fmt = None
        row = db.execute(
            "SELECT id, name, ekta_oiid, date, format FROM event WHERE competition_id = ? AND season = ?",
            (comp_id, e.season)).fetchone()
        if row and row[2]:
            ctx.issue(f"ekta {e.oiid}", "warning", "ekta_duplicate_instance",
                      f"{row[1]} is already linked to Ekta instance {row[2]}; skipped {e.oiid}. Two Ekta "
                      "competitions were probably matched to one SACAA competition; merge or pin them.")
            continue
        if row:
            event_id, name, _, csv_date, csv_fmt = row
            for what, mine, theirs in (("date", csv_date, date), ("format", csv_fmt, fmt)):
                if mine and theirs and mine != theirs:
                    ctx.issue(f"ekta {e.oiid}", "warning", "ekta_event_differs",
                              f"{name}: data/results/events.csv says {what} {mine}, Ekta says {theirs}; "
                              "kept events.csv.")
            # Venue and address go together: Ekta's pair only fills an event that gives neither
            # (and isn't virtual, by events.csv or Ekta).
            fill = (csv_fmt or fmt) != "virtual"
            db.execute("UPDATE event SET ekta_oiid = ?, date = coalesce(date, ?),"
                       " venue = CASE WHEN venue IS NULL AND address IS NULL THEN ? ELSE venue END,"
                       " address = CASE WHEN venue IS NULL AND address IS NULL THEN ? ELSE address END,"
                       " host = coalesce(host, ?), format = coalesce(format, ?), logo = ? WHERE id = ?",
                       (e.oiid, date, venue if fill else None, address if fill else None, host, fmt,
                        r.get("logo") or None, event_id))
        else:
            event_id = db.execute(
                "INSERT INTO event (name, competition_id, season, date, venue, address, host, format, logo,"
                " ekta_oiid, data_ref) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (f"{comp_names[comp_id]} {e.season}", comp_id, e.season, date,
                 *((venue, address) if fmt != "virtual" else (None, None)), host, fmt, r.get("logo") or None,
                 e.oiid, f"ekta {e.oiid}"),
            ).lastrowid
        ctx.event_by_oiid[e.oiid] = event_id
