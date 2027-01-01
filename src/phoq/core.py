"""Core building blocks: parameters, ports, components and the Setup that wires them
together.

A *component* is any piece of lab equipment (laser, fiber, detector, oscilloscope …).
Its settings are declared as :class:`Param` class attributes, so they are ordinary
instance attributes::

    laser = Laser(power_dbm=-3)
    laser.wavelength = 1310e-9  # validated; observers (the visualizer) are notified

Components expose *ports* (``laser.out``, ``pd.inp``, ``pd.rf``). A :class:`Setup` owns
the components and the connections between ports, made with :meth:`Setup.connect` or drawn
with arrows, ``laser >> pd >> scope.ch1`` (:mod:`phoq.wiring`). Optical ports are always
joined through a fiber patch cord; connecting two bulkhead ports directly inserts a 1 m
:class:`~phoq.Fiber`.
"""

from __future__ import annotations

import copy
import json
import keyword
import math
import re
import runpy
import secrets
import warnings
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from fractions import Fraction
from functools import wraps
from inspect import signature
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

from .history import History
from .wiring import Arrows

_MISSING = object()

SCRIPT_CLOCK = "set by the script"
"""``Setup.clock_source`` while only the script sets the lab clock."""


class Param:
    """A validated, self-describing component setting.

    ``choices`` are enforced (for string options); ``presets`` are only suggested values
    that the lab lists under ▾ beside a number box. ``display=(unit, scale)`` shows e.g.
    meters as nanometers. ``renamed`` maps former choices to their new names: they still
    work, with a deprecation warning.
    """

    def __init__(
        self,
        default: Any,
        *,
        unit: str = "",
        label: str = "",
        doc: str = "",
        min: float | None = None,
        max: float | None = None,
        choices=None,
        renamed: dict[str, str] | None = None,
        presets=None,
        log: bool = False,
        display: tuple[str, float] | None = None,
    ):
        self.default = default
        self.unit = unit
        self.label = label
        self.doc = doc
        self.min = min
        self.max = max
        self.choices = tuple(choices) if choices else None
        self.renamed = renamed or {}
        self.presets = tuple(presets) if presets else None
        self.log = log
        self.display = display
        self.type = type(default).__name__
        self.name = ""

    def __set_name__(self, owner, name: str) -> None:
        self.name = name
        if not self.label:
            self.label = name.replace("_", " ").capitalize()

    def __get__(self, obj, owner=None):
        if obj is None:
            return self
        return obj._values[self.name]

    def __set__(self, obj, value) -> None:
        value = self.validate(value)
        old = obj._values.get(self.name, _MISSING)
        obj._values[self.name] = value
        if old is not _MISSING and old != value:
            obj._param_changed(self.name)

    def validate(self, value):
        try:
            if self.type == "bool":
                value = (
                    value.strip().lower() in ("1", "true", "yes", "on")
                    if isinstance(value, str)
                    else bool(value)
                )
            elif self.type == "int":
                if isinstance(value, float) and not value.is_integer():
                    raise ValueError
                value = int(value)
            elif self.type == "float":
                value = float(value)
                if not math.isfinite(value):
                    raise ValueError
            elif self.type == "str":
                value = str(value)
        except TypeError, ValueError:
            raise TypeError(
                f"{self.name}: expected {self.type}, got {value!r}"
            ) from None
        if self.renamed and value in self.renamed:
            import warnings

            new = self.renamed[value]
            warnings.warn(
                f"{self.name}={value!r} is now {self.name}={new!r}",
                DeprecationWarning,
                stacklevel=3,
            )
            value = new
        if self.choices is not None and value not in self.choices:
            raise ValueError(
                f"{self.name}: {value!r} is not one of {list(self.choices)}"
            )
        if self.min is not None and value < self.min:
            raise ValueError(
                f"{self.name}: {value!r} is below the minimum {self.min!r}"
            )
        if self.max is not None and value > self.max:
            raise ValueError(
                f"{self.name}: {value!r} is above the maximum {self.max!r}"
            )
        return value

    def format(self, value) -> str:
        """``value`` with its unit, as a person reads it: in the display unit when
        there is one (1550 nm), with an SI prefix for a plain unit (5 GHz), and as it
        is in decibels or a compound unit (3 dB, 0.9 A/W)."""
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return str(value)
        if self.display:
            unit, scale = self.display
            return f"{value * scale:.4g} {unit}"
        if not self.unit:
            return f"{value:g}"
        if self.unit.startswith("dB") or ("/" in self.unit and self.unit != "S/s"):
            return f"{value:g} {self.unit}"
        from .units import fmt_si

        return fmt_si(float(value), self.unit)

    def spec(self) -> dict:
        return {
            "name": self.name,
            "label": self.label,
            "type": self.type,
            "unit": self.unit,
            "default": self.default,
            "doc": self.doc,
            "min": self.min,
            "max": self.max,
            "choices": list(self.choices) if self.choices else None,
            "presets": list(self.presets) if self.presets else None,
            "log": self.log,
            "display": list(self.display) if self.display else None,
        }


