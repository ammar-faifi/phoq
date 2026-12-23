"""Where everything in a schematic goes (:mod:`phoq.drawing`).

:class:`Wiring` reads a setup: which part's port a fiber or cable joins to which, and
the way the light runs. :class:`Station` lays the parts of one party, or of the whole
setup, out in columns along the light and orders them to cross the fewest fibers.
:class:`Page` sets the stations side by side, stands the instruments over and under
them, and finds the cables their way out of the optics.

Places in a station are counted along the light (u) and across it (v);
:meth:`Station.page` turns them into places on the page.
"""

from __future__ import annotations

import math
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import cached_property
from itertools import combinations, permutations
from typing import NamedTuple

from .core import Component, Port, Setup
from .symbols import Symbol, symbol_of, text_width, value_of

NAME_SIZE = 8.5
"""Font size of a part's name."""

VALUE_SIZE = 8.0
"""Font size of the value under it."""

LABEL = 12.0
"""Least distance from the light to the label under a part, so that the labels of a
straight row line up."""

GAP = 24.0
"""Least distance between two columns."""

BORDER = 10.0
"""Least distance between a column and the station's border."""

ROW = 18.0
"""Least distance between two parts in a column."""

PASS = 11.0
"""Least distance between a part and a fiber that passes it."""

CHANNEL = 4.5
"""Distance between cables side by side in a gap between columns."""

PITCH = 10.0
"""Distance between an instrument's connectors."""

APART = 30.0
"""Distance between two parties' frames."""

FIBER_CROSSING = 90.0
"""How much longer a cable's way may be to cross no fiber instead of one; for n fibers,
n² times as much."""


# ---- the wiring ----------------------------------------------------------------------
@dataclass(frozen=True, eq=False)
class Link:
    """A fiber or a cable from one part's port to another's."""

    start: Port
    end: Port

    lit: bool = False
    """Light runs through it, from ``start`` to ``end``."""

    cords: tuple[str, ...] = ()
    """The patch cords it is made of."""


def follow(port: Port) -> tuple[tuple[str, ...], Port | None]:
    """The patch cords plugged into a port, end to end, and the port they lead to: None
    where the last one hangs open."""
    cords, p = [], port.peer
    while p is not None and p.component.is_cord:
        cords.append(p.component.name)
        a, b = p.component.ports.values()
        p = (b if p is a else a).peer
    return tuple(cords), p


def optical_ports(c: Component) -> list[Port]:
    return [p for p in c.ports.values() if p.kind == "optical"]


def wired_to(
    parts: list[Component], links: list[Link]
) -> dict[Component, dict[Component, None]]:
    """What each part is wired to, in the order it was wired."""
    near: dict[Component, dict[Component, None]] = {c: {} for c in parts}
    for link in links:
        a, b = link.start.component, link.end.component
        if a is not b:
            near[a][b] = near[b][a] = None
    return near


class Wiring:
    """What a setup wires to what, and which way the light runs through it."""

    def __init__(self, setup: Setup):
        self.parts = [c for c in setup if not (c.is_cord or c.is_plug)]
        """What is drawn as a symbol: all but the patch cords and the terminators."""

        self.symbols = {c: symbol_of(c) for c in self.parts}

        self.optics = [c for c in self.parts if optical_ports(c)]
        """The parts that light goes through or ends in."""

        self.instruments = [c for c in self.parts if not optical_ports(c)]
        """Those with electrical ports only."""

        self.fibers = self._fibers()
        """The fibers between parts, in the order the light reaches them."""

        self.cables = [
            (Link(b, a) if a.direction == "in" and b.direction != "in" else Link(a, b))
            for a, b in setup.connections()
            if a.kind == "electrical"
        ]
        """The electrical cables, from output to input."""

        self.turned: dict[Component, bool] = {}
        """Whether each part is drawn turned around, its left side to the right."""

        self._turn()
        self.column = self._columns()
        """The column of each part, counted along the light."""

    def side(self, port: Port) -> str:
        """The side a port is on, its part turned as it is drawn."""
        side = self.symbols[port.component].side(port.name)
        return FLIP.get(side, side) if self.turned[port.component] else side

    def _fibers(self) -> list[Link]:
        """The fibers between parts in the order the light reaches them from the
        sources: light that enters on one side of a symbol leaves on the other. Then
        those no light reaches."""
        fibers, seen, entered = [], set(), set()
        leaving = deque(
            p
            for c in self.optics
            if c.category == "source"
            for p in optical_ports(c)
            if p.direction != "in"
        )
        while leaving:
            start = leaving.popleft()
            cords, end = follow(start)
            if end is None or end.component.is_plug or end in entered:
                continue
            entered.add(end)
            if frozenset((start, end)) not in seen:
                seen.add(frozenset((start, end)))
                fibers.append(Link(start, end, True, cords))
            s = self.symbols[end.component]
            leaving.extend(
                p
                for p in optical_ports(end.component)
                if s.side(p.name) != s.side(end.name)
            )
        for c in self.optics:
            for p in optical_ports(c):
                cords, q = follow(p)
                if q is None or q.component.is_plug or frozenset((p, q)) in seen:
                    continue
                seen.add(frozenset((p, q)))
                start, end = (p, q) if self.symbols[c].side(p.name) == "E" else (q, p)
                fibers.append(Link(start, end, False, cords))
        return fibers

    def _turn(self) -> None:
        """Turn parts around so that the light runs left to right."""
        self.turned = {c: False for c in self.optics if c.category == "source"}
        rest = list(self.fibers)
        while len(self.turned) < len(self.optics):
            for f in rest:
                p, q = f.start, f.end
                if p.component not in self.turned:
                    p, q = q, p
                if p.component not in self.turned:
                    continue
                if q.component not in self.turned:
                    into = self.symbols[q.component].side(q.name)
                    self.turned[q.component] = into == self.side(p)
                rest.remove(f)
                break
            else:  # what no source is wired to
                first = next(c for c in self.optics if c not in self.turned)
                self.turned[first] = False

    def _columns(self) -> dict[Component, int]:
        """A part goes right of all that feed it, but for a fiber that closes a loop. A
        source goes next to what it feeds, and a part alone in one arm of an
        interferometer in the middle of it."""
        right: dict[Component, list[Component]] = defaultdict(list)
        left: dict[Component, list[Component]] = defaultdict(list)

        def reaches(a: Component, b: Component) -> bool:
            seen, todo = {a}, [a]
            while todo:
                for c in right[todo.pop()]:
                    if c not in seen:
                        seen.add(c)
                        todo.append(c)
            return b in seen

        for f in self.fibers:
            a, b = f.start, f.end
            if self.side(a) != "E":
                a, b = b, a
            if (self.side(a), self.side(b)) == ("E", "W") and not reaches(
                b.component, a.component
            ):
                right[a.component].append(b.component)
                left[b.component].append(a.component)
        early: dict[Component, int] = {}
        waiting = {c: len(left[c]) for c in self.optics}
        ready = deque(c for c in self.optics if not waiting[c])
        while ready:
            c = ready.popleft()
            early[c] = 1 + max((early[d] for d in left[c]), default=-1)
            for d in right[c]:
                waiting[d] -= 1
                if not waiting[d]:
                    ready.append(d)
        order = sorted(self.optics, key=lambda c: early[c])
        late: dict[Component, int] = {}
        for c in reversed(order):
            late[c] = min((late[d] - 1 for d in right[c]), default=early[c])
        # a source, and the parts in a row after it, up to the first that joins others
        leading: set[Component] = set()
        for c in order:
            if right[c] and (
                not left[c]
                or len(left[c]) == 1
                and left[c][0] in leading
                and len(right[left[c][0]]) == 1
            ):
                leading.add(c)
        column: dict[Component, int] = {}
        for c in reversed(order):
            column[c] = (
                min(column[d] for d in right[c]) - 1
                if c in leading
                else early[c] + (late[c] - early[c]) // 2
            )
        return column


