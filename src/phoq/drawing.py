"""A setup as a 2D schematic, an SVG drawing for a document.

In Python::

    from pathlib import Path
    from phoq import schematic

    Path("setup.svg").write_text(schematic(setup).to_svg(), encoding="utf-8")

Every component is drawn once, as the symbol of its type (:mod:`phoq.symbols`) with its
name. A fiber patch cord is the line between two parts, and a terminator an end mark on
the port it closes; neither shows its name. An electrical cable is thinner, with an
arrow at the input it goes to.

The schematic has a layout of its own, not that of the virtual lab's table:

* The light runs left to right. Each part stands in a column to the right of all that
  feed it, and a part that light enters by its output end is drawn turned around.
* Within a column the parts are in the order that crosses the fewest fibers, for which a
  coupler may also be turned over: which of its ports is drawn above the other means
  nothing.
* Instruments that drive something stand above the optics, those that only read below.
  Their connectors are in port order, from the left.
* With parties, each has a frame around its parts. A part no party lists goes with the
  nearest one that is listed, as on the virtual lab's tables, and outside the frames if
  it is wired to none. The light runs right to left in a frame it leaves to the left. It
  runs top-down in one it enters from both sides, unless a fiber between two others
  passes it.

``phoq export FILE --format schematic``, the lab's Export → Schematic and
``GET /api/export/schematic`` all write :meth:`Schematic.to_svg`.
"""

from __future__ import annotations

import html
import math
from collections.abc import Iterable
from itertools import combinations

from ._layout import (
    LABEL,
    NAME_SIZE,
    VALUE_SIZE,
    Hop,
    Link,
    Page,
    Path,
    Station,
    connectors,
    follow,
)
from .core import Component, Port, Setup
from .symbols import (
    CABLE,
    FIBER,
    FIBER_WIDTH,
    FONT,
    INK,
    INSTRUMENT_HEIGHT,
    SIGNS,
    SOFT,
    STUB,
    symbol_of,
)

HOMEPAGE = "https://github.com/ammar-faifi/phoq"
"""phoq's address, given in each file's metadata."""

LANE = 7.0
"""Distance between cables side by side over or under the optics."""

Point = tuple[float, float]


def schematic(setup: Setup, parties: Iterable = ()) -> Schematic:
    """Draw ``setup`` as a 2D schematic.

    ``parties`` are a protocol's ``PARTIES`` (:class:`~phoq.parties.Party` classes).
    Each gets a frame with its name around the parts its ``instruments`` list.
    """
    return Schematic(setup, parties)


class Schematic:
    """A setup drawn as a 2D schematic, as it was when :func:`schematic` was called."""

    def __init__(self, setup: Setup, parties: Iterable = ()):
        self.setup = setup.name
        """The setup's name."""

        self._svg = _Sheet(Page(setup, parties)).svg()

    def to_svg(self) -> str:
        """The schematic as an SVG document, black and red on a transparent
        background. Its metadata names phoq, with version and address, as the
        creator."""
        return self._svg

    def _repr_svg_(self) -> str:
        """What a notebook shows."""
        return self._svg


# ---- the SVG -------------------------------------------------------------------------
def _metadata() -> str:
    """phoq and its version as the file's creator, in the Dublin Core terms that
    Inkscape and other programs read. There is no date: the same setup gives the same
    file."""
    from . import __version__

    return (
        "<metadata>\n"
        '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"'
        ' xmlns:cc="http://creativecommons.org/ns#"'
        ' xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        '<cc:Work rdf:about="">\n'
        f"<dc:creator><cc:Agent><dc:title>phoq {__version__}, {HOMEPAGE}</dc:title>"
        "</cc:Agent></dc:creator>\n"
        "</cc:Work>\n</rdf:RDF>\n</metadata>\n"
    )