class Port(Arrows):
    """A connector on a component. ``kind`` is "optical" or "electrical"."""

    __slots__ = ("component", "name", "kind", "direction", "label", "peer")

    def __init__(
        self,
        component: Component,
        name: str,
        kind: str = "optical",
        direction: str = "bidi",
        label: str = "",
    ):
        self.component = component
        self.name = name
        self.kind = kind
        self.direction = direction
        """One of "in", "out" or "bidi"."""

        self.label = label or name
        self.peer: Port | None = None

    @property
    def path(self) -> str:
        return f"{self.component.name}.{self.name}"

    @property
    def connector(self) -> str | None:
        """Connector type of an optical port (``"FC/UPC"``, ``"FC/APC"``, …); None if
        electrical, and for a mating sleeve the type plugged into its other side
        (None while that is empty).
        """
        return (
            self.component.connector_of(self.name) if self.kind == "optical" else None
        )

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "direction": self.direction,
            "label": self.label,
            "connector": self.connector,
            "peer": self.peer.path if self.peer else None,
        }

    def __repr__(self) -> str:
        return (
            f"<Port {self.path}"
            f" {self.kind}{' → ' + self.peer.path if self.peer else ''}>"
        )


class Transfer(NamedTuple):
    """Light entering a component leaves through ``port`` with complex amplitude gain
    ``amp``."""

    port: Port
    amp: complex
    delay: float = 0.0
    mod: Any = None
    """A modulator applying a time-dependent factor, if any."""


