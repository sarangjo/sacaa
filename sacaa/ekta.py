"""Bring an Ekta snapshot (data/ekta/*.csv, written by sacaa.ekta_export) into the build.

Ekta is the base: its teams, competitions and their seasons all become SACAA
records, and the results in data/results/ attach to them.

- Teams and competitions are matched to Ekta organizations by name: any name an
  organization has used in any season, against SACAA's names and aliases. Set
  ekta_org_id in data/teams.csv or data/competitions.csv to pin a match, or to
  'none' to say a team or competition isn't in Ekta.
- Ekta organizations with no SACAA match become new teams and competitions; a
  new competition Ekta ever marks `elevated` gets type 'championship'.
- Each Ekta instance becomes a team_season or event, linked by ekta_oiid.
- An `elevated` competition gets its manager's elevated designation (e.g. ASA
  Championship), and Ekta labels become designations of that manager, matched by
  name to data/designations.csv.

Everything here runs only if data/ekta/org_instances.csv exists.
"""

from __future__ import annotations

import difflib
from collections import defaultdict
from dataclasses import dataclass, field

from . import build as B
from .build import Ctx, give_designation, in_term, key, read_csv

REF = "data/ekta/org_instances.csv"


@dataclass
class Instance:
    oiid: str
    org_id: str
    org_type: str
    season: int                  # Ekta's number: spring year
    circuit_ids: list[int]
    name: str
    affiliation: str
    elevated: bool
    label_ids: list[str]

    @property
    def start_year(self) -> int:
        return self.season - 1

    @property
    def season_text(self) -> str:
        return f"{self.season - 1}-{self.season % 100:02d}"


@dataclass
class Snapshot:
    instances: list[Instance]
    labels: dict[str, dict[str, str]]
    by_org: dict[str, list[Instance]] = field(default_factory=lambda: defaultdict(list))

    def __post_init__(self):
        for i in self.instances:
            self.by_org[i.org_id].append(i)
        for insts in self.by_org.values():
            insts.sort(key=lambda i: i.season)


def load(ctx: Ctx) -> Snapshot | None:
    if not (B.DATA / "ekta" / "org_instances.csv").exists():
        return None
    instances = []
    for n, row in enumerate(read_csv("ekta/org_instances.csv"), start=2):
        where = f"{REF} line {n}"
        circuits = [c for c in row["circuits"].split(";") if c]
        unknown = [c for c in circuits if c not in ctx.circuit_by_ekta]
        if unknown or not circuits:
            ctx.issue(where, "warning", "ekta_unknown_circuit",
                      f"Ekta {row['org_type']} {row['name']!r} has circuit(s) {unknown or '(none)'} "
                      "not in the ekta_circuit column of data/circuits.csv; skipped.")
            continue
        if row["org_type"] not in ("team", "competition") or not row["season"].isdigit():
            ctx.issue(where, "warning", "ekta_bad_row", f"Unreadable Ekta row for {row['name']!r}; skipped.")
            continue
        instances.append(Instance(
            oiid=row["oiid"], org_id=row["organization_id"], org_type=row["org_type"],
            season=int(row["season"]), circuit_ids=[ctx.circuit_by_ekta[c] for c in circuits],
            name=row["name"].strip(), affiliation=row["affiliation"], elevated=row["elevated"] == "1",
            label_ids=[x for x in row["label_ids"].split(";") if x],
        ))
    labels = {}
    if (B.DATA / "ekta" / "labels.csv").exists():
        labels = {r["label_id"]: r for r in read_csv("ekta/labels.csv")}
    return Snapshot(instances, labels)


# ---------------------------------------------------------------- identities


def _names(insts: list[Instance]) -> list[str]:
    return list(dict.fromkeys(i.name for i in reversed(insts) if i.name))   # newest first


