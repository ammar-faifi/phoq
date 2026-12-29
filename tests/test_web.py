"""The lab's page and what the server streams to it: what can be checked without a
browser."""

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from phoq import Laser, Photodiode, Setup, server
from phoq.engine import trace
from phoq.units import fmt_time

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


def test_the_top_bar_reads_out_the_frame_rate_and_both_times():
    """A symbol stands for each time; the tooltip and a screen reader name it."""
    page = (WEB / "index.html").read_text(encoding="utf-8")
    script = (WEB / "js" / "ui.js").read_text(encoding="utf-8")
    spans = re.findall(r'<span id="([\w-]+)" class="read"(.*?)</span>', page, re.S)
    names = [
        re.search(r'(aria-label|data-name)="([^"]+)"', s).groups() for _, s in spans
    ]
    assert names == [
        ("data-name", "Effective frame rate"),
        ("aria-label", "Wall clock"),
        ("aria-label", "Lab time"),
    ]
    assert [s.count("<svg") for _, s in spans] == [0, 1, 1]
    assert all("<b></b>" in s and f"$('{id_}')" in script for id_, s in spans)


def test_every_frame_carries_the_wall_clock_and_the_lab_clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])
    setup = Setup.from_chain(Laser(), Photodiode())
    session = server.LabSession(setup)

    def frame():
        (time,) = [m["time"] for m in session.tick(False) if m["type"] == "time"]
        return time

    first = {"elapsed": 0.0, "clock": 0.0, "clock_source": "wall clock"}
    assert frame() == first | {"limit": server.FRAME_HZ}
    now[0] += 75.5
    time = frame()  # without a protocol both read the same
    assert time["elapsed"] == time["clock"] == 75.5 == setup.clock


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
    session.experiment.block = 3
    session.experiment._set_clock(trace(session.setup))
    (time,) = [m["time"] for m in session.tick(False) if m["type"] == "time"]
    assert time["elapsed"] >= 60.0 and 0.0 < time["clock"] < 1.0
    assert time["clock"] == session.setup.clock
    assert time["clock_source"].startswith("3 blocks × ")


def test_times_read_the_same_in_python_and_on_the_page():
    """fmt_time() and the page's fmtTime(), which tests/js/util.test.mjs checks with
    the same times."""
    times = [0, 320e-6, 2.56e-3, 5.25, 59.9, 60, 86.99999999999999, 2560, 90_000]
    assert [fmt_time(s) for s in times] == [
        *("0 s", "320 µs", "2.56 ms", "5.25 s", "59.9 s"),
        *("00:01:00", "00:01:27", "00:42:40", "25:00:00"),
    ]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
@pytest.mark.parametrize("what", ["util", "scope"])
def test_what_the_page_computes_itself(what):
    """The clock and the frame rate in the top bar, and the oscilloscope's screen."""
    script = TESTS / "js" / f"{what}.test.mjs"
    run = subprocess.run(
        ["node", str(script)], capture_output=True, text=True, timeout=60
    )
    assert run.returncode == 0, run.stdout + run.stderr
