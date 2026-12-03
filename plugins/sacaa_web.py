"""Loads the archive's own pages (sacaa/web.py) into Datasette: teams, competitions, events, the map.

Display only, and safe for a public server: it reads the database and writes nothing.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sacaa.web import register_routes  # noqa: F401
