# Ideas

Things we might add later. Not planned yet.

## Show who an award was shared with

A shared award is one row per winning team in `data/results/awards.csv`, with the same event and category (e.g. Anahat 2019-20 Outstanding Arrangement: CMU Saans and USC Asli Baat). Nothing in the views says an award was shared, so it looks like an ordinary award unless you spot the other row.

The build could work it out from rows with the same event and category, and add a `shared_with` column to `award_winners`, `event_results` and `team_history`. For example, it would show "USC Asli Baat" next to CMU Saans's arrangement award. No change to the CSVs.

Open question: two rows for teammates (e.g. Jeena 2022-23, two Rutgers RAAG soloists) currently reads as "each won it", and one row with both names as "they won it together". Should `shared_with` treat those differently?
