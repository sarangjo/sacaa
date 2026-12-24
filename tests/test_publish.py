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
site, plugins_dir = sys.argv[1:]
ds = Datasette([site + "/sacaa.db"], plugins_dir=plugins_dir,
               metadata=json.load(open(site + "/metadata.json")))
async def run():
    plugins = (await ds.client.get("/-/plugins.json")).json()
    pages = {u: await ds.client.get(u) for u in ("/", "/teams", "/competitions", "/map", "/sacaa", "/sacaa/team")}
    print(json.dumps({"pages": [r.status_code for r in pages.values()],
                      "editor_link": any(">Editor<" in r.text for r in pages.values()),
                      "plugins": sorted(p["name"] for p in plugins),
                      "web": sys.modules["sacaa.web"].__file__}))
asyncio.run(run())
"""


def serve(site, plugins_dir):
    """Served the way Procfile does, in a fresh process: Datasette registers plugins for the whole
    process, so plugins loaded by other tests would still be there. The login plugin isn't installed
    here, so every page opens."""
    out = subprocess.run([sys.executable, "-I", "-c", CHECK, str(site), str(plugins_dir)], cwd=site,
                         capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_the_site_has_no_editor(site):
    """The editor is its own app (sacaa/editor.py) and is never copied; all that's left of it in
    Datasette is the Editor menu link (plugins/sacaa_editor.py), which the public site doesn't load."""
    result = serve(site, site / "plugins")
    assert result["pages"] == [200] * 6
    assert result["web"] == str(site / "sacaa" / "web.py")     # the folder's copy, not this repository's
    assert {"sacaa_links.py", "sacaa_web.py"} <= set(result["plugins"]) and "sacaa_editor.py" not in result["plugins"]
    assert not result["editor_link"]
    # The same pages with this repository's plugins do have the link, so the check above can fail.
    assert serve(site, publish.ROOT / "plugins")["editor_link"]
