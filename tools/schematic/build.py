"""Draw the documentation's schematics: two examples side by side for the main README,
and the symbols and the MP-QKD example for docs/README.md.

    uv run python tools/schematic/build.py

They are phoq's own drawings (phoq.drawing), so rebuild them after changing a symbol,
the layout or one of these examples (tests/test_schematic.py fails until you do).
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

from phoq import Attenuator, Component, Schematic, Setup, schematic
from phoq.loading import import_source
from phoq.symbols import CABLE, FIBER, FIBER_WIDTH, FONT, INK, SIGNS, SOFT, SYMBOLS

ROOT = Path(__file__).resolve().parents[2]
IMAGES = ROOT / "docs" / "images"
SVG = "http://www.w3.org/2000/svg"
CELL = 84, 98
"""Width and height of a symbol's place on the sheet."""

ROWS = {
    "Sources and modulators": (
        "Laser",
        "PhaseModulator",
        "IntensityModulator",
        "IQModulator",
        "OpticalSwitch",
    ),
    "Passive parts": (
        "Coupler",
        "Attenuator",
        "FiberSpool",
        "OpticalDelayLine",
        "PhaseShifter",
        "Isolator",
        "MatingSleeve",
        "FiberTerminator",
    ),
    "Detectors": (
        "Photodiode",
        "SinglePhotonDetector",
        "BalancedPhotodetector",
        "PowerMeter",
    ),
    "Instruments": (
        "ArbitraryWaveformGenerator",
        "DCPowerSupply",
        "Oscilloscope",
        "SpectrumAnalyzer",
        "PhotonCounter",
        "RoomTemperatureController",
    ),
}
"""The component types on the sheet, row by row; a last row has the lines and signs."""


def drawing_of(name: str) -> ET.Element:
    """A component type's symbol as a schematic draws it, without its name."""
    setup = Setup("One part")
    if name == "FiberTerminator":
        part = setup.terminate(setup.add(Attenuator("HOST")).p1)
    else:
        part = setup.add(Component.registry[name]("PART"))
    root = ET.fromstring(schematic(setup).to_svg())
    drawing = next(e for e in root if e.get("data-name") == part.name)
    for child in list(drawing):
        if child.tag in (f"{{{SVG}}}title", f"{{{SVG}}}text"):
            drawing.remove(child)
    return drawing


def cell(name: str, x: float, y: float) -> str:
    """A component type's symbol around (x, y) with its fibers, and its label below."""
    cls, fibers = Component.registry[name], ""
    if name == "FiberTerminator":  # a mark around the port it closes
        x0, y0 = (
            float(v) for v in drawing_of(name)[0].get("d")[1:].split("L")[0].split()
        )
        place = f"translate({x + 4 - x0:.1f} {y - y0:.1f})"
    else:
        place, symbol = f"translate({x:g} {y:g})", SYMBOLS[name]
        for port in cls("PART").ports.values():
            if port.kind == "optical":
                px, py = symbol.ports[port.name]
                out = -7 if symbol.side(port.name) == "W" else 7
                fibers += stroke(f"M{x + px:g} {y + py:g}h{out}", FIBER, FIBER_WIDTH)
    drawing = drawing_of(name)
    drawing.set("transform", place)
    for key in ("class", "data-name"):
        del drawing.attrib[key]
    return fibers + ET.tostring(drawing, "unicode") + label(cls.label, x, y + 38)


def stroke(d: str, color: str, width: float) -> str:
    return f'<path d="{d}" fill="none" stroke="{color}" stroke-width="{width:g}"/>'


def label(text: str, x: float, y: float) -> str:
    lines = [""]
    for word in text.split():
        if lines[-1] and len(lines[-1]) + len(word) > 17:
            lines.append("")
        lines[-1] = f"{lines[-1]} {word}".strip()
    return "".join(
        f'<text x="{x:g}" y="{y + 9.5 * i:g}" font-size="8" text-anchor="middle"'
        f' fill="{SOFT}">{t}</text>'
        for i, t in enumerate(lines)
    )


def heading(text: str, y: float) -> str:
    return (
        f'<text x="12" y="{y:g}" font-size="9.5" font-weight="700"'
        f' fill="{INK}">{text}</text>'
    )


