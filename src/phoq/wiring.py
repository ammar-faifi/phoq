"""``>>`` and ``<<``: connections written the way one draws them.

::

    laser >> im >> spool >> pd >> scope.ch1  # the light, then the photocurrent
    im.rf << awg.ch1  # the same as awg.ch1 >> im.rf
    bs_in.b1 >> 0.5 >> ps >> 0.5 >> bs_out.a1  # cords of 0.5 m

An arrow finds the two ports, and :meth:`phoq.Setup.connect` joins them, so both ways of
wiring give the same bench.

* The arrow points along the light or the signal, from an output to an input.
* A part stands for its only port that fits. Where several do, as on a coupler or an
  oscilloscope, the arrow raises instead of picking one: name the port.
* Light goes through a part with two fiber ends from ``p1`` to ``p2``, and through a cord
  from ``a`` to ``b``. The other way round, name the ports.
* A number is the length [m] of the cord between two ports, and the cord's ends match
  them. Without a number it is 1 m.
* One of the two parts has to be on a setup already. A new one joins it, and
  ``setup << laser >> pd`` puts the first one there (:meth:`phoq.Setup.add`).
"""

from __future__ import annotations

import warnings
from numbers import Real
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .core import Component, Port


class Arrows:
    """``>>`` and ``<<``, which ports and parts have in common."""

    __slots__ = ()

    def __rshift__(self, other: Port | Component | float) -> Component | Cord:
        """Connect to ``other``; returns the part arrived at, from which the next ``>>``
        goes on. A number starts a cord of that length [m] instead."""
        return _draw(self, ">>", other)

    def __lshift__(self, other: Port | Component | float) -> Component | Cord:
        """``a << b`` is ``b >> a``; returns the part the signal comes from, from which
        the next ``<<`` goes on."""
        return _draw(self, "<<", other)


class Cord:
    """``bs.b1 >> 0.5``: a cord in hand, with one end in a port. The next arrow plugs in
    the other end, and only then is the cord on the bench."""

    def __init__(self, start: Port, length: float, arrow: str):
        self.start = start
        """The port that one end is in."""

        self.length = length
        """[m]"""

        self.arrow = arrow
        """``>>`` or ``<<``; the next one has to point the same way."""

        self.used = False
        """The other end went into a port, or an error said why it can't."""

    def __rshift__(self, other: Port | Component) -> Component:
        return self._go_on(">>", other)

    def __lshift__(self, other: Port | Component) -> Component:
        return self._go_on("<<", other)

    def _go_on(self, arrow: str, other: Port | Component) -> Component:
        self.used = True
        line = f"{self} {arrow} {_name(other)}"
        if arrow != self.arrow:
            raise ConnectionError(f"{line}: the two arrows have to point the same way")
        if _is_length(other):
            raise ConnectionError(f"{line}: two cords need a MatingSleeve in between")
        return _draw(self.start, arrow, other, self)

    def __str__(self) -> str:
        return f"{_name(self.start)} {self.arrow} {self.length:g}"

    def __repr__(self) -> str:
        return f"<{self.length:g} m cord in {_name(self.start)}, other end in hand>"

    def __del__(self) -> None:
        if not self.used:
            warnings.warn(
                f"{self}: this cord isn't on the bench, because its other end is in no"
                " port. Go on with a second arrow",
                RuntimeWarning,
                stacklevel=2,
            )


def _draw(
    here: Port | Component,
    arrow: str,
    there: Port | Component | float,
    cord: Cord | None = None,
) -> Component | Cord:
    """``here >> there`` or ``here << there``, through ``cord`` if one is in hand."""
    line = f"{cord or _name(here)} {arrow} {_name(there)}"  # what the errors quote
    out = arrow == ">>"
    if _is_length(there):
        ways = _ways(here, out, line)
        fiber = [p for p in ways if p.kind == "optical"]
        start = _only(here, fiber or ways, line)
        _check_takes_cord(start, line)
        return Cord(start, float(there), arrow)
    if not isinstance(there, Arrows):
        return NotImplemented
    a, b = (here, there) if out else (there, here)
    for x, wrong in ((a, "in"), (b, "out")):
        if _part(x) is not x and x.direction == wrong:
            raise ConnectionError(
                f"{line}: the arrow points the wrong way, {_name(x)} is an {wrong}put"
                " (setup.connect() takes two ports in either order)"
            )
    outs, ins = _ways(a, True, line), _ways(b, False, line)
    kinds = {p.kind for p in outs} & {p.kind for p in ins}
    if not kinds:
        signal = {"optical": "light", "electrical": "an electrical signal"}
        raise ConnectionError(
            f"{line}: {_name(a)} gives {signal[outs[0].kind]}, {_name(b)} takes"
            f" {signal[ins[0].kind]}"
        )
    ports = [
        _only(x, [p for p in ways if p.kind in kinds], line)
        for x, ways in ((a, outs), (b, ins))
    ]
    benches = [p.component.setup for p in ports if p.component.setup is not None]
    if not benches:
        raise ConnectionError(
            f"{line}: neither part is on a setup yet, so start the line with setup <<"
        )
    if cord is None:
        benches[0].connect(*ports)
    else:
        for port in ports:
            _check_takes_cord(port, line)
        benches[0].connect(*ports, length=cord.length)
    return _part(there)


def _ways(x: Port | Component, out: bool, line: str) -> list[Port]:
    """The ports by which an arrow can leave ``x`` (``out``) or arrive at it, connected
    already or not: at least one, or it raises."""
    if _part(x) is not x:
        return [x]
    ways = []
    for kind in ("optical", "electrical"):
        ports = [p for p in x.ports.values() if p.kind == kind]
        if [p.direction for p in ports] == ["bidi", "bidi"]:  # light goes through it
            marked = x.outputs if out else x.inputs
            ways += [p for p in ports if p.name in marked] or ports
        else:
            ways += [p for p in ports if p.direction != ("in" if out else "out")]
    if not ways:
        raise ConnectionError(f"{line}: {_name(x)} has no {'out' if out else 'in'}put")
    return ways


def _only(x: Port | Component, ways: list[Port], line: str) -> Port:
    """The one port that fits. Several, even with one of them left, are for the user to
    tell apart, since what is left changes with every edit of the lines before."""
    if len(ways) == 1:
        return ways[0]
    free = ", ".join(p.name for p in ways if p.peer is None) or "none"
    raise ConnectionError(
        f"{line}: {_name(x)} has several ports that fit, so name one (free: {free})"
    )


def _check_takes_cord(port: Port, line: str) -> None:
    """Refuse a cord where none goes: connect() would ignore its length."""
    part = port.component
    if port.kind == "electrical":
        why = "phoq's cables have no length"
    elif part.is_cord:
        why = f"{_name(part)} is a cord itself, and a MatingSleeve joins two"
    elif part.is_plug:
        why = f"{_name(part)} plugs straight in, without a cord"
    else:
        return
    raise ConnectionError(f"{line}: {why}")


def _is_length(x: object) -> bool:
    return isinstance(x, Real) and not isinstance(x, bool)


def _part(x: Port | Component) -> Component:
    """The part a port is on, or the part itself."""
    from .core import Port

    return x.component if isinstance(x, Port) else x


def _name(x: object) -> str:
    """How the user knows it; a part without a name yet goes by its type."""
    if not isinstance(x, Arrows):
        return f"{x:g}" if _is_length(x) else repr(x)
    part = _part(x)
    name = part.name or type(part).__name__
    return name if part is x else f"{name}.{x.name}"