def link_identities(ctx: Ctx, snap: Snapshot):
    """Match SACAA teams/competitions to Ekta organizations; create the rest."""
    ctx.team_by_org, ctx.comp_by_org = {}, {}
    team_orgs = {o: v for o, v in snap.by_org.items() if v[0].org_type == "team"}
    comp_orgs = {o: v for o, v in snap.by_org.items() if v[0].org_type == "competition"}

    # --- teams: SACAA names/aliases are already in ctx.team_by_key as (circuit, key)
    candidates: dict[tuple[int, str], set[str]] = defaultdict(set)
    for org, insts in team_orgs.items():
        for i in insts:
            candidates[(i.circuit_ids[0], key(i.name))].add(org)
    keys_by_team: dict[int, list[tuple[int, str]]] = defaultdict(list)
    for k, team_id in ctx.team_by_key.items():
        keys_by_team[team_id].append(k)

    for team_id in sorted(ctx.curated_team_ids):
        name = ctx.team_names[team_id]
        circuit_id = ctx.db.execute("SELECT circuit_id FROM team WHERE id = ?", (team_id,)).fetchone()[0]
        same_circuit = {o: v for o, v in team_orgs.items() if v[-1].circuit_ids[0] == circuit_id}
        orgs = _match(ctx, "team", team_id, name, same_circuit,
                      {o for k in keys_by_team[team_id] for o in candidates.get(k, ())})
        if orgs:
            _link_team(ctx, team_id, orgs, snap)

    for org, insts in team_orgs.items():
        if org in ctx.team_by_org:
            continue
        circuit_id = insts[-1].circuit_ids[0]
        name = _free_name(ctx, "team", insts[-1].name or f"Ekta team {org}", circuit_id)
        team_id = ctx.db.execute(
            "INSERT INTO team (name, circuit_id) VALUES (?, ?)", (name, circuit_id)).lastrowid
        ctx.team_names[team_id] = name
        _link_team(ctx, team_id, org, snap)

    # --- competitions
    comp_candidates: dict[str, set[str]] = defaultdict(set)
    for org, insts in comp_orgs.items():
        for i in insts:
            comp_candidates[key(i.name)].add(org)
    for name, (comp_id, _) in list(ctx.competition_by_name.items()):
        found = {o for n in [name, *ctx.competition_aliases.get(comp_id, [])] for o in comp_candidates.get(key(n), ())}
        orgs = _match(ctx, "competition", comp_id, name, comp_orgs, found)
        if orgs:
            _link_competition(ctx, name, comp_id, orgs, snap)

    for org, insts in comp_orgs.items():
        if org in ctx.comp_by_org:
            continue
        name = _free_name(ctx, "competition", insts[-1].name or f"Ekta competition {org}")
        # A competition Ekta marks elevated is a manager's own championship.
        comp_type = "championship" if any(i.elevated for i in insts) else "competition"
        comp_id = ctx.db.execute("INSERT INTO competition (name, type) VALUES (?, ?)", (name, comp_type)).lastrowid
        ctx.competition_by_name[name] = (comp_id, ())
        ctx.competition_keys.setdefault(key(name), name)
        _link_competition(ctx, name, comp_id, org, snap)


def _match(ctx, kind, sacaa_id, name, orgs, found: set[str]) -> str | None:
    """Pick the Ekta org for a SACAA record, honoring a pinned ekta_org_id."""
    file = "data/teams.csv" if kind == "team" else "data/competitions.csv"
    pinned = ctx.ekta_override.get((kind, sacaa_id), "")
    if pinned.lower() == "none":
        return None
    if pinned:
        if pinned not in orgs:
            ctx.issue(file, "warning", "ekta_pinned_missing",
                      f"{name}: ekta_org_id {pinned} is not a {kind} in the Ekta snapshot.")
            return None
        return pinned
    taken = ctx.team_by_org if kind == "team" else ctx.comp_by_org
    found = {o for o in found if o not in taken}
    if len(found) == 1:
        return found.pop()
    if len(found) > 1:
        options = "; ".join(f"{o} ({' / '.join(_names(orgs[o]))})" for o in sorted(found))
        ctx.issue(file, "warning", "ekta_ambiguous",
                  f"{name} matches several Ekta {kind}s; set ekta_org_id to pick one: {options}")
        return None
    # No exact match: suggest close names so the ekta_org_id is easy to fill in.
    all_names = {n: o for o, insts in orgs.items() if o not in taken for n in _names(insts)}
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
    ctx.issue(REF, "warning", "ekta_name_collision",
              f"Ekta {kind} {name!r} has the same name (or alias) as a different SACAA {kind}; "
              f"imported as {name + f' ({n})'!r}. Link them with ekta_org_id if they're the same.")
    return f"{name} ({n})"