def symbol_sheet() -> str:
    """Every symbol, with the label of its component type."""
    ET.register_namespace("", SVG)
    (dx, dy), out = CELL, []
    for row, (title, names) in enumerate(ROWS.items()):
        out.append(heading(title, 20 + dy * row))
        middle = 58 + dy * row
        out += [cell(n, 12 + dx * (i + 0.5), middle) for i, n in enumerate(names)]
    top = dy * len(ROWS)
    out.append(heading("Lines, and signs under electrical inputs", 20 + top))
    x, y = 12 + dx / 2, 46 + top
    tip = f'<path d="M{x + dx + 15:g} {y - 2.4:g}l5 2.4l-5 2.4Z" fill="{CABLE}"/>'
    out += [
        stroke(f"M{x - 20:g} {y:g}h40", FIBER, FIBER_WIDTH),
        label("Fiber patch cord", x, y + 22),
        stroke(f"M{x + dx - 20:g} {y:g}h38", CABLE, 1.05) + tip,
        label("Electrical cable", x + dx, y + 22),
    ]
    for i, (sign, text) in enumerate(
        {"rf": "RF drive", "dc": "DC bias", "control": "Control level"}.items(), 2
    ):
        at = f'transform="translate({x + dx * i:g} {y:g})"'
        out += [f"<g {at}>{SIGNS[sign]}</g>", label(text, x + dx * i, y + 22)]
    width, height = 24 + dx * max(map(len, ROWS.values())), top + 84
    return (
        f'<svg xmlns="{SVG}" width="{width}" height="{height}"'
        f' viewBox="0 0 {width} {height}" font-family="{FONT}">\n'
        "<title>The symbols of phoq's schematics</title>\n"
        '<rect width="100%" height="100%" fill="#fff"/>\n'
        + "\n".join(out).replace(f' xmlns="{SVG}"', "")
        + "\n</svg>\n"
    )


def side_by_side(
    drawings: dict[str, Schematic], gap: float = 12, scale: float = 1.2
) -> str:
    """Several schematics in one picture, at one scale, each on a white card under its
    name."""
    boxed = []
    for name, drawing in drawings.items():
        svg = drawing.to_svg()
        box = [float(v) for v in re.search('viewBox="([^"]+)"', svg)[1].split()]
        body = svg.partition("</metadata>\n")[2].removesuffix("</svg>\n")
        boxed.append((name, box, body))
    head, tallest = 24, max(box[3] for _, box, _ in boxed)
    x, high, cards = 0.5, head + tallest, []
    for name, (x0, y0, wide, tall), body in boxed:
        across, down = x - x0, head + (tallest - tall) / 2 - y0
        cards += [
            f'<rect x="{x:.1f}" y="0.5" width="{wide:.1f}" height="{high:.1f}"'
            ' rx="6" fill="#fff" stroke="#d1d9e0"/>',
            f'<text x="{x + 12:.1f}" y="19" font-size="9.5" fill="{SOFT}">'
            f"{name}</text>",
            f'<g transform="translate({across:.1f} {down:.1f})">\n{body}</g>',
        ]
        x += wide + gap
    width, height = x - gap + 0.5, high + 1
    return (
        f'<svg xmlns="{SVG}" width="{width * scale:.0f}" height="{height * scale:.0f}"'
        f' viewBox="0 0 {width:.1f} {height:.1f}" font-family="{FONT}">\n'
        f"<title>phoq schematics: {', '.join(drawings)}</title>\n"
        + "\n".join(cards)
        + "\n</svg>\n"
    )


def examples() -> str:
    """A bench, and a protocol with a frame around each party's parts."""
    link = Setup.load(ROOT / "examples" / "modulated_link.py")
    bb84 = import_source(ROOT / "examples" / "bb84")
    return side_by_side(
        {
            "modulated_link.py": schematic(link),
            # without Eve's station, whatever else has been loaded
            "bb84": schematic(bb84.build(eve=False), bb84.PARTIES),
        }
    )


def mpqkd() -> str:
    """The MP-QKD example, on white so that it reads on a dark page too."""
    protocol = import_source(ROOT / "examples" / "mpqkd")
    svg = schematic(protocol.build(), protocol.PARTIES).to_svg()
    x, y, *_ = svg.partition('viewBox="')[2].split()
    paper = f'<rect x="{x}" y="{y}" width="100%" height="100%" fill="#fff"/>'
    return svg.replace("</metadata>\n", f"</metadata>\n{paper}\n", 1)


def pictures() -> dict[str, str]:
    """Each picture by its file name in docs/images."""
    return {
        "symbols.svg": symbol_sheet(),
        "schematic.svg": mpqkd(),
        "schematic-examples.svg": examples(),
    }


if __name__ == "__main__":
    for file, svg in pictures().items():
        (IMAGES / file).write_text(svg, encoding="utf-8")
        print(f"wrote {IMAGES / file}")
