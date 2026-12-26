# Ideas

Things we might add later. Not planned yet.

## Show who an award was shared with

A shared award is one row per winning team in `data/results/awards.csv`, with the same event and category (e.g. Anahat 2019-20 Outstanding Arrangement: CMU Saans and USC Asli Baat). Nothing in the views says an award was shared, so it looks like an ordinary award unless you spot the other row.

The build could work it out from rows with the same event and category, and add a `shared_with` column to `award_winners`, `event_results` and `team_history`. For example, it would show "USC Asli Baat" next to CMU Saans's arrangement award. No change to the CSVs.

Open question: two rows for teammates (e.g. Jeena 2022-23, two Rutgers RAAG soloists) currently reads as "each won it", and one row with both names as "they won it together". Should `shared_with` treat those differently?

## Record a season hosted in place of another competition

Laasya travels: a different organization hosts it each year. In 2026-27 Seattle Sitaara hosts it ("Seattle Laasya", at UW) instead of holding its own competition, Sitaara, that year. Other host organizations may have done the same in the past.

A traveling competition already works: Laasya's row in `competitions.csv` leaves `school` and `host` blank, and each season's row in `results/events.csv` gives its own (2026-27: `school` = `UW`, `host` = `Seattle Sitaara`). What's missing is the link: Sitaara's page simply skips 2026-27, and Laasya 2026-27 doesn't say it replaced anything.

Add an optional `in_place_of` column to `results/events.csv`, naming the competition that wasn't held that season because this event took its place. On the `Laasya,2026-27` row it would be `Sitaara`. Then:

- Sitaara's season list gets a 2026-27 line: "Not held: Seattle Sitaara hosted Laasya 2026-27 instead", linking to that event.
- The Laasya 2026-27 page says "Hosted by Seattle Sitaara, in place of Sitaara 2026-27".
- An unknown competition name stops the build, the same as for teams. So does the replaced competition having its own event that season.
- Past cases work the same way: add the Laasya season's row with its host and `in_place_of`.

Use this column rather than matching host names automatically, since host names are free text and get written differently.

Until then: put "Billed as Seattle Laasya; hosted in place of Sitaara" in the Laasya 2026-27 row's `notes`, and give Sitaara's row in `competitions.csv` the host `Seattle Sitaara`.

## Generic piece titles in `sets_from_awards` (to resolve)

Some arrangements are named with a description rather than a published song: "Thillana Medley", "Bhairavi Thillana". The data already allows this: a row in `results/set_items.csv` can have a `title` and blank `songs`, needing nothing in `songs.csv`. Titles aren't shared, so two teams' "Thillana Medley" stay separate, and the build links an award to a piece by the piece's title as well as by its songs.

`python -m sacaa.sets_from_awards` doesn't allow for it yet:

- It turns every award's song into a `songs.csv` song. A dry run would add "Thillana Medley" for Illini Awaaz 2023-24 (award 455). A second team's "Thillana Medley" would then be filed as an arrangement of that same song.
- It compares only a piece's songs with the award, never its title. So even after "Thillana Medley" is entered by hand as a title-only piece, the script still offers to add it.

Fix: match existing pieces by their title too, so entering such a piece by hand settles it.

Also check song 100 in `songs.csv`, "Dharmavathi Thillana" (UGA Kalakaar 2024-25, set item 84). If it's a known composition, give it a composer. If it's the team's own piece, move it to set item 84's `title`, clear that item's `songs` and delete the song.
