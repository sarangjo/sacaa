"""Adds "Editor" to Datasette's menu, linking to the archive's editor (sacaa/editor.py),
which runs on its own:

    uv run python -m sacaa.editor          # http://127.0.0.1:8010

Set SACAA_EDITOR_URL if it runs somewhere else. Only the local Datasette loads this
(--plugins-dir plugins); the public site doesn't, and the editor itself is never public.
"""

import os

from datasette import hookimpl


@hookimpl
def menu_links(datasette):
    return [{"href": os.environ.get("SACAA_EDITOR_URL", "http://127.0.0.1:8010"), "label": "Editor"}]
