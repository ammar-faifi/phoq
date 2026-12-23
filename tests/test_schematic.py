"""The 2D schematic (phoq.drawing, phoq.symbols): every part, fiber and cable of a setup
drawn once and nothing on top of anything else, which each test reads back from the SVG;
the layout along the light, the parties' frames, and the command line, the server and the
lab that show it."""

import math
import os
import re
import subprocess
import sys
import tomllib
import xml.etree.ElementTree as ET
from itertools import combinations
from pathlib import Path
from types import SimpleNamespace

import pytest

import phoq
from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    BalancedPhotodetector,
    Component,
    Coupler,
    DCPowerSupply,
    FiberSpool,
    IntensityModulator,
    Isolator,
    Laser,
    MatingSleeve,
    OpticalSwitch,
    Oscilloscope,
    PhaseModulator,
    Photodiode,
    PhotonCounter,
    PowerMeter,
    Setup,
    SinglePhotonDetector,
    SpectrumAnalyzer,
    schematic,
    symbols,
)
from phoq.__main__ import main
from phoq.core import _ensure_registry
from phoq.loading import import_source

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
PROTOCOLS = ("mpqkd", "bb84", "cow", "cow_vacuum")


# ---- reading a drawing back ------------------------------------------------------------
def flatten(d: str) -> list[list[tuple[float, float]]]:
    """The lines of an SVG path as lists of points, its curves in short steps."""
    counts = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "A": 7, "Z": 0}
    tokens = re.findall(r"[A-Za-z]|-?\d*\.?\d+", d)
    lines, at, control, letter, i = [], (0.0, 0.0), None, "", 0
    while i < len(tokens):
        if tokens[i].isalpha():
            letter, i = tokens[i], i + 1
        kind, n = letter.upper(), counts[letter.upper()]
        v, i = [float(t) for t in tokens[i : i + n]], i + n
        if letter == "h":
            v = [v[0] + at[0]]
        elif letter == "v":
            v = [v[0] + at[1]]
        elif letter.islower():
            v = [x + at[k % 2] for k, x in enumerate(v)]
        if kind == "M":
            lines.append([(v[0], v[1])])
            at, letter = (v[0], v[1]), "l" if letter == "m" else "L"
            continue
        if kind == "Z":
            v = list(lines[-1][0])
        end = {"H": (v[0], at[1]), "V": (at[0], v[0])}.get(kind, tuple(v[-2:]))
        if kind == "S":
            before = control or at
            v = [2 * at[0] - before[0], 2 * at[1] - before[1], *v]
        if kind in "CSQ":
            p = [at, *zip(v[::2], v[1::2])]
            for t in (k / 12 for k in range(1, 13)):
                q = p
                while len(q) > 1:  # de Casteljau
                    q = [
                        tuple(a + (b - a) * t for a, b in zip(*pair))
                        for pair in zip(q, q[1:])
                    ]
                lines[-1].append(q[0])
        elif kind == "A":
            lines[-1] += arc(at, v[0], v[3] != v[4], v[4], end)
        else:
            lines[-1].append(end)
        control = tuple(v[2:4]) if kind in "CS" else None
        at = end
    return lines


