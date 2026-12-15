"""Parser for the original 'ASA Competition Results.xlsx' spreadsheet.

Only used by sacaa.convert_xlsx, which turned the spreadsheet into data/results/*.csv.
The build itself reads the CSVs; nothing here runs during a normal build.

The spreadsheet has one sheet per competition and one row per season: the top
three teams, then pairs of award columns (a winner column and a TEAM column).
Hyperlinks point to videos, and some cells have comments holding extra videos or,
on empty cells, results that were never typed into the cell.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from .build import Ctx, clean_url, key, lines, squash

PLACEMENTS = {"first": 1, "second": 2, "third": 3}

# (needle in the lowercased header, category name in data/award_categories.csv).
# Order matters: "female solo" contains "male solo", "non-south asian" contains "south asian".
CATEGORY_HEADERS: list[tuple[str, str]] = [
    ("people's choice", "People's Choice"),
    ("story", "Outstanding Story/Theme"),
    ("vocal percussion", "Outstanding Vocal Percussionist"),
    (" vp", "Outstanding Vocal Percussionist"),
    ("visual performance", "Outstanding Visual Performance"),
    ("arrangement", "Outstanding Arrangement"),
    ("non-south asian", "Outstanding Soloist in a Non-South Asian Song"),
    ("non south-asian", "Outstanding Soloist in a Non-South Asian Song"),
    ("non south asian", "Outstanding Soloist in a Non-South Asian Song"),
    ("south asian", "Outstanding Soloist in a South Asian Song"),
    ("south-asian", "Outstanding Soloist in a South Asian Song"),
    ("female solo", "Outstanding Female Solo"),
    ("male solo", "Outstanding Male Solo"),
]

HYPERLINK_RE = re.compile(
    r'^=HYPERLINK\(\s*"((?:[^"]|"")*)"\s*,\s*"((?:[^"]|"")*)"\s*\)$', re.IGNORECASE | re.DOTALL
)
SEASON_RE = re.compile(r"^(\d{4})\s*[-–]\s*(\d{4}|\d{2})\s*(?:\((.*)\))?$")
YEAR_RE = re.compile(r"^(\d{4})\s*(?:\((.*)\))?$")
PERSON_SPLIT_RE = re.compile(r"\s*,\s*and\s+|\s*,\s*|\s+and\s+|\s*&\s*|\s*\+\s*|\s*/\s*")
URL_RE = re.compile(r"(https?://\S+)")


def category_for(header: str) -> str | None:
    h = " " + header.lower()
    for needle, name in CATEGORY_HEADERS:
        if needle in h:
            return name
    return None


# ---------------------------------------------------------------- cells


def read_cell(cell) -> tuple[object, str | None, bool]:
    """Return (value, url, is_junk_formula)."""
    v = cell.value
    url = cell.hyperlink.target if cell.hyperlink else None
    if isinstance(v, str):
        m = HYPERLINK_RE.match(v.strip())
        if m:
            url, v = m.group(1).replace('""', '"'), m.group(2).replace('""', '"')
        elif v.startswith("="):
            return v, None, True
        v = v.replace("\xa0", " ")
        if not v.strip():
            v = None
    return v, clean_url(url), False


def comment_text(cell) -> str | None:
    """A cell comment's text, minus Excel's threaded-comment stub and the
    'Marked as resolved' / 'Re-opened' replies."""
    if not cell.comment:
        return None
    t = re.sub(r"^\[Threaded comment\].*?Comment:\s*", "", cell.comment.text, flags=re.DOTALL)
    t = re.split(r"\n\s*Reply:", t)[0]
    return t.strip() or None


def comment_links(text: str) -> list[tuple[str, str, str]]:
    """'Alternate: URL Alt 2: URL' -> [(label, url, trailing note), ...]."""
    parts = URL_RE.split(text)
    out = []
    for i in range(1, len(parts), 2):
        label = parts[i - 1].strip().rstrip(":").strip()
        trailing = parts[i + 1].strip() if i + 2 >= len(parts) else ""
        out.append((label, parts[i], trailing))
    return out


@dataclass
class Season:
    season: str | None
    start_year: int | None
    label: str | None = None
    inferred: bool = False


def parse_season(v) -> Season | None:
    if isinstance(v, dt.datetime):
        # Excel turned "2005-06" into June 2005.
        if v.month == (v.year + 1) % 100:
            return Season(f"{v.year}-{v.month:02d}", v.year)
        return None
    label = None
    if isinstance(v, (int, float)):
        year = int(v)
    else:
        text = squash(str(v))
        if m := SEASON_RE.match(text):
            start, end = int(m.group(1)), m.group(2)
            end = int(end) % 100
            if end != (start + 1) % 100:
                return None
            return Season(f"{start}-{end:02d}", start, label=m.group(3))
        if not (m := YEAR_RE.match(text)):
            return None
        year, label = int(m.group(1)), m.group(2)
    # A bare year: these competitions are held in the spring, so 2022 -> 2021-22.
    return Season(f"{year - 1}-{year % 100:02d}", year - 1, label=label, inferred=True)


@dataclass
class Winner:
    persons: list[str]
    songs: list[str]
    inline_teams: list[str] | None
    raw: str


def extract_songs(text: str) -> tuple[str, list[str]]:
    songs: list[str] = []

    def take(m):
        songs.append(m.group(1))
        return " "

    text = re.sub(r'"([^"]+)"?', take, text)              # "Song"  (possibly unclosed)
    text = re.sub(r"\(\s*([^()]*?)\s*(?:\)|$)", take, text)  # (Song)
    songs = [squash(s.strip(' "')) for s in songs]
    return text, [s for s in songs if re.search(r"\w", s)]


def parse_winner(ctx: Ctx, text: str) -> Winner:
    rest, songs = extract_songs(text)
    rest = re.sub(r"\s+for\s*$", "", squash(rest)).strip(" ,;:")
    # Connectors left behind once songs are removed: '("A") and ("B")' -> 'and'.
    rest = re.sub(r"^(?:and|&|\+)(?:\s+|$)|\s+(?:and|&|\+)$", "", rest, flags=re.IGNORECASE).strip(" ,;:")
    if not rest:
        return Winner([], songs, None, text)
    if teams := ctx.split_known_teams(rest):
        return Winner([], songs, teams, text)
    inline = None
    if m := re.match(r"^(.*),\s*([^,]+)$", rest):  # noqa: SIM102 -- clearer than one `if` with two walruses
        if teams := ctx.split_known_teams(m.group(2)):
            rest, inline = m.group(1).strip(" ,"), teams
    persons = [p.strip(" .") for p in PERSON_SPLIT_RE.split(rest) if p.strip(" .")]
    return Winner(persons, songs, inline, text)


# ---------------------------------------------------------------- sheets


@dataclass
class Column:
    index: int
    header: str
    role: str                       # season, location, placement, award
    placement: int | None = None
    category: str | None = None
    team_index: int | None = None   # for award columns: the paired TEAM column


def map_columns(header_row, ref_prefix, ctx) -> list[Column]:
    headers = [squash(str(c.value)) if c.value is not None else "" for c in header_row]
    cols: list[Column] = []
    used_as_team: set[int] = set()
    for i, h in enumerate(headers):
        lower = h.lower()
        if i in used_as_team or not h:
            continue
        if lower in ("year", "season"):
            cols.append(Column(i, h, "season"))
        elif lower == "location":
            cols.append(Column(i, h, "location"))
        elif lower in PLACEMENTS:
            cols.append(Column(i, h, "placement", placement=PLACEMENTS[lower]))
        elif lower.endswith(" team"):
            # A TEAM column with no winner column before it: team-only award.
            cols.append(Column(-1, h[:-5].strip(), "award", category=category_for(h), team_index=i))
        elif cat := category_for(h):
            nxt = i + 1
            team_index = None
            if nxt < len(headers) and (headers[nxt].lower().endswith(" team") or not headers[nxt]):
                team_index = nxt
                used_as_team.add(nxt)
            cols.append(Column(i, h, "award", category=cat, team_index=team_index))
        else:
            ctx.issue(f"{ref_prefix}{header_row[i].coordinate}", "warning", "unknown_column",
                      f"Column {h!r} was not recognised and was skipped.")
    return cols


def performance(ctx: Ctx, event_id, team_id, ref, placement=None, label=None, video=None) -> int:
    """The team's performance at the event, made on first mention (the spreadsheet
    lists a team under a placing, an award or a comment)."""
    row = ctx.db.execute(
        "SELECT id, placement, video_url FROM performance WHERE event_id = ? AND team_id = ?",
        (event_id, team_id),
    ).fetchone()
    if row is None:
        return ctx.db.execute(
            "INSERT INTO performance (event_id, team_id, placement, placement_label, video_url,"
            " data_ref) VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, team_id, placement, label, video, ref),
        ).lastrowid
    perf_id, old_placement, old_video = row
    if placement is not None:
        if old_placement is not None and old_placement != placement:
            ctx.issue(ref, "warning", "duplicate_placement",
                      f"{ctx.team_names[team_id]} is listed in two placements at the same event.")
        else:
            ctx.db.execute(
                "UPDATE performance SET placement = ?, placement_label = ?, data_ref = ?"
                " WHERE id = ?", (placement, label, ref, perf_id))
    if video and not old_video:
        ctx.db.execute("UPDATE performance SET video_url = ? WHERE id = ?", (video, perf_id))
    return perf_id


def import_workbook(ctx: Ctx, wb):
    """Each sheet is one competition, named by its name or an alias in data/competitions.csv."""
    for ws in wb.worksheets:
        comp_name = ctx.competition_keys.get(key(ws.title))
        if comp_name is None:
            ctx.issue(f"{ws.title}!A1", "error", "unknown_competition",
                      f"Sheet {ws.title!r} isn't the name or an alias of a competition in "
                      "data/competitions.csv; skipped.")
            continue
        import_sheet(ctx, ws, comp_name)


def import_sheet(ctx: Ctx, ws, comp_name: str):
    db = ctx.db
    ref = lambda cell: f"{ws.title}!{cell.coordinate}"
    comp_id, circuit_ids = ctx.competition_by_name[comp_name]
    ctx.lookup_circuits = list(circuit_ids)
    circuit_id = circuit_ids[0]

    rows = list(ws.iter_rows())
    cols = map_columns(rows[0], f"{ws.title}!", ctx)
    season_col = next((c for c in cols if c.role == "season"), None)
    if season_col is None:
        ctx.issue(f"{ws.title}!A1", "error", "no_season_column", "Sheet has no Year/Season column; skipped.")
        return

    for row in rows[1:]:
        values, from_comment = {}, set()
        for i, cell in enumerate(row):
            v, url, junk = read_cell(cell)
            if junk:
                ctx.issue(ref(cell), "info", "formula_skipped", "Non-hyperlink formula ignored.", v)
                v, url = None, None
            note = comment_text(cell)
            if v is None and note and not URL_RE.search(note):
                v = note                     # a result typed into a comment on an empty cell
                from_comment.add(i)
            values[i] = (v, url, cell)
        if all(v is None for v, _, _ in values.values()):
            continue

        season_cell_value, event_video, season_cell = values[season_col.index]
        if season_cell_value is None:
            content = [f"{c.coordinate}={v!r}" for v, _, c in values.values() if v is not None]
            ctx.issue(ref(row[0]), "warning", "row_without_season",
                      "Row has content but no season; skipped.", "; ".join(content))
            continue
        season = parse_season(season_cell_value)
        if season is None:
            ctx.issue(ref(season_cell), "error", "bad_season",
                      f"Could not read season {season_cell_value!r}; row skipped.", season_cell_value)
            continue
        if season.inferred:
            ctx.issue(ref(season_cell), "info", "season_inferred",
                      f"Bare year {season_cell_value!r} read as season {season.season}.", season_cell_value)

        # The sheet's one location column (venue and city together) is kept whole as the address.
        location = next((values[c.index][0] for c in cols if c.role == "location"), None)
        # Events are identified by competition + season; an edition label in the sheet
        # (e.g. "2022 Non-Bid") is kept in the notes. Designations record the rest.
        name = f"{comp_name} {season.season}"
        event_id = db.execute(
            "INSERT INTO event (name, competition_id, season, season_inferred,"
            " address, livestream, notes, data_ref)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (name, comp_id, season.season, int(season.inferred),
             location, event_video, season.label, ref(season_cell)),
        ).lastrowid

        recorded = 0
        cell_teams: dict[int, list[int]] = {}
        for col in cols:
            if col.role == "placement":
                cell_teams[col.index] = import_placement(ctx, event_id, circuit_id, col, values[col.index], ref)
                recorded += bool(cell_teams[col.index]) or values[col.index][0] is not None
            elif col.role == "award":
                person_val = values[col.index] if col.index >= 0 else (None, None, None)
                team_val = values[col.team_index] if col.team_index is not None else (None, None, None)
                note = ("From a comment on an empty cell in the original spreadsheet."
                        if col.index in from_comment else None)
                recorded += import_award(ctx, event_id, circuit_id, col, person_val, team_val, ref, note)
        if recorded == 0:
            ctx.issue(ref(season_cell), "info", "no_results",
                      f"{name}: no placements or awards recorded.")

        # Comments holding links: alternates, parts, livestreams, per-team videos.
        award_header = {c.index: c.header for c in cols if c.role == "award"}
        award_header.update({c.team_index: c.header for c in cols if c.role == "award" and c.team_index is not None})
        for i, (_, _, cell) in values.items():
            note = comment_text(cell)
            if i in from_comment or not note or not URL_RE.search(note):
                continue
            for label, url, trailing in comment_links(note):
                import_link(ctx, event_id, circuit_id, label, url, trailing,
                            team_ids=cell_teams.get(i, []), award=award_header.get(i), where=ref(cell))


def import_link(ctx, event_id, circuit_id, label, url, trailing, team_ids, award, where):
    lower = label.lower()
    notes = [x for x in (trailing,) if x]
    team_id = team_ids[0] if len(team_ids) == 1 else None
    if lower.startswith("alt"):
        kind = "alternate"
        if lower not in ("alt", "alternate"):
            notes.insert(0, label)
    elif m := re.search(r"part\s*(\d+)", lower):
        kind = "part"
        notes.insert(0, f"Part {m.group(1)}")
    elif "livestream" in lower:
        kind = "livestream"
    elif lower.startswith("event"):
        kind = "event page"
    else:
        kind = "video"
        if label:
            if (t := ctx.resolve_team(label)) is not None:
                team_id = t
            else:
                notes.insert(0, label)
                ctx.issue(where, "warning", "link_unknown_team",
                          f"Comment link label {label!r} isn't a known team; kept it as a note.")
    if award:
        notes.append(award)
    ctx.db.execute(
        "INSERT INTO link (event_id, team_id, kind, url, notes, data_ref) VALUES (?, ?, ?, ?, ?, ?)",
        (event_id, team_id, kind, clean_url(url), "; ".join(notes) or None, where))


def import_placement(ctx, event_id, circuit_id, col, value, ref) -> list[int]:
    text, url, cell = value
    if text is None:
        return []
    text = squash(str(text))
    if text.lower().startswith("cancel"):
        ctx.db.execute("UPDATE event SET status = 'cancelled', notes = ? WHERE id = ?", (text, event_id))
        return []
    teams = ctx.split_known_teams(text) or [text]
    team_ids = []
    for t in teams:
        team_id = ctx.team(t, circuit_id, ref(cell))
        performance(ctx, event_id, team_id, ref(cell), col.placement, None, url)
        team_ids.append(team_id)
    return team_ids


def import_award(ctx, event_id, circuit_id, col, person_val, team_val, ref, note=None) -> int:
    p_text, p_url, p_cell = person_val
    t_text, t_url, t_cell = team_val
    if p_text is None and t_text is None:
        return 0
    cell_ref = ref(p_cell if p_cell is not None else t_cell)
    raw = " | ".join(str(x) for x in (p_text, t_text) if x is not None)
    video = p_url or t_url
    p_lines, t_lines = lines(p_text), lines(t_text)
    winners = [parse_winner(ctx, line) for line in p_lines]
    review = False

    # Pair each winner with its team line.
    pairs: list[tuple[Winner | None, str | None]]
    if len(t_lines) <= 1:
        pairs = [(w, t_lines[0] if t_lines else None) for w in winners] or [(None, t_lines[0])]
    elif len(winners) == len(t_lines):
        pairs = list(zip(winners, t_lines))
    elif len(winners) == 1 and not winners[0].persons and len(winners[0].songs) == len(t_lines):
        # One line listing several songs, one per team.
        w = winners[0]
        pairs = [(Winner([], [s], None, w.raw), t) for s, t in zip(w.songs, t_lines)]
    else:
        review = True
        ctx.issue(cell_ref, "warning", "award_unpaired",
                  f"{col.header}: {len(winners)} winner line(s) but {len(t_lines)} team line(s); "
                  "could not tell who goes with which team.", raw)
        pairs = [(None, t) for t in t_lines]

    for winner, team_line in pairs:
        teams = ctx.split_known_teams(team_line) or [team_line] if team_line else []
        if winner and winner.inline_teams:
            if teams and {ctx.resolve_team(t) for t in teams} != {ctx.resolve_team(t) for t in winner.inline_teams}:
                ctx.issue(cell_ref, "warning", "award_team_conflict",
                          f"{col.header}: team named in the winner cell differs from the TEAM column; "
                          "used the TEAM column.", raw)
                review = True
            teams = teams or winner.inline_teams
        persons = winner.persons if winner else []
        songs = winner.songs if winner else []
        if len(teams) > 1 and persons:
            review = True
            ctx.issue(cell_ref, "warning", "award_people_multiple_teams",
                      f"{col.header}: people listed alongside a tie between teams.", raw)

        for team in teams or [None]:
            team_id = ctx.team(team, circuit_id, cell_ref) if team else None
            perf_id = performance(ctx, event_id, team_id, cell_ref) if team_id else None
            award_id = ctx.db.execute(
                "INSERT INTO award (event_id, category_id, label, team_id, performance_id, song_title,"
                " video_url, raw_text, needs_review, notes, data_ref)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (event_id, ctx.category_ids[col.category], col.header, team_id, perf_id,
                 " / ".join(songs) or None, video, raw if review else (winner.raw if winner else raw),
                 int(review), note, cell_ref),
            ).lastrowid
            for name in persons:
                ctx.db.execute("INSERT OR IGNORE INTO award_person (award_id, person_id) VALUES (?, ?)",
                               (award_id, ctx.person(name)))
    return 1