def _link_team(ctx, team_id, org, snap):
    ctx.team_by_org[org] = team_id
    ctx.db.execute("UPDATE team SET ekta_org_id = ? WHERE id = ?", (org, team_id))
    # Ekta's names become aliases, so the results files can use them too.
    for i in snap.by_org[org]:
        k = (i.circuit_ids[0], key(i.name))
        if i.name and ctx.team_by_key.setdefault(k, team_id) == team_id:
            ctx.remember_alias(i.name, team_id)


def _link_competition(ctx, name, comp_id, org, snap):
    ctx.comp_by_org[org] = comp_id
    ctx.db.execute("UPDATE competition SET ekta_org_id = ? WHERE id = ?", (org, comp_id))
    _, circuit_ids = ctx.competition_by_name[name]
    ekta_circuits = list(dict.fromkeys(c for i in snap.by_org[org] for c in i.circuit_ids))
    for c in ekta_circuits:
        if c not in circuit_ids:
            ctx.db.execute("INSERT INTO competition_circuit VALUES (?, ?)", (comp_id, c))
    ctx.competition_by_name[name] = (comp_id, tuple(dict.fromkeys([*circuit_ids, *ekta_circuits])))


# ---------------------------------------------------------------- seasons


def link_seasons(ctx: Ctx, snap: Snapshot):
    """Turn Ekta instances into events and team seasons (after the results are loaded)."""
    db = ctx.db
    comp_names = {cid: n for n, (cid, _) in ctx.competition_by_name.items()}
    ctx.event_by_oiid = {}
    for i in snap.instances:
        if i.org_type == "competition":
            comp_id = ctx.comp_by_org.get(i.org_id)
            if comp_id is None:
                continue
            row = db.execute(
                "SELECT id, ekta_oiid FROM event WHERE competition_id = ? AND season_start_year = ?"
                " AND label IS NULL", (comp_id, i.start_year)).fetchone()
            if row and row[1]:
                ctx.issue(REF, "warning", "ekta_duplicate_instance",
                          f"{comp_names[comp_id]} has two Ekta instances for {i.season_text} "
                          f"({row[1]}, {i.oiid}); kept the first.")
                continue
            if row:
                event_id = row[0]
                db.execute("UPDATE event SET ekta_oiid = ? WHERE id = ?", (i.oiid, event_id))
            else:
                event_id = db.execute(
                    "INSERT INTO event (name, competition_id, season, season_start_year, ekta_oiid, data_ref)"
                    " VALUES (?, ?, ?, ?, ?, ?)",
                    (f"{comp_names[comp_id]} {i.season_text}", comp_id, i.season_text, i.start_year,
                     i.oiid, f"ekta {i.oiid}"),
                ).lastrowid
            ctx.event_by_oiid[i.oiid] = event_id
        else:
            team_id = ctx.team_by_org.get(i.org_id)
            if team_id is None:
                continue
            cur = db.execute(
                "INSERT INTO team_season (team_id, season, season_start_year, name, affiliation,"
                " ekta_oiid, source) VALUES (?, ?, ?, ?, ?, ?, 'ekta')"
                " ON CONFLICT (team_id, season_start_year) DO NOTHING",
                (team_id, i.season_text, i.start_year, i.name or None, i.affiliation or None, i.oiid))
            if cur.rowcount == 0:
                ctx.issue(REF, "warning", "ekta_duplicate_instance",
                          f"{ctx.team_names[team_id]} has two Ekta instances for {i.season_text}; "
                          f"kept the first (skipped {i.oiid}).")