def arc(a, r, other_side, sweep, b):
    """Points on a circle of radius ``r`` from ``a`` to ``b``."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    half = math.hypot(dx, dy) / 2
    h = math.sqrt(max(0.0, r * r - half * half)) * (1 if other_side else -1)
    cx = (a[0] + b[0]) / 2 - h * dy / (2 * half)
    cy = (a[1] + b[1]) / 2 + h * dx / (2 * half)
    start, end = (math.atan2(p[1] - cy, p[0] - cx) for p in (a, b))
    turn = (end - start) % math.tau if sweep else -((start - end) % math.tau)
    angles = (start + turn * k / 12 for k in range(1, 13))
    return [(cx + r * math.cos(t), cy + r * math.sin(t)) for t in angles]


def transform(text: str | None, m=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0)):
    """The matrix of a transform attribute, after the matrix ``m``."""
    for name, args in re.findall(r"(\w+)\(([^)]*)\)", text or ""):
        v = [float(x) for x in args.split()]
        a, b, c, d, e, f = {
            "translate": (1, 0, 0, 1, v[0], v[-1]),
            "scale": (v[0], 0, 0, v[-1], 0, 0),
            "matrix": (*v, 0, 0, 0, 0, 0)[:6],
        }[name]
        m = (*move(m, (a, b), 0), *move(m, (c, d), 0), *move(m, (e, f)))
    return m


def move(m, p, shift=1):
    a, b, c, d, e, f = m
    return a * p[0] + c * p[1] + e * shift, b * p[0] + d * p[1] + f * shift


class Drawing:
    """A schematic read back from its SVG, everything in page coordinates."""

    def __init__(self, drawing):
        self.svg = drawing.to_svg()
        root = ET.fromstring(self.svg)
        self.view = tuple(float(x) for x in root.get("viewBox").split())
        self.fibers: dict[str, list] = {}
        self.cables: dict[tuple[str, str], list] = {}
        self.symbols: dict[str, tuple] = {}
        self.frames: dict[str, tuple] = {}
        self.names: list[tuple[str, tuple]] = []
        for e in root:
            kind = e.get("class")
            if kind == "fiber":
                assert e.get("data-name") not in self.fibers
                (self.fibers[e.get("data-name")],) = flatten(e.get("d"))
            elif kind == "cable":
                ends = e.get("data-from"), e.get("data-to")
                assert ends not in self.cables
                (self.cables[ends],) = flatten(e[0].get("d"))
            elif kind in ("part", "party"):
                points, names = [], []
                self._read(e, transform(None), points, names)
                xs, ys = zip(*points)
                box = min(xs), min(ys), max(xs), max(ys)
                self.names += names
                name = e.get("data-name") or names[0][0]
                into = self.symbols if kind == "part" else self.frames
                assert name not in into
                into[name] = box

    def _read(self, e, m, points, names):
        m = transform(e.get("transform"), m)
        kind = e.tag.rpartition("}")[2]
        if kind == "rect":
            x, y, w, h = (float(e.get(k)) for k in ("x", "y", "width", "height"))
            points += [move(m, (x, y)), move(m, (x + w, y + h))]
        elif kind == "circle":
            x, y, r = (float(e.get(k, 0)) for k in ("cx", "cy", "r"))
            points += [move(m, (x - r, y - r)), move(m, (x + r, y + r))]
        elif kind == "path":
            points += [move(m, p) for part in flatten(e.get("d")) for p in part]
        elif kind == "text":
            x, y = move(m, (float(e.get("x")), float(e.get("y"))))
            size = float(e.get("font-size"))
            width = symbols.text_width(e.text, size)
            x -= width / 2 if e.get("text-anchor") == "middle" else 0
            names.append((e.text, (x, y - 0.73 * size, x + width, y + 0.02 * size)))
        for child in e:
            self._read(child, m, points, names)

    def middle(self, name: str) -> tuple[float, float]:
        x0, y0, x1, y1 = self.symbols[name]
        return (x0 + x1) / 2, (y0 + y1) / 2

    def crossings(self) -> int:
        """How often two fibers cross."""
        n = 0
        for a, b in combinations(self.fibers.values(), 2):
            for p, q in zip(a, a[1:]):
                for r, s in zip(b, b[1:]):
                    ux, uy, vx, vy = q[0] - p[0], q[1] - p[1], s[0] - r[0], s[1] - r[1]
                    d = ux * vy - uy * vx
                    if abs(d) > 1e-9:
                        wx, wy = r[0] - p[0], r[1] - p[1]
                        t, u = (wx * vy - wy * vx) / d, (wx * uy - wy * ux) / d
                        n += 0 < t <= 1 and 0 < u <= 1
        return n


def drawn(setup: Setup, *parties) -> Drawing:
    """The setup's schematic, checked: it is complete, and everything on it is clear."""
    d = Drawing(
        schematic(setup, [SimpleNamespace(name=n, instruments=i) for n, i in parties])
    )
    plugs = {c.name for c in setup if c.is_plug and c.ports["p"].peer is not None}
    parts = {c.name for c in setup if not c.is_cord and not c.is_plug}
    assert set(d.symbols) == parts | plugs
    cords = {n for name in d.fibers for n in name.split()}
    joining = {
        c.name
        for c in setup
        if c.is_cord
        and all(p.peer and p.peer.component.name not in plugs for p in c.ports.values())
    }
    assert cords == joining
    electrical = [w for w in setup.connections() if w[0].kind == "electrical"]
    assert {frozenset(ends) for ends in d.cables} == {
        frozenset((a.path, b.path)) for a, b in electrical
    }
    assert obstructions(d, setup) == []
    return d


