"""The 2D symbols that a schematic is drawn with (:mod:`phoq.drawing`), one for each
component type.

They are phoq's own set, close to what fiber-optics papers draw; they follow no
published standard. Each is drawn around (0, 0) in SVG's coordinates, x to the right and
y down, with the light running left to right along y = 0. One unit is 1 px at the
drawing's own size, where a part's name is 8.5 px high.

:data:`SYMBOLS` holds them by class name. A component type that is not in it is drawn as
its nearest base class that is, if their ports are the same, or else as a plain box with
its ports around it (:func:`plain_box`). To give one a symbol of its own::

    from phoq.symbols import SYMBOLS, Symbol, box, line

    SYMBOLS["Circulator"] = Symbol(
        24, 24, box(24, 24, 12) + line("M-5 0A5 5 0 1 1 0 5"),
        {"p1": (-12, 0), "p2": (12, -6), "p3": (12, 6)},
    )
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

from .core import Component, Port

INK = "#1a1a1a"
"""Color of the symbols and the names."""

FIBER = "#b3261e"
"""Color of the fibers."""

CABLE = "#475569"
"""Color of the electrical cables."""

SOFT = "#64748b"
"""Color of the values under the names and of the parties' frames."""

FIBER_WIDTH = 1.8
"""Line width of a fiber."""

STUB = 4.0
"""Length of the short line that marks an electrical port on the edge of a box."""

INSTRUMENT_HEIGHT = 30.0
"""Height of every instrument's box, so that they stand in even rows."""

SIGN_ROW = 9.0
"""Height of the row of signs inside a box, under its electrical ports."""


def box(width: float, height: float, radius: float = 2.5, low: float = 0.0) -> str:
    """A rectangle with round corners, centered on (0, 0), or reaching ``low`` below the
    light and the rest of its height above it."""
    top = low - height if low else -height / 2
    return (
        f'<rect x="{-width / 2:g}" y="{top:g}" width="{width:g}" height="{height:g}"'
        f' rx="{radius:g}"/>'
    )


def line(d: str, width: float = 1.3, color: str = INK, dashes: str = "") -> str:
    """The path ``d`` as a line, not filled."""
    dash = f' stroke-dasharray="{dashes}"' if dashes else ""
    return (
        f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width:g}"{dash}/>'
    )


def arrow(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    head: float = 5.0,
    spread: float = 28.0,
    width: float = 1.2,
) -> str:
    """A line from (x0, y0) to an open arrowhead at (x1, y1): two strokes of length
    ``head``, ``spread`` degrees to each side."""
    back = math.atan2(y0 - y1, x0 - x1)
    (xa, ya), (xb, yb) = (
        (x1 + head * math.cos(back + s), y1 + head * math.sin(back + s))
        for s in (math.radians(spread), -math.radians(spread))
    )
    return line(
        f"M{x0:g} {y0:g}L{x1:g} {y1:g}"
        f"M{xa:.2f} {ya:.2f}L{x1:g} {y1:g}L{xb:.2f} {yb:.2f}",
        width,
    )


SIGNS = {
    "rf": line("M-3.3 0C-2.2 -3.2 -1.1 -3.2 0 0S2.2 3.2 3.3 0", 1),
    "dc": line("M-3.3 -1.3H3.3M-3.3 1.4H-1.8M-0.75 1.4H0.75M1.8 1.4H3.3", 1),
    "control": line("M-3.3 2H-1.6V-2H1.6V2H3.3", 1),
}
"""What an electrical port takes, drawn inside the box under it: a sine for RF, the
direct-current sign for DC, a pulse for a control level."""