# ---------------------------------------------------------------- designations


def apply_designations(ctx: Ctx, snap: Snapshot):
    """Elevated competitions and labels -> designations. Runs after the CSV
    designations, which win if the two disagree."""
    db = ctx.db
    manager_of_ci: dict[str, int] = {}
    for i in snap.instances:
        if i.org_type != "competition" or not i.elevated or i.oiid not in ctx.event_by_oiid:
            continue
        mgrs = [m for m in ctx.elevated_designation if in_term(ctx, m, i.circuit_ids, i.start_year)]
        event_id = ctx.event_by_oiid[i.oiid]
        event_name = db.execute("SELECT name FROM event WHERE id = ?", (event_id,)).fetchone()[0]
        if len(mgrs) != 1:
            ctx.issue(f"ekta {i.oiid}", "warning", "ekta_elevated_no_manager",
                      f"Ekta marks {event_name} as elevated, but "
                      + ("no circuit manager" if not mgrs else "more than one manager")
                      + " with an elevated designation covers that circuit and season "
                      "(see data/circuit_managers.csv and the elevated column of data/designations.csv).")
            continue
        mgr = mgrs[0]
        manager_of_ci[i.oiid] = mgr
        _give(ctx, event_id, event_name, mgr, ctx.elevated_designation[mgr], f"ekta {i.oiid} (elevated)")

    # The reverse check: SACAA says it's the manager's own competition, Ekta says it isn't.
    elevated_oiids = {i.oiid for i in snap.instances if i.elevated}
    for event_name, oiid, mgr in db.execute(
            "SELECT e.name, e.ekta_oiid, cm.abbreviation FROM event_designation ed"
            " JOIN designation d ON d.id = ed.designation_id AND d.elevated = 1"
            " JOIN event e ON e.id = ed.event_id JOIN circuit_manager cm ON cm.id = ed.circuit_manager_id"
            " WHERE e.ekta_oiid IS NOT NULL").fetchall():
        if oiid not in elevated_oiids:
            ctx.issue(f"ekta {oiid}", "warning", "ekta_elevated_mismatch",
                      f"{event_name} has {mgr}'s elevated designation, but Ekta doesn't mark it elevated.")

    for label_id, label in snap.labels.items():
        mgr = manager_of_ci.get(label["owner_ciid"])
        if mgr is None:
            ctx.issue(f"ekta label {label_id}", "warning", "ekta_label_no_manager",
                      f"Ekta label {label['name']!r} belongs to competition instance {label['owner_ciid']}, "
                      "which isn't a linked elevated competition; skipped.")
            continue
        des_id = ctx.designation_ids.get((mgr, key(label["name"])))
        if des_id is None:
            ctx.issue(f"ekta label {label_id}", "warning", "ekta_label_unknown",
                      f"Ekta label {label['name']!r} has no matching {ctx.manager_names[mgr]} designation; "
                      "add it to data/designations.csv to import it.")
            continue
        for i in snap.instances:
            if label_id in i.label_ids and i.oiid in ctx.event_by_oiid:
                event_id = ctx.event_by_oiid[i.oiid]
                event_name = db.execute("SELECT name FROM event WHERE id = ?", (event_id,)).fetchone()[0]
                _give(ctx, event_id, event_name, mgr, des_id, f"ekta label {label_id}")


def _give(ctx, event_id, event_name, mgr, des_id, ref):
    prior = give_designation(ctx, event_id, mgr, des_id, ref)
    if prior and prior[0] != des_id:
        names = dict(ctx.db.execute("SELECT id, name FROM designation WHERE id IN (?, ?)", (des_id, prior[0])))
        ctx.issue(ref, "warning", "ekta_designation_conflict",
                  f"{event_name}: Ekta says {ctx.manager_names[mgr]} {names[des_id]!r}, but "
                  f"{prior[1]} says {names[prior[0]]!r}; kept {names[prior[0]]!r}.")