FLIP = {"W": "E", "E": "W"}


# ---- parties -------------------------------------------------------------------------
def owners(wiring: Wiring, parties: list[tuple[str, tuple]]) -> dict[Component, str]:
    """The party of each part, as the virtual lab puts it on their tables: the one that
    lists it, else that of the nearest listed part along fibers and cables, and of two
    as near the one earlier on the light's way, so that a spool goes with the station
    that feeds it. A part wired to none of them has no party."""
    listed = {
        c: name for name, names in parties for c in wiring.parts if c.name in names
    }
    near = wired_to(wiring.parts, wiring.fibers + wiring.cables)
    steps = steps_from_sources(wiring)
    order = [name for name, _ in parties]
    owner = dict(listed)
    for c in wiring.parts:
        ring, seen = [c], {c}
        while ring and c not in owner:
            ring = [m for n in ring for m in near[n] if not (m in seen or seen.add(m))]
            found = [m for m in ring if m in listed]
            if found:
                first = min(
                    found,
                    key=lambda m: (steps.get(m, math.inf), order.index(listed[m])),
                )
                owner[c] = listed[first]
    return owner


def steps_from_sources(wiring: Wiring) -> dict[Component, int]:
    """How many fibers each part is from a source, or from the first part of what no
    source is wired to."""
    near = wired_to(wiring.optics, wiring.fibers)
    steps: dict[Component, int] = {}

    def spread(todo: list[Component]) -> None:
        for c in todo:
            steps[c] = 0
        queue = deque(todo)
        while queue:
            c = queue.popleft()
            for d in near[c]:
                if d not in steps:
                    steps[d] = steps[c] + 1
                    queue.append(d)

    spread([c for c in wiring.optics if c.category == "source"])
    for c in wiring.optics:
        if c not in steps and near[c]:
            spread([c])
    return steps


def line_up(
    names: list[str], owner: dict[Component, str], fibers: list[Link]
) -> list[str]:
    """The parties left to right: linked ones next to each other, the light running left
    to right where it can."""
    if not 1 < len(names) <= 7:
        return names
    links = [
        (a, b, f.lit)
        for f in fibers
        if (a := owner.get(f.start.component)) != (b := owner.get(f.end.component))
    ]

    def cost(order: tuple[str, ...]) -> float:
        at = {name: i for i, name in enumerate(order)}
        return sum(
            abs(at[a] - at[b]) + 0.1 * (lit and at[a] > at[b]) for a, b, lit in links
        )

    return list(min(permutations(names), key=cost))