class _Sheet:
    """Draws a page as SVG."""

    def __init__(self, page: Page):
        self.page = page
        self.nodes, self.home = page.nodes, page.home
        boxes = [page.extent(n) for n in page.nodes.values()]
        passing = [
            s.page(n.u, n.v)[1]
            for s in page.stations
            for col in s.columns
            for n in col
            if n.part is None
        ]
        self.top = min([b[1] for b in boxes] + passing, default=0.0)
        self.bottom = max([b[3] for b in boxes] + passing, default=0.0)
        """The optics' extent, names included."""

        self.connector = {
            c.ports[name]: page.middle[c] + x
            for c in page.wiring.instruments
            for name, x in connectors(c).items()
        }
        """Where each instrument's connectors are on the page."""

        self.lane: dict[tuple[Link, bool], int] = {}
        """The lane of each cable above the optics (True) or below, counted from the
        instruments."""

        deep = {above: self._assign_lanes(above) for above in (True, False)}
        self.above = self.top - 16 - LANE * deep[True]
        """The lower edge of the instruments above."""

        self.under = self.bottom + 14 + LANE * deep[False]
        """The upper edge of the instruments below."""

        self.high, self.low = self.top, self.bottom
        if page.above:
            self.high = self.above - INSTRUMENT_HEIGHT - 14
        elif deep[True]:
            self.high = self.top - LANE * deep[True] - 12
        if len(page.above) < len(page.wiring.instruments):
            self.low = self.under + INSTRUMENT_HEIGHT + 14

    def svg(self) -> str:
        page, stations = self.page, self.page.stations
        framed = any(s.name for s in stations)
        x0, x1 = min(s.left for s in stations) - 6, max(s.right for s in stations) + 6
        y0, y1 = self.high - 12, self.low + 12
        if framed:
            y0, y1 = self.high - 32, self.low + 16
        width, height = f"{x1 - x0:.1f}", f"{y1 - y0:.1f}"
        body = [
            *(self._frame(s) for s in stations if s.name),
            *self._fibers(),
            *(self._terminator(c) for c in page.setup if c.is_plug),
            *(self._cable(c) for c in page.wiring.cables),
            *(self._part(c) for c in page.wiring.optics),
            *(self._instrument(c) for c in page.wiring.instruments),
        ]
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"'
            f' viewBox="{x0:.1f} {y0:.1f} {width} {height}" font-family="{FONT}">\n'
            f"<title>{html.escape(page.setup.name)}</title>\n"
            + _metadata()
            + "\n".join(element for element in body if element)
            + "\n</svg>\n"
        )

    # ---- lanes -----------------------------------------------------------------------
    def _assign_lanes(self, above: bool) -> int:
        """Give the cables over or under the optics a lane each, those that don't
        overlap sharing one, in the order that crosses the fewest. Returns how many it
        takes."""
        page = self.page
        runs: list[tuple[Link, list[tuple[float, bool]]]] = []
        for cable in page.wiring.cables:
            links = page.links_rows(cable)
            if not links and page.runs_above(cable) != above:
                continue
            ends = []
            for p in (cable.start, cable.end):
                if p.component in self.nodes:
                    ends.append((page.exit_x(p), False))
                elif links and (p.component in page.above) != above:
                    ends.append((page.channel[cable.start], False))
                else:
                    ends.append((self.connector[p], True))
            runs.append((cable, ends))
        spans = [(min(ends)[0], max(ends)[0]) for _, ends in runs]

        def meets(x: float, k: int) -> bool:
            return spans[k][0] - 1 < x < spans[k][1] + 1

        def price(i: int, j: int) -> int:
            """The crossings of two cables with i's lane nearer to the instruments."""
            return sum(meets(x, i) for x, at_box in runs[j][1] if at_box) + sum(
                meets(x, j) for x, at_box in runs[i][1] if not at_box
            )

        n = len(runs)
        prices = [[price(i, j) if i != j else 0 for j in range(n)] for i in range(n)]
        order = sorted(range(n), key=lambda i: (spans[i][1] - spans[i][0], i))

        def total(order: list[int]) -> int:
            return sum(prices[i][j] for i, j in combinations(order, 2))

        best, better = total(order), True
        while better and best:
            better = False
            for i in range(n):
                for j in range(n):
                    moved = list(order)
                    moved.insert(j, moved.pop(i))
                    if (now := total(moved)) < best:
                        order, best, better = moved, now, True
        lanes: dict[int, int] = {}
        for k, i in enumerate(order):
            low, high = spans[i]
            beside = [
                lanes[j]
                for j in order[:k]
                if spans[j][1] - spans[j][0] >= 1.5
                and spans[j][0] < high + 4
                and spans[j][1] > low - 4
            ]
            straight = high - low < 1.5
            lanes[i] = 0 if straight else 1 + max(beside, default=-1)
            self.lane[runs[i][0], above] = lanes[i]
        return max(lanes.values(), default=-1) + 1

    def _lane_y(self, cable: Link, above: bool) -> float:
        lane = LANE * self.lane[cable, above]
        return self.above + 9 + lane if above else self.under - 11 - lane

    # ---- elements --------------------------------------------------------------------
    def _frame(self, s: Station) -> str:
        return (
            f'<g class="party"><rect x="{s.left:.1f}" y="{self.high - 26:.1f}"'
            f' width="{s.right - s.left:.1f}" height="{self.low - self.high + 36:.1f}"'
            f' rx="7" fill="none" stroke="{SOFT}" stroke-width="0.9"'
            ' stroke-dasharray="5 3.5"/>'
            f'<text x="{s.left + 9:.1f}" y="{self.high - 11:.1f}" font-size="11"'
            f' font-weight="700" fill="{INK}">{html.escape(s.name)}</text></g>'
        )

    def _fibers(self) -> list[str]:
        stations = self.page.stations
        place = {s: i for i, s in enumerate(stations)}
        out = []
        for f in self.page.wiring.fibers:
            a = place[self.home[f.start.component]]
            b = place[self.home[f.end.component]]
            way: list[tuple[Point, ...]] = []
            before = None
            for i in range(a, b + 1) if b >= a else range(a, b - 1, -1):
                s = stations[i]
                path = s.paths[f]
                points = [tuple(s.page(*p) for p in q) for q in _thread(s, path)]
                if before is not None:
                    from_, end = before
                    leaves = from_.direction(1 if end.col else -1, 0)
                    enters = s.direction(1 if path.stops[0][0].col else -1, 0)
                    way.append(_bridge(way[-1][-1], leaves, points[0][0], enters))
                    points = points[1:]
                way += points
                before = s, path.stops[-1][0]
            names = " ".join(f.cords)
            out.append(
                f'<path class="fiber" data-name="{names}" d="{_path_data(way)}"'
                f' fill="none" stroke="{FIBER}" stroke-width="{FIBER_WIDTH}"'
                ' stroke-linejoin="round"/>'
            )
        return out

    def _terminator(self, c: Component) -> str:
        """An end mark on the port it closes; nothing where it closes none."""
        _, port = follow(next(iter(c.ports.values())))
        if port is None or port.component not in self.nodes:
            return ""
        n, s = self.nodes[port.component], self.home[port.component]
        x, y = s.port(n, port.name)
        dx, dy = s.direction(1 if n.side(port.name) == "E" else -1, 0)
        ex, ey = x + 8 * dx, y + 8 * dy
        return (
            f'<g class="part" data-name="{c.name}"><title>{_title(c)}</title>'
            f'<path d="M{x:.1f} {y:.1f}L{ex:.1f} {ey:.1f}" stroke="{FIBER}"'
            f' stroke-width="{FIBER_WIDTH}"/>'
            f'<path d="M{ex - 4.5 * dy:.1f} {ey - 4.5 * dx:.1f}'
            f'L{ex + 4.5 * dy:.1f} {ey + 4.5 * dx:.1f}" stroke="{INK}"'
            ' stroke-width="2.2"/></g>'
        )

    def _cable(self, cable: Link) -> str:
        page, a, b = self.page, cable.start, cable.end
        if page.links_rows(cable):
            down = a.component in page.above
            y0, y1 = self._lane_y(cable, down), self._lane_y(cable, not down)
            middle = [(page.channel[a], y0), (page.channel[a], y1)]
        else:
            y0 = y1 = self._lane_y(cable, page.runs_above(cable))
            middle = []
        points = _corners(
            [*self._cable_end(a, y0), *middle, *reversed(self._cable_end(b, y1))]
        )
        (x0, y0), (x, y) = points[-2:]
        length = math.dist((x0, y0), (x, y)) or 1.0
        ux, uy = (x - x0) / length, (y - y0) / length
        return (
            f'<g class="cable" data-from="{a.path}" data-to="{b.path}">'
            f'<path d="{_rounded(points)}" fill="none"'
            f' stroke="{CABLE}" stroke-width="1.05"/>'
            f'<path d="M{x - 5 * ux - 2.4 * uy:.1f} {y - 5 * uy + 2.4 * ux:.1f}'
            f"L{x:.1f} {y:.1f}"
            f'L{x - 5 * ux + 2.4 * uy:.1f} {y - 5 * uy - 2.4 * ux:.1f}Z"'
            f' fill="{CABLE}"/></g>'
        )

    def _cable_end(self, p: Port, y: float) -> list[Point]:
        """A cable's way from a port to its lane at ``y``."""
        page = self.page
        if p.component not in self.nodes:
            x = self.connector[p]
            box = self.above + 2 if p.component in page.above else self.under - 2
            return [(x, box), (x, y)]
        n, s = self.nodes[p.component], self.home[p.component]
        x, y0 = s.port(n, p.name)
        if page.exits[p] is None:
            return [(x, y0), (x, y)]
        side, out = n.side(p.name), page.channel[p]
        if s.flow != "down":
            if side in "WE":
                return [(x, y0), (out, y0), (out, y)]
            y1 = y0 - 7 - 2.8 * page.step[p]
            return [(x, y0), (x, y1), (out, y1), (out, y)]
        start, end = s.spans[n.col]
        if side in "WE":
            off = 5 + 4 * page.step[p]
            y1 = s.page(start - off if side == "W" else end + off, 0)[1]
            return [(x, y0), (x, y1), (out, y1), (out, y)]
        if out < x:
            return [(x, y0), (out, y0), (out, y)]
        x1, y1 = x - 5, s.page(start - 5, 0)[1]
        return [(x, y0), (x1, y0), (x1, y1), (out, y1), (out, y)]

    def _part(self, c: Component) -> str:
        n, s = self.nodes[c], self.home[c]
        x, y = s.page(n.u, n.v)
        along = -1 if n.turned != (s.flow == "left") else 1
        body = n.symbol.body
        if n.symbol.upright:
            pass
        elif s.flow == "down":
            body = f'<g transform="matrix(0 {along} 1 0 0 0)">{body}</g>'
        elif along < 0:
            body = f'<g transform="scale(-1 1)">{body}</g>'
        for p in c.ports.values():
            if n.side(p.name) != "N":
                continue
            px, py = s.direction(*n.at(p.name))
            dx, dy = s.direction(0, 1)
            ex, ey = px + STUB * dx, py + STUB * dy
            body += f'<path d="M{px:.1f} {py:.1f}L{ex:.1f} {ey:.1f}"/>'
            if sign := SIGNS.get(n.symbol.signs.get(p.name, "")):
                gx, gy = px + (STUB + 5) * dx, py + (STUB + 5) * dy
                body += f'<g transform="translate({gx:.1f} {gy:.1f})">{sign}</g>'
        for u, v, mark in n.symbol.marks:
            mx, my = s.direction(-u if n.turned else u, -v if n.over else v)
            upright = f"M{mx:.1f} {my - 1.7:.1f}v3.4" if mark == "+" else ""
            body += (
                f'<path d="M{mx - 1.7:.1f} {my:.1f}h3.4{upright}" fill="none"'
                ' stroke-width="0.9"/>'
            )
        if s.flow == "down":
            tx, ty, anchor = n.edge + 6, 3 - 5 * (len(n.label) - 1), "start"
        else:
            tx, ty, anchor = 0.0, max(n.edge, LABEL) + 9.5, "middle"
        return _component(c, x, y, body, n.label, tx, ty, anchor)

    def _instrument(self, c: Component) -> str:
        s, above = symbol_of(c), c in self.page.above
        half = s.height / 2
        y = self.above - half if above else self.under + half
        body = s.body + "".join(
            f'<circle cx="{x:.1f}" cy="{half if above else -half:g}" r="2"'
            ' stroke-width="1.1"/>'
            for x in connectors(c).values()
        )
        ty = -half - 5 if above else half + 10.5
        return _component(c, self.page.middle[c], y, body, [c.name], 0.0, ty, "middle")


