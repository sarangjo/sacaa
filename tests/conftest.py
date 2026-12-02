import shutil
from pathlib import Path

import pytest

import sacaa.build as b

FIXTURE = Path(__file__).parent / "fixtures" / "data"


@pytest.fixture
def data(tmp_path, monkeypatch):
    """A copy of the fixture data/, built into tmp_path / "t.db"."""
    d = tmp_path / "data"
    shutil.copytree(FIXTURE, d)
    monkeypatch.setattr(b, "DATA", d)
    monkeypatch.setattr(b, "DEFAULT_REPORT", tmp_path / "report.md")
    b.build(tmp_path / "t.db", tmp_path / "report.md")
    return d