def obstructions(d: Drawing, setup: Setup) -> list[str]:
    """What lies on something else: names, symbols and lines."""

    def overlap(a, b, gap):
        return all(a[k] < b[k + 2] - gap and b[k] < a[k + 2] - gap for k in (0, 1))

    def inside(p, box, gap):
        return all(box[k] + gap < p[k] < box[k + 2] - gap for k in (0, 1))

    found = [
        f"name {a} on name {b}"
        for (a, box), (b, other) in combinations(d.names, 2)
        if overlap(box, other, 0.3)
    ]
    found += [
        f"name {a} on symbol {b}"
        for a, box in d.names
        for b, other in d.symbols.items()
        if overlap(box, other, 0.3)
    ]
    ends = {}
    for name in d.fibers:
        ports = [p.peer for c in name.split() for p in setup[c].ports.values()]
        ends[name] = {p.component.name for p in ports}
    for name in d.cables:
        ends[name] = {path.rpartition(".")[0] for path in name}
    for (a, box), (b, other) in combinations(d.symbols.items(), 2):
        plug = next((c for c in (setup[a], setup[b]) if c.is_plug), None)
        if overlap(box, other, 0.7) and plug is None:
            found.append(f"symbol {a} on symbol {b}")
    dense = {}
    for name, line in (d.fibers | d.cables).items():
        dense[name] = points = [line[0]]
        for p, q in zip(line, line[1:]):
            n = max(1, math.ceil(math.dist(p, q)))
            points += [
                tuple(a + (b - a) * k / n for a, b in zip(p, q))
                for k in range(1, n + 1)
            ]
        found += [
            f"line {name} through name {t}"
            for t, box in d.names
            if any(inside(p, box, 0.2) for p in points)
        ]
        found += [
            f"line {name} through symbol {t}"
            for t, box in d.symbols.items()
            if t not in ends[name] and any(inside(p, box, 1.2) for p in points)
        ]
    for (a, line), (b, other) in combinations(dense.items(), 2):
        cells = {(round(x), round(y)) for x, y in other}
        along = "".join("x" if (round(x), round(y)) in cells else " " for x, y in line)
        if "xxxxxx" in along:
            found.append(f"line {a} along line {b}")
    x, y, w, h = d.view
    page = (x, y, x + w, y + h)
    boxes = [*d.names, *d.symbols.items(), *d.frames.items()]
    for name, box in boxes:
        if not all(page[k] <= box[k] and box[k + 2] <= page[k + 2] for k in (0, 1)):
            found.append(f"{name} beyond the page")
    return found


def bench(parts: dict[str, type[Component]], *wires: str) -> Setup:
    """A setup of parts by name, wired "A.port B.port"."""
    s = Setup("Test bench")
    s.add(*(cls(name) for name, cls in parts.items()))
    for wire in wires:
        s.connect(*wire.split())
    return s


# ---- symbols ---------------------------------------------------------------------------
def test_every_phoq_part_has_a_symbol_with_its_ports():
    """So that a new part can't be drawn as a plain box by accident. A modulator's signs
    say what the ports' labels say."""
    _ensure_registry()
    for name, cls in Component.registry.items():
        if not cls.__module__.startswith("phoq.") or cls.is_cord or cls.is_plug:
            continue
        part, symbol = cls("X"), symbols.SYMBOLS[name]
        assert symbols.symbol_of(part) is symbol
        if symbol.screen:
            continue
        assert set(symbol.ports) == set(part.ports), name
        for port in part.ports.values():
            side, sign = symbol.side(port.name), symbol.signs.get(port.name)
            if port.kind == "optical":
                assert side in "WE" and sign is None, port.path
            elif port.direction == "in":
                first = port.label.lower()
                assert side == "N" and first.startswith(sign), port.path


def test_what_an_instrument_shows_keeps_clear_of_its_screens_frame():
    for name, symbol in symbols.SYMBOLS.items():
        if not symbol.screen:
            continue
        shown = ET.fromstring(f"<svg>{symbol.body}</svg>")[2:]  # after box and screen
        lines = [e for e in shown if e.get("stroke") != symbols.SOFT]  # not the grid
        points = [p for e in lines for part in flatten(e.get("d", "")) for p in part]
        assert points, name
        assert all(abs(x) <= 17.5 and abs(y) <= 7.5 for x, y in points), name