# ---- one station's optics ------------------------------------------------------------
@dataclass(eq=False)
class Node:
    """A part in its column or, without a part, the place where a fiber on its way to
    another column passes. Along the light its middle is at ``u``, across it at ``v``.
    """

    part: Component | None = None
    symbol: Symbol | None = None
    turned: bool = False
    """Drawn right to left."""

    down: bool = False
    """In a station whose light runs top-down."""

    over: bool = False
    """Drawn upside down, its ports swapped."""

    col: int = 0
    rank: int = 0
    """Its place in a column whose order the station next door sets, from 1; else 0."""

    u: float = 0.0
    v: float = 0.0

    def side(self, port: str) -> str:
        """The side a port is on, the part turned as it is drawn."""
        side = self.symbol.side(port)
        return FLIP.get(side, side) if self.turned else side

    def at(self, port: str | None) -> tuple[float, float]:
        """Where a port is from the node's middle, along the light and across it."""
        if port is None:
            return 0.0, 0.0
        x, y = self.symbol.ports[port]
        if self.symbol.side(port) in "WE":
            if self.down and self.symbol.upright:
                x = math.copysign(self.symbol.height / 2, x)
            if self.over:
                y = -y
        return (-x if self.turned else x), y

    def v_of(self, port: str | None) -> float:
        """Where a port is across the light."""
        return self.v + self.at(port)[1]

    @cached_property
    def label(self) -> list[str]:
        """The part's name and value."""
        if self.part is None:
            return []
        value = value_of(self.part)
        return [self.part.name, value] if value else [self.part.name]

    @cached_property
    def label_width(self) -> float:
        sizes = NAME_SIZE, VALUE_SIZE
        return max((text_width(t, s) for t, s in zip(self.label, sizes)), default=0.0)

    @cached_property
    def edge(self) -> float:
        """How far its box reaches on the side of its label."""
        s = self.symbol
        return s.width / 2 if self.down and s.upright else s.below

    @cached_property
    def before(self) -> float:
        """How far it reaches across the light on the side away from its label."""
        if self.part is None:
            return 0.0
        s = self.symbol
        return s.width / 2 if self.down and s.upright else s.above

    @cached_property
    def after(self) -> float:
        """How far it reaches across the light with its label."""
        if self.part is None:
            return 0.0
        if self.down:  # beside the part
            return self.edge + 6 + self.label_width
        return max(self.edge, LABEL) + 2 + 10 * len(self.label)

    @cached_property
    def length(self) -> float:
        """How long it is along the light, label included."""
        if self.part is None:
            return 0.0
        s = self.symbol
        if self.down:
            return max(s.height if s.upright else s.width, 10 * len(self.label))
        return max(s.width, self.label_width)


class Hop(NamedTuple):
    """A fiber's way through one gap between columns, from a node's port to another's;
    None instead of a port where the fiber passes a column."""

    a: Node
    a_port: str | None
    b: Node
    b_port: str | None


class Path(NamedTuple):
    """A fiber's way through a station: the parts and columns it touches, and the gaps
    between them."""

    stops: list[tuple[Node, str | None]]
    gaps: list[int]


class Pull(NamedTuple):
    """A cable at a part: the port, and whether it runs above the optics or below."""

    node: Node
    port: Port
    above: bool


@dataclass(eq=False)
class Station:
    """A party's parts, or without parties all of them."""

    name: str
    """The party's name, "" for none: then it has no frame."""

    optics: list[Component]
    instruments: list[Component]

    flow: str = "right"
    """Where the light runs: "right", "left" or "down"."""

    bordered: bool = False
    """It has fibers to other stations, or some that pass it. Its first and last columns
    are then the borders, with the places where these fibers come in and go out."""

    columns: list[list[Node]] = field(default_factory=list)
    """Its parts, and the places where fibers pass, along the light."""

    gaps: list[list[Hop]] = field(default_factory=list)
    """The fibers through each gap; ``gaps[k]`` is before ``columns[k]``."""

    paths: dict[Link, Path] = field(default_factory=dict)
    """The way of each fiber that touches the station."""

    borders: dict[tuple[Link, bool], Node] = field(default_factory=dict)
    """Where a fiber crosses to the station on the left (True) or on the right."""

    channels: dict[int | str, list[Pull | Link]] = field(
        default_factory=lambda: defaultdict(list)
    )
    """The cables that run through each gap, or down one side: the end of one at a part,
    or a whole one between two instruments."""

    spans: list[tuple[float, float]] = field(default_factory=list)
    """Where each column starts and ends along the light."""

    returns: dict[Hop, float] = field(default_factory=dict)
    """How far along the light each fiber reaches that comes back into the column it
    left."""

    x: float = 0.0
    y: float = 0.0
    """The page position of u = v = 0."""

    left: float = 0.0
    right: float = 0.0
    """The frame's sides on the page."""

    @property
    def span(self) -> float:
        return self.spans[-1][1] if self.spans else 0.0

    def page(self, u: float, v: float) -> tuple[float, float]:
        """A place along and across the light, on the page."""
        if self.flow == "down":
            return self.x + v, self.y + u
        return self.x + (self.span - u if self.flow == "left" else u), self.y + v

    def direction(self, du: float, dv: float) -> tuple[float, float]:
        """A direction along and across the light, on the page."""
        return {"right": (du, dv), "left": (-du, dv), "down": (dv, du)}[self.flow]

    def port(self, node: Node, port: str) -> tuple[float, float]:
        """Where a port is on the page."""
        du, dv = node.at(port)
        return self.page(node.u + du, node.v + dv)

    # ---- fibers through the columns --------------------------------------------------
    def add_path(
        self, fiber: Link, a: Node, a_port: str | None, b: Node, b_port: str | None
    ) -> None:
        """Lead a fiber from one node to another, through a place of its own in every
        column between them."""

        def gap(n: Node, port: str | None) -> int:
            after = n.col == 0 if port is None else n.side(port) == "E"
            return n.col + after

        start, end = gap(a, a_port), gap(b, b_port)
        step = 1 if end > start else -1
        stops, gaps = [(a, a_port)], [start]
        for g in range(start, end, step):
            n = Node(col=g if step > 0 else g - 1, down=self.flow == "down")
            self.columns[n.col].append(n)
            stops.append((n, None))
            gaps.append(g + step)
        stops.append((b, b_port))
        for g, (m, m_port), (n, n_port) in zip(gaps, stops, stops[1:]):
            self.gaps[g].append(Hop(m, m_port, n, n_port))
        self.paths[fiber] = Path(stops, gaps)

    def order(self, pulls: list[Pull]) -> None:
        """Order the parts within each column and place them across the light: first
        what is wired together, piece by piece, then the parts wired to nothing, in
        rows."""
        wired, alone = self._pieces()
        everything = self.gaps
        bottom = None
        for columns in wired:
            inside = {n for col in columns for n in col}
            gaps = [[h for h in gap if h.a in inside] for gap in everything]
            links = neighbors(gaps)
            untangle(columns, gaps, links, [p for p in pulls if p.node in inside])
            level(columns, links)
            top = min(n.v - n.before for n in inside)
            if bottom is not None:
                for n in inside:
                    n.v += bottom + 2 * ROW - top
            bottom = max(n.v + n.after for n in inside)
        self.columns = [
            [n for columns in wired for n in columns[k]]
            for k in range(len(self.columns))
        ]
        inner = len(self.columns) - 2 if self.bordered else max(len(self.columns), 6)
        for i in range(0, len(alone), max(inner, 1)):
            row = alone[i : i + max(inner, 1)]
            middle = max(n.before for n in row)
            middle += 0.0 if bottom is None else bottom + 2 * ROW
            for k, n in enumerate(row):
                n.col, n.v = k + self.bordered, middle
                if n.col >= len(self.columns):
                    self.columns.append([])
                    self.gaps.append([])
                self.columns[n.col].append(n)
            bottom = max(n.v + n.after for n in row)

    def _pieces(self) -> tuple[list[list[list[Node]]], list[Node]]:
        """The nodes that hang together, each piece as columns of its own, and those
        that stand alone."""
        root = {n: n for col in self.columns for n in col}

        def find(n: Node) -> Node:
            while root[n] is not n:
                n = root[n]
            return n

        for gap in self.gaps:
            for h in gap:
                root[find(h.b)] = find(h.a)
        pieces: dict[Node, list[list[Node]]] = {}
        for k, col in enumerate(self.columns):
            for n in col:
                piece = pieces.setdefault(find(n), [[] for _ in self.columns])
                piece[k].append(n)
        wired, alone = [], []
        for piece in pieces.values():
            nodes = [n for col in piece for n in col]
            if len(nodes) > 1:
                wired.append(piece)
            else:
                alone += nodes
        wired.sort(
            key=lambda p: min((n.rank for c in p for n in c if n.rank), default=0)
        )
        return wired, alone

    # ---- lengths along the light -----------------------------------------------------
    def stretch(self) -> None:
        """Place the columns along the light, each as wide as its widest label."""
        u, self.spans = 0.0, []
        for k, col in enumerate(self.columns):
            if k:
                u += self._gap_width(k)
            width = max((n.length for n in col), default=0.0)
            for n in col:
                n.u = u + width / 2
            self.spans.append((u, u + width))
            u += width
        self.returns = {}
        for g, hops in enumerate(self.gaps):
            for col, edge, out in ((g - 1, 1, 1), (g, 0, -1)):
                back = [h for h in hops if h.a.col == h.b.col == col]
                back.sort(key=lambda h: abs(h.a.v_of(h.a_port) - h.b.v_of(h.b_port)))
                for k, h in enumerate(back):  # one inside the other
                    self.returns[h] = self.spans[col][edge] + out * (15 + 5 * k)

    def _gap_width(self, g: int) -> float:
        """Wide enough for the slope of its fibers and for the cables that run through
        it."""
        hops = self.gaps[g]
        slope = max(
            (
                abs(h.a.v_of(h.a_port) - h.b.v_of(h.b_port))
                for h in hops
                if h.a.col != h.b.col
            ),
            default=0.0,
        )
        turns = sum(h.a.col == h.b.col for h in hops)
        borders = {0, len(self.columns) - 1} if self.bordered else set()
        width = BORDER if borders & {g - 1, g} else GAP
        if slope > 1:
            width = max(width, min(56.0, 12 + 0.36 * slope))
        return width + CHANNEL * len(self.channels[g]) + 9 * turns


