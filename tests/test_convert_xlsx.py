"""The one-off spreadsheet conversion (skipped once the spreadsheet is deleted)."""

import pytest

import sacaa.convert_xlsx as cx


@pytest.mark.skipif(not cx.DEFAULT_XLSX.exists(), reason="original spreadsheet has been retired")
def test_conversion(tmp_path):
    cx.convert(cx.DEFAULT_XLSX, tmp_path)
    counts = {f: len((tmp_path / f).read_text().splitlines()) - 1 for f in cx.FILES}
    assert counts == {"events.csv": 79, "performances.csv": 206, "awards.csv": 279, "links.csv": 23}
    # Never overwrite results that may have been edited since.
    with pytest.raises(SystemExit, match="--force"):
        cx.convert(cx.DEFAULT_XLSX, tmp_path)