def test_a_part_type_of_ones_own():
    """It is drawn as the phoq part it extends or, having other ports, as a plain box
    with its ports around it; a symbol can be given to it."""

    class Pump(Laser):
        pass

    class Circulator(Component):
        prefix, label = "CIR", "Circulator"
        inputs, outputs = ("p1",), ("p2", "p3")

        def _build(self):
            for n in ("p1", "p2", "p3"):
                self.add_port(n)
            self.add_port("heat", "electrical", "in", "DC heater")
            self.add_port("temp", "electrical", "out", "Thermistor")

    try:
        assert symbols.symbol_of(Pump("P")) is symbols.SYMBOLS["Laser"]
        plain = symbols.symbol_of(Circulator("C"))
        sides = {p: plain.side(p) for p in plain.ports}
        assert sides == {"p1": "W", "p2": "E", "p3": "E", "heat": "N", "temp": "E"}
        assert plain.signs == {"heat": "dc"}
        parts = {"LD": Pump, "CIR": Circulator, "PD": Photodiode, "OPM": PowerMeter}
        parts |= {"PSU": DCPowerSupply, "OSC": Oscilloscope}
        wires = "LD.out CIR.p1", "CIR.p2 PD.inp", "CIR.p3 OPM.inp", "PSU.ch1 CIR.heat"
        s = bench(parts, *wires, "CIR.temp OSC.ch1", "PD.rf OSC.ch2")
        assert drawn(s).middle("LD")[0] < drawn(s).middle("CIR")[0]
        ring = symbols.box(24, 24, 12) + symbols.line("M-5 0A5 5 0 1 1 0 5")
        at = {"p1": (-12, 0), "p2": (12, -6), "p3": (12, 6)}
        at |= {"heat": (0, -12 - symbols.STUB), "temp": (12, 0)}
        symbols.SYMBOLS["Circulator"] = symbols.Symbol(24, 24, ring, at)
        assert ring in drawn(s).svg
        with pytest.raises(ValueError, match="port p1 at"):
            symbols.Symbol(24, 24, ring, {"p1": (0, 12)})
    finally:
        symbols.SYMBOLS.pop("Circulator", None)
        for name in ("Pump", "Circulator"):
            Component.registry.pop(name, None)


# ---- layout ----------------------------------------------------------------------------
@pytest.mark.parametrize("path", sorted(EXAMPLES.glob("*.py")), ids=lambda p: p.stem)
def test_every_example_is_drawn_whole_and_clear(path):
    module = import_source(path)
    setup = getattr(module, "setup", None)
    if setup is None and hasattr(module, "build"):
        setup = module.build()
    if not isinstance(setup, Setup):
        pytest.skip("defines no setup")
    # a 90° hybrid can't do without one crossing
    assert drawn(setup).crossings() == (path.stem == "iq_modulator")


@pytest.mark.parametrize("name", PROTOCOLS)
def test_every_protocol_has_its_parties_in_frames(name):
    module = import_source(EXAMPLES / name)
    parties = [(p.name, p.instruments) for p in module.PARTIES]
    d = drawn(module.build(), *parties)
    assert d.crossings() == 0
    assert set(d.frames) == {n for n, _ in parties}
    for party, instruments in parties:
        x0, y0, x1, y1 = d.frames[party]
        for part in set(instruments) & set(d.symbols):
            x, y = d.middle(part)
            assert x0 < x < x1 and y0 < y < y1, (party, part)


def test_the_light_runs_left_to_right_between_the_instruments():
    d = drawn(import_source(EXAMPLES / "modulated_link.py").setup)
    light = [d.middle(n) for n in ("LD-1", "IM-1", "SPL-1", "PD-1")]
    assert light == sorted(light)
    for driver in ("FG-1", "FG-2", "PSU-1"):
        assert d.symbols[driver][3] < d.symbols["IM-1"][1]
    for reader in ("OSC-1", "RTC-1"):
        assert d.symbols[reader][1] > d.symbols["IM-1"][3]
    texts = dict(d.names)
    assert "1550 nm" in texts and "10 km" in texts


