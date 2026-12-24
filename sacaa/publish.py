"""The read-only public site: a folder ready to deploy to Heroku as a Python app.

    python -m sacaa.publish dist/heroku [--db sacaa.db]

The folder holds the built database as it is, the metadata, the display-only plugins (the
archive's own pages, sacaa/web.py, and the link plugin) and the files Heroku needs
(requirements.txt, .python-version, Procfile). The editor is its own app (sacaa/editor.py)
and is never copied, nor is the plugin that links to it from Datasette's menu, so the public
site can't change anything and doesn't point at it. Every page asks for a login (HTTP basic auth, from the
datasette-auth-passwords plugin); the password's hash is read from the SACAA_PASSWORD_HASH
config var on Heroku, so it never goes in the folder. scripts/publish_heroku.sh builds the
folder and deploys it.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import json
import shutil
import sqlite3
from pathlib import Path

from datasette.utils import parse_metadata

ROOT = Path(__file__).resolve().parent.parent

# The only plugins the public site loads: they display data and write nothing.
PUBLIC_PLUGINS = ("sacaa_links.py", "sacaa_web.py")
# What sacaa_web.py loads, from the sacaa package: the pages and their templates, nothing else.
PUBLIC_MODULES = ("sacaa/__init__.py", "sacaa/web.py", "sacaa/templates/web")

# The login: one account for everyone you share it with.
USERNAME = "sacaa"
PASSWORD_HASH_VAR = "SACAA_PASSWORD_HASH"
AUTH_PASSWORDS_VERSION = "1.1.1"
PYTHON_VERSION = "3.14"


def requirements() -> list[str]:
    """The same Datasette and map plugin versions as here, so the site looks the same."""
    return [f"datasette=={importlib.metadata.version('datasette')}",
            f"datasette-cluster-map=={importlib.metadata.version('datasette-cluster-map')}",
            f"datasette-auth-passwords=={AUTH_PASSWORDS_VERSION}"]


def metadata() -> dict:
    meta = parse_metadata((ROOT / "metadata.yml").read_text())
    if "plugins" in meta:
        raise SystemExit("metadata.yml has plugin settings; check they're safe to publish, then update "
                         "sacaa/publish.py to merge them")
    meta["plugins"] = {"datasette-auth-passwords": {
        "http_basic_auth": True,
        f"{USERNAME}_password_hash": {"$env": PASSWORD_HASH_VAR},
    }}
    return meta


def write_app(out: Path, db: Path):
    if out.exists():
        raise SystemExit(f"{out} already exists; remove it first")
    (out / "plugins").mkdir(parents=True)
    with sqlite3.connect(db) as src, sqlite3.connect(out / "sacaa.db") as copy:
        src.backup(copy)    # a consistent copy, even if a build is writing it
    for name in PUBLIC_PLUGINS:
        shutil.copy(ROOT / "plugins" / name, out / "plugins" / name)
    for rel in PUBLIC_MODULES:
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        if (ROOT / rel).is_dir():
            shutil.copytree(ROOT / rel, out / rel)
        else:
            shutil.copy(ROOT / rel, out / rel)
    (out / "metadata.json").write_text(json.dumps(metadata(), indent=2, ensure_ascii=False) + "\n")
    (out / "requirements.txt").write_text("\n".join(requirements()) + "\n")
    (out / ".python-version").write_text(PYTHON_VERSION + "\n")
    # -i: the database is immutable, so Datasette can cache counts and open it read-only.
    (out / "Procfile").write_text(
        "web: datasette serve --host 0.0.0.0 --port $PORT -i sacaa.db"
        " --metadata metadata.json --plugins-dir plugins\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("out", type=Path, help="folder to write (must not exist)")
    parser.add_argument("--db", type=Path, default=ROOT / "sacaa.db", help="the built database (default: sacaa.db)")
    args = parser.parse_args()
    write_app(args.out, args.db)
    print(f"Wrote the public site to {args.out}")


if __name__ == "__main__":
    main()