@dataclass(frozen=True)
class Symbol:
    """How a component type is drawn."""

    width: float
    """Of its box, along the light."""

    height: float
    """Of its box, across the light."""

    body: str
    """The drawing, as SVG elements."""

    ports: dict[str, tuple[float, float]] = field(default_factory=dict)
    """Where each port is: an optical one on the box's left or right edge, an electrical
    input ``STUB`` above the box and an electrical output on its right edge. Left empty
    for an instrument (``screen``)."""

    low: float = 0.0
    """How far the box reaches below the light; 0 means half its height."""

    overhang: float = 0.0
    """How far the drawing reaches above the light, where that is beyond the box and the
    ports."""

    signs: dict[str, str] = field(default_factory=dict)
    """The sign inside the box under an electrical port, a key of :data:`SIGNS`."""

    marks: tuple[tuple[float, float, str], ...] = ()
    """Plus and minus signs, as (x, y, "+" or "-"), upright however the part is
    turned."""

    upright: bool = False
    """The drawing never turns with the light, only its ports do: a gauge, a letter."""

    reversible: bool = False
    """It looks the same upside down, so its ports may swap places to save a
    crossing."""

    screen: bool = False
    """An instrument: its connectors go on the edge that faces the optics."""

    def __post_init__(self) -> None:
        for name, (x, y) in self.ports.items():
            if abs(x) < self.width / 2 and y >= 0:
                raise ValueError(
                    f"port {name} at ({x:g}, {y:g}): a port goes on the left or right"
                    f" edge (x = ±{self.width / 2:g}) or above the box"
                )

    @property
    def below(self) -> float:
        """How far the box reaches below the light."""
        return self.low or self.height / 2

    @property
    def above(self) -> float:
        """How far the drawing reaches above the light, ports included."""
        ports = [-y for _, y in self.ports.values()]
        return max(self.height - self.below, self.overhang, *ports)

    def side(self, port: str) -> str:
        """The side a port is on: "W" left, "E" right or "N" above."""
        x, _ = self.ports[port]
        if abs(x) < self.width / 2:
            return "N"
        return "W" if x < 0 else "E"


# ---- parts of the drawings -----------------------------------------------------------
def _through(width: float, y: float = 0.0) -> dict[str, tuple[float, float]]:
    """The ports of a part that light passes straight through."""
    return {"p1": (-width / 2, y), "p2": (width / 2, y)}


def _dee(x: float, y: float, r: float) -> str:
    """A photodiode: a D whose flat side takes the light."""
    return (
        f'<path d="M{x:g} {y - r:g}H{x + 5:g}A{r:g} {r:g} 0 0 1 {x + 5:g} {y + r:g}'
        f'H{x:g}Z"/>'
    )


def _dot(x: float, y: float, r: float) -> str:
    return f'<circle cx="{x:g}" cy="{y:g}" r="{r:g}" fill="{INK}" stroke="none"/>'


def _mach_zehnder(x0: float, x1: float, y: float = 0.0, d: float = 4.5) -> str:
    """The path of a waveguide split in two and joined again."""
    a, b = x0 + 4, x1 - 4
    upper = f"M{x0:g} {y:g}H{a:g}L{a + 5:g} {y - d:g}H{b - 5:g}L{b:g} {y:g}H{x1:g}"
    lower = f"M{a:g} {y:g}L{a + 5:g} {y + d:g}H{b - 5:g}L{b:g} {y:g}"
    return upper + lower


def _modulator(width: float, height: float, low: float, body: str, **inputs) -> Symbol:
    """A modulator: its waveguide, and over it its electrical inputs, given as
    name=(x, sign)."""
    y = low - height - STUB
    return Symbol(
        width,
        height,
        box(width, height, 1.5, low) + body,
        _through(width) | {name: (x, y) for name, (x, _) in inputs.items()},
        low=low,
        signs={name: sign for name, (_, sign) in inputs.items()},
    )


def _instrument(trace: str, width: float = 50.0) -> Symbol:
    """A box with a screen."""
    screen = (
        f'<rect x="{5 - width / 2:g}" y="-10" width="{width - 10:g}" height="20"'
        ' rx="1.5" stroke-width="0.9"/>'
    )
    body = box(width, INSTRUMENT_HEIGHT) + screen + trace
    return Symbol(width, INSTRUMENT_HEIGHT, body, screen=True)