def test_a_relay_is_drawn_top_down_between_its_users():
    module = import_source(EXAMPLES / "mpqkd")
    d = drawn(module.build(), *((p.name, p.instruments) for p in module.PARTIES))
    assert sorted(d.frames, key=d.frames.get) == ["ALICE", "CHARLIE", "BOB"]
    x = {n: d.middle(n)[0] for n in d.symbols}
    assert x["ALICE-LD"] < x["ALICE-SPL"] < x["CHARLIE"] < x["BOB-SPL"] < x["BOB-LD"]
    assert d.middle("CHARLIE")[1] < d.middle("DET-L")[1] == d.middle("DET-R")[1]


def test_a_part_wired_the_wrong_way_round_is_turned():
    """Light enters the attenuator by p2 and the coupler by b1, so both are drawn turned,
    and the light still runs left to right."""
    parts = {"LD": Laser, "VOA": Attenuator, "ISO": Isolator, "BS": Coupler}
    parts |= {"DET-0": SinglePhotonDetector, "DET-1": SinglePhotonDetector}
    wires = "LD.out VOA.p2", "VOA.p1 ISO.p1", "ISO.p2 BS.b1", "BS.a1 DET-0.inp"
    d = drawn(bench(parts, *wires, "BS.a2 DET-1.inp"))
    x = [d.middle(n)[0] for n in ("LD", "VOA", "ISO", "BS", "DET-0")]
    assert x == sorted(x) and d.crossings() == 0


def test_light_that_comes_back():
    """A Sagnac loop, whose detector is on the laser's side, and a recirculating loop."""
    parts = {"LD": Laser, "BS": Coupler, "PM": PhaseModulator, "PD": Photodiode}
    parts |= {"OSC": Oscilloscope, "AWG": ArbitraryWaveformGenerator}
    wires = "LD.out BS.a1", "BS.b1 PM.p1", "PM.p2 BS.b2", "BS.a2 PD.inp"
    cables = "PD.rf OSC.ch1", "AWG.ch1 PM.rf", "AWG.ch2 OSC.ch2"
    d = drawn(bench(parts, *wires, *cables))
    assert d.crossings() == 0
    assert d.middle("PD")[0] < d.middle("BS")[0] < d.middle("PM")[0]
    parts = {"LD": Laser, "BS": Coupler, "SPL": FiberSpool, "VOA": Attenuator}
    wires = "LD.out BS.a1", "BS.b2 SPL.p1", "SPL.p2 VOA.p1", "VOA.p2 BS.a2"
    d = drawn(bench(parts | {"PD": Photodiode}, *wires, "BS.b1 PD.inp"))
    assert d.crossings() == 0
    s = bench({"LD": Laser, "BS": Coupler}, "LD.out BS.a1", "BS.b1 BS.b2")
    assert len(drawn(s).fibers) == 2


def test_a_modulator_in_each_arm():
    """The lower one's cables go around the upper one, each on its own way."""
    parts = {"LD": Laser, "BS1": Coupler, "BS2": Coupler, "PM-A": PhaseModulator}
    parts |= {"PM-B": PhaseModulator, "BPD": BalancedPhotodetector}
    parts |= {"AWG": ArbitraryWaveformGenerator, "PSU": DCPowerSupply}
    wires = "LD.out BS1.a1", "BS1.b1 PM-A.p1", "BS1.b2 PM-B.p1", "PM-A.p2 BS2.a1"
    wires += "PM-B.p2 BS2.a2", "BS2.b1 BPD.inp_plus", "BS2.b2 BPD.inp_minus"
    cables = "AWG.ch1 PM-A.rf", "AWG.ch2 PM-B.rf", "PSU.ch1 PM-A.bias"
    cables += "PSU.ch2 PM-B.bias", "BPD.rf OSC.ch1", "BPD.mon_plus OSC.ch2"
    s = bench(parts | {"OSC": Oscilloscope}, *wires, *cables, "BPD.mon_minus OSC.ch3")
    assert drawn(s).crossings() == 0


