# Project details

How the archive's data is organized and built. Keep this up to date as the project changes; the [README](README.md) covers getting started.

## Ekta

[Ekta](https://github.com/ekta-app/ekta) is the base for teams, competitions and seasons. The archive's results, awards and history attach to Ekta's records.

Ekta's data needs cleaning before it can be used: some organizations are duplicated, and some instances are attached to the wrong organization. So it comes in three steps, each its own set of CSVs under `data/ekta/`:

| Step | Where | What it is | Edit it? |
|---|---|---|---|
| Export | `raw/` | Ekta's organization instances, exactly as fetched | No: re-export |
| Fixes | `fixes.csv` | Your corrections to the export | **Yes** |
| Clean | `clean/` | The export with the fixes applied: one row per team, per competition, per competition season | No: generated |

1. **Export a snapshot.** This is read-only. Only public fields are requested: names, seasons, circuits, affiliations, locations and `elevated`; each organization's own contact details (`info.contact`: email, Facebook, Instagram, Twitter, Snapchat, TikTok); team details (gender, colors, logo, website, founded year, music links); competition details (logo, date, venue, format, host, livestream). Long free text (bios and blurbs) is left out for now. Users, memberships, payment and registration details, and join codes are never fetched.

   ```bash
   EKTA_MONGO_URI="mongodb://..." uv run --extra ekta python -m sacaa.ekta_export
   ```

   To export only some circuits, add `--circuit` with Ekta's circuit type (`aCappella`, `bollywood`, `raas`, `bhangra`, `classical`), repeated for several:

   ```bash
   EKTA_MONGO_URI="mongodb://..." uv run --extra ekta python -m sacaa.ekta_export --circuit aCappella
   ```

   A team is included if its circuit matches. A competition is included if any of its circuits matches, and keeps all of them (Mehfil@UCSB stays "A Cappella; Fusion"). Ekta's labels aren't fetched: designations come only from `event_designations.csv`.

   This writes `data/ekta/raw/` and then runs the cleaning step, printing what needs attention.
2. **Fix what's wrong** in `data/ekta/fixes.csv`, then re-run the cleaning step to check (no Ekta access needed):

   ```bash
   uv run python -m sacaa.ekta_clean
   ```

   Each row is one fix, with the columns `action`, `target`, `field`, `value`, `notes`. Targets are Ekta IDs, either an organization ID or an organization instance ID (both appear in the clean files and in the messages).

   | Action | Target | Value | Use it when |
   |---|---|---|---|
   | `merge` | organization | organization to keep | Two organizations are the same team or competition. All the target's instances move to the one you keep. |
   | `move` | instance | organization | An instance is attached to the wrong organization. A value that isn't an existing ID splits the instance off into a new organization. |
   | `drop` | instance or organization | | Test data or junk. |
   | `set` | instance or organization | new value, with the column name in `field` | A field is wrong, e.g. `set,<id>,date,2023-02-18,`. On an organization, it changes every instance. |

   Fixes are applied in that order (merges, then moves, drops, sets). A fix whose target is no longer in the export (because it was fixed in Ekta itself) is reported as `ekta_fix_unused` and otherwise ignored.

   The cleaning step reports:
   - `ekta_possible_duplicate`: organizations of the same type and circuit that share a name, with a ready-to-paste `merge` line. It warns when their seasons overlap, since they may be two different teams.
   - `ekta_similar_names`: near-identical names.
   - `ekta_duplicate_season`: one organization with two instances in the same season. It keeps the newest; `drop` or `move` the other.
   - `ekta_bad_date` and `ekta_date_outside_season`: dates that can't be read or don't fit their season, often a sign of an instance in the wrong season or organization.
3. **Rebuild.** The build re-runs the cleaning step every time, so `clean/` never goes stale. Then it:
   - matches SACAA teams and competitions to Ekta organizations by any name they've used, and creates the Ekta organizations that have no match. A team with no exact match is also linked to an Ekta team at the same school whose name ends with its own, or the reverse, ignoring a trailing "A Cappella": UCB Dil Se and "Dil Se", or Raagapella and "Stanford Raagapella". Each of these is listed as `ekta_matched_by_school` so you can check it. The school comes from Ekta's affiliation: a school's short name, full name or alias in `schools.csv`, or the one school whose full name starts with it ("University of Maryland" → University of Maryland, College Park). Matches are saved in the database (`team.ekta_org_id`, the `ekta_links` view), not in your CSVs; fill in `ekta_org_id` yourself only to fix one;
   - **teams:** compresses each Ekta team's seasons into one `team`, with the details of its latest season (gender, colors, logo, website, founded year, Spotify/YouTube/Apple Music/SoundCloud/Amazon Music links, and contact details: email, Facebook, Instagram, Twitter, Snapchat, TikTok) and its first and last Ekta seasons. Ekta's other names become aliases. Where `teams.csv` already gives a school or founded year, that wins; otherwise the school is filled in when the affiliation matches a school's short name, full name or alias in `schools.csv`. A team's location is its school's (city, state and map position), so Ekta's affiliation, city and state aren't kept. An Ekta team whose affiliation matches no school is reported as `ekta_team_no_school`, with how to fix it: add the school or an alias to `schools.csv`, or set the team's school in `teams.csv`;
   - **competitions:** fills the `host` and `school` where `competitions.csv` leaves them blank, and likewise the `website`, `logo` and contact details, one column at a time, each from the latest season that has it;
   - **events:** turns each competition season into an `event`, filling `date` and `format` where `results/events.csv` leaves them blank, and the `venue` and `address` as a pair: only when `events.csv` gives neither and the event isn't virtual (by `events.csv` or Ekta), so an address never ends up beside some other venue. With no street address, the address is Ekta's city and state. The cleaned `events.csv` has Ekta's `venue` and `address` exactly as they are, with `city`, `state` and `country` beside them, and the `host` only when Ekta's host changes from season to season (a competition that travels: the competition then gets no host of its own, and the report notes it as `ekta_host_varies` with each season's host, so it can be checked; seasons with no host don't count), and setting the season's own `logo` (competitions often have a new one each year). Where both give a date or format and they differ, `events.csv` wins and the report shows `ekta_event_differs`;
   - **championships:** Ekta marks a national championship `elevated`. Being a championship is a property of the competition, so every season of it must be elevated, or none. If an Ekta organization has some of each, something is wrong in Ekta: the export stops before writing anything, and the build stops too, until it's fixed in Ekta (or, for now, with a `set` fix on `elevated` in `fixes.csv`). The cleaned `competitions.csv` gives each competition a `type`: `championship` if it's elevated, otherwise `competition`. A competition that only comes from Ekta gets that type. One that's also in `competitions.csv` must have the same type in both, or the build stops. Set the type there, fix it in Ekta, or, if the match is wrong, set `ekta_org_id`. Ekta doesn't give designations: they come only from `event_designations.csv`.
4. **Review** the `ekta_*` entries in the data report (the matches to confirm in `reports/info.md`, the rest in `reports/issues.md`), and the `ekta_links` view. To fix a match, set `ekta_org_id` in `data/teams.csv` or `data/competitions.csv` to the right organization ID, or to `none` for a team or competition that isn't in Ekta. Problems in Ekta's own data belong in `fixes.csv`.

Seasons: Ekta numbers a season by its spring year (2027 = 2026-27); SACAA writes it `2026-27` everywhere, and converts Ekta's numbers on import. Seasons written this way sort correctly as text.

## How the data flows

Everything under `data/` is the source of truth; edit those files (in a text editor or a spreadsheet app) and rebuild, or add teams and awards with the [editor](#adding-results-in-the-browser). `sacaa.db` and the data report (`reports/info.md` and `reports/issues.md`) are generated from scratch on every build: never edit them by hand. The build copies its result into the existing `sacaa.db`, so a running Datasette shows the new data after a page reload, without a restart.

### Results: `data/results/`

Each file identifies an event by `competition` and `season`: one event per competition per season (except `set_items.csv`, whose rows belong to a team's season: `team` and `season`). `season` is written `2016-17`, or as a bare year read as the spring of a season (`2017` means 2016-17). What kind of event it was (e.g. a non-bid edition) is a designation, recorded in `event_designations.csv`.

Every row has two citation columns (see [Sources](#sources)): `source` for the primary source and `secondary_source` for a compilation it was taken from. `links.csv` has only `secondary_source`: a link's URL is its own source.

Every row also has an `id`, the first column: a whole number, unique within its file. Data refs, the data report and the editor point at a row by its id (`data/results/awards.csv id 41`), so they stay right when rows are added, deleted or sorted. In the database, a performance, award, link, set item or song has its row's id as its own, so its Datasette page (`/sacaa/award/41`) stays the same from build to build. Rows can be in any order. A deleted row leaves a gap in the numbers, which is fine: a new row gets one more than the file's largest id, so a number in the middle is never given out again. `event_designations.csv` and `songs.csv` have ids too. The code is in `sacaa/ids.py`.

- **Adding rows by hand:** leave `id` blank, then number them with:

  ```bash
  uv run python -m sacaa.ids fill
  ```

  The build stops on a blank id, an id that isn't a whole number (`02` isn't), or two rows with the same id. For a copied row, blank the copy's id and run `fill`. The editor numbers the rows it adds itself.
- **Checking for gaps:** the build doesn't care about gaps, but to list them (exits with status 1 if there are any):

  ```bash
  uv run python -m sacaa.ids gaps
  ```

- **`events.csv`**: one row per event. An event used in the other files must be listed here or exist in Ekta: if Ekta has the competition's season, performances, awards and links attach to it with no row needed here. Add a row when the event isn't in Ekta, or to record something Ekta doesn't have (it fills in only what you leave blank). Columns: `date` (written `YYYY-MM-DD`, e.g. `2016-11-19`; a date outside the season gets a warning), `venue` and `address` (where it was held: the venue's name, e.g. `Herbst Theatre`, and its address, e.g. `401 Van Ness Ave, San Francisco, CA 94102`, or just the city when that's all that's known; both blank for a virtual event, and a virtual event with either is reported as `virtual_with_location`), `school` and `host` (only for a season that isn't held at the competition's usual school or by its usual host: a competition that travels, or a one-off move; see below), `format` (`in-person`, `virtual` or `hybrid`; blank if unknown, matching Ekta's competition types), `status` (`held` or `cancelled`), `no_placings` and `no_awards` (`yes` when the event gave none, e.g. a showcase, or one that only gave awards; blank otherwise, including when they just aren't known yet, so a blank stays a gap to fill: a placement in `performances.csv` or an award in `awards.csv` for an event marked this way stops the build, as do either on a cancelled event), `livestream` (the whole show, live or recorded: one link, which the teams' `timestamp`s in `performances.csv` point into), `playlist` (a playlist of the teams' sets, one link), `teams_source`, `lineup_source`, `placings_source` and `awards_source` (see "An event's results sources" below), `notes`. Any other event videos go in `links.csv` with the team left blank: another day's livestream as a `livestream`, another recording of the show as an `alternate`. A YouTube playlist in `livestream`, or a single YouTube video in `playlist`, stops the build, as does an old `video_url` column. Ekta has a livestream field too, but it's empty, so it isn't read.
- **`performances.csv`**: one row per team that competed at an event (it was called `placements.csv`). `placement` is a number for a team that placed (two teams with the same placement are a tie), or blank for a team that competed but didn't place. `show_order` is the team's slot in the running order (1 = first on stage), or blank if it isn't known; it can skip numbers (an exhibition act's slot, or slots not known yet), but two teams at one event can't share a slot. An event with show order for only some of its teams is noted in the report (`show_order_partial`). `title` is the set's name or theme, if it had one (e.g. `Kahaani`), and is optional; `set` says which of the team's sets that season it performed, when it had more than one (see `set_items.csv` below): blank for its main set, a set's label, or `none` for a performance with none of its recorded sets; it shows under the team on the event's page and under the competition on the team's page, and is in the `event_results` and `team_history` views. `video_url` is the set's main video, and holds one link: any other videos go in `links.csv` (the build stops on a second link here, or on a value that isn't a link). `timestamp` is where the set starts in the event's livestream (`events.csv`), written `1:02:15` or `12:05`; the build stops on any other form, or on a timestamp for an event with no livestream. The build turns it into a link to the livestream at that time (`livestream_url`; a YouTube link starts there, other sites from the beginning), shown with the set's videos as "Livestream at 1:02:15". A team can only be listed once per event. Every team at an event that won an award or has a link must have a row here (the build stops otherwise), so this file is the full record of who competed.
- **`awards.csv`**: one row per award winner:
  - `team` is required, and the team needs a `performances.csv` row for the event (with a blank placement if it didn't place). In the database an award belongs to that performance, which gives it its event, team and video.
  - `category` must be in `data/award_categories.csv`.
  - `people` is `;`-separated. `song` and `notes` are optional.
  - `song` is linked to the piece of the team's set that has it (`award.set_item_id`; see `set_items.csv` below): the set the performance performed, and the piece in it with every song the award names (a mashup is written `Alive x Maahi Ve` or `Channa Mereya/Kabira`), by title or alias, or with the piece's own title. An award whose song isn't in that set, is in two of its pieces, or whose performance has no set, is noted in the report (`award_song_unlinked`) and left unlinked. `python -m sacaa.sets_from_awards` adds the pieces awards name (below).
  - There's no video column: the team's video goes on its `performances.csv` row, and any more in `links.csv`. A video of the award being announced is a source: cite it in `source`, with a timestamp.
  - `whole_team` = `yes` means the award went to the whole team, even though its category usually goes to a person (e.g. an "Outstanding Male Solo" given to the whole team). Such a row has no `people`, and a `team` category (e.g. "Outstanding Arrangement") never has `whole_team` set, since it already goes to the whole team.
  - A person whose awards are for different teams is flagged in the data report: a warning (`person_awards_two_teams_one_event`) when it happens at one event, which is almost certainly a wrong team or two people with the same name, and a note (`person_awards_several_teams`) when it's across events, which is fine if they moved or sang with more than one team.
  - A blank `people` on an individual award means the winner's name isn't known.

- **An event's results sources:** four columns of `events.csv`, each holding exactly one source for one part of the event's results, for the whole event:
  - `teams_source`: the list of the teams that competed (an announcement of the competing teams);
  - `lineup_source`: the line-up, the order the teams performed in (`show_order`);
  - `placings_source`: the placings;
  - `awards_source`: the awards.

  Each is written like a citation (see [Sources](#sources)): a key from `sources.csv` or a URL, optionally followed by a space and a locator, e.g. `https://youtu.be/live 2:41:10` for the results announced in the livestream. It's a primary source, and it backs that part for every performance or award at the event: `placings_source` is a source for every performance's `placement` there, `lineup_source` for every `show_order`, `teams_source` for every performance's team, and `awards_source` for every award row. A source for just one performance (a team's own post about its placing) goes in that performance's `source` in `performances.csv`, and the event's other sources (for its date, venue and so on) in its own `source` and `secondary_source`. The build stops for more than one source in a column (a `;`), for `[columns]` (the column already says what it backs), for any of them on a cancelled event, and for `placings_source` on an event marked `no_placings` or `awards_source` on one marked `no_awards`. One given before that part of the results is recorded (a `placings_source` with no placings yet) is reported as `event_link_without_results`, a reminder to add them from it. `reports/issues.md` lists the events with results but a missing source: `teams_source` once any team is in, `lineup_source` once any show order is, `placings_source` once any placing is, `awards_source` once any award is.
- **`links.csv`**: extra videos and pages, for the whole event or for one `team`. `kind` is one of: `video`, `alternate`, `part` (with the part number in `notes`), `livestream`, `event page`. A page that backs up a fact isn't a link: cite it in the `source` or `secondary_source` column of the row it backs (in `events.csv` for the whole event). A `source` row here stops the build. A team's link belongs to its performance at that event (the team needs a `performances.csv` row), so a performance can have any number of videos: its main `video_url` in `performances.csv`, its set in the event's livestream (its `timestamp`), then one `links.csv` row for each other video (an alternate angle, each part of a multi-part upload). The `performance_videos` view lists them together, the links in order of their ids (normally the order they were added). An event's main video is its `livestream` in `events.csv`. The build holds these to one shape:
  - `kind` must be one of `alternate`, `part`, `video`, `livestream`, `event page`, and `url` holds one link.
  - A video is listed once per performance (or event): a link that repeats the main video, or another link, stops the build. The same YouTube video written two ways (`youtu.be/x`, `youtube.com/watch?v=x&t=30`) counts as one.
  - An `alternate` needs the main video it's an alternate of (for the whole event: its `livestream`).
  - An event's `livestream` goes in `events.csv`; a `livestream` row here with the team blank is for another one (a second day's), so it stops the build for an event that has none there yet. The event's `playlist` counts as listed too.
  - A video in parts has no main video: leave `video_url` (or the event's `livestream`) blank and list every part as a `part` row, with `Part 1`, `Part 2`, ... in `notes`, in order. A `part` for a performance that has a `video_url` stops the build.
  - Editing a team's links in the editor (below) keeps to this too.
- **`set_items.csv`**: the teams' sets, piece by piece. A team usually performs the same set at every competition in a season, so a set belongs to the team's season, not to one performance: it's entered once, and every performance by the team that season performs it. Each row is one piece: an arrangement of one or more songs, or an intro or skit with a title and no songs. Columns: `team`, `season`, `set` (blank for the team's main set; a label such as `Spring` for another), `position` (its place in the set, 1 = first, unique within the set; blank when it isn't known, as for a piece known only from an award; such pieces are listed after the numbered ones, unnumbered), `title` (a name of its own: a mashup's title, `Intro`; needed when there are no songs), `songs` (separated by `;`, in the order they're sung, each written as in `songs.csv` below), `arrangers` (people, separated by `;`), `notes`, `source` and `secondary_source` (where the set list comes from, usually the performance's video).
  - The team must have a performance in `performances.csv` that season (the build stops otherwise), and is found among the teams that performed that season, by name or alias.
  - A team that changed its set during the season has one set per version: copy the rows, give them a label in `set`, and edit them, rather than writing down only the differences. A performance performs the team's main (unlabelled) set, or its only set if that one has a label, unless its `set` column in `performances.csv` names another. A team with only labelled sets, more than one of them, needs every performance's `set` filled in (the build stops otherwise), and a label that isn't one of the team's sets that season stops the build. A labelled set that no performance names is reported as `set_unused`. A difference too small for its own set ("cut the intro for time") goes in the performance's `notes`.
  - A song that isn't in `songs.csv` stops the build, as an unknown team does, so a typo can't make a second copy of a song.
  - **Filling sets in from awards:** an award with a song (a solo, an arrangement) means the team sang it that season. `uv run python -m sacaa.sets_from_awards` shows the pieces and songs this implies that aren't recorded yet, and `--write` adds them (pieces to the team's main set, with a blank position, the awards' sources, and an Outstanding Arrangement award's people as arrangers; songs to `songs.csv`, title only) and rebuilds. An award's song can be a mashup (`Alive x Maahi Ve`, `Channa Mereya/Kabira`); awards naming the same piece in one season (at two competitions, in another order, or a solo naming one of a mashup's songs) make one piece. An award whose songs are all in one of the team's pieces that season adds nothing, so it can be run again after adding awards. One that only partly matches a piece there, or a team whose only sets that season are labelled, is listed to check by hand, as are new titles that look like another spelling of a song (`Silsila Ye Chahat Ka`, `Silsila Ye Chaahat`): to merge two, delete one from `songs.csv` and add its title to the other's `aliases`.
  - The `set_lists` view lists every piece in order with its songs, arrangers, the events where its set was performed and the awards linked to it; `song_arrangements` has one row per song in a piece (every arrangement of every song). The code is in `sacaa/sets.py`.

Team names go through `data/teams.csv` (names and aliases); competition names go through `data/competitions.csv` (names and aliases). An unknown team, competition, category or event stops the build with the file and the row's id (or line number, in files without ids), so typos can't quietly create new records.

### Sources

A **primary source** is where a fact was originally published: the competition's video, its results post, a program, the circuit's website. A **secondary source** is a compilation built from primary sources, like the original ASA spreadsheet.

- **`data/sources.csv`** registers sources so many rows can cite them by a short `key`. Columns: `type` (video, social post, website, article, program, spreadsheet, ...), `title`, `url`, `author`, `published`, `notes`. The original spreadsheet is registered as `asa-xlsx`.
- **When a source was retrieved:** pages change and disappear, so it helps to know when a source said what it's cited for.
  - **`retrieved` in `sources.csv`** is the day you looked at it, written `YYYY-MM-DD` (e.g. `2026-11-14`; anything else stops the build). Fill it in for a source that changes, like a live spreadsheet.
  - **Every other source with a URL**, including a URL cited straight in a data row, gets `first_committed`: the day its URL was first committed to a data file. You nearly always look at a page the day you cite it, so this stands in for the retrieved date with no typing. The build reads it from git history in one `git log` over `data/` (leaving out `data/ekta/`, which only Ekta's export writes). It counts the URL's first appearance in any column, so a video added as a `video_url` and later cited as a source keeps its first day. A URL that isn't committed yet has no date until it is. A build from a folder that isn't in git, like the test fixtures, gives no dates.
  - **The site** shows "retrieved" with `retrieved`, else `first_committed`.
- **In any data file**, the `source` and `secondary_source` columns each hold one or more citations, separated by `;`. A citation is:
  - a key from `sources.csv`, or
  - a URL, which is fine for one-off sources.

  Either can be followed by a space and a locator: a timestamp, page or cell. Examples:
  - `anahat-2019-video 1:02:15`
  - `https://www.instagram.com/p/abc123`
  - `asa-xlsx A3!L7`
- **What a citation backs:** a citation with nothing more backs the whole row. One that backs only some of the row's facts ends with those columns, in square brackets, separated by commas:
  - `results-post [placement]`: the results post gives the placement; the show order and the rest come from elsewhere.
  - `https://youtu.be/abc 1:02:15 [show_order, video_url]`: the livestream gives the slot and the video.
  - `program-pdf p. 2 [date, venue, address]` in `events.csv`: the program gives the date and venue.

  The names are the file's own column names (any but `id`, `notes`, `source` and `secondary_source`), written exactly: `[venue]` doesn't also cover `address`. A name that isn't one of them, or empty brackets, stops the build, with the list of names that file allows. Something the build works out from a column, like a performance's place in the livestream from its `timestamp`, is backed by citing that column. A source can back a column that's blank in the row (a results post that shows a team didn't place); it has no footnote on the site, since there's no fact to put it by.
- **Every converted row** cites `asa-xlsx` plus its original cell as its `secondary_source`. The `source` column starts empty; fill it in as you trace facts back to their primary sources.
- **Coverage:** the "Primary sources" table in `reports/info.md` shows how many records cite one, and "Sources by fact" how many of the teams that competed, show orders, placements, awards, event dates and event venues a primary source backs (the event's results source for that part, a citation naming the column, or one for the whole row). `reports/issues.md` lists the events missing a results source.
- **An unknown key** stops the build.

### Reference data: `data/*.csv`

- **`schools.csv`** lists the schools (universities) by `short_name` (TAMU, UCLA, ...), with an optional full `name`, other names in `aliases` (separated by `;`, e.g. UCI: `UC Irvine`), its `city` and `state`, and the campus `latitude` and `longitude` in decimal degrees (e.g. `30.2849`, `-97.7341`) for the map. The coordinates were filled in from general knowledge of where each campus is, so check any that look off. Give both coordinates or neither. An alias works anywhere a short name does, and Ekta affiliations are matched against aliases too, so one alias covers every team that spells the school that way. Both `teams.csv` and `competitions.csv` refer to schools by short name, and both point to the same school record, so a school is the same wherever it appears. A school that isn't listed here stops the build. A team's or competition's location comes only from its school: there's no city or state of its own. A team in `teams.csv` with no school has no location, and is reported as `team_no_school`.
- **`venues.csv`** gives the map a position for the venues championships are held at (a championship has no school of its own to place it by). One row per venue: its `name`, other spellings of it in `aliases` (separated by `;`, e.g. `The Englert Theatre; Englert Theater`), its `latitude` and `longitude` (both or neither), and `notes` (the street address, for checking). An event is linked to a venue when its `venue` (from `results/events.csv` or Ekta) matches the venue's name or one of its aliases, ignoring case and punctuation; there's no city, so if two different venues ever share a name, the build needs a way to tell them apart. A name or alias that's already used by another row stops the build. A venue that no event's venue matches is noted as `venue_unused` (usually a spelling that needs adding to `aliases`). The coordinates were filled in from general knowledge of where each venue is, so check any that look off. The data report lists held, non-virtual championship editions that have no mapped venue, and why ("Championship editions without a mapped venue").
- **`teams.csv`** has one row per team, with its `circuit` (a name from `circuits.csv`, e.g. `A Cappella` or `Classical`; required), its `school` and every other spelling of its name in `aliases` (separated by `;`). A team is in one circuit, and results only find a team in their competition's circuit(s): naming an a cappella team at a classical competition stops the build as an unknown team. Names and aliases only need to be unique within a circuit, so a school's a cappella and classical teams can share a name (a name or alias used twice in one circuit stops the build). To rename a team, change `name` and add the old name to `aliases`; no results need to change. The optional `ekta_org_id` column pins a match to Ekta.
- **`competitions.csv`** has one row per competition: its `type`, its circuit(s) (several separated by `;`), the `school` it's held at, the `host` organization that puts it on (optional), and any other names in `aliases`. To rename a competition, change `name` and add the old name to `aliases`.
  - **A competition held somewhere new each year** (or a season held away from the usual school): leave `school` (and `host`) blank here and give each season's `school` (a short name from `schools.csv`; an unknown one stops the build) and `host` in `results/events.csv`. A season that leaves them blank takes the competition's. The `event_host` view gives every event's school and host, saying where each came from (`event` or `competition`). An events.csv school or host that's the same as the competition's is noted as `event_same_as_competition`, since it can be left blank. The site says a competition with no school of its own, whose events have one, is hosted by a different school each year, and the map places it at the school of its latest event that has one. The data report lists held events that have no school either way ("Events with no school", shown only when there are any), except championships, which the map places by their venue instead (see `venues.csv`).
  - `type` is `championship` for a circuit's national championship (All-American Awaaz), and `competition` or blank for everything else. Team records count competition and championship results separately and never add them together (see `team_summary`). It applies to every season of the competition.
  - The optional `ekta_org_id` column pins a match to Ekta.
  - The optional profile columns `website`, `logo` (an image URL), `email`, `facebook`, `instagram`, `twitter`, `snapchat` and `tiktok` (leave out any you don't use) are shown on the competition's page. A social column takes a handle (`anahat`, `@anahat`) or a full link. Each one you fill in wins over Ekta's; Ekta fills in only the ones left blank. To hide a wrong website or contact detail from Ekta, write `none`.
- **`award_categories.csv`** lists the award categories, each `individual` or `team`.
- **`songs.csv`** has one row per original song, however many teams arrange it. Only `title` is required, so a song can start as just its name. The other columns: `aliases` (other spellings of the title, separated by `;`, e.g. `Tujhe Dekha Toh` for `Tujhe Dekha To`), `artists` (who performed it: singers or a band) and `composers` (who wrote the music, e.g. a film's music director), each separated by `;`, `from` (the film or album it's from), `language`, `year` (four digits), `url` (one link to the original), `musicbrainz` (the MusicBrainz id of its original recording; see below), `notes`. `set_items.csv` names a song by its title or an alias, ignoring case and punctuation. When two songs share a title, say who it's by in brackets: `Kabira (Pritam)` picks the one whose artists or composers include Pritam; the bare title stops the build. Two rows with the same title and the same artists and composers stop the build. The report lists songs with neither artists nor composers ("Songs with no artist").
  - **MusicBrainz:** [MusicBrainz](https://musicbrainz.org) is an open music encyclopedia. A song is matched to its original recording there by hand, by putting the recording's id in `musicbrainz` (a malformed id, or one recording on two songs, stops the build); the song's page links to it. `uv run python -m sacaa.musicbrainz search` looks up the songs with no match by title (and artists, if any) and writes the best few recordings for each to `reports/musicbrainz.md`, with their ids, artists, first release and year (`--song 12` for one song, `--limit 20` for the first 20). `uv run python -m sacaa.musicbrainz fill` then shows what the matched recordings would fill in: blank `artists` (the recording's artist credit), `composers` (the composers of the work it records), `from` (the release it first came out on) and `year`; `--write` writes them to `songs.csv`. It never changes a filled-in column. It makes at most one request a second, and sends only song titles and artists; set `MUSICBRAINZ_CONTACT` (an email address or URL) to include a way to reach you in its User-Agent, as MusicBrainz asks. The code is in `sacaa/musicbrainz.py`.
- **`circuits.csv`** lists the circuits, with each one's Ekta `CircuitType` value in `ekta_circuit`.
- **`circuit_managers.csv`** records which organization managed which circuit, and when. It has one row per manager per circuit per term:
  - Seasons are written as in the results files. A blank `start_season` means the start isn't known; a blank `end_season` means the manager is still active.
  - Rows that share an abbreviation are the same manager, and terms may overlap.
- **`designations.csv`** lists each manager's own designations (e.g. ASA: `A3 Bid Competition`). Designation names only need to be unique within one manager. Being a national championship isn't a designation: it's the competition's `type`.
- **`event_designations.csv`** has one row per designation given to a specific event, identified the same way as in the results files, with `source` and `secondary_source` columns like the results files:
  - An event can hold designations from several managers, but only one from each. A conflict stops the build.
  - The data report warns about rows whose event isn't in `results/events.csv` or Ekta, and about designations outside the manager's term.
- **`ekta/`** is a snapshot exported from Ekta (see above). Regenerate it by re-exporting; don't edit it by hand.

### Generated

- **`sacaa.db`**: the database, rebuilt on every run. A failed build leaves the previous one as it was.
- **The data report**, in two files (`--reports` picks another folder):
  - **`reports/info.md`**, for information: how many rows each main table has, the Ekta matches to confirm (`ekta_matched_by_school`: usually right, but worth a look), how many records cite a primary source, and how many key facts (teams that competed, show orders, placements, awards, event dates and venues) one backs.
  - **`reports/issues.md`**, what to check or fix: every other entry in the `import_issue` table, grouped by kind, each pointing at the file and row to fix (by id in the files that have ids, otherwise by line); then the gaps to fill: events with no results or no date (cancelled events aren't listed), each with where it's defined (its `events.csv` row, or "Ekta only" for an event that needs a row added), events with teams but no awards (except those marked `no_awards`), events with no school (only when there are any), championship editions without a mapped venue, songs with no artist, and the events with a full line-up (teams beyond the placings) where at least one team has no show order, with how many teams have one, and the events with results but a missing results source (`teams_source`, `lineup_source`, `placings_source` or `awards_source`), naming which.

  Only events that have already happened are listed as having no results: those dated before today, and undated ones in an earlier season (a season runs from July to June). Events still to come aren't listed until their date has passed.

  One of the checks is `placeholder_value`: a cell in any CSV the build reads, ours or Ekta's cleaned files (`data/ekta/clean/`), that holds a stand-in for "nothing": `NA`, `N/A`, `none`, `null`, `-`, `TBD`, `TBA`, `?`, `unknown` or `x` (any capitalization). Leave such a cell blank instead. For Ekta's data, the message gives the line to add to `data/ekta/fixes.csv` to blank it (`set,<id>,<column>,,`), or correct it in Ekta. `ekta_org_id` = `none` in `teams.csv` and `competitions.csv` is meant (not in Ekta) and isn't reported. The archive's pages don't turn these values into links.

### Other

- **`notes/to-verify.md`**: results that look odd and need checking against other sources.
- **`notes/ideas.md`**: features we might add later.
- **The original spreadsheet** (`ASA Competition Results.xlsx`, source key `asa-xlsx`) was converted into `data/results/` by `python -m sacaa.convert_xlsx`. That conversion doesn't run again: it refuses to overwrite the results files, which may have been edited since. Each sheet is read as the competition whose name or alias is the sheet's name (e.g. the `A3` sheet is All-American Awaaz), and each season's location became `events.csv`'s `location`, later split by hand into `venue` and `address`. Cell comments holding extra videos became `links.csv` rows, and two results typed only into comments (A3 2016-17) became award rows. Awards later lost their `video_url` column: each video was moved to the team's performance (a second recording became an `alternate` link; a dead link went into the award's notes), and every awarded team was given a `performances.csv` row. The Awaazein scratch cells (K12–K15) were left out. Once you're happy with the CSVs, the spreadsheet can be deleted.

## Adding results in the browser

A small editor runs inside Datasette for adding teams (placed or not) and awards one row at a time, and for editing or deleting the ones already recorded. Start Datasette with the editor plugin:

```bash
uv run datasette sacaa.db -m metadata.yml --plugins-dir plugins
```

then open http://localhost:8001/-/add-results (it's also in Datasette's menu, top right).

- **An event's videos and results sources:** the top of an event's page has boxes for its `livestream` and `playlist` (each with a link to open it) and for its four results sources (teams that competed, line-up, placings, awards), filled in with what's there. **Save videos and sources** writes them to the event's row in `data/results/events.csv` (keeping the rest of the row; a YouTube link loses its `si=` share id) and rebuilds. An event that's only in Ekta gets a row. Something the build refuses (a YouTube playlist as the livestream, a single video as the playlist, two sources in one box, an unknown key) is shown above the boxes, with what you typed kept in them, and the file is put back. Another day's livestream or another recording of the show still goes in `links.csv`.
- **The start page** lists the events with no results and the events with teams but no awards (the same lists as `reports/issues.md`). An event marked `no_placings` or `no_awards` says so on its page, which also notes that its places stay blank and that it takes no awards. Any other event can be picked by name.
- **An event's page** shows what's recorded so far (each team's main video, then its other videos by kind, e.g. `video, alternate`; a video in parts shows as `Part 1, Part 2, ...`), a form for a team and a form for an award. Fill in the boxes and press Enter (or the button) to add the row:
  - the row is added to the end of `data/results/performances.csv` or `awards.csv`, with the next id and the event's competition and season filled in;
  - the database is rebuilt;
  - the page reloads showing the new row.
- **Typing is kept short:**
  - team names autocomplete from the teams in the event's circuit(s) and their aliases (the aliases results have already used); an award's team is picked from the teams already added to the event, so add the team first;
  - the next place number is filled in; leave it blank for a team that didn't place, and it stays blank for the next row, so a line-up can be typed one team after another;
  - once any team at the event has a show order, the next slot is filled in too, so a running order can be typed one team after another; until then it's left blank. "Recorded so far" lists teams with a slot first, in running order, then the rest by placing, with awards last;
  - `source` and `secondary_source` carry over from the row you just added. They take a citation's columns in brackets too (`results-post [placement]`; see [Sources](#sources)).
  - **Title or theme** is the set's name, if it had one; it's optional, and "Recorded so far" shows it after the team in brackets.
  - **Livestream time** is the set's `timestamp` in the event's livestream (e.g. `1:02:15`). The event's livestream and playlist are in the boxes at the top of the page, and "Recorded so far" lists the set as `livestream at 1:02:15` with its other videos. A time for an event with no livestream is rejected, with nothing written: add the livestream at the top first.
  - **A team's videos:** the Video URL box takes the main video only. Each other video goes in the "Other videos and links" box below it, one per row, with its kind (`alternate` by default, or `part`, `video`, `livestream`) and optional notes. For a video in parts, leave the Video URL blank and add every part as a `part` row (`Part 1`, `Part 2`, ... in notes); a Video URL with parts is refused. **Add another link** adds a row. Rows left empty are skipped. The links are added to the end of `data/results/links.csv` along with the team's row.
  - **Whole team** only shows for an individual category (e.g. Outstanding Male Solo); a team category already goes to the whole team, so the box is hidden for one.
  - YouTube's `?si=...` share tracking is dropped from any link you paste (`https://youtu.be/abc?si=xyz` is saved as `https://youtu.be/abc`); other parameters, like `t=` for a timestamp, are kept.
- **A team that isn't known yet** (no team in the event's circuit(s) has that name or alias) opens a **New team** page instead of an error, so a circuit can be filled in event by event from a clean slate. It keeps everything typed for the performance, and offers:
  - **Similar teams** already in the circuit (a close spelling, or a name that contains it), in case it's a typo or another name for one of them: pick one to add the performance for that team instead. To keep the spelling you typed, add it to that team's `aliases` afterwards.
  - **Create team and add it:** fill in the team's name (the one you typed, to start with), its circuit (fixed when the competition has one; picked from the competition's circuits when it has several), its school (a short name or alias from `schools.csv`, which autocompletes; add a new school there first, or leave it blank) and any aliases. The team is inserted into `data/teams.csv` where it sorts by name (ignoring case), the performance is added, and the database is rebuilt once. If the build rejects either (an unknown school, a name or alias another team in the circuit already has), neither file changes and the error is shown on the page.
  - **Back** adds nothing and returns to the event with what you typed.

  Undo after creating a team removes the team from `teams.csv` along with the performance, unless the team has other performances by then. Other details of a team (`ekta_org_id`, more aliases) are edited in `teams.csv` by hand.
- **Set** (on the team form) says which of the team's sets that season it performed: blank for its main set, a set's label, or `none` (see `set_items.csv` above).
- **Set list** (next to each team in the "Recorded so far" table) opens the team's sets for the season, at `/-/add-results/set?team=<team>&season=<season>`. A set belongs to the team's season, so the page is the same from every event the team went to that season. It lists the team's performances that season and which set each performed, then each set's pieces in order, with **Edit** and **Delete** next to each, and a form for a piece:
  - **Set** is blank for the main set, or a label (`Spring`) for another; the labels already used are suggested. **Position** is filled in with the next one after that set's last piece. **Title** is for a piece with a name of its own, or one with no songs (an intro, a skit).
  - **Songs** has one box per song, in the order they're sung, suggesting the songs in `songs.csv` by title (a title two songs share is offered with who each is by, as `Kabira (Pritam)`); **Add another song** adds a box. A box can also hold several songs separated by `;`.
  - **New songs:** a song that isn't in `songs.csv` is caught before anything is written. The form comes back with a box for each new song (its title, artists, composers, film or album, language, year, and a link to the original; only the title is needed), and saving adds them to `songs.csv` with the piece, in one rebuild. If the build rejects the piece, the new songs are taken out again too.
  - **Arrangers**, **notes**, **source** and **secondary source** are as in the file. The set, source and secondary source carry over to the next piece.
  - A piece is added to `data/results/set_items.csv` with the next id, and saving an edit rewrites only its line, as for teams and awards. Deleting a piece leaves its songs in `songs.csv`. There's no undo; `git diff data/` shows what changed.
  - Other details of a song (`aliases`, more artists) are edited in `songs.csv` by hand.
- **A row the build rejects** (a team placed twice, a bad source key) is taken back out of the CSV. The error appears above the form, with what you typed still in it.
- **New warnings** caused by the row (e.g. an individual award with no name) are shown at the top of the page.
- **Undo** removes the row you just added, found by its id (so it works even after other rows were added), along with any links added with it.
- **A file open in LibreOffice** (it has a `.~lock.<name>#` file beside it) is never written: the editor says so and changes nothing, since saving the file in LibreOffice afterwards would undo the editor's change. Close it there and try again.
- **Edit** (next to each team and award in the "Recorded so far" table) opens that row in a form:
  - **Save** rewrites only that line of the CSV (every other line keeps its exact text) and rebuilds. If the build rejects the change, the file is put back and the error is shown.
  - A team's form also lists its links, which can be changed the same way. Clear a link's URL to remove it, or fill in the empty row (or **Add another link**) to add one. Only the links you changed are rewritten.
  - Changing a team's name on a performance also changes it on that performance's awards and links, so they stay with it. The page says how many there are, and the message after saving lists the rows changed.
  - **Delete** removes the row; no other row's id changes. Deleting a team deletes its links too; a team with awards at the event can't be deleted until those are.
  - If the row (or one of its links) changed after the page was loaded (another edit, or the file edited by hand), nothing is saved: reload and make the change again.
  - There's no undo for an edit or a delete; `git diff data/` shows what changed.

To add or change events, an event's livestream and playlist, or its own links (another livestream, event pages), or to move a row to another event, edit the CSVs by hand. The editor writes to `data/`, so only use it locally: don't pass `--plugins-dir plugins` to a public Datasette (the public site below leaves it out). The code is in `sacaa/editor.py`, its pages in `sacaa/templates/`, and `plugins/sacaa_editor.py` loads it into Datasette.

`plugins/` also holds `sacaa_links.py`, which only changes how cells look. On its own, Datasette links a cell only when the whole value is one URL, so a note or a source that mentions a link or two showed as plain text. The plugin keeps the text as written and makes each URL in it a link. It writes nothing, so unlike the editor it's safe on a public server; the public site gets it and `sacaa_web.py` (the archive's pages, below), nothing else.

## The archive's pages

Besides Datasette's tables, the site has its own pages for readers, at the top of the same server (`sacaa/web.py`, loaded by `plugins/sacaa_web.py`):

- **`/`:** the home page: counts, the latest results, and where to go next. (Datasette's own database page is at `/sacaa`, linked as "Data".)
- **`/teams`:** every team, with its logo (from Ekta, or its initials), school, location, medals and awards. Type in the box to filter; click a heading to sort.
- **`/teams/<team>`:** one team: its details (school, location, founded year, colors, website, social media, email), its record (championships and competitions counted apart, as in `team_summary`), and its history season by season, newest first. Each row is one event: the result as a medal, the awards it won there, and its videos (the main one, then alternates and parts). Under each season's table are the team's set lists for that season, each with the events it was performed at and the awards its pieces won. Championship rows are tinted.
- **`/competitions`:** every competition, the championship first, with its logo (from Ekta, or its initials), and its host (or school) under its name; one held somewhere new each year has nothing there.
- **`/competitions/<competition>`:** one competition: its details ("Hosted by a different school each year" when it has no school but its events do) and every event (that season's logo, season, date, venue and its own host and school where they aren't the competition's, teams, podium ("No placings" for an event marked `no_placings`), livestream and playlist, designations such as an A3 bid). A championship also gets a **Champions** table (each season's top three, with logos) and **Titles by team**.
- **`/competitions/<competition>/<season>`:** one event: its logo, date, host and school (that season's, else the competition's), venue, designations, livestream, playlist and other links, then the placings, the other teams that competed, the running order (each team's slot and result, when show order is recorded; once every team has a slot, the "Also competed" section is left out and the running order shows the teams' notes, sources and videos instead), the sets (each team's set list for the season, in order, with its songs linked to their pages, who each song is by, arrangers, and the awards each piece won, wherever in the season; a labelled set says which; and the other events the team performed it at), and the awards (winners, team, song, video; an award's song links to each song's page once it's linked to a set piece); an event marked `no_placings` or `no_awards` says it gave none. It has links to the seasons before and after. The season in the breadcrumbs at the top goes to that season's page.
- **`/seasons/<season>`:** every event held that season, laid out like the home page's latest results. The championship comes first, then the latest event, with each event's 1st, 2nd and 3rd place ("No placings" for one marked `no_placings`, which counts as having results once its teams are in) and its livestream, playlist and other links. A list of every season and links to the seasons before and after let you move between seasons. `/seasons` shows the latest season with results.
- **`/songs`:** every song in `songs.csv`, with who it's by (its artists, else its composers), the film or album it's from, and how many set pieces and teams have it. Type in the box to filter; click a heading to sort.
- **`/songs/<song>`:** one song: its artists, composers ("Music by"), film or album, year, language, other spellings, a link to the original and to its MusicBrainz recording, and every piece that has it, newest season first: the team, the piece (its other songs and arrangers, this song in bold) and the events where that set was performed. Two songs with the same title get who the second is by added to its address (`/songs/kabira-pritam`).
- **`/map`:** teams at their schools and competitions at their host school (a competition held somewhere new each year at its latest event's school), each kind in its own color, in groups that split up as you zoom in. The legend above the map says what each color means, and its boxes show or hide each kind. Click one for a popup with its logo and a link to its page.

An event's logo is that season's own (from Ekta). A season with none shows the logo of the nearest season of the same competition that has one: the oldest one's for an earlier season, the newest one's for a later season, and the older of the two when a season is as near to both. If no season has a logo, it shows the competition's. The `event_logo` view gives every event's logo and where it came from (`logo_season`, and `logo_from`: `event`, `nearest season` or `competition`). This is the logo on the home, seasons, competition and event pages.

A page's address comes from the name: `UMD Anokha` is `/teams/umd-anokha`, `Mehfil@UCSB` is `/competitions/mehfil-ucsb`. Two teams with the same name get their circuit added (`/teams/awaaz-fusion`). Renaming a team or competition changes its address.

**Sources** are footnotes: a small `[1]` after a fact, listed under Sources at the bottom of the page, numbered in order of first use on that page. A primary source cited at two timestamps is two notes (a YouTube link opens at the timestamp); a compilation like the ASA spreadsheet is one note however many of its cells are cited, marked "compilation". A source with no title shows its address, shortened. A source that names the columns it backs (see [Sources](#sources)) goes by just those facts: on an event's page, a source for its `date` goes after the date and one for its `venue` or `address` after the venue, and the rest go after the event's name; a performance's source for its `show_order` goes by its slot in the running order, and the rest by its medal (or its team when it didn't place). A team's page doesn't show show orders, so a source for nothing but a show order isn't noted there. An event's results sources are one note each, by their heading on its page: the placings source after "Placings", the line-up after "Running order", the awards after "Awards", and the teams after the table that lists every team ("Also competed", else a complete running order, else "Placings"); one post that gives two parts is one note. On a team's page, which has no such headings, the placings source goes by the team's medal (the teams source by "Competed") and the awards source by each award it won there. Each note ends with the day the source was retrieved, when it's known (see [Sources](#sources)).

The pages read the database and write nothing, so they're safe on the public site, which includes them (see below). They use their own templates, in `sacaa/templates/web/`, not Datasette's. Template changes show on reload; changes to `sacaa/web.py` need Datasette restarted. The map uses the Leaflet files that `datasette-cluster-map` already installs, with OpenStreetMap tiles.

## Sharing the site

The site can be shared read-only on Heroku, behind one shared login. `sacaa/publish.py` writes the folder Heroku runs, and `scripts/publish_heroku.sh` builds it and deploys it.

What the folder holds (`dist/heroku/`, ignored by git):

- **`sacaa.db`:** a copy of the built database, exactly as you see it locally: every table and column, including the contact details from Ekta.
- **`plugins/`:** only `sacaa_links.py` and `sacaa_web.py`, with what the latter loads (`sacaa/web.py` and `sacaa/templates/web/`, copied into the folder). Never the editor, so the site can't change anything; Datasette opens the database read-only (`-i`) and only runs `SELECT` queries.
- **`metadata.json`:** `metadata.yml`, plus the login settings.
- **`requirements.txt`, `.python-version`, `Procfile`:** what Heroku needs to run it as a Python app, with the same Datasette and map plugin versions as here.

Every page asks for the login: username `sacaa`, and the password you set. It's HTTP basic auth, from the `datasette-auth-passwords` plugin, which only the public site installs. Heroku keeps only the password's hash, in the `SACAA_PASSWORD_HASH` config var, so the password never goes in the folder or in git. Without that config var nobody can log in.

To set it up once:

1. Install the [Heroku CLI](https://devcenter.heroku.com/articles/heroku-cli) and run `heroku login`.
2. Create the app: `heroku create APP` (the site will be at `https://APP-....herokuapp.com`), and pick a dyno type covered by your plan (e.g. `heroku ps:type eco -a APP` once it's deployed).
3. Set the password: `scripts/publish_heroku.sh APP --password`. Run it again to change the password; tell your friends the new one.

To publish, or update the site after changing the data: `scripts/publish_heroku.sh APP`. It rebuilds `sacaa.db`, writes `dist/heroku/` and pushes it to the app's Heroku git remote (a throwaway repository with only the public folder, so nothing else from this repository is uploaded). The site doesn't change until you run it again.

## One event's results

The `event_results` view lists everything that happened at an event: its placings in order, then the other teams that competed (section `competed`), then its awards, with the team, the winners' names, the song and any primary sources. In Datasette, click a competition and then a season in the facets above the table (or pick the event from the `event` facet). The URL is shareable, e.g. `/sacaa/event_results?competition=Anahat&season=2019-20`. Use `section` to show only `placement`, `competed` or `award` rows. `more_videos` counts a performance's extra videos (its set in the livestream included); they're listed in `performance_videos`. An award row's `video_url` is the winning team's performance video.

## Every event at a glance

The `event_summary` view lists every event (competition + season), newest first, with its date and status and how much is recorded for it: `participations` (teams in `performances.csv`, placed or not), `placed` and `awards`. Cancelled events are included. Sort by `participations` to find the events with few or no teams recorded, or use the `competition` facet to see one competition's seasons side by side.

## One team's history

The `team_history` view lists every event a team competed at (placed or `competed`) and every award it won, oldest first. Within a season, events are ordered by date where known, with the championship last. Each row shows the competition, whether it's a `competition` or a `championship`, the result, the winners' names, the song and any primary sources. In Datasette, pick a team from the `team` facet, e.g. `/sacaa/team_history?team=UTD+Dhunki`. Use the `type` and `section` facets to narrow it to championships, or to placings, other events competed at, or awards. The totals are in `team_summary`.

## The map

The `map` view has one row per team, placed at its school's coordinates, and one per competition: a competition at its school (or, for one that travels, the school of its latest event that has one), and a championship at the venue of its latest held edition whose venue has coordinates in `venues.csv` (the `venue` and `edition` columns say which), falling back to its school. Datasette draws it as a clustered map (the `datasette-cluster-map` plugin finds the `latitude` and `longitude` columns on its own). Filter or facet on `kind` to see only teams, competitions or championships, or on `circuit` or `state`. Click a pin for its details.

Only records with coordinates are shown. The site's `/map` page colors the three kinds differently, with a legend.

## Data model

`circuit` → `competition` (a `competition` or a `championship`, in one or more circuits via `competition_circuit`) → `event` (one season's edition) → `performance` (a team at an event, with its placement if it placed; extra videos are `link` rows with its `performance_id`) → `award` (each belongs to a performance, which gives its event, team and video; winners are `person` rows through `award_person`).

`team` is a team's lasting identity, with the details of its latest Ekta season. `team_season` records the seasons a team appears in the results. For now, Ekta's per-season team instances are compressed into the team rather than kept season by season. Competitions do keep their seasons: each Ekta competition instance is an `event`. `ekta_org_id` and `ekta_oiid` hold the matching Ekta IDs.

`circuit_manager` is linked to circuits for a span of seasons through `circuit_manager_term`. Each manager has its own `designation`s, and `event_designation` links events to them, at most one per manager per event. Unlike in Ekta, a manager (e.g. ASA) is its own lasting organization rather than its championship competition. The `event_designations` view lists every event with its designations. A national championship is a competition with `type` = `championship`, which corresponds to Ekta's `elevated`; a competition created from Ekta becomes a `championship` if Ekta ever marks it `elevated`.

`link` holds extra videos and pages for an event or a team's set.

`team_set` is a team's set in a season (usually one; more, each with a `label`, for a team that changed its set), and `performance.set_id` says which one a performance performed. `set_item` is one piece of a set, in `position` order; `set_item_song` lists its songs in order, and `set_item_arranger` its arrangers (people). `song` is an original song, with its other spellings in `song_alias` and its singers, bands and composers in `artist` through `song_artist` (`role` `artist` or `composer`).

`source` is the registry of sources, and `citation` links facts (events, performances, awards, links, designations, set items) to them as `primary` or `secondary`, with an optional locator. A citation that names the columns it backs has them in `citation_field`; one with none there backs its whole row. An event's results sources are citations of the event with `covers` set to the part they back (`teams`, `lineup`, `placings`, `awards`). `fact_column` lists the columns of each kind of record that a citation can name, and the `fact_sources` view has one row per fact and citation backing it (`entity`, `entity_id`, `field`, with `whole_row` = 1 for a citation spread over every column), so "what backs this placement?" is one lookup; an event's results sources appear there under each performance or award they back, with `covers` saying which. The `citations` view lists every citation with a readable description of the fact and the columns it names (`fields`); `results` and `award_winners` show each row's `primary_sources`.

Every record also has a `data_ref`: the file and row in this repo where it's defined, by id for the results files and `event_designations.csv` (`data/results/awards.csv id 41`) and by line for the others (`data/teams.csv line 8`), or `ekta <id>` for records from Ekta. That's where to edit it, as opposed to where the information came from.

`performance_credit` (soloists, choreographers) and `event_role` (judges) exist in the schema but aren't filled yet.
