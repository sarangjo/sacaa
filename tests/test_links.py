"""plugins/sacaa_links.py: every URL in a Datasette cell is a link."""

import asyncio
import importlib.util
import re
from pathlib import Path

import pytest
from datasette.app import Datasette

import sacaa.build as b

ROOT = Path(__file__).parent.parent
spec = importlib.util.spec_from_file_location("sacaa_links", ROOT / "plugins" / "sacaa_links.py")
links = importlib.util.module_from_spec(spec)
spec.loader.exec_module(links)


@pytest.mark.parametrize("value", [None, 3, "", "no link here", "https://youtu.be/a", " https://youtu.be/a "])
def test_left_to_datasette(value):
    assert links.link_urls(value) is None


@pytest.mark.parametrize("sep", [" ", "; ", ";", ", ", ",", "\n"])
def test_every_url_is_linked(sep):
    html = links.link_urls(f"https://youtu.be/a{sep}https://youtu.be/b?t=5")
    assert html == (f'<a href="https://youtu.be/a">https://youtu.be/a</a>{sep}'
                    '<a href="https://youtu.be/b?t=5">https://youtu.be/b?t=5</a>')


def test_text_around_a_url_is_kept_and_escaped():
    html = links.link_urls("Gone <3: https://youtu.be/a?x=1&y=2. See https://example.com/p_(1)")
    assert html == ('Gone &lt;3: <a href="https://youtu.be/a?x=1&amp;y=2">https://youtu.be/a?x=1&amp;y=2</a>.'
                    ' See <a href="https://example.com/p_(1)">https://example.com/p_(1)</a>')


def test_pages(data):
    """A note with two links: both are links in Datasette's table."""
    path = data / "results" / "performances.csv"
    note = "Also at https://a.example/1 and https://a.example/2."
    path.write_text(path.read_text().replace("Jeena,2017-18,1,,CWRU Dhamakapella,,,", f"Jeena,2017-18,1,,CWRU Dhamakapella,,{note},", 1))
    b.build(data.parent / "t.db", data.parent / "report.md")
    ds = Datasette([str(data.parent / "t.db")], plugins_dir=str(ROOT / "plugins"))

    async def run():
        table = await ds.client.get("/t/event_results?event=Jeena+2017-18&section=placement")
        cell = re.search(r'<td class="col-notes[^"]*">(.*?)</td>', table.text, re.DOTALL).group(1)
        assert cell.strip() == ('Also at <a href="https://a.example/1">https://a.example/1</a> and '
                                '<a href="https://a.example/2">https://a.example/2</a>.')

    asyncio.run(run())