def test_a_detector_that_drives_a_part():
    parts = {"LD": Laser, "BS": Coupler, "PD": Photodiode, "SLV": MatingSleeve}
    parts |= {"SW": OpticalSwitch, "A": PowerMeter, "B": PowerMeter}
    wires = "LD.out BS.a1", "BS.b1 SW.a1", "BS.b2 SLV.p1", "SLV.p2 SW.a2"
    wires += "SW.b1 A.inp", "SW.b2 B.inp", "BS.a2 PD.inp", "PD.rf SW.ctrl"
    d = drawn(bench(parts, *wires))
    assert d.crossings() == 0
    assert d.middle("BS")[1] == pytest.approx(d.middle("SLV")[1] - 9, abs=3)


def test_what_is_wired_to_nothing():
    """No source, no optics, loose parts in rows, a terminated port, and nothing."""
    assert drawn(Setup("Empty")).symbols == {}
    s = bench({"VOA": Attenuator, "BS": Coupler, "PD": Photodiode}, "VOA.p2 BS.a1")
    s.connect("BS.b1", "PD.inp")
    s.terminate_spares()
    assert sum(name.startswith("TRM") for name in drawn(s).symbols) == 3
    parts = {"AWG": ArbitraryWaveformGenerator, "OSC": Oscilloscope}
    parts |= {"ESA": SpectrumAnalyzer, "PSU": DCPowerSupply}
    drawn(bench(parts, "AWG.ch1 OSC.ch1", "AWG.ch2 ESA.inp"))
    loose = {f"VOA-{i}": Attenuator for i in range(9)} | {"OSC": Oscilloscope}
    d = drawn(bench({"LD": Laser, "IM": IntensityModulator} | loose, "LD.out IM.p1"))
    assert len({d.middle(f"VOA-{i}")[1] for i in range(9)}) == 2
    # a terminator on nothing, an open cord and a cord into a terminator show nothing
    s = bench({"LD": Laser, "PD": Photodiode}, "LD.out PD.inp")
    s.disconnect("PD.inp")
    assert drawn(s).fibers == {}


def test_an_instrument_below_that_drives_a_part():
    """One with two-way ports only: its cable comes up beside the part, to the top."""

    class Lock(Component):
        category, prefix, label = "instrument", "LOCK", "Lock box"

        def _build(self):
            self.add_port("io", "electrical", "bidi", "In and out")

    try:
        parts = {"LD": Laser, "PM": PhaseModulator, "LOCK": Lock}
        d = drawn(bench(parts, "LD.out PM.p1", "LOCK.io PM.bias"))
        assert d.symbols["LOCK"][1] > d.symbols["PM"][3]
        (cable,) = d.cables.values()
        assert min(y for _, y in cable) < d.symbols["PM"][1]
    finally:
        Component.registry.pop("Lock", None)


def test_a_long_name_makes_room_for_itself():
    names = [f"A-VERY-LONG-NAME-FOR-PART_{i}" for i in range(4)]
    s = bench(dict.fromkeys(names, Attenuator) | {"LD": Laser}, f"LD.out {names[0]}.p1")
    for a, b in zip(names, names[1:]):
        s.connect(f"{a}.p2", f"{b}.p1")
    drawn(s)


# ---- parties ---------------------------------------------------------------------------
def users(*names: str) -> tuple[Setup, list]:
    """A laser, a coupler and a spool for each user, and a relay with a detector."""
    s = Setup("Users")
    for n in names:
        s.add(Laser(f"{n}-LD"), Coupler(f"{n}-BS"), FiberSpool(f"{n}-SPL"))
        s.connect(f"{n}-LD.out", f"{n}-BS.a1")
        s.connect(f"{n}-BS.b1", f"{n}-SPL.p1")
    s.add(Coupler("RELAY-1"), Coupler("RELAY-2"), PhotonCounter("TAGGER"))
    for i in range(3):
        s.connect(s.add(SinglePhotonDetector(f"DET-{i}")).out, f"TAGGER.ch{i + 1}")
    parties = [(n, (f"{n}-LD", f"{n}-BS")) for n in names]
    return s, [*parties, ("RELAY", ("RELAY-1", "RELAY-2", "TAGGER"))]


def test_three_users_of_one_relay():
    """Two of them on the same side: their fibers come in one inside the other."""
    s, parties = users("ALICE", "BOB", "DAVE")
    s.connect("ALICE-SPL.p2", "RELAY-1.a1")
    s.connect("BOB-SPL.p2", "RELAY-1.a2")
    s.connect("DAVE-SPL.p2", "RELAY-2.a2")
    s.connect("RELAY-1.b2", "RELAY-2.a1")
    for port, det in (("1.b1", 0), ("2.b1", 1), ("2.b2", 2)):
        s.connect(f"RELAY-{port}", f"DET-{det}.inp")
    d = drawn(s, *parties)
    assert d.crossings() == 0
    assert sorted(d.frames, key=d.frames.get) == ["ALICE", "BOB", "RELAY", "DAVE"]


