"""Loads the add-results editor (sacaa/editor.py) into Datasette:

    uv run datasette sacaa.db -m metadata.yml --plugins-dir plugins

For local use only: it writes to data/. Don't use --plugins-dir plugins on a public server.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sacaa.editor import menu_links, register_routes  # noqa: F401