# ---- the symbols ---------------------------------------------------------------------
SYMBOLS: dict[str, Symbol] = {
    # a laser diode and the light it gives off
    "Laser": Symbol(
        34,
        24,
        box(34, 24)
        + f'<path d="M-11 -6.5L1.5 0L-11 6.5Z" fill="{INK}"/>'
        + line("M1.5 -6.5V6.5")
        + arrow(5, -2.5, 10, -7.5, 3.4, 38, 1)
        + arrow(8, 1.5, 13, -3.5, 3.4, 38, 1),
        {"out": (17, 0)},
    ),
    # the arrow of something adjustable, its head clear of the box
    "Attenuator": Symbol(
        22,
        15,
        box(22, 15, 2) + arrow(-15.5, 12, 15.5, -12, 5, 28, 1.25),
        _through(22),
        overhang=12,
        upright=True,
    ),
    "FiberSpool": Symbol(
        36,
        4,
        "".join(
            f'<circle cx="{x}" cy="-9" r="9" fill="none" stroke="{FIBER}"'
            ' stroke-width="1.5"/>'
            for x in (-6, 0, 6)
        )
        + line("M-18 0H18", FIBER_WIDTH, FIBER),
        _through(36),
        overhang=18,
    ),
    # the two connectors that meet in it
    "MatingSleeve": Symbol(
        12,
        12,
        line("M-6 0H6", FIBER_WIDTH, FIBER) + line("M-2 -5.5V5.5M2 -5.5V5.5", 1.5),
        _through(12),
    ),
    # two fibers brought together over the coupling region
    "Coupler": Symbol(
        36,
        18,
        line(
            "M-18 -9C-9 -9 -8 -1.6 0 -1.6S9 -9 18 -9M-18 9C-9 9 -8 1.6 0 1.6S9 9 18 9",
            FIBER_WIDTH,
            FIBER,
        )
        + line("M-7 -4.5H7V4.5H-7Z"),
        {"a1": (-18, -9), "a2": (-18, 9), "b1": (18, -9), "b2": (18, 9)},
        reversible=True,
    ),
    "PhaseShifter": Symbol(
        26,
        20,
        box(26, 20) + '<circle r="4.6" fill="none"/>' + line("M0 -7.5V7.5"),
        _through(26),
        upright=True,
    ),
    # a carriage that slides along the light's path
    "OpticalDelayLine": Symbol(
        42,
        20,
        box(42, 20, 1.5)
        + line("M-21 4H21", 1.6, FIBER)
        + '<path d="M-5 0.5H5V7.5H-5Z" stroke-width="1.2"/>'
        + arrow(0, -5, 10, -5, 3.2, 40, 1)
        + arrow(0, -5, -10, -5, 3.2, 40, 1),
        _through(42, 4),
    ),
    "Isolator": Symbol(
        28, 16, box(28, 16, 8) + arrow(-8, 0, 8, 0, 5, 38, 1.4), _through(28)
    ),
    "PhaseModulator": _modulator(
        42,
        26,
        9,
        line(
            "M-15 0C-12.5 -6.5 -10 -6.5 -7.5 0S-2.5 6.5 0 0 5 -6.5 7.5 0 12.5 6.5 15 0",
            1.2,
        ),
        rf=(-10, "rf"),
        bias=(10, "dc"),
    ),
    "IntensityModulator": _modulator(
        42,
        25,
        9,
        line(_mach_zehnder(-21, 21), 1.1),
        rf=(-10, "rf"),
        bias=(10, "dc"),
    ),
    # a Mach–Zehnder in each arm of a third
    "IQModulator": _modulator(
        58,
        39,
        15,
        line(
            "M-29 0H-24L-19 -8M-24 0L-19 8M19 -8L24 0H29M19 8L24 0"
            + _mach_zehnder(-19, 19, -8, 3.6)
            + _mach_zehnder(-19, 19, 8, 3.6),
            1.1,
        ),
        rf_i=(-20, "rf"),
        rf_q=(-10, "rf"),
        bias_i=(0, "dc"),
        bias_q=(10, "dc"),
        bias_p=(20, "dc"),
    ),
    # the bar state's routes solid, the cross state's dashed
    "OpticalSwitch": Symbol(
        36,
        36,
        box(36, 36, 2.5, 14)
        + line("M-18 -9H18M-18 9H18", 1.6, FIBER)
        + line("M-11 -9L11 9M-11 9L11 -9", 1.2, FIBER, "2.6 2"),
        {
            "a1": (-18, -9),
            "a2": (-18, 9),
            "b1": (18, -9),
            "b2": (18, 9),
            "ctrl": (0, -22 - STUB),
        },
        low=14,
        signs={"ctrl": "control"},
        reversible=True,
    ),
    "Photodiode": Symbol(14, 18, _dee(-7, 0, 9), {"inp": (-7, 0), "rf": (7, 0)}),
    "SinglePhotonDetector": Symbol(
        14,
        18,
        _dee(-7, 0, 9) + _dot(-0.5, 0, 2.2),
        {"inp": (-7, 0), "out": (7, 0)},
    ),
    # both photodiodes, each with its monitor output, and the amplifier of their
    # difference, the RF output
    "BalancedPhotodetector": Symbol(
        48,
        40,
        box(48, 40)
        + _dee(-20.5, -9, 6)
        + _dee(-20.5, 9, 6)
        + line("M-5 -9V-15H24M-5 9V15H24", 0.8, CABLE)
        + line("M-9.5 -9H-5V-4.5H0M-9.5 9H-5V4.5H0M16 0H24", 1.1)
        + '<path d="M0 -9.5L16 0L0 9.5Z" stroke-width="1.2"/>',
        {
            "inp_plus": (-24, -9),
            "inp_minus": (-24, 9),
            "rf": (24, 0),
            "mon_plus": (24, -15),
            "mon_minus": (24, 15),
        },
        marks=((3.9, -4.1, "+"), (3.9, 4.1, "-")),
        reversible=True,
    ),
    "PowerMeter": Symbol(
        28,
        22,
        box(28, 22) + line("M-9 5A10 10 0 0 1 9 5M0 5L5 -3", 1.2),
        {"inp": (-14, 0)},
        upright=True,
    ),
    "ArbitraryWaveformGenerator": _instrument(
        line("M-14 0C-10.5 -9 -7 -9 -3.5 0S3.5 9 7 0 12.5 -8 14 -3")
    ),
    "DCPowerSupply": _instrument(line("M-10 -3H10M-10 3H-5.5M-2.2 3H2.2M5.5 3H10")),
    "Oscilloscope": _instrument(
        line("M0 -9V9M-19 0H19", 0.6, SOFT)
        + line(
            "M-15 0C-12.5 -8.5 -10 -8.5 -7.5 0S-2.5 8.5 0 0 5 -8.5 7.5 0 12.5 8.5 15 0"
        )
    ),
    "SpectrumAnalyzer": _instrument(
        line("M-17 7L-12 6L-8 7L-4 5.5L0 -7L4 5.5L8 7L12 6L17 7")
    ),
    "PhotonCounter": _instrument(
        line("M-15 7V0M-9 7V-6M-3 7V-1M3 7V-7M9 7V1M15 7V-3", 1.6)
    ),
    "RoomTemperatureController": _instrument(
        line("M-9.7 1.7V-5A1.7 1.7 0 0 1 -6.3 -5V1.7A2.9 2.9 0 1 1 -9.7 1.7Z", 1)
        + line("M-8 4V-2", 1.3)
        + _dot(-8, 4, 1.3)
        + line("M2 -4.5H12M2 0H9M2 4.5H12", 1)
    ),
}
"""The symbol of each component type, by class name. A patch cord is a line and a
terminator an end mark on the port it closes, so neither has one."""