def test_a_fiber_that_passes_the_relay():
    s, parties = users("ALICE", "BOB")
    for n, port in (("ALICE", "a1"), ("BOB", "a2")):
        s.connect(f"{n}-SPL.p2", f"RELAY-1.{port}")
        s.add(Coupler(f"{n}-BS2"))
        s.connect(f"{n}-BS.b2", f"{n}-BS2.a1")
        s.connect(f"{n}-BS2.b1", f"RELAY-2.{port}")
    s.add(Photodiode("BOB-PD"))
    s.connect("ALICE-BS2.b2", "BOB-PD.inp")
    s.connect("RELAY-1.b1", "DET-0.inp")
    s.connect("RELAY-2.b1", "DET-1.inp")
    parties[1] = ("BOB", (*parties[1][1], "BOB-PD"))
    d = drawn(s, *parties)
    assert d.crossings() == 0
    assert sorted(d.frames, key=d.frames.get) == ["ALICE", "RELAY", "BOB"]


def test_stations_in_a_ring_and_light_both_ways():
    names = ("ALICE", "BOB", "CHARLIE")
    s = Setup("Ring")
    for n in names:
        s.add(Laser(f"{n}-LD"), IntensityModulator(f"{n}-IM"), Photodiode(f"{n}-PD"))
        s.connect(f"{n}-LD.out", f"{n}-IM.p1")
    for a, b in zip(names, names[1:] + names[:1]):
        s.connect(f"{a}-IM.p2", f"{b}-PD.inp")
    parties = [(n, (f"{n}-LD", f"{n}-IM", f"{n}-PD")) for n in names]
    assert set(drawn(s, *parties).frames) == set(names)


def test_a_part_of_no_party_stands_outside_the_frames():
    s, parties = users("ALICE", "BOB")
    s.connect("ALICE-SPL.p2", "RELAY-1.a1")
    s.connect("BOB-SPL.p2", "RELAY-1.a2")
    s.add(Laser("LD-9"), Photodiode("PD-9"), Oscilloscope("OSC-9"), PowerMeter("P"))
    s.connect("LD-9.out", "PD-9.inp")
    s.connect("PD-9.rf", "OSC-9.ch1")
    d = drawn(s, *parties)
    edge = max(x1 for _, _, x1, _ in d.frames.values())
    assert all(d.symbols[n][0] > edge for n in ("LD-9", "PD-9", "OSC-9", "P"))
    # one that is wired to a party's part goes with it, though no party lists it
    x0, _, x1, _ = d.frames["ALICE"]
    assert x0 < d.middle("ALICE-SPL")[0] < x1


# ---- the file --------------------------------------------------------------------------
def test_the_svg_stands_alone():
    """Plain SVG for any program that takes one: no styles, scripts or links, and names
    escaped."""
    s = bench({"LD": Laser, "PD": Photodiode}, "LD.out PD.inp")
    s.name = 'Fringes at < 1 % & "more"'
    d = drawn(s, ("A < B & C", ("LD", "PD")))
    assert d.svg.startswith('<svg xmlns="http://www.w3.org/2000/svg" ')
    title = ET.fromstring(d.svg)[0]
    assert title.tag.endswith("title") and title.text == s.name
    assert set(d.frames) == {"A < B & C"}
    for word in ("<style", "<script", "href", "url(", "var(", "foreignObject", "nan"):
        assert word not in d.svg
    assert schematic(s)._repr_svg_() == schematic(s).to_svg()


def test_the_metadata_names_phoq_and_its_version_as_the_creator(monkeypatch):
    s = bench({"LD": Laser, "PD": Photodiode}, "LD.out PD.inp")
    dc, cc = "{http://purl.org/dc/elements/1.1/}", "{http://creativecommons.org/ns#}"

    def creator():
        root = ET.fromstring(schematic(s).to_svg())
        assert root[1].tag.endswith("}metadata")  # after the title, which comes first
        return root[1].findtext(f".//{dc}creator/{cc}Agent/{dc}title")

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    homepage = project["project"]["urls"]["Homepage"]
    assert creator() == f"phoq {phoq.__version__}, {homepage}"
    monkeypatch.setattr(phoq, "__version__", "9.8.7")
    assert creator() == f"phoq 9.8.7, {homepage}"