class Component(Arrows):
    """Base class for every piece of equipment."""

    category: ClassVar[str] = "component"
    """source | passive | modulator | detector | instrument | cord."""

    prefix: ClassVar[str] = "X"
    label: ClassVar[str] = "Component"
    description: ClassVar[str] = ""
    inputs: ClassVar[tuple[str, ...]] = ()
    """Port order used by Setup.chain(). Of a part's two fiber ends, the one that an arrow
    goes in by, and in ``outputs`` the one that it comes out by."""

    outputs: ClassVar[tuple[str, ...]] = ()
    is_cord: ClassVar[bool] = False
    """Fiber patch cords join optical ports."""

    is_adaptor: ClassVar[bool] = False
    """A mating sleeve: the connectors in its two sides mate."""

    is_plug: ClassVar[bool] = False
    """Plugs straight into a port or a sleeve, like a cord's end (a terminator)."""

    singleton: ClassVar[bool] = False
    """At most one per setup, like the room temperature controller."""

    spectral_curves: ClassVar[dict[str, str]] = {}
    """Datasheet curves a preset may give: name → unit."""

    bom_params: ClassVar[tuple[str, ...]] = ()
    """Parameters the bill of materials lists for this part (:mod:`phoq.bom`): what a
    buyer matches, a photodiode's bandwidth, not how the part is run, a scope's
    timebase."""

    bom_if_set: ClassVar[tuple[str, ...]] = ()
    """Those of ``bom_params`` listed only away from their default, which means none
    or ideal: an oscilloscope's ADC resolution, 0 = no quantization."""

    registry: ClassVar[dict[str, type[Component]]] = {}
    aliases: ClassVar[dict[str, str]] = {}
    """A renamed class's old name → its name now."""

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if not cls.__name__.startswith("_"):
            Component.registry[cls.__name__] = cls

    @staticmethod
    def canonical(name: str) -> str:
        """A class name, with a renamed class's old name replaced by the current one."""
        return Component.aliases.get(name, name)

    @staticmethod
    def lookup(name: str) -> type[Component] | None:
        """The registered class called ``name`` (or formerly called so), None if there
        is none. Saved setups, presets and the API name classes this way."""
        return Component.registry.get(Component.canonical(name))

    @classmethod
    def param_specs(cls) -> dict[str, Param]:
        specs: dict[str, Param] = {}
        for klass in reversed(cls.__mro__):
            for key, value in vars(klass).items():
                if isinstance(value, Param):
                    specs[key] = value
        return specs

    def __init__(self, name: str | None = None, *, preset: str | None = None, **params):
        self.name = name
        self.setup: Setup | None = None
        self._values: dict[str, Any] = {
            k: p.default for k, p in self.param_specs().items()
        }
        self._preset = None
        """The applied part preset; None = generic (class defaults)."""

        self.ports: dict[str, Port] = {}
        self._build()
        if preset:
            self.apply_preset(preset)
        self.set(**params)

    def _build(self) -> None:
        """Create the component's ports (overridden by subclasses)."""

    def add_port(
        self, name: str, kind: str = "optical", direction: str = "bidi", label: str = ""
    ) -> Port:
        port = Port(self, name, kind, direction, label)
        self.ports[name] = port
        return port

    def __getattr__(self, item):
        ports = self.__dict__.get("ports")
        if ports is not None and item in ports:
            return ports[item]
        raise AttributeError(f"{type(self).__name__} has no attribute or port {item!r}")

    def __getitem__(self, port: str) -> Port:
        """A port by its name, such as one that a loop makes up: ``tagger[f"ch{k}"]``."""
        if port not in self.ports:
            raise KeyError(
                f"{self.name or type(self).__name__} has no port {port!r} (ports:"
                f" {', '.join(self.ports)})"
            )
        return self.ports[port]

    __iter__ = None
    """A part is no sequence of its ports, which ``[]`` alone would make of it."""

    def set(self, **params) -> Component:
        """Set several parameters at once: ``laser.set(power_dbm=0, mode="cw")``."""
        specs = self.param_specs()
        for key, value in params.items():
            if key not in specs:
                raise TypeError(
                    f"{type(self).__name__} has no parameter {key!r} (valid:"
                    f" {', '.join(specs)})"
                )
            setattr(self, key, value)
        return self

    @property
    def params(self) -> dict[str, Any]:
        return dict(self._values)

    # ---- part presets (see phoq.presets) ---------------------------------------------
    @property
    def preset(self) -> str:
        """Id of the applied part preset, or ``"generic"`` for the class defaults."""
        from .presets import GENERIC

        return self._preset.id if self._preset is not None else GENERIC

    @property
    def preset_info(self):
        """The applied :class:`~phoq.presets.Preset` (a synthesized generic one when
        none is)."""
        from .presets import generic_for

        return self._preset if self._preset is not None else generic_for(type(self))

    @property
    def limits(self) -> dict[str, Any]:
        """Absolute maximum ratings from the preset (empty for a generic part)."""
        return dict(self._preset.limits) if self._preset is not None else {}

    def curve(self, name: str):
        """The preset's datasheet curve ``name`` (a :class:`~phoq.presets.Curve`), or
        None."""
        return self._preset.curves.get(name) if self._preset is not None else None

    def _curve_info(self, name: str, label: str) -> dict[str, str]:
        """Inspector read-out naming a preset's spectral curve and where it comes from
        (nothing without one)."""
        curve = self.curve(name)
        if curve is None:
            return {}
        lo, hi = curve.span
        return {
            label: (
                f"{lo * 1e9:.0f}–{hi * 1e9:.0f} nm ·"
                f" {curve.provenance.kind.replace('-', ' ')}"
            )
        }

    def apply_preset(self, preset) -> Component:
        """Set this part up as a product: ``im.apply_preset("exail/mx-ln-10")``.

        Only the parameters the preset lists are set, so operating settings (a laser's
        power, a scope's timebase) stay as they are; the ones the previous preset had
        set go back to their defaults first. ``"generic"`` returns to the class
        defaults.
        """
        from . import presets as _presets

        p = _presets.resolve(preset, type(self))
        _presets.validate_for(p, type(self))
        specs = self.param_specs()
        if self._preset is not None:
            for key in self._preset.params:
                if key in specs:
                    setattr(self, key, specs[key].default)
        self._preset = None if p.generic else p
        self.set(**p.params)
        return self

    def provenance(self) -> dict[str, dict]:
        """Where each preset-set parameter comes from, and whether it was edited
        since."""
        if self._preset is None:
            return {}
        return {
            key: {
                **prov.to_dict(),
                "overridden": self._values.get(key) != self._preset.params[key],
            }
            for key, prov in self._preset.provenance.items()
        }

    def baseline(self) -> dict[str, Any]:
        """Parameter values before any edit: the class defaults overlaid with the
        preset's."""
        base = {k: p.default for k, p in self.param_specs().items()}
        if self._preset is not None:
            base.update(self._preset.params)
        return base

    def ui_fields(self) -> list[str]:
        """Parameters worth showing for the current settings
        (the visualizer hides the rest)."""
        return [k for k in self.param_specs() if not k.startswith("connector")]

    def bom_spec(self) -> list[tuple[str, str]]:
        """(label, value) pairs that say which part this is, for its line in a bill of
        materials: its ``bom_params`` in order, less those the current settings don't
        use (a CW laser's pulse width) and those of ``bom_if_set`` at their default."""
        used = set(self.ui_fields())
        specs = self.param_specs()
        out = []
        for key in self.bom_params:
            p, value = specs[key], self._values[key]
            # the inspector never shows connectors, but every one is on the bench
            if not key.startswith("connector") and key not in used:
                continue
            if key in self.bom_if_set and value == p.default:
                continue
            out.append((p.label, p.format(value)))
        return out

    def connector_of(self, port: str) -> str:
        """Connector type on an optical port: the part's ``connector`` setting, else
        FC/UPC."""
        from .units import DEFAULT_CONNECTOR

        return self._values.get("connector", DEFAULT_CONNECTOR)

    def info(self) -> dict[str, str]:
        """Derived, human-readable quantities shown as read-outs."""
        return {}

    def param_units(self) -> dict[str, str]:
        """Units that follow another setting, in place of a parameter's own (an
        analyzer's reference level is in its display units)."""
        return {}

    def scatter(self, port: Port, wavelength: float) -> list[Transfer]:
        """Optical transfer: light entering ``port`` → list of outgoing Transfers."""
        return []

    def report_warnings(self, net) -> list[str]:
        """What this part wants the report to warn about on the traced bench ``net``,
        one text each (:func:`phoq.engine.report`)."""
        return []

    def clock_error(self) -> float | None:
        """How much faster than the lab clock the clock runs that times this part's
        output [ppm]. None if its output needs no clock."""
        return None

    @property
    def history(self) -> History:
        """This part's random numbers, the same for everyone who looks at it
        (:mod:`phoq.history`). The bench's seed and the part's name fix them. A part on
        no bench has some of its own."""
        seed = self.setup.history_seed if self.setup is not None else id(self)
        return History(seed, self.name)

    @property
    def room_temperature(self) -> float:
        """The temperature this part sits at [°C]: the room's, as the setup's
        :class:`~phoq.RoomTemperatureController` sets it, or the reference temperature
        (``phoq.units.REFERENCE_TEMPERATURE``) without one."""
        if self.setup is not None:
            return self.setup.room_temperature()
        from .units import REFERENCE_TEMPERATURE

        return REFERENCE_TEMPERATURE

    @property
    def thermal_offset(self) -> float:
        """How far the room is above the reference temperature [K]: what a part's
        thermal coefficients multiply."""
        from .units import REFERENCE_TEMPERATURE

        return self.room_temperature - REFERENCE_TEMPERATURE

    def _param_changed(self, name: str) -> None:
        if self.setup is not None:
            self.setup._notify("param", self, name)

    def to_dict(self, full: bool = False) -> dict:
        """Name, type, preset id (if any) and the parameters that differ from the
        baseline."""
        base = self.baseline()
        params = {k: v for k, v in self._values.items() if full or v != base[k]}
        out: dict[str, Any] = {"name": self.name, "type": type(self).__name__}
        if self._preset is not None:
            out["preset"] = self._preset.id
        out["params"] = params
        return out

    def __repr__(self) -> str:
        base = self.baseline()
        args = [repr(self.name)] if self.name else []
        if self._preset is not None:
            args.append(f"preset={self._preset.id!r}")
        args += [f"{k}={v!r}" for k, v in self._values.items() if v != base[k]]
        return f"{type(self).__name__}({', '.join(args)})"