def symbol_of(c: Component) -> Symbol:
    """The symbol a component is drawn with: its class's in :data:`SYMBOLS`, or that of
    its nearest base class with the same ports, or else a plain box."""
    for cls in type(c).__mro__:
        s = SYMBOLS.get(cls.__name__)
        if s is not None and (s.screen or set(c.ports) <= set(s.ports)):
            return s
    return plain_box(c)


def plain_box(c: Component) -> Symbol:
    """The symbol of a component type without one: a box, its class's ``inputs`` on the
    left and ``outputs`` on the right, its electrical inputs on top and outputs on the
    right too. An electrical input whose label starts with RF, DC or Control gets that
    sign."""
    optical = [p for p in c.ports.values() if p.kind == "optical"]
    if not optical:
        return _instrument("", max(50, 10 * len(c.ports) + 10))
    left: list[Port] = []
    right: list[Port] = []
    for p in optical:
        if p.name in c.inputs or p.direction == "in":
            left.append(p)
        elif p.name in c.outputs or p.direction == "out":
            right.append(p)
        else:
            (left if len(left) <= len(right) else right).append(p)
    electrical = [p for p in c.ports.values() if p.kind == "electrical"]
    right += [p for p in electrical if p.direction == "out"]
    over = [p for p in electrical if p.direction != "out"]
    signs = {p.name: s for p in over if (s := _sign_by_label(p))}
    width = max(36, 10 * len(over) + 10)
    low = max(20, 14 * max(len(left), len(right)) + 6) / 2
    top = low + (SIGN_ROW if signs else 0)
    at = {p.name: (-width / 2, y) for p, y in zip(left, _spread(len(left), 14))}
    at |= {p.name: (width / 2, y) for p, y in zip(right, _spread(len(right), 14))}
    at |= {p.name: (x, -top - STUB) for p, x in zip(over, _spread(len(over), 10))}
    return Symbol(
        width, top + low, box(width, top + low, 2.5, low), at, low=low, signs=signs
    )