# ---- order and place across the light ------------------------------------------------
class Tie(NamedTuple):
    """What a node is wired to in the column next to it."""

    other: Node
    other_port: str | None
    port: str | None

    before: bool
    """The other column comes first along the light."""


def neighbors(gaps: list[list[Hop]]) -> dict[Node, list[Tie]]:
    ties: dict[Node, list[Tie]] = defaultdict(list)
    for hops in gaps:
        for a, a_port, b, b_port in hops:
            if a.col != b.col:
                ties[a].append(Tie(b, b_port, a_port, b.col < a.col))
                ties[b].append(Tie(a, a_port, b_port, a.col < b.col))
    return ties


def crosses(h: Hop, k: Hop, place: dict[Node, int], g: int) -> bool:
    """Whether two fibers cross in gap ``g``, given the order of the nodes in the
    columns beside it."""

    def ends(hop: Hop) -> tuple[bool, list[tuple[int, float]]]:
        a, a_port, b, b_port = hop
        at = sorted(
            (n.col - g, place[n] * 1000 + n.at(p)[1])
            for n, p in ((a, a_port), (b, b_port))
        )
        return a.col == b.col, at

    h_returns, h_ends = ends(h)
    k_returns, k_ends = ends(k)
    if not h_returns and not k_returns:
        (_, a), (_, b) = h_ends
        (_, c), (_, d) = k_ends
        return (a - c) * (b - d) < 0
    if h_returns and k_returns:  # both come back into the column they left
        (side, a), (_, b) = h_ends
        (other, c), (_, d) = k_ends
        return side == other and (a < c < b < d or c < a < d < b)
    (side, a), (_, b) = h_ends if h_returns else k_ends
    through = dict(k_ends if h_returns else h_ends)
    return a < through[side] < b


def in_the_way(
    pull: Pull,
    columns: list[list[Node]],
    gaps: list[list[Hop]],
    at: dict[Node, int],
) -> int:
    """How much a cable has to cross to get out of the optics: 1 for each fiber, 2 for
    each part."""
    n = pull.node
    side = n.side(pull.port.name)
    if side == "N":
        return sum(1 if m.part is None else 2 for m in columns[n.col][: at[n]])
    return sum(
        (at[m] > at[n]) != pull.above
        for h in gaps[n.col + (side == "E")]
        for m in (h.a, h.b)
        if m.col == n.col and m is not n
    )


