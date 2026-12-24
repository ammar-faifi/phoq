"""The lab's page and what the server streams to it: what can be checked without a
browser."""

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from phoq import Laser, Photodiode, Setup, server

TESTS = Path(__file__).resolve().parent
WEB = TESTS.parent / "src" / "phoq" / "web"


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


def test_every_frame_carries_the_wall_clock_since_the_start(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])
    setup = Setup.from_chain(Laser(), Photodiode())
    session = server.LabSession(setup)

    def frame():
        (time,) = [m["time"] for m in session.tick(False) if m["type"] == "time"]
        return time

    assert frame() == {"elapsed": 0.0, "limit": server.FRAME_HZ}
    now[0] += 75.5
    assert frame()["elapsed"] == 75.5 == setup.clock  # no protocol: the lab clock too


def test_frames_keep_a_steady_beat_and_leave_edits_their_turn():
    beat = 1 / server.FRAME_HZ

    def gaps(*takes):
        """Times between the starts of frames that take so long to compute."""
        due = now = 0.0
        starts = []
        for took in takes:
            due = now = server.next_frame(due, now)
            starts.append(now)
            now += took
        return [b - a for a, b in zip(starts, starts[1:])]

    # up to the beat the time a frame takes doesn't matter
    assert gaps(*[0.001, 0.03, 0.05] * 5) == pytest.approx([beat] * 14)
    # slower frames follow each other after a breath
    assert gaps(*[0.2] * 5) == pytest.approx([0.2 + server.BREATH] * 4)
    # and after one of them the beat goes on, with no burst to catch up
    assert gaps(0.01, 0.5, 0.01, 0.01, 0.01) == pytest.approx(
        [beat, 0.5 + server.BREATH, beat, beat]
    )


def test_a_protocols_lab_clock_is_not_the_wall_clock():
    """The wall clock runs on while the lab clock waits for the next block."""
    from phoq.loading import import_source

    bb84 = import_source(TESTS.parent / "examples" / "bb84")
    session = server.LabSession(bb84.build(eve=False), parties=bb84.PARTIES)
    session.started -= 60.0
    (time,) = [m["time"] for m in session.tick(False) if m["type"] == "time"]
    assert time["elapsed"] >= 60.0 and session.setup.clock < 1.0


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_the_pages_clock_and_rate():
    script = TESTS / "js" / "util.test.mjs"
    run = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, timeout=60
    )
    assert run.returncode == 0, run.stdout + run.stderr
