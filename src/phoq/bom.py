"""A bill of materials: the parts a setup needs, counted, with what each must be.

In Python::

    from phoq import bill_of_materials
    bom = bill_of_materials(setup)
    print(bom.to_markdown())

Parts of one class, one product and one specification share a line, with their count
and names. A part's specification is its :meth:`~phoq.Component.bom_spec`: the
parameters its class lists in ``bom_params``, what a buyer matches rather than how the
part is run. A part with none shows its class description instead. The product is the
part preset it was set up from, vendor and part number, or ``generic`` for phoq's
defaults, where no product has been chosen. A preset part whose datasheet values were
changed since says which, since the part number no longer describes it.

The room temperature controller is the lab's climate, not a part on the bench: it gets
its own section, and the cable to its MOD IN stays out of the electrical connections.
The file lists what else it leaves out. ``phoq export FILE --format bom``, the lab's
Export → Bill of materials and ``GET /api/export/bom`` all write
:meth:`BillOfMaterials.to_markdown`.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass

from .core import Component, Port, Setup

CATEGORY_ORDER = ("source", "modulator", "passive", "cord", "detector", "instrument")
"""The parts list's order: along the light, then the instruments."""

GENERIC = "generic"
"""The product column of a part set up from no preset."""

NOT_LISTED = (
    "Laptops and the network of a protocol run: phoq's parties are code, not parts of"
    " the setup.",
    "Cable and connector types of the electrical connections: phoq models neither.",
    "The optical table, mounts, posts and fiber management.",
    "Parameters the part's settings don't use, such as a CW laser's pulse width, and"
    " those at a value that means none or ideal, such as an oscilloscope's ADC"
    " resolution at 0.",
)
"""What the file says it leaves out."""


@dataclass(frozen=True)
class Line:
    """One line of the parts list: identical parts, counted."""

    part: str
    """The class's label, "Photodiode"."""

    component: str
    """The class's name, "Photodiode"."""

    category: str
    """The class's category, for the list's order."""

    spec: tuple[tuple[str, str], ...]
    """(label, value) pairs; empty when the class lists no parameters."""

    description: str
    """The class's description, shown when ``spec`` is empty."""

    product: str
    """Vendor and part number of the preset, or ``GENERIC``."""

    preset: str
    """The preset's id, ``"generic"`` for none."""

    edited: tuple[str, ...]
    """Labels of the preset's values changed since it was applied."""

    designators: tuple[str, ...]
    """The parts' names, in natural order: FIB-2 before FIB-10."""

    @property
    def quantity(self) -> int:
        return len(self.designators)

    def spec_text(self) -> str:
        """The specification as one line of text."""
        if not self.spec:
            return self.description
        return " · ".join(f"{label}: {value}" for label, value in self.spec)

    def product_text(self) -> str:
        """The product, and the preset values changed since."""
        if not self.edited:
            return self.product
        return f"{self.product}, edited: {', '.join(self.edited)}"


@dataclass(frozen=True)
class Connection:
    """An electrical connection, from an output to an input."""

    source: str
    """Part and port, "FG-1 CH1 out"."""

    target: str
    """Part and port, "IM-1 RF drive in"."""


@dataclass(frozen=True)
class Citation:
    """Where a preset's product data come from."""

    product: str
    """Vendor and part number, as in the Product column."""

    preset: str
    """The preset's id, "thorlabs/det08cfc"."""

    source: str
    """The datasheet: title, revision, document and address, as the preset gives
    them."""


@dataclass
class BillOfMaterials:
    """The parts, electrical connections, environment and datasheets of a setup."""

    setup: str
    """The setup's name."""

    date: _dt.date
    """The day it was made."""

    version: str
    """phoq's version."""

    lines: list[Line]
    """The parts list, along the light and then the instruments."""

    connections: list[Connection]
    """The electrical connections, less the room's."""

    environment: list[str]
    """One sentence per part that sets the lab's environment rather than sits on the
    bench: the room temperature controller."""

    citations: list[Citation]
    """The datasheet of every preset in the setup, once each."""

    @property
    def parts(self) -> int:
        """How many parts in all."""
        return sum(line.quantity for line in self.lines)

    def to_markdown(self) -> str:
        """The bill of materials as a Markdown document."""
        cables = len(self.connections)
        out = [
            f"# Bill of materials: {_text(self.setup)}",
            "",
            f"Generated by phoq {self.version} on {self.date.isoformat()}:"
            f" {self.parts} parts on {len(self.lines)} lines,"
            f" {cables} electrical connection{'' if cables == 1 else 's'}.",
            "",
            "## Parts",
            "",
        ]
        if self.lines:
            out += [
                "| # | Qty | Part | Specification | Product | Designators |",
                "| ---: | ---: | --- | --- | --- | --- |",
            ]
        else:
            out.append("None.")
        for i, line in enumerate(self.lines, 1):
            cells = (
                str(i),
                str(line.quantity),
                line.part,
                line.spec_text(),
                line.product_text(),
                ", ".join(line.designators),
            )
            out.append("| " + " | ".join(_cell(c) for c in cells) + " |")
        if any(line.product == GENERIC for line in self.lines):
            out += [
                "",
                f"*{GENERIC}*: phoq's defaults for the part, no product chosen; the"
                " specification is what to look for.",
            ]
        out += ["", "## Electrical connections", ""]
        if self.connections:
            out += [
                "One cable each; phoq models no cable or connector types.",
                "",
                "| # | From | To |",
                "| ---: | --- | --- |",
            ]
            out += [
                f"| {i} | {_cell(c.source)} | {_cell(c.target)} |"
                for i, c in enumerate(self.connections, 1)
            ]
        else:
            out.append("None.")
        if self.environment:
            out += ["", "## Environment", ""]
            out += [f"- {_text(sentence)}" for sentence in self.environment]
        if self.citations:
            out += ["", "## Sources", "", "Product data come from these presets:", ""]
            for c in self.citations:
                source = _text(c.source or "no source given")
                out.append(f"- {_text(c.product)} (`{c.preset}`): {source}")
        out += ["", "## Not listed", ""]
        out += [f"- {item}" for item in NOT_LISTED]
        return "\n".join(out) + "\n"