def _title(c: Component) -> str:
    return html.escape(f"{c.name}: {c.label}")


def _component(
    c: Component,
    x: float,
    y: float,
    body: str,
    label: list[str],
    tx: float,
    ty: float,
    anchor: str,
) -> str:
    """A component's symbol at (x, y) with its label at (tx, ty) from there."""
    text = "".join(
        f'<text x="{tx:.1f}" y="{ty + 10 * i:.1f}" font-size="{size:g}"'
        f' text-anchor="{anchor}" fill="{color}" stroke="none">{html.escape(t)}</text>'
        for i, (t, size, color) in enumerate(
            zip(label, (NAME_SIZE, VALUE_SIZE), (INK, SOFT))
        )
    )
    return (
        f'<g class="part" data-name="{c.name}" transform="translate({x:.1f} {y:.1f})"'
        f' fill="#fff" stroke="{INK}" stroke-width="1.3" stroke-linecap="round"'
        f' stroke-linejoin="round"><title>{_title(c)}</title>{body}{text}</g>'
    )


# ---- lines ---------------------------------------------------------------------------
def _thread(s: Station, path: Path) -> list[tuple[Point, ...]]:
    """A fiber's line through one station, along and across the light: level through
    each column, an S from one level to another in the gaps, a U-turn where it comes
    back. A start, then lines (one point) and curves (two control points and an end)."""
    first, port = path.stops[0]
    du, dv = first.at(port)
    way: list[tuple[Point, ...]] = [((first.u + du, first.v + dv),)]
    for g, a_stop, b_stop in zip(path.gaps, path.stops, path.stops[1:]):
        (a, a_port), (b, b_port) = a_stop, b_stop
        before = s.spans[g - 1][1] if g else -12.0
        after = s.spans[g][0] if g < len(s.spans) else s.span + 12
        u0 = before if a.col == g - 1 else after
        u1 = before if b.col == g - 1 else after
        v0, v1 = a.v_of(a_port), b.v_of(b_port)
        way.append(((u0, v0),))
        if a.col != b.col:
            middle = (u0 + u1) / 2
            if abs(v0 - v1) < 0.5:
                way.append(((u1, v1),))
            else:
                way.append(((middle, v0), (middle, v1), (u1, v1)))
            continue
        out = 1 if a.col == g - 1 else -1
        far = s.returns[Hop(*a_stop, *b_stop)]
        down = math.copysign(1, v1 - v0)
        r = min(9.0, abs(v1 - v0) / 2)
        k = 0.45 * r
        way += [
            ((far - out * r, v0),),
            ((far - out * k, v0), (far, v0 + down * k), (far, v0 + down * r)),
            ((far, v1 - down * r),),
            ((far, v1 - down * k), (far - out * k, v1), (far - out * r, v1)),
            ((u1, v1),),
        ]
    last, port = path.stops[-1]
    du, dv = last.at(port)
    way.append(((last.u + du, last.v + dv),))
    return way