def untangle(
    columns: list[list[Node]],
    gaps: list[list[Hop]],
    ties: dict[Node, list[Tie]],
    pulls: list[Pull],
) -> None:
    """Order the nodes within each column, and turn over what looks the same upside
    down, so that the fewest fibers cross and, that being equal, the fewest cables."""
    nodes = [n for col in columns for n in col]

    def places() -> dict[Node, int]:
        return {n: i for col in columns for i, n in enumerate(col)}

    def cost() -> float:
        at = places()
        fibers = sum(
            crosses(h, k, at, g)
            for g, hops in enumerate(gaps)
            for h, k in combinations(hops, 2)
        )
        cables = sum(in_the_way(p, columns, gaps, at) for p in pulls)
        return 4 * fibers + cables + 0.01 * sum(n.over for n in nodes)

    # first guess: each node level with what it is wired to, sweeping back and forth
    for sweep in range(10):
        ahead = sweep % 2 == 0
        for col in columns if ahead else columns[::-1]:
            at = places()

            def aim(n: Node) -> tuple[int, float]:
                near = [
                    at[t.other] * 100 + t.other.at(t.other_port)[1] - n.at(t.port)[1]
                    for t in ties[n]
                    if t.before == ahead
                ]
                return n.rank, sum(near) / len(near) if near else at[n] * 100

            col.sort(key=aim)

    # then any single change that helps, until none does
    reversible = [n for n in nodes if n.part is not None and n.symbol.reversible]
    pairs = [
        (m, n)
        for m, n in combinations(reversible, 2)
        if any(t.other is n for t in ties[m])
    ]
    best = cost()

    def attempt(change, *args) -> bool:
        nonlocal best
        saved, over = [list(col) for col in columns], [n.over for n in reversible]
        change(*args)
        now = cost()
        if now < best - 1e-9:
            best = now
            return True
        for col, was in zip(columns, saved):
            col[:] = was
        for n, was in zip(reversible, over):
            n.over = was
        return False

    def turn_over(*parts: Node) -> None:
        for n in parts:
            n.over = not n.over

    def move(col: list[Node], i: int, j: int) -> None:
        col.insert(j, col.pop(i))

    def mirror(first: int, last: int) -> None:
        for col in columns[first : last + 1]:
            if not any(n.rank for n in col):
                col.reverse()
                turn_over(*(n for n in col if n in reversible))

    for _ in range(8):
        if best < 0.02:
            break
        changes = [(turn_over, n) for n in reversible]
        changes += [(turn_over, m, n) for m, n in pairs]
        changes += [
            (move, col, i, j)
            for col in columns
            if not any(n.rank for n in col)
            for i in range(len(col))
            for j in range(len(col))
            if i != j
        ]
        changes += [
            (mirror, i, j) for i in range(len(columns)) for j in range(i, len(columns))
        ]
        if not sum(attempt(*change) for change in changes):
            break


def space(a: Node, b: Node) -> float:
    """Least distance between the middles of two neighbors in a column."""
    gap = PASS if a.part is None or b.part is None else ROW
    return a.after + b.before + gap


def settle(
    wants: list[float], weights: list[float], spaces: list[float]
) -> list[float]:
    """Places in a row as near as they can be to where they are wanted, each at least
    its space after the one before; where two get in each other's way, the heavier one
    gives way less."""
    offset, offsets, blocks = 0.0, [], []
    for want, weight, least in zip(wants, weights, spaces):
        offset += least
        offsets.append(offset)
        blocks.append((want - offset, weight, 1))
        while len(blocks) > 1 and blocks[-2][0] > blocks[-1][0]:
            v, w, k = blocks.pop()
            v0, w0, k0 = blocks.pop()
            blocks.append(((v0 * w0 + v * w) / (w0 + w), w0 + w, k0 + k))
    places = [v for v, _, k in blocks for _ in range(k)]
    return [v + offset for v, offset in zip(places, offsets)]


def level(columns: list[list[Node]], ties: dict[Node, list[Tie]]) -> None:
    """Place the nodes across the light, in their order, as level as they can be with
    what they are wired to."""

    def level_with(n: Node, t: Tie) -> float:
        return t.other.v_of(t.other_port) - n.at(t.port)[1]

    def place(col: list[Node], wants: list[float], weights: list[float]) -> None:
        spaces = [0.0, *(space(a, b) for a, b in zip(col, col[1:]))]
        for n, v in zip(col, settle(wants, weights, spaces)):
            n.v = v

    for col in columns:
        place(col, [0.0] * len(col), [1.0] * len(col))
    for sweep in range(60):
        ahead = sweep % 2 == 0
        for col in columns if ahead else columns[::-1]:
            wants, weights = [], []
            for n in col:
                near = [
                    level_with(n, t)
                    for t in ties[n]
                    if t.before == ahead or sweep >= 10
                ]
                near = near or [level_with(n, t) for t in ties[n]] or [n.v]
                wants.append(sum(near) / len(near))
                weights.append(len(near))
            place(col, wants, weights)
    # then exactly level with a single neighbor, where there is room
    for col in 4 * (columns + columns[::-1]):
        for i, n in enumerate(col):
            low = col[i - 1].v + space(col[i - 1], n) if i else -math.inf
            high = col[i + 1].v - space(n, col[i + 1]) if i + 1 < len(col) else math.inf
            for before in (True, False):
                near = [level_with(n, t) for t in ties[n] if t.before == before]
                if len(near) == 1 and low <= near[0] <= high:
                    n.v = near[0]
                    break


