"""The lab's page as the server sends it: what can be checked without a browser."""

import re
from html.parser import HTMLParser
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "src" / "phoq" / "web"


class TopBar(HTMLParser):
    """The buttons of the top bar: their attributes, icons and text."""

    def __init__(self, page: str):
        super().__init__()
        self.buttons: list[dict] = []
        self.inside = self.button = False
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "div" and attrs.get("class") == "actions":
            self.inside = True
        elif self.inside and tag == "button":
            self.button = True
            self.buttons.append(attrs | {"icons": 0, "text": ""})
        elif self.button and tag == "svg":
            self.buttons[-1]["icons"] += 1

    def handle_endtag(self, tag):
        if tag == "button":
            self.button = False
        elif tag == "div":
            self.inside = False

    def handle_data(self, data):
        if self.button:
            self.buttons[-1]["text"] += data


def test_the_top_bars_buttons_are_icons_with_a_name_and_a_tooltip():
    buttons = TopBar((WEB / "index.html").read_text(encoding="utf-8")).buttons
    names = [b["aria-label"] for b in buttons]
    assert len(names) == len(set(names)) == 10
    for b in buttons:
        assert b["icons"] == 1 and b["data-tip"], b
        assert not re.search("[A-Za-z]", b["text"]), b  # a count or ▾ at most
        assert "title" not in b, b  # the browser would show a second tooltip
    # those the 2D view turns off say why
    script = (WEB / "js" / "schematic.js").read_text(encoding="utf-8")
    off = re.search(r"for \(const id of \[(.*?)\]\) .*\.disabled = show", script)[1]
    assert {b["id"] for b in buttons if b.get("data-off")} == set(
        re.findall(r"[\w-]+", off)
    )
