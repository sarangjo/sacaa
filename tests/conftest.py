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
    monkeypatch.setattr(b, "DEFAULT_REPORTS", tmp_path)
    b.build(tmp_path / "t.db", tmp_path)
    return d


@pytest.fixture
def client(data):
    """The editor (sacaa/editor.py) on the built copy of the fixture data."""
    from starlette.testclient import TestClient

    from sacaa.editor import create_app

    return TestClient(create_app(data.parent / "t.db", data.parent))