def bill_of_materials(setup: Setup, date: _dt.date | None = None) -> BillOfMaterials:
    """The bill of materials of ``setup``, dated ``date`` (today by default)."""
    from . import __version__

    room = [c for c in setup if getattr(c, "is_room", False)]
    groups: dict[tuple, list[Component]] = {}
    for c in setup:
        if c in room:
            continue
        info = c.preset_info
        product = GENERIC if info.generic else _product(info)
        edited = tuple(
            type(c).param_specs()[key].label
            for key, prov in c.provenance().items()
            if prov["overridden"]
        )
        key = (type(c).__name__, product, c.preset, edited, tuple(c.bom_spec()))
        groups.setdefault(key, []).append(c)
    lines = []
    for (name, product, preset, edited, spec), parts in groups.items():
        cls = type(parts[0])
        lines.append(
            Line(
                part=cls.label,
                component=name,
                category=cls.category,
                spec=spec,
                description=cls.description,
                product=product,
                preset=preset,
                edited=edited,
                designators=tuple(sorted((c.name for c in parts), key=natural)),
            )
        )
    lines.sort(key=_line_order)
    return BillOfMaterials(
        setup=setup.name,
        date=date or _dt.date.today(),
        version=__version__,
        lines=lines,
        connections=_connections(setup, room),
        environment=[_environment(c) for c in room],
        citations=_citations(setup),
    )


def natural(name: str) -> list:
    """Sort key that reads the numbers in a name as numbers: FIB-2 before FIB-10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def _line_order(line: Line):
    rank = (
        CATEGORY_ORDER.index(line.category)
        if line.category in CATEGORY_ORDER
        else len(CATEGORY_ORDER)
    )
    return rank, line.part, line.product, natural(line.designators[0])


def _product(info) -> str:
    """Vendor and part number of a preset, else its title."""
    if info.part_number:
        if info.vendor and info.vendor != GENERIC:
            return f"{info.vendor} {info.part_number}"
        return info.part_number
    return info.title


def _end(port: Port) -> str:
    return f"{port.component.name} {port.label}"


def _connections(setup: Setup, room: list[Component]) -> list[Connection]:
    """Every electrical connection, output first, less those to the room."""
    out = []
    for a, b in setup.connections():
        if a.kind != "electrical" or a.component in room or b.component in room:
            continue
        if a.direction == "in" and b.direction != "in":
            a, b = b, a
        out.append(Connection(_end(a), _end(b)))
    return sorted(out, key=lambda c: (natural(c.source), natural(c.target)))


def _environment(room: Component) -> str:
    """What a room temperature controller sets, and why it is not a part."""
    specs = type(room).param_specs()
    drive = room.info().get("MOD IN", "")
    driven = f"MOD IN from {drive}" if room.drive() is not None else "nothing on MOD IN"
    return (
        f"{room.name}, the {room.label.lower()}, sets the temperature every part sits"
        f" at: setpoint {specs['setpoint'].format(room.setpoint)}, gain"
        f" {specs['gain'].format(room.gain)}, {driven}. phoq models the room as the"
        " lab's climate, not a part on the bench, so it is not in the parts list."
    )


def _citations(setup: Setup) -> list[Citation]:
    """The datasheet behind each preset in the setup, once each."""
    seen: dict[str, Citation] = {}
    for c in setup:
        info = c.preset_info
        if info.generic or info.id in seen:
            continue
        src = info.source or {}
        where = " · ".join(
            str(src[k]) for k in ("title", "revision", "document", "url") if src.get(k)
        )
        seen[info.id] = Citation(_product(info), info.id, where)
    return sorted(seen.values(), key=lambda c: c.preset)


def _text(text: str) -> str:
    """Markdown text with no ``$`` or ``<`` that GitHub would read as math or a tag."""
    return str(text).replace("$", "\\$").replace("<", "&lt;")


def _cell(text: str) -> str:
    """Text for a Markdown table cell: also no pipes or line breaks of its own."""
    return _text(str(text).replace("\n", " ").replace("|", "\\|"))
