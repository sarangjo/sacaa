# Project details

How the archive's data is organized and built. Keep this up to date as the project changes; the [README](README.md) covers getting started.

## Ekta

[Ekta](https://github.com/ekta-app/ekta) is the base for teams, competitions and seasons. The archive's results, awards and history attach to Ekta's records.

1. Export a snapshot. This is read-only, and only public fields are requested (names, seasons, circuits, affiliations, `elevated`, labels); users, contact details and join codes are never fetched:

   ```bash
   EKTA_MONGO_URI="mongodb://..." uv run --extra ekta python -m sacaa.ekta_export
   ```

   This writes `data/ekta/org_instances.csv` and `data/ekta/labels.csv`.
2. Rebuild. When `data/ekta/` exists, the build:
   - matches SACAA teams and competitions to Ekta organizations by any name they've used;
   - creates the Ekta organizations that have no match;
   - turns each Ekta instance into a `team_season` or `event`;
   - gives `elevated` competitions their manager's elevated designation, and turns Ekta labels into designations.
3. Review the `ekta_*` entries in the import report, and the `ekta_links` view. To fix a match, set `ekta_org_id` in `data/teams.csv` or `data/competitions.csv` to the right organization ID, or to `none` for a team or competition that isn't in Ekta.

Seasons: Ekta numbers a season by its spring year (2027 = 2026-27). SACAA's `event` and `team_season` tables have an `ekta_season` column with that number.

## How the data flows

Everything under `data/` is the source of truth; edit those files (in a text editor or a spreadsheet app) and rebuild. `sacaa.db` and `reports/import_report.md` are generated from scratch on every build: never edit them by hand.

### Results: `data/results/`

Each file identifies an event by `competition`, `season` and `label`. `season` is written `2016-17`, or as a bare year read as the spring of a season (`2017` means 2016-17). Leave `label` blank for the usual edition; use e.g. `Non-Bid` for a second edition in the same season.

Every row has two citation columns (see [Sources](#sources)): `source` for the primary source and `secondary_source` for a compilation it was taken from.

- **`events.csv`**: one row per event. Every event used in the other files must be listed here. Columns: `date` (written `YYYY-MM-DD`, e.g. `2016-11-19`; a date outside the season gets a warning), `location` (where it was held; blank for a virtual event), `format` (`in-person`, `virtual` or `hybrid`; blank if unknown, matching Ekta's competition types), `status` (`held` or `cancelled`), `video_url` (full show or playlist), `notes`.
- **`placements.csv`**: one row per placing team, with `placement` as a number. Two teams with the same placement are a tie.
- **`awards.csv`**: one row per award winner:
  - `category` must be in `data/award_categories.csv`. `award_as_printed` is the competition's own wording, if it differs.
  - `people` is `;`-separated. `team`, `song`, `video_url` and `notes` are optional, but each row needs at least a team, people or a song.
  - `whole_team` = `yes` means the award went to the whole team, even though its category usually goes to a person (e.g. an "Outstanding Male Solo" given to the whole team). Such a row needs a `team` and no `people`.
  - A blank `people` on an individual award means the winner's name isn't known.

- **`links.csv`**: extra videos and pages, for the whole event or for one `team`. `kind` is one of: `video`, `alternate`, `part` (with the part number in `notes`), `livestream`, `event page`.

Team names go through `data/teams.csv` (names and aliases); competition names go through `data/competitions.csv` (names and aliases). An unknown team, competition, category or event stops the build with the file and line number, so typos can't quietly create new records.

### Sources

A **primary source** is where a fact was originally published: the competition's video, its results post, a program, the circuit's website. A **secondary source** is a compilation built from primary sources, like the original ASA spreadsheet.

- **`data/sources.csv`** registers sources so many rows can cite them by a short `key`. Columns: `type` (video, social post, website, article, program, spreadsheet, ...), `title`, `url`, `author`, `published`, `notes`. The original spreadsheet is registered as `asa-xlsx`.
- **In any data file**, the `source` and `secondary_source` columns each hold one or more citations, separated by `;`. A citation is:
  - a key from `sources.csv`, or
  - a URL, which is fine for one-off sources.

  Either can be followed by a space and a locator: a timestamp, page or cell. Examples:
  - `anahat-2019-video 1:02:15`
  - `https://www.instagram.com/p/abc123`
  - `asa-xlsx A3!L7`
- **Every converted row** cites `asa-xlsx` plus its original cell as its `secondary_source`. The `source` column starts empty; fill it in as you trace facts back to their primary sources.
- **Coverage:** the import report's "Primary sources" table shows how many records cite one.
- **An unknown key** stops the build.

### Reference data: `data/*.csv`

- **`schools.csv`** lists the schools (universities) by `short_name` (TAMU, UCLA, ...), with an optional full `name`, its `city` and `state`, and the campus `latitude` and `longitude` in decimal degrees (e.g. `30.2849`, `-97.7341`) for the map. The coordinates were filled in from general knowledge of where each campus is, so check any that look off. Give both coordinates or neither. Both `teams.csv` and `competitions.csv` refer to schools by short name, and both point to the same school record, so a school is the same wherever it appears. A school that isn't listed here stops the build.
- **`teams.csv`** has one row per team, with its `school` and every other spelling of its name in `aliases` (separated by `;`). To rename a team, change `name` and add the old name to `aliases`; no results need to change. The optional `ekta_org_id` column pins a match to Ekta.
- **`competitions.csv`** has one row per competition: its `type`, its circuit(s) (several separated by `;`), the `school` it's held at, the `host` organization that puts it on (optional), and any other names in `aliases`. To rename a competition, change `name` and add the old name to `aliases`.
  - `type` is `championship` for a circuit's national championship (All-American Awaaz), and `competition` or blank for everything else. Team records count competition and championship results separately and never add them together (see `team_summary`). It applies to every season of the competition.
  - A championship should also carry its manager's elevated designation (e.g. ASA `Championship`) in `event_designations.csv`. The import report warns when the two disagree: a championship event without the designation (`championship_not_designated`), or the designation on a competition that isn't a championship (`designation_not_championship`).
  - The `sheet` column is only used by the one-off spreadsheet conversion. The optional `ekta_org_id` column pins a match to Ekta.
- **`award_categories.csv`** lists the award categories, each `individual` or `team`.
- **`circuits.csv`** lists the circuits, with each one's Ekta `CircuitType` value in `ekta_circuit`.
- **`circuit_managers.csv`** records which organization managed which circuit, and when. It has one row per manager per circuit per term:
  - Seasons are written as in the results files. A blank `start_season` means the start isn't known; a blank `end_season` means the manager is still active.
  - Rows that share an abbreviation are the same manager, and terms may overlap.
- **`designations.csv`** lists each manager's own designations (e.g. ASA: `Bid`, `Championship`). Designation names only need to be unique within one manager. Mark at most one per manager `elevated` = `yes`: the designation for the manager's own competition, which Ekta flags `elevated`. Ekta labels are matched to designations by name.
- **`event_designations.csv`** has one row per designation given to a specific event, identified the same way as in the results files, with `source` and `secondary_source` columns like the results files:
  - An event can hold designations from several managers, but only one from each. A conflict stops the build.
  - The import report warns about rows whose event isn't in `results/events.csv` or Ekta, and about designations outside the manager's term.
- **`ekta/`** is a snapshot exported from Ekta (see above). Regenerate it by re-exporting; don't edit it by hand.

### Generated

- **`sacaa.db`**: the database, rebuilt on every run.
- **`reports/import_report.md`**: data-quality warnings, each pointing at the file and line to fix. Also available as the `import_issue` table.

### Other

- **`notes/to-verify.md`**: results that look odd and need checking against other sources.
- **The original spreadsheet** (`ASA Competition Results.xlsx`, source key `asa-xlsx`) was converted into `data/results/` by `python -m sacaa.convert_xlsx`. That conversion doesn't run again: it refuses to overwrite the results files, which may have been edited since. Cell comments holding extra videos became `links.csv` rows, and two results typed only into comments (A3 2016-17) became award rows. The Awaazein scratch cells (K12–K15) were left out. Once you're happy with the CSVs, the spreadsheet can be deleted.

## One event's results

The `event_results` view lists everything that happened at an event: its placings in order, then its awards, with the team, the winners' names, the song and any primary sources. In Datasette, click a competition and then a season in the facets above the table (or pick the event from the `event` facet). The URL is shareable, e.g. `/sacaa/event_results?competition=Anahat&season=2019-20`. Use `section` to show only `placement` or `award` rows.

## One team's history

The `team_history` view lists every placing and award a team has won, oldest first. Within a season, events are ordered by date where known, with the championship last. Each row shows the competition, whether it's a `competition` or a `championship`, the result, the winners' names, the song and any primary sources. In Datasette, pick a team from the `team` facet, e.g. `/sacaa/team_history?team=UTD+Dhunki`. Use the `type` and `section` facets to narrow it to championships, or to placings or awards. Awards that don't name a team aren't listed. The totals are in `team_summary`.

## The map

The `map` view has one row per team, and one per competition, placed at its school's coordinates. Datasette draws it as a clustered map (the `datasette-cluster-map` plugin finds the `latitude` and `longitude` columns on its own). Filter or facet on `kind` to see only teams, competitions or championships, or on `circuit` or `state`. Click a pin for its details.

Only records whose school has coordinates are shown. All-American Awaaz moves every year and has no school, so it isn't on the map; mapping it would need coordinates for each event's `location`.

## Data model

`circuit` → `competition` (a `competition` or a `championship`, in one or more circuits via `competition_circuit`) → `event` (one season's edition) → `performance` (a team at an event, with its placement) → `award`, credited to a team and/or `person` through `award_person`.

`team` is a team's lasting identity; `team_season` is the team in one season, with that season's name and affiliation. This mirrors Ekta's organizations and their per-season instances; `ekta_org_id` and `ekta_oiid` hold the matching Ekta IDs.

`circuit_manager` is linked to circuits for a span of seasons through `circuit_manager_term`. Each manager has its own `designation`s, and `event_designation` links events to them, at most one per manager per event. Unlike in Ekta, a manager (e.g. ASA) is its own lasting organization rather than its championship competition; the designation marked `elevated` says which event is its competition each season. The `event_designations` view lists every event with its designations. A competition's `type` and the elevated designation say the same thing in two places: the type drives the separate tallies, and the designation records whose championship it is and links to Ekta. A competition created from Ekta becomes a `championship` if Ekta ever marks it `elevated`.

`link` holds extra videos and pages for an event or a team's set.

`source` is the registry of sources, and `citation` links facts (events, placements, awards, links, designations) to them as `primary` or `secondary`, with an optional locator. The `citations` view lists every citation with a readable description of the fact; `results` and `award_winners` show each row's `primary_sources`.

Every record also has a `data_ref`: the file and line in this repo where it's defined (or `ekta <id>` for records from Ekta). That's where to edit it, as opposed to where the information came from.

`set_song`, `performance_credit` (soloists, choreographers) and `event_role` (judges) exist in the schema but aren't filled yet.