def test_the_same_setup_gives_the_same_bytes():
    """In any process: nothing depends on the order of a set."""
    code = (
        "import sys; from phoq.__main__ import main; main(['export', '--protocol',"
        " 'examples/bb84', '--party', 'examples/bb84/eve.py', '--format', 'schematic'])"
    )
    runs = [
        subprocess.Popen(
            [sys.executable, "-c", code],
            cwd=ROOT,
            env=os.environ | {"PYTHONHASHSEED": seed, "PYTHONUTF8": "1"},
            stdout=subprocess.PIPE,
        )
        for seed in ("1", "2")
    ]
    one, two = (run.communicate(timeout=60)[0] for run in runs)
    assert one == two and one.count(b'class="party"') == 3


# ---- the ways to it --------------------------------------------------------------------
def test_the_command_line_draws_a_setup_or_a_protocol(tmp_path, capsys):
    out = tmp_path / "setup.svg"
    link = str(EXAMPLES / "modulated_link.py")
    main(["export", link, "--format", "schematic", "-o", str(out)])
    assert capsys.readouterr().out == f"wrote {out}\n"
    text = out.read_text(encoding="utf-8")
    assert "<title>Modulated link</title>" in text and 'class="party"' not in text
    main(["export", str(EXAMPLES / "mpqkd"), "--format", "schematic"])
    assert capsys.readouterr().out.count('class="party"') == 3
    with pytest.raises(SystemExit, match="give a setup's file"):
        main(["export", "--format", "schematic"])
    # the other formats have no use for a package's parties, and don't ask for its build()
    package = tmp_path / "bench"
    package.mkdir()
    code = "from phoq import Laser, Setup\nPARTIES = ()\nsetup = Setup('Bench')\n"
    (package / "__init__.py").write_text(code + "setup.add(Laser('LD'))\n")
    main(["export", str(package), "--format", "json"])
    assert '"name": "Bench"' in capsys.readouterr().out


def test_the_server_serves_the_schematic_as_the_setup_is_now():
    from fastapi.testclient import TestClient

    from phoq.server import create_app

    setup = bench({"LD": Laser, "VOA": Attenuator}, "LD.out VOA.p1")
    with TestClient(create_app(setup)) as client:
        r = client.get("/api/export/schematic")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/svg+xml")
        assert r.text == schematic(setup).to_svg() and "10.0 dB" in r.text
        client.patch("/api/components/VOA", json={"params": {"attenuation_db": 3}})
        assert ">3.0 dB<" in client.get("/api/export/schematic").text


def test_the_documents_pictures_are_the_drawings_of_now(monkeypatch):
    """Whichever version of phoq drew them: a release needs no new pictures."""
    tool = import_source(ROOT / "tools" / "schematic" / "build.py")
    monkeypatch.setattr(phoq, "__version__", "a later one")
    for file, svg in tool.pictures().items():
        there = (ROOT / "docs" / "images" / file).read_text(encoding="utf-8")
        there = re.sub("phoq [^ ]+, https", "phoq a later one, https", there)
        assert there == svg, (
            f"{file} is not the current drawing; rebuild it with"
            " `uv run python tools/schematic/build.py`"
        )
    listed = {name for names in tool.ROWS.values() for name in names}
    assert listed == {*symbols.SYMBOLS, "FiberTerminator"}


def test_the_lab_gives_every_color_of_the_drawing_one_of_its_own():
    """The 2D view is dark: a color its style sheet missed would show up as black."""
    css = (ROOT / "src" / "phoq" / "web" / "style.css").read_text(encoding="utf-8")
    module = import_source(EXAMPLES / "iq_modulator.py")
    svg = schematic(module.build()).to_svg()
    used = set(re.findall(r'(stroke|fill)="(#\w+)"', svg))
    used |= {("stroke", symbols.SOFT)}  # the frames
    assert len(used) >= 6
    for kind, color in used:
        assert f'#schematic [{kind}="{color}"]' in css, (kind, color)