def kept(read_out: Callable) -> Callable:
    """Decorates a part's read-out that is slow to compute, such as an average over every
    symbol of a loaded pattern. On a bench it is computed once and kept until anything
    there changes: a setting, a pattern, a connection or the room's temperature."""
    name = f"_kept_{read_out.__name__}"

    @wraps(read_out)
    def get(self):
        if self.setup is None:
            return read_out(self)
        now = (self.setup, self.setup.changes, self.setup.room_temperature())
        then, value = vars(self).get(name, (None, None))
        if then != now:
            value = read_out(self)
            vars(self)[name] = (now, value)
        return value

    return get


class FiberConnectors:
    """Mixin for parts with fiber ports: one ``connector`` type for all of them."""

    connector = Param(
        "FC/UPC",
        choices=("FC/UPC", "FC/APC", "FC/PC"),
        label="Connectors",
        doc=(
            "End-face polish of this part's fiber connectors: FC/UPC (blue) and FC/PC"
            " are flat, FC/APC (green) is angled 8°. An APC mated to a flat connector"
            " leaves an air gap."
        ),
    )


class Recorder:
    """Mixin for an instrument that records the bench over a stretch of lab time. Its
    records follow one another: the next starts at the lab clock or, if that is later,
    where the last one ended. While it waits for a trigger it goes on where it stopped,
    however far the lab clock has run on, and so misses no signal."""

    recorded_until: Fraction | None = None
    """The lab time at which its last record ended [s]; None before the first one and
    after a rewind."""

    waiting_since: Fraction | None = None
    """The lab time from which it has searched all of the signal for its trigger [s], up
    to ``recorded_until``; None while it does not wait for one."""

    def next_start(self) -> Fraction:
        """The lab time at which its next record starts [s]."""
        if self.waiting_since is not None:
            return self.recorded_until
        clock = Fraction(self.setup.clock if self.setup is not None else 0)
        last = self.recorded_until
        return clock if last is None else max(clock, last)

    def restart(self) -> None:
        """Take the next record from the lab clock on, wherever the last one ended."""
        self.recorded_until = self.waiting_since = None

    def rewind(self) -> None:
        """Forget what it has recorded (:meth:`phoq.Setup.rewind`): the next record
        starts at the lab clock. One that keeps more from record to record drops that as
        well."""
        self.restart()


def _check_rng(part: Component) -> None:
    """Warn about a part written for an earlier phoq, which passed a random generator to
    these methods."""
    for name in ("start", "phase", "intensity_factor"):
        method = getattr(part, name, None)
        if callable(method) and "rng" in signature(method).parameters:
            warnings.warn(
                f"{type(part).__name__}.{name}() takes an rng, which phoq no longer"
                " passes. Draw from self.history instead (docs/engine.md, 1).",
                stacklevel=3,
            )


def _free_port(comp: Component, names: tuple[str, ...], kind: str) -> Port | None:
    for n in names:
        p = comp.ports.get(n)
        if p is not None and p.kind == kind and p.peer is None:
            return p
    return None


