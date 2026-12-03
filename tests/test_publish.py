"""sacaa/publish.py: the public site's folder holds nothing that can change the data."""

import json
import sqlite3
import subprocess
import sys

import pytest

from sacaa import publish


@pytest.fixture
def site(data, tmp_path):
    out = tmp_path / "heroku"
    publish.write_app(out, data.parent / "t.db")
    return out


def columns(db_path, table):
    with sqlite3.connect(db_path) as db:
        return [r[1] for r in db.execute(f"PRAGMA table_info({table})")]


def test_the_folder(site):
    assert sorted(p.relative_to(site).as_posix() for p in site.rglob("*")) == [
        ".python-version", "Procfile", "metadata.json", "plugins", "plugins/sacaa_links.py",
        "requirements.txt", "sacaa.db"]
    procfile = (site / "Procfile").read_text()
    assert procfile.startswith("web: datasette serve ") and "--plugins-dir plugins" in procfile
    assert " -i sacaa.db" in procfile     # opened read-only
    assert "datasette-auth-passwords==" in (site / "requirements.txt").read_text()


def test_every_page_needs_the_login(site):
    auth = json.loads((site / "metadata.json").read_text())["plugins"]["datasette-auth-passwords"]
    assert auth == {"http_basic_auth": True, "sacaa_password_hash": {"$env": "SACAA_PASSWORD_HASH"}}


def test_the_data_is_published_as_it_is(data, site):
    """Every table and column, contact details included, exactly as built."""
    def dump(path):
        with sqlite3.connect(path) as db:
            return list(db.iterdump())
    assert dump(site / "sacaa.db") == dump(data.parent / "t.db")
    assert "email" in columns(site / "sacaa.db", "team")


def test_an_existing_folder_is_left_alone(data, site):
    with pytest.raises(SystemExit, match="already exists"):
        publish.write_app(site, data.parent / "t.db")


CHECK = """
import asyncio, json, sys
from datasette.app import Datasette
site = sys.argv[1]
ds = Datasette([site + "/sacaa.db"], plugins_dir=site + "/plugins",
               metadata=json.load(open(site + "/metadata.json")))
async def run():
    plugins = (await ds.client.get("/-/plugins.json")).json()
    print(json.dumps({"team": (await ds.client.get("/sacaa/team")).status_code,
                      "editor": (await ds.client.get("/-/add-results")).status_code,
                      "plugins": sorted(p["name"] for p in plugins)}))
asyncio.run(run())
"""


def test_the_site_has_no_editor(site):
    """Served the way Procfile does, in a fresh process (Datasette registers plugins for the whole
    process, so the editor loaded by other tests would still be there). The login plugin isn't
    installed here."""
    out = subprocess.run([sys.executable, "-c", CHECK, str(site)], capture_output=True, text=True, check=True)
    result = json.loads(out.stdout)
    assert result["team"] == 200 and result["editor"] == 404
    assert "sacaa_links.py" in result["plugins"] and "sacaa_editor.py" not in result["plugins"]