def _bridge(a: Point, leaves: Point, b: Point, enters: Point) -> tuple[Point, ...]:
    """A line or a curve from one station's border to the next one's, given the
    directions out of each."""
    across, down = abs(b[0] - a[0]), abs(b[1] - a[1])
    if leaves[0] and enters[0]:
        if down < 0.5:
            return (b,)
        ka = kb = 0.5 * across
    else:  # into a relay from above, or out of it below
        ka = 0.6 * (across if leaves[0] else down)
        kb = 0.9 * (across if enters[0] else down)
    return (
        (a[0] + leaves[0] * ka, a[1] + leaves[1] * ka),
        (b[0] + enters[0] * kb, b[1] + enters[1] * kb),
        b,
    )


def _path_data(way: list[tuple[Point, ...]]) -> str:
    """SVG path data of a start, lines and curves, lines that go on straight in one."""
    out = [way[0]]
    for points in way[1:]:
        if len(points) == 1:
            if math.dist(out[-1][-1], points[0]) < 0.05:
                continue
            if len(out) > 1 and len(out[-1]) == 1:
                if _straight(out[-2][-1], out[-1][0], points[0]):
                    out.pop()
        out.append(points)
    letters = ["M", *("L" if len(points) == 1 else "C" for points in out[1:])]
    return "".join(
        letter + " ".join(f"{x:.1f} {y:.1f}" for x, y in points)
        for letter, points in zip(letters, out)
    )


