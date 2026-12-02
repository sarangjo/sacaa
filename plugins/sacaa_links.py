"""Links every URL in a cell, not just a cell that is one URL.

Datasette only links a cell whose whole value is a single URL, so a video_url holding
several videos ("https://youtu.be/a; https://youtu.be/b") or a note that mentions a link
shows as plain text. This keeps the text as written and turns each URL in it into a link.

Display only, and safe for a public server (unlike sacaa_editor.py, it writes nothing).
"""

import re

from datasette import hookimpl
from markupsafe import Markup, escape

# A URL ends at whitespace, ';' or ',' (how the CSVs separate links); a trailing '.' is
# the end of a sentence in a note, not part of the link.
URL = re.compile(r"https?://[^\s;,]+?(?=\.?(?:[\s;,]|$))")


def link_urls(value):
    """The value as HTML with each URL linked, or None to let Datasette render it as usual
    (not text, no URL, or exactly one URL that Datasette already links)."""
    if not isinstance(value, str) or "http" not in value:
        return None
    urls = list(URL.finditer(value))
    if not urls or (len(urls) == 1 and urls[0].group(0) == value.strip()):
        return None
    out, end = [], 0
    for m in urls:
        out.append(escape(value[end:m.start()]))
        url = escape(m.group(0))
        out.append(Markup(f'<a href="{url}">{url}</a>'))
        end = m.end()
    out.append(escape(value[end:]))
    return Markup("").join(out)


@hookimpl
def render_cell(value):
    return link_urls(value)