# ---- the page ------------------------------------------------------------------------
class Page:
    """A setup laid out on a page: its stations side by side, and in them every part,
    cable and name."""

    def __init__(self, setup: Setup, parties: Iterable):
        self.setup = setup
        self.wiring = Wiring(setup)
        self.stations = self._stations(
            [(p.name, tuple(p.instruments)) for p in parties]
        )
        self.home = {c: s for s in self.stations for c in s.optics + s.instruments}
        self.nodes: dict[Component, Node] = {}
        """The parts with optical ports."""

        self.above = {
            c
            for c in self.wiring.instruments
            if any(p.direction == "out" for p in c.ports.values())
        }
        """The instruments that stand above the optics: those that drive something."""

        self.exits: dict[Port, int | str | None] = {}
        """How the cable at a part gets out of the optics: by a gap between columns, on
        the "left" or "right" of a station whose light runs down, or None, straight."""

        self.step: dict[Port, int] = {}
        """Of the cables that turn off beside the same part, or beside the same row of a
        station whose light runs down, the place of this one, counted from the part."""

        self.channel: dict[Port, float] = {}
        """Where on the page a cable runs through a gap, by its port at the part, or by
        the output of a cable between two instruments."""

        self.middle: dict[Component, float] = {}
        """Where on the page each instrument stands."""

        self._lay_out_optics()
        self._lead_out_cables()
        self._place()

    # ---- stations --------------------------------------------------------------------
    def _stations(self, parties: list[tuple[str, tuple]]) -> list[Station]:
        w = self.wiring
        if not parties or not w.parts:
            return [Station("", w.optics, w.instruments)]
        owner = owners(w, parties)
        names = line_up([name for name, _ in parties], owner, w.fibers)
        return [
            Station(
                name,
                [c for c in w.optics if owner.get(c, "") == name],
                [c for c in w.instruments if owner.get(c, "") == name],
            )
            for name in [*names, ""]  # last, without a frame, the parts of no party
            if name in owner.values() or not name and len(owner) < len(w.parts)
        ]

    def _lay_out_optics(self) -> None:
        """The parts of each station in columns, ordered and level."""
        place = {s: i for i, s in enumerate(self.stations)}
        at = {c: place[self.home[c]] for c in self.wiring.optics}
        self.between = [
            (f, at[f.start.component], at[f.end.component])
            for f in self.wiring.fibers
            if at[f.start.component] != at[f.end.component]
        ]
        """The fibers from one station to another, and which two these are."""

        for i, s in enumerate(self.stations):
            entered = {a < i for f, a, b in self.between if b == i and f.lit}
            leaving = sum(
                1 if b > i else -1 for f, a, b in self.between if a == i and f.lit
            )
            passed = any(min(a, b) < i < max(a, b) for _, a, b in self.between)
            s.flow = "right"
            if len(entered) == 2 and not passed:
                s.flow = "down"
            elif leaving < 0:
                s.flow = "left"
            self._fill(i, s)
        pulls: dict[Station, list[Pull]] = defaultdict(list)
        for cable in self.wiring.cables:
            for p in (cable.start, cable.end):
                if p.component in self.nodes:
                    pull = Pull(self.nodes[p.component], p, self.runs_above(cable))
                    pulls[self.home[p.component]].append(pull)
        done: list[int] = []
        # a relay last, its fibers in the order in which its neighbors send them
        relays = [s.flow == "down" for s in self.stations]
        for i in sorted(place.values(), key=lambda i: relays[i]):
            self._take_over_order(i, done)
            self.stations[i].order(pulls[self.stations[i]])
            done.append(i)

    def _fill(self, i: int, s: Station) -> None:
        """Put a station's parts in its columns and lead its fibers through them."""
        column = self.wiring.column
        used = sorted({column[c] for c in s.optics})
        passing = [(f, a, b) for f, a, b in self.between if min(a, b) <= i <= max(a, b)]
        s.bordered = bool(passing)
        s.columns = [[] for _ in range(len(used) + 2 * s.bordered)]
        s.gaps = [[] for _ in range(len(s.columns) + 1)]
        down = s.flow == "down"
        for c in s.optics:
            n = Node(c, self.wiring.symbols[c], self.wiring.turned[c], down)
            n.col = used.index(column[c]) + s.bordered
            s.columns[n.col].append(n)
            self.nodes[c] = n
        inside = set(s.optics)
        for f in self.wiring.fibers:
            a, b = f.start, f.end
            if a.component in inside and b.component in inside:
                na, nb = self.nodes[a.component], self.nodes[b.component]
                s.add_path(f, na, a.name, nb, b.name)

        def border(f: Link, other: int, port: Port | None = None) -> Node:
            """Where a fiber from or to another station crosses this one's border."""
            if down and port is not None:
                first = self.nodes[port.component].side(port.name) == "W"
            else:
                first = (other < i) == (s.flow != "left")
            n = Node(down=down, col=0 if first else len(s.columns) - 1)
            s.columns[n.col].append(n)
            s.borders[f, other < i] = n
            return n

        for f, a, b in passing:
            if a == i:
                node = self.nodes[f.start.component]
                s.add_path(f, node, f.start.name, border(f, b, f.start), None)
            elif b == i:
                node = self.nodes[f.end.component]
                s.add_path(f, border(f, a, f.end), None, node, f.end.name)
            else:
                s.add_path(f, border(f, a), None, border(f, b), None)

    def _take_over_order(self, i: int, done: list[int]) -> None:
        """The fibers from a neighbor that is laid out cross the border in the order in
        which they left it."""
        s, rank = self.stations[i], 0
        for left in (True, False):
            j = i - 1 if left else i + 1
            if j not in done or self.stations[j].flow == "down":
                continue
            theirs = self.stations[j].borders
            shared = [
                (theirs[f, not left].v, n)
                for (f, side), n in s.borders.items()
                if side == left and (f, not left) in theirs
            ]
            # into a relay from its left, the lower fiber turns down first
            shared.sort(key=lambda t: t[0], reverse=left and s.flow == "down")
            for _, n in shared:
                rank += 1
                n.rank = rank

    # ---- cables ----------------------------------------------------------------------
    def runs_above(self, cable: Link) -> bool:
        """Whether a cable runs above the optics or below: on the side of its
        instrument, and above between two parts."""
        ends = (cable.start.component, cable.end.component)
        beside = [c for c in ends if c not in self.nodes]
        return beside[0] in self.above if beside else True

    def links_rows(self, cable: Link) -> bool:
        """Whether a cable runs from an instrument above the optics to one below."""
        a, b = cable.start.component, cable.end.component
        if a in self.nodes or b in self.nodes:
            return False
        return (a in self.above) != (b in self.above)

    def _lead_out_cables(self) -> None:
        """Choose how each cable at a part gets out of the optics."""
        for cable in self.wiring.cables:
            for p in (cable.start, cable.end):
                if p.component not in self.nodes:
                    continue
                n, s = self.nodes[p.component], self.home[p.component]
                above = self.runs_above(cable)
                self.exits[p] = way = self._exit(s, n, n.side(p.name), above)
                if way is not None:
                    s.channels[way].append(Pull(n, p, above))
        beside: dict[object, list[Pull]] = defaultdict(list)
        for s in self.stations:
            for pulls in s.channels.values():
                for pull in pulls:
                    n, side = pull.node, pull.node.side(pull.port.name)
                    row = (s, n.col, side) if s.flow == "down" else n
                    beside[row].append(pull)
        for pulls in beside.values():  # the one nearest to the gap turns off first
            pulls.sort(key=lambda pull: -pull.node.at(pull.port.name)[0])
            self.step |= {pull.port: i for i, pull in enumerate(pulls)}

    def _exit(self, s: Station, n: Node, side: str, above: bool) -> int | str | None:
        """Straight up or down when nothing stands in the way, else by the gap beside
        the part or, in a station whose light runs down, by the emptier side."""
        col = s.columns[n.col]
        if s.flow != "down":
            over = [m for m in col if m.part is not None and m.v < n.v]
            if side == "N" and above and not over:
                return None
            return n.col + (side != "W")
        beyond = s.columns[: n.col] if above else s.columns[n.col + 1 :]
        if side == ("W" if above else "E") and not any(
            m.part is not None for c in beyond for m in c
        ):
            return None
        lefts = [m for m in col if m.v < n.v]
        if side == "N":
            return "right" if any(m.part is not None for m in lefts) else "left"
        return "left" if len(lefts) < len(col) - 1 - len(lefts) else "right"

    # ---- places on the page ----------------------------------------------------------
    def _place(self) -> None:
        """Place everything along the page, then make room for the cables that run from
        the instruments above the optics to those below."""
        self._place_all()
        linking = [c for c in self.wiring.cables if self.links_rows(c)]
        ways = [self._way_down(c) for c in linking]
        for cable, (station, way) in zip(linking, ways):
            station.channels[way].append(cable)
        if linking:
            self._place_all()

    def _place_all(self) -> None:
        for s in self.stations:
            s.stretch()
        self._level_stations()
        self._place_channels()
        self._place_instruments()
        self._set_side_by_side()

    def _way_down(self, cable: Link) -> tuple[Station, int | str]:
        """The way for a cable from one row of instruments to the other: the shortest,
        going around fibers rather than across them."""
        s = self.home[cable.start.component]
        ends = [self.middle[p.component] for p in (cable.start, cable.end)]
        options: list[tuple[float, float, int | str]] = []
        crossed = {left: 0 for left in (True, False)}
        for (_, left), _n in s.borders.items():
            crossed[left] += 1
        if s.flow == "down":
            options += [
                (crossed[True], s.left, "left"),
                (crossed[False], s.right, "right"),
            ]
        else:
            last = len(s.columns)
            for g in range(last + 1):
                if 0 < g < last:
                    u = (s.spans[g - 1][1] + s.spans[g][0]) / 2
                    fibers = sum(h.a.col != h.b.col for h in s.gaps[g])
                else:
                    u = s.span + 5 if g else -5.0
                    fibers = crossed[(s.flow == "left") == bool(g)]
                options.append((fibers, s.page(u, 0)[0], g))

        def cost(option: tuple[float, float, int | str]) -> float:
            fibers, x, _ = option
            return FIBER_CROSSING * fibers**2 + sum(abs(x - e) for e in ends)

        return s, min(options, key=cost)[2]

    def _level_stations(self) -> None:
        """Shift the stations up or down so that the fibers between them run straight; a
        relay goes a little below, its fibers coming in from above."""
        for s in self.stations:
            s.y = 0.0
        joints = [
            (f, *pair)
            for f, a, b in self.between
            for k in range(min(a, b), max(a, b))
            for pair in ((k, k + 1), (k + 1, k))
        ]
        placed = {0}
        for _ in self.stations:
            for f, i, j in joints:
                s, t = self.stations[i], self.stations[j]
                m, n = s.borders.get((f, j < i)), t.borders.get((f, i < j))
                if i in placed and j not in placed and m and n:
                    drop = 24 * ((t.flow == "down") - (s.flow == "down"))
                    t.y = s.page(m.u, m.v)[1] - t.page(n.u, n.v)[1] + drop
                    placed.add(j)
            rest = [j for j in range(len(self.stations)) if j not in placed]
            if rest and not any((i in placed) != (j in placed) for _, i, j in joints):
                placed.add(rest[0])

    def _place_channels(self) -> None:
        """Set the cables that share a gap side by side, those of the parts on its left
        first; of two that leave the same column, the one that starts further from where
        they go turns further out, so that they don't cross."""
        for s in self.stations:
            for way, users in s.channels.items():
                if isinstance(way, str):
                    nodes = [n for col in s.columns for n in col]
                    if way == "left":
                        start, step = min(n.v - n.before for n in nodes) - 6, -CHANNEL
                    else:
                        start, step = max(n.v + n.after for n in nodes) + 6, CHANNEL
                    for i, user in enumerate(users):
                        self.channel[port_of(user)] = s.x + start + step * i
                    continue

                def order(user: Pull | Link) -> tuple[int, float, int]:
                    if isinstance(user, Link):
                        return 1, 0.0, 0
                    v = user.node.v_of(user.port.name)
                    v = v if user.above else -v
                    if user.node.col == way - 1:
                        return 0, v, -self.step[user.port]
                    return 2, -v, -self.step[user.port]

                start = s.spans[way - 1][1] if way else -CHANNEL * len(users) - 6
                for i, user in enumerate(sorted(users, key=order)):
                    u = start + 5 + CHANNEL * i
                    self.channel[port_of(user)] = s.page(u, 0)[0]

    def exit_x(self, port: Port) -> float:
        """Where on the page the cable at a part runs up or down."""
        if self.exits[port] is not None:
            return self.channel[port]
        c = port.component
        return self.home[c].port(self.nodes[c], port.name)[0]

    def _place_instruments(self) -> None:
        """Stand each instrument over, or under, the parts it is wired to, connector
        over port where there is room."""
        wired: dict[Component, list[tuple[Port, Port]]] = defaultdict(list)
        for cable in self.wiring.cables:
            wired[cable.start.component].append((cable.start, cable.end))
            wired[cable.end.component].append((cable.end, cable.start))
        aims = {
            c: [
                self.exit_x(q) - connectors(c)[p.name]
                for p, q in wired[c]
                if q.component in self.nodes
            ]
            for c in self.wiring.instruments
        }
        want = {c: sum(xs) / len(xs) if xs else None for c, xs in aims.items()}
        for s in self.stations:
            for above in (True, False):
                row = [c for c in s.instruments if (c in self.above) == above]
                for c in row:
                    if want[c] is None:  # wired only to other instruments
                        xs = [want.get(q.component) for _, q in wired[c]]
                        xs = [x for x in xs if x is not None]
                        want[c] = sum(xs) / len(xs) if xs else None
                known = [want[c] for c in row if want[c] is not None]
                for c in row:
                    if want[c] is None:  # wired to nothing: at the end of the row
                        want[c] = max(known) + 1 if known else s.x + s.span / 2
                row.sort(key=lambda c: want[c])
                self._place_row(row, want, aims)

    def _place_row(
        self,
        row: list[Component],
        want: dict[Component, float],
        aims: dict[Component, list[float]],
    ) -> None:
        half = [width_of(c) / 2 for c in row]
        spaces = [0.0, *(a + b + 14 for a, b in zip(half, half[1:]))][: len(row)]
        places = settle([want[c] for c in row], [1.0] * len(row), spaces)
        # instruments that touch then move together, by what sets the most cables
        # straight
        free = [x1 - x0 - d for x0, x1, d in zip(places, places[1:], spaces[1:])]
        i = 0
        while i < len(row):
            j = i + 1
            while j < len(row) and free[j - 1] < 0.5:
                j += 1
            off = [x - places[k] for k in range(i, j) for x in aims[row[k]]]
            low = min(9.0, free[i - 1]) if i else 9.0
            high = min(9.0, free[j - 1]) if j < len(row) else 9.0
            fits = [d for d in off if -low <= d <= high]
            shift = max(
                fits,
                key=lambda d: (sum(abs(d - e) < 0.3 for e in off), -abs(d)),
                default=0.0,
            )
            for k in range(i, j):
                places[k] += shift
            if j < len(row):
                free[j - 1] -= shift
            i = j
        self.middle.update(zip(row, places))

    def _set_side_by_side(self) -> None:
        """Frame each station around its parts, instruments and cables, next to the one
        before."""
        x = 0.0
        for s in self.stations:
            sides = [
                side
                for c in s.optics
                for side in self.extent(self.nodes[c])[::2]  # left and right
            ]
            for c in s.instruments:
                sides += [
                    self.middle[c] - width_of(c) / 2,
                    self.middle[c] + width_of(c) / 2,
                ]
            users = [u for users in s.channels.values() for u in users]
            sides += [self.channel[port_of(u)] for u in users]
            if s.flow != "down":
                sides += [s.page(u, 0)[0] for u in s.returns.values()]
            sides = sides or [s.x]
            s.left, s.right = min(sides) - 14, max(sides) + 14
            move = x - s.left
            s.x, s.left, s.right = s.x + move, x, s.right + move
            for c in s.instruments:
                self.middle[c] += move
            for u in users:
                self.channel[port_of(u)] += move
            x = s.right + APART

    def extent(self, n: Node) -> tuple[float, float, float, float]:
        """What a part covers on the page, label included: left, top, right, bottom."""
        s = self.home[n.part]
        x, y = s.page(n.u, n.v)
        if s.flow == "down":
            return x - n.before, y - n.length / 2, x + n.after, y + n.length / 2
        return x - n.length / 2, y - n.before, x + n.length / 2, y + n.after


def port_of(user: Pull | Link) -> Port:
    return user.start if isinstance(user, Link) else user.port


def connectors(c: Component) -> dict[str, float]:
    """Where an instrument's connectors are along its edge, from its middle: in port
    order, from the left."""
    n = len(c.ports)
    pitch = min(PITCH, (symbol_of(c).width - 8) / max(1, n))
    return {name: (i - (n - 1) / 2) * pitch for i, name in enumerate(c.ports)}


def width_of(c: Component) -> float:
    """How wide an instrument is, name included."""
    return max(symbol_of(c).width, text_width(c.name, NAME_SIZE))