def _straight(a: Point, b: Point, c: Point) -> bool:
    """Whether the way from a to c by b goes straight on."""
    ux, uy, vx, vy = b[0] - a[0], b[1] - a[1], c[0] - b[0], c[1] - b[1]
    return abs(ux * vy - uy * vx) < 0.01 and ux * vx + uy * vy > 0


def _corners(points: list[Point]) -> list[Point]:
    """The corners of an angular line: its points without repeats and without those on a
    straight run."""
    out = points[:1]
    for p in points[1:]:
        if math.dist(p, out[-1]) <= 0.3:
            continue
        if len(out) > 1 and _straight(*out[-2:], p):
            out.pop()
        out.append(p)
    return out if len(out) > 1 else [out[0], (out[0][0], out[0][1] + 0.1)]


def _rounded(points: list[Point], radius: float = 4.5) -> str:
    """SVG path data of an angular line with its corners rounded."""

    def toward(p: Point, q: Point, by: float) -> Point:
        part = by / math.dist(p, q)
        return p[0] + (q[0] - p[0]) * part, p[1] + (q[1] - p[1]) * part

    out = ["M{:.1f} {:.1f}".format(*points[0])]
    for a, b, c in zip(points, points[1:], points[2:]):
        r = min(radius, math.dist(a, b) / 2, math.dist(b, c) / 2)
        start, end = toward(b, a, r), toward(b, c, r)
        out.append(
            f"L{start[0]:.1f} {start[1]:.1f}"
            f"Q{b[0]:.1f} {b[1]:.1f} {end[0]:.1f} {end[1]:.1f}"
        )
    out.append("L{:.1f} {:.1f}".format(*points[-1]))
    return "".join(out)