class Setup:
    """An experiment: a set of named components and the connections between their
    ports."""

    averaging_time = Param(
        0.1,
        unit="s",
        label="Averaging time",
        min=1e-4,
        max=100.0,
        presets=(1e-4, 1e-3, 1e-2, 0.1, 1.0, 10.0),
        log=True,
        doc=(
            "How long the power meters average, and with them every mean power that has"
            " to be measured. What is slower shows as it is now"
        ),
    )
    time_bin = Param(
        1e-6,
        unit="s",
        label="Time bin",
        min=1e-12,
        max=5e-5,
        presets=(1e-11, 1e-10, 1e-9, 1e-8, 1e-7, 1e-6, 1e-5),
        log=True,
        doc=(
            "The power meters look at the light once in every bin. Shorter bins make"
            " their error smaller, and take longer"
        ),
    )

    def __init__(self, name: str = "experiment", *, seed: int | None = None):
        self.name = name
        self._values = {k: p.default for k, p in self.param_specs().items()}
        self.components: dict[str, Component] = {}
        self._listeners: list[Callable] = []
        self._light = None
        """The mean powers measured so far, kept until anything in the setup changes."""

        self.changes = 0
        """How often anything in the setup has changed; see :func:`kept`."""

        self._history_seed = None
        self.seed = seed
        self._clock = 0.0
        """The lab clock's reading [s]; see ``clock``."""

        self.clock_source = SCRIPT_CLOCK
        """Where the lab clock comes from, named in the lab's top bar: the script, the
        lab server's wall clock, or a protocol run's blocks."""

        self.clock_warning: str | None = None
        """Why the lab clock may mislead, when it may: a protocol run whose block period
        does not fit its records."""

        self.protocol_runs = False
        """Whether a protocol run steps the lab clock, which nobody then rewinds."""

        self.room: Component | None = None
        """The :class:`~phoq.RoomTemperatureController`, if the setup has one."""

        self._room_at: tuple[float, float] | None = None
        """(clock, °C) of the last reading of the room temperature, kept until the clock
        moves or anything in the setup changes."""

        self._held: float | None = None
        """Inside ``held_at(T)``: the room reads T [°C] whatever drives it."""

        self._room_traces = None
        """The network traced at the reference temperature and 1 K above it, kept until
        anything in the setup changes: they give each path's drift and its delay per
        kelvin."""

    @staticmethod
    def param_specs() -> dict[str, Param]:
        """The settings of the bench itself: how its power meters average."""
        return {k: p for k, p in vars(Setup).items() if isinstance(p, Param)}

    def _param_changed(self, name: str) -> None:
        self._notify("param", None, name)

    @property
    def seed(self) -> int | None:
        """Makes a run repeat: the same noise, phases and clicks every time. None, the
        default, draws new ones for every run."""
        return self._seed

    @seed.setter
    def seed(self, seed: int | None) -> None:
        self._seed = seed
        self.history_seed = secrets.randbits(63) if seed is None else seed

    @property
    def history_seed(self) -> int:
        """The seed in use for what the parts do at random (:mod:`phoq.history`):
        ``seed`` or, without one, a number drawn for it. A seed given to a run takes its
        place from then on."""
        return self._history_seed

    @history_seed.setter
    def history_seed(self, seed: int) -> None:
        if str(seed) != str(self._history_seed):
            self.changes += 1  # what was measured before no longer holds
        self._history_seed = seed

    def _own_values(self) -> dict[str, float]:
        """The settings that differ from their defaults."""
        specs = self.param_specs()
        return {k: v for k, v in self._values.items() if v != specs[k].default}

    # ---- building --------------------------------------------------------------------
    def add(self, *components: Component):
        """Add components (auto-naming unnamed ones). Returns the component, or a
        tuple. ``setup << part`` is short for it."""
        for c in components:
            if c.setup is self:
                continue
            if c.setup is not None:
                raise ValueError(f"{c.name} already belongs to setup {c.setup.name!r}")
            if c.name is None:
                c.name = self._auto_name(c)
            elif c.name in self.components:
                raise ValueError(f"duplicate component name {c.name!r}")
            elif not re.fullmatch(r"[A-Za-z0-9_\-]+", c.name):
                raise ValueError(
                    "component names may only use letters, digits, '-' and '_':"
                    f" {c.name!r}"
                )
            if c.singleton:
                other = next((o for o in self if type(o) is type(c)), None)
                if other is not None:
                    raise ValueError(
                        f"a setup has one {c.label.lower()}: {other.name} is already in"
                        f" {self.name!r}"
                    )
            _check_rng(c)
            c.setup = self
            self.components[c.name] = c
            if getattr(c, "is_room", False):
                self.room = c
            self._notify("add", c)
        return components[0] if len(components) == 1 else components

    def __lshift__[P: Component | Port | tuple | list](self, parts: P) -> P:
        """``laser = setup << Laser("LD-1")``: add a part and return it, or a tuple of
        several. A line of arrows can start with it, also from a port of the new part:
        ``setup << DCPowerSupply().ch1 >> im.bias``."""
        several = parts if isinstance(parts, (tuple, list)) else (parts,)
        if not all(isinstance(p, (Component, Port)) for p in several):
            return NotImplemented
        self.add(*(p.component if isinstance(p, Port) else p for p in several))
        return parts

    def _auto_name(self, c: Component) -> str:
        i = 1
        while f"{c.prefix}-{i}" in self.components:
            i += 1
        return f"{c.prefix}-{i}"

    def remove(self, component: Component | str) -> None:
        c = self[component] if isinstance(component, str) else component
        for p in c.ports.values():
            if p.peer is not None:
                self.disconnect(p)
        del self.components[c.name]
        c.setup = None
        if c is self.room:
            self.room = None
        self._notify("remove", c)

    def port(self, ref: Port | str) -> Port:
        """Resolve a Port or a ``"NAME.port"`` reference."""
        if isinstance(ref, Port):
            return ref
        name, _, port = ref.rpartition(".")
        if name not in self.components:
            raise KeyError(f"no component named {name!r}")
        return self.components[name][port]

    def connect(
        self,
        a: Port | str,
        b: Port | str,
        fiber: Component | None = None,
        *,
        length: float = 1.0,
    ):
        """Connect two ports. Two bulkhead optical ports get a patch cord (returned) in
        between; a plug (a terminator) mates straight onto the other port. ``a >> b`` is
        short for it, and ``a >> 0.5 >> b`` with a cord of 0.5 m (:mod:`phoq.wiring`).
        """
        a, b = self.port(a), self.port(b)
        for p in (a, b):
            if p.component.setup is not self:
                self.add(p.component)
        if a.kind != b.kind:
            raise ConnectionError(
                f"cannot connect {a.kind} port {a.path} to {b.kind} port {b.path}"
            )
        if a is b:
            raise ConnectionError(f"cannot connect {a.path} to itself")
        for p in (a, b):
            if p.peer is not None:
                raise ConnectionError(f"{p.path} is already connected to {p.peer.path}")
        if (
            a.kind == "electrical"
            and a.direction == b.direction
            and a.direction != "bidi"
        ):
            raise ConnectionError(
                f"cannot connect two electrical {a.direction}puts ({a.path}, {b.path})"
            )
        if a.kind == "optical" and a.component.is_plug and b.component.is_plug:
            raise ConnectionError(f"cannot plug {a.path} into {b.path}: both are plugs")
        if a.kind == "optical" and not any(
            p.component.is_cord or p.component.is_plug for p in (a, b)
        ):
            from .passive import Fiber

            # the patch cord a lab would take: its ends match the two ports
            if fiber is None:
                from .units import DEFAULT_CONNECTOR

                fiber = Fiber(
                    length=length,
                    connector_a=a.connector
                    or DEFAULT_CONNECTOR,  # an empty sleeve has none yet
                    connector_b=b.connector or DEFAULT_CONNECTOR,
                )
            self.add(fiber)
            self._mate(fiber.ports["a"], a)
            self._mate(fiber.ports["b"], b)
            return fiber
        self._mate(a, b)
        return None

    def terminate(self, port: Port | str, connector: str | None = None) -> Component:
        """Cap an unused optical port with a fiber terminator of its own connector type
        (or ``connector``), as one caps a homodyne's vacuum input or a coupler's spare
        output.
        """
        from .passive import FiberTerminator
        from .units import DEFAULT_CONNECTOR

        p = self.port(port)
        cap = self.add(
            FiberTerminator(connector=connector or p.connector or DEFAULT_CONNECTOR)
        )
        self.connect(p, cap.ports["p"])
        return cap

    def spare_ports(self) -> list[Port]:
        """Unused optical ports of the passive parts and modulators, such as a coupler's
        spare input or output. A laser with nothing on it, a free detector input and an
        unplugged cord end are not spares."""
        from .detectors import _Detector
        from .sources import Laser

        return [
            p
            for c in self
            if not (
                c.is_cord
                or c.is_adaptor
                or c.is_plug
                or isinstance(c, (Laser, _Detector))
            )
            for p in c.ports.values()
            if p.kind == "optical" and p.peer is None
        ]

    def terminate_spares(self) -> list[Component]:
        """Cap every spare port (:meth:`spare_ports`) with a terminator of its own
        connector type; returns the terminators."""
        return [self.terminate(p) for p in self.spare_ports()]

    def _mate(self, a: Port, b: Port) -> None:
        a.peer, b.peer = b, a
        self._notify("connect", a.component)

    def disconnect(self, port: Port | str) -> None:
        p = self.port(port)
        if p.peer is None:
            return
        q = p.peer
        p.peer = q.peer = None
        self._notify("disconnect", p.component)

    def chain(self, *items: Component) -> Setup:
        """Wire components one after another, e.g.
        ``chain(laser, Fiber(length=2), pd, scope)``. Of several ports that fit it takes
        the first free one, such as a scope's ``ch1``, where ``>>`` asks for its name.
        """
        prev = None
        for item in items:
            if item.setup is not self:
                self.add(item)
            if prev is not None:
                self._link(prev, item)
            prev = item
        return self

    def _link(self, a: Component, b: Component) -> None:
        for kind in ("optical", "electrical"):
            out, inp = _free_port(a, a.outputs, kind), _free_port(b, b.inputs, kind)
            if out and inp:
                self.connect(out, inp)
                return
        raise ConnectionError(
            f"chain: no free compatible ports from {a.name} to {b.name}"
        )

    @classmethod
    def from_chain(
        cls, *items: Component, name: str = "experiment", seed: int | None = None
    ) -> Setup:
        return cls(name, seed=seed).chain(*items)

    # ---- queries ---------------------------------------------------------------------
    def __getitem__(self, name: str) -> Component:
        """The part of that name, or one of its ports: ``setup["BS-1.b1"]``."""
        if isinstance(name, str) and "." in name:
            return self.port(name)
        return self.components[name]

    def __contains__(self, item: Component | Port | str) -> bool:
        """Whether a part or a port is on this bench, given itself or by name."""
        if isinstance(item, str):
            name, dot, port = item.partition(".")
            part = self.components.get(name)
            return part is not None and (not dot or port in part.ports)
        part = item.component if isinstance(item, Port) else item
        return isinstance(part, Component) and part.setup is self

    def __iter__(self) -> Iterator[Component]:
        return iter(list(self.components.values()))

    def __len__(self) -> int:
        return len(self.components)

    def of_type(self, *types: type) -> list:
        return [c for c in self if isinstance(c, types)]

    def connections(self) -> list[tuple[Port, Port]]:
        seen, out = set(), []
        for c in self:
            for p in c.ports.values():
                if p.peer is not None and id(p.peer) not in seen:
                    seen.add(id(p))
                    out.append((p, p.peer))
        return out

    def describe(self) -> str:
        """Plain-text netlist."""
        lines = [f"Setup {self.name!r}: {len(self)} components"]
        lines += [f"  {c!r}" for c in self]
        lines += [f"  {a.path} ── {b.path}" for a, b in self.connections()]
        return "\n".join(lines)

    def __repr__(self) -> str:
        return (
            f"<Setup {self.name!r}: {len(self)} components, {len(self.connections())}"
            " connections>"
        )

    # ---- running ---------------------------------------------------------------------
    def run(self, *instruments, seed: int | None = None):
        """Acquire every instrument (or the given ones), each from the lab clock on, also
        if it has recorded beyond that: a run rewinds the bench first. With a seed, this
        one or the setup's, it repeats; without one every run draws new noise. Returns
        :class:`~phoq.Results`."""
        from .runner import Runner

        self.rewind(self.clock)
        if seed is None:
            seed = secrets.randbits(63) if self.seed is None else self.seed
        return Runner(self, seed=seed).run(*instruments)

    def serve(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 8000,
        save_path: str | Path | None = None,
    ) -> None:
        """Start the API server and the 3D virtual lab for this setup
        (blocks until Ctrl-C)."""
        from .server import serve

        print(
            f"virtual lab: http://{host}:{port}   API docs: http://{host}:{port}/docs"
        )
        serve(
            self, host=host, port=port, save_path=Path(save_path) if save_path else None
        )

    # ---- change notifications --------------------------------------------------------
    def on_change(self, fn: Callable) -> Callable:
        """Register ``fn(event, component, param)``; called on every edit."""
        self._listeners.append(fn)
        return fn

    def _notify(
        self, event: str, component: Component | None = None, param: str | None = None
    ) -> None:
        self.changes += 1
        self._room_at = None
        self._room_traces = None
        for fn in list(self._listeners):
            fn(event, component, param)

    # ---- the lab clock ---------------------------------------------------------------
    @property
    def clock(self) -> float:
        """The bench's one time [s], the lab time: every record is a stretch of it. An
        instrument's next record starts here or, if that is later, where its last one
        ended, and a driven room is as warm as it is at that time. A script sets the
        clock; the lab server runs it with the wall clock, and a protocol run steps it
        block by block. Each says so in ``clock_source``. An instrument that has
        recorded beyond a clock set back goes back with it."""
        return self._clock

    @clock.setter
    def clock(self, t: float) -> None:
        self.set_clock(t, SCRIPT_CLOCK)

    def set_clock(self, t: float, source: str, warning: str | None = None) -> None:
        """Set the lab clock to ``t`` [s] and say where that time comes from
        (``clock_source``, ``clock_warning``)."""
        if t < self._clock:
            self._forget_records()
        self._clock = float(t)
        self.clock_source, self.clock_warning = source, warning

    def rewind(self, t: float = 0.0) -> None:
        """Go back to the lab time ``t`` [s], to look at the same stretch of it again:
        the lab clock reads ``t``, every instrument's next record starts there, and a
        spectrum analyzer's averaged trace starts anew. It only goes back;
        ``setup.clock = t`` goes forward. While a protocol runs, nobody can rewind."""
        if self.protocol_runs:
            raise RuntimeError(
                f"{self.name}: a protocol run steps the lab clock; stop it to rewind"
            )
        ends = [c.recorded_until for c in self if isinstance(c, Recorder)]
        latest = float(max([self._clock, *(end for end in ends if end is not None)]))
        if t > latest:
            raise ValueError(
                f"{self.name} has run until {latest:g} s of lab time, not yet {t:g} s:"
                " rewind(t) only goes back, setup.clock = t goes forward"
            )
        if t != self._clock:
            self.clock = t
        self._forget_records()

    def _forget_records(self) -> None:
        for c in self:
            if isinstance(c, Recorder):
                c.rewind()

    # ---- the room --------------------------------------------------------------------
    def room_temperature(self) -> float:
        """The room's temperature [°C] at the lab clock: the
        :class:`~phoq.RoomTemperatureController`'s, or the reference temperature
        (``phoq.units.REFERENCE_TEMPERATURE``) without one. Every part sits at it."""
        if self._held is not None:
            return self._held
        if self.room is None:
            from .units import REFERENCE_TEMPERATURE

            return REFERENCE_TEMPERATURE
        if self._room_at is None or self._room_at[0] != self.clock:
            self._room_at = (self.clock, self.room.temperature_at(self.clock))
        return self._room_at[1]

    @contextmanager
    def held_at(self, temperature: float):
        """Within the block the room reads ``temperature`` [°C], whatever drives it."""
        keep, self._held = self._held, temperature
        try:
            yield self
        finally:
            self._held = keep

    def at_reference(self):
        """Within the block the room reads as the reference temperature: the bench as
        it was calibrated."""
        from .units import REFERENCE_TEMPERATURE

        return self.held_at(REFERENCE_TEMPERATURE)

    # ---- copies ----------------------------------------------------------------------
    def copy(self) -> Setup:
        """A bench of its own at the same lab clock: the same parts, wired alike, with
        their settings and what they hold (an AWG's pattern, a captured sweep). A change
        to one bench leaves the other as it is, and whoever listens to this one
        (:meth:`on_change`) hears nothing of the copy."""
        # deepcopy looks up in ``memo`` what has its copy already. With every part and
        # port in there it never follows the wiring from part to part, which on a long
        # chain would go deeper than Python can.
        memo = {
            id(self): copy.copy(self),
            id(self._listeners): [],
            # they lead through this bench's parts: the copy traces its own when it needs
            # them
            id(self._room_traces): None,
            id(self._light): None,
        }
        for c in self:
            memo[id(c)] = copy.copy(c)
            memo[id(c._preset)] = c._preset  # a datasheet, which nothing changes
            memo |= {id(p): copy.copy(p) for p in c.ports.values()}
        for c in self:
            for p in c.ports.values():
                twin = memo[id(p)]
                twin.component, twin.peer = memo[id(c)], memo.get(id(p.peer))
        for thing in (self, *self):
            for key, value in vars(thing).items():
                try:
                    vars(memo[id(thing)])[key] = copy.deepcopy(value, memo)
                except Exception as exc:
                    raise TypeError(
                        f"{thing.name} can't be copied, because of its {key!r} ({exc})"
                    ) from exc
        return memo[id(self)]

    # ---- persistence -----------------------------------------------------------------
    def to_dict(self, full: bool = False) -> dict:
        return {
            "name": self.name,
            "seed": self.seed,
            **self._own_values(),
            "components": [c.to_dict(full) for c in self],
            "connections": [[a.path, b.path] for a, b in self.connections()],
        }

    @classmethod
    def from_dict(cls, data: dict) -> Setup:
        _ensure_registry()
        setup = cls(data.get("name", "experiment"), seed=data.get("seed"))
        for key in setup.param_specs().keys() & data:
            setattr(setup, key, data[key])
        for cd in data["components"]:
            ctype = Component.lookup(cd["type"])
            if ctype is None:
                raise ValueError(f"unknown component type {cd['type']!r}")
            setup.add(
                ctype(cd["name"], preset=cd.get("preset"), **cd.get("params", {}))
            )
        for a, b in data.get("connections", []):
            setup._mate(setup.port(a), setup.port(b))
        return setup

    def save(self, path: str | Path) -> Path:
        path = Path(path)
        path.write_text(
            json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        return path

    @classmethod
    def load(cls, path: str | Path) -> Setup:
        """Load a setup from a ``.json`` file, a Python script, or a package directory
        that defines ``setup`` or ``build()``. In a file with both, ``setup`` is the one
        its author chose and ``build()`` only holds the defaults, so ``setup`` wins."""
        path = Path(path)
        if path.suffix == ".json":
            return cls.from_dict(json.loads(path.read_text()))
        if path.is_dir():  # a package such as examples/mpqkd
            from .loading import import_source

            namespace = vars(import_source(path))
        else:
            namespace = runpy.run_path(str(path), run_name="__lab__")
        setup = namespace.get("setup")
        if not isinstance(setup, Setup):
            setup = (
                namespace["build"]()
                if callable(namespace.get("build"))
                else next((v for v in namespace.values() if isinstance(v, Setup)), None)
            )
        if not isinstance(setup, Setup):
            raise ValueError(
                f"{path} defines no Setup (expected a `setup` variable or a `build()`"
                " function)"
            )
        return setup

    def to_python(self) -> str:
        """Python source that rebuilds this setup (parameters that differ from defaults
        only)."""
        var: dict[str, str] = {}
        for c in self:
            v = re.sub(r"\W+", "_", c.name).strip("_").lower() or "part"
            if v[0].isdigit() or keyword.iskeyword(v):
                v = f"c_{v}"
            while v in var.values():
                v += "_"
            var[c.name] = v
        types = sorted({type(c).__name__ for c in self})
        seed = f", seed={self.seed!r}" if self.seed is not None else ""
        out = [
            f'"""{self.name} — generated by phoq."""',
            "",
            f"from phoq import {', '.join(['Setup'] + types)}",
            "",
            f"setup = Setup({self.name!r}{seed})",
        ]
        out += [f"setup.{key} = {value!r}" for key, value in self._own_values().items()]
        for c in self:
            d = c.to_dict()
            args = [repr(c.name)]
            if "preset" in d:
                args.append(f"preset={d['preset']!r}")
            args += [f"{k}={v!r}" for k, v in d["params"].items()]
            out.append(
                f"{var[c.name]} = setup.add({type(c).__name__}({', '.join(args)}))"
            )
        out.append("")
        for a, b in self.connections():
            out.append(
                f"setup.connect({var[a.component.name]}.{a.name},"
                f" {var[b.component.name]}.{b.name})"
            )
        out += [
            "",
            'if __name__ == "__main__":',
            "    print(setup.run().summary())",
            "",
        ]
        return "\n".join(out)


def _ensure_registry() -> None:
    from . import (  # noqa: F401
        detectors,
        environment,
        generators,
        instruments,
        modulators,
        passive,
        sources,
    )