def _sign_by_label(port: Port) -> str:
    word = port.label.lower()
    return next((s for s in SIGNS if word.startswith(s)), "")


def _spread(n: int, step: float) -> list[float]:
    """``n`` places ``step`` apart, centered on 0."""
    return [(i - (n - 1) / 2) * step for i in range(n)]


VALUES: dict[str, Callable[[Component], str]] = {
    "Laser": lambda c: _setting(c, "wavelength"),
    "FiberSpool": lambda c: _setting(c, "length"),
    "Attenuator": lambda c: f"{c.attenuation_db:.1f} dB",
    "Coupler": lambda c: f"{100 * c.ratio:.3g}:{100 * (1 - c.ratio):.3g}",
    "OpticalDelayLine": lambda c: c.param_specs()["delay"].format(
        min(c.delay, c.max_delay)
    ),
}
"""The value written under a part's name, by class name: the one a reader needs to
follow the setup, such as a laser's wavelength or a coupler's split ratio."""


def _setting(c: Component, name: str) -> str:
    return c.param_specs()[name].format(getattr(c, name))


def value_of(c: Component) -> str:
    """The value written under a component's name, "" for a type without one."""
    for cls in type(c).__mro__:
        if cls.__name__ in VALUES:
            return VALUES[cls.__name__](c)
    return ""


FONT = "Helvetica, Arial, sans-serif"
"""The drawing's font; all three have the widths below, or nearly."""

_WIDTHS = {
    **dict.fromkeys("ijl", 222),
    **dict.fromkeys(" .:Ift", 278),
    **dict.fromkeys("-r", 333),
    **dict.fromkeys("Jckvsxyz", 500),
    **dict.fromkeys("0123456789_Labdeghnopqu", 556),
    "µ": 576,
    **dict.fromkeys("FTZ", 611),
    **dict.fromkeys("ABEKPSVXY", 667),
    **dict.fromkeys("CDHNRUw", 722),
    **dict.fromkeys("GOQ", 778),
    **dict.fromkeys("Mm", 833),
    "W": 944,
}
"""Helvetica's widths of the characters in names and values, in thousandths of the font
size."""


def text_width(text: str, size: float) -> float:
    """About how wide ``text`` is in the drawing's font."""
    return sum(_WIDTHS.get(ch, 700) for ch in text) * size / 1000
