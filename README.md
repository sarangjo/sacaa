# South Asian Competitive Arts Archive

A data-rich archive to look up details of South Asian arts competitions: fusion dance, classical dance, Bhangra, Garba Raas, a cappella.

## Quick start

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv run python -m sacaa.build      # data/  ->  sacaa.db + reports/info.md, reports/issues.md
uv run datasette sacaa.db -m metadata.yml --plugins-dir plugins
uv run python -m sacaa.editor     # the editor, in another terminal
```

Then open http://localhost:8001 for the archive's own pages (teams, competitions, events, a map), or http://localhost:8001/sacaa for the tables. Good starting points among the tables: `event_results`, `event_summary`, `team_summary`, `map`, `results`, `award_winners`, `person_awards`, `ekta_links`, `import_issue`. To add and correct results, events, teams, set lists, songs and sources from the browser, open the editor at http://127.0.0.1:8010 (local use only: it writes to `data/`).

Run the tests with `uv run --extra ekta pytest`. Most tests use a frozen copy of the data in `tests/fixtures/data/`, so editing `data/` won't break them; `test_live_data_builds` checks that the real `data/` still builds. Check the code with `uv run ruff check`; ruff's version is pinned in `pyproject.toml`, so its rules only change when you raise it.

To share the site read-only, behind a login, see "Sharing the site" in [DETAILS.md](DETAILS.md).

For how the data is organized, edited and built, see [DETAILS.md](DETAILS.md).
