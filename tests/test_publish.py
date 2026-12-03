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
    files = sorted(p.relative_to(site).as_posix() for p in site.rglob("*") if p.is_file())
    templates = sorted(f"sacaa/templates/web/{p.name}" for p in (publish.ROOT / "sacaa/templates/web").iterdir())
    assert files == sorted([".python-version", "Procfile", "metadata.json", "plugins/sacaa_links.py",
                            "plugins/sacaa_web.py", "requirements.txt", "sacaa.db",
                            "sacaa/__init__.py", "sacaa/web.py", *templates])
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
                      "pages": [(await ds.client.get(u)).status_code for u in ("/", "/teams", "/competitions", "/map")],
                      "plugins": sorted(p["name"] for p in plugins),
                      "web": sys.modules["sacaa.web"].__file__}))
asyncio.run(run())
"""


def test_the_site_has_no_editor(site):
    """Served the way Procfile does, in a fresh process (Datasette registers plugins for the whole
    process, so the editor loaded by other tests would still be there). The login plugin isn't
    installed here."""
    out = subprocess.run([sys.executable, "-I", "-c", CHECK, str(site)], cwd=site, capture_output=True, text=True,
                         check=True)
    result = json.loads(out.stdout)
    assert result["team"] == 200 and result["editor"] == 404 and result["pages"] == [200] * 4
    assert result["web"] == str(site / "sacaa" / "web.py")     # the folder's copy, not this repository's
    assert {"sacaa_links.py", "sacaa_web.py"} <= set(result["plugins"]) and "sacaa_editor.py" not in result["plugins"]
