"""Passive fiber components. All are linear and reciprocal unless stated otherwise."""

from __future__ import annotations

import cmath
import math
import warnings

from .core import Component, FiberConnectors, Param, Transfer
from .units import (
    C0,
    COMMON_WAVELENGTHS,
    CONNECTORS,
    FIBER_DELAY,
    FIBER_TCD,
    N_AIR,
    N_EFF,
    REFERENCE_TEMPERATURE,
    ZERO_CELSIUS,
    db_to_t,
    fiber_attenuation,
    fmt_si,
)


def _span(
    length: float, wavelength: float, extra_db: float = 0.0, warming: float = 0.0
) -> tuple[complex, float]:
    """Amplitude gain and delay of a length of SMF-28, ``warming`` [K] above the
    reference temperature: its phase and group delay grow by FIBER_TCD per meter and
    kelvin."""
    loss_db = fiber_attenuation(wavelength) * length / 1e3 + extra_db
    n = N_EFF + C0 * FIBER_TCD * warming
    phase = (2 * math.pi * n * length / wavelength) % (2 * math.pi)
    return (
        math.sqrt(db_to_t(loss_db)) * cmath.exp(-1j * phase),
        length * (FIBER_DELAY + FIBER_TCD * warming),
    )


class Fiber(Component):
    """Single-mode patch cord. Its ends ``a`` and ``b`` each carry an FC/UPC (blue) or
    FC/APC (green) connector; a cord with one of each is a hybrid cord."""

    category = "cord"
    prefix = "FIB"
    label = "Fiber patch cord"
    description = "SMF-28, FC/UPC or FC/APC ends"
    inputs = ("a",)
    outputs = ("b",)
    is_cord = True

    bom_params = ("length", "connector_a", "connector_b")

    length = Param(
        1.0, unit="m", min=0.05, max=100.0, presets=(0.5, 1.0, 1.5, 2.0, 3.0, 5.0)
    )
    connector_a = Param("FC/UPC", choices=CONNECTORS, label="Connector A")
    connector_b = Param("FC/UPC", choices=CONNECTORS, label="Connector B")

    def _build(self):
        self.add_port("a", "optical", "bidi", "end A")
        self.add_port("b", "optical", "bidi", "end B")

    def connector_of(self, port):
        return self.connector_b if port == "b" else self.connector_a

    @property
    def delay(self) -> float:
        """Propagation delay at the room's temperature [s]."""
        return self.length * (FIBER_DELAY + FIBER_TCD * self.thermal_offset)

    def scatter(self, port, wavelength):
        amp, delay = _span(self.length, wavelength, warming=self.thermal_offset)
        other = self.ports["b"] if port.name == "a" else self.ports["a"]
        return [Transfer(other, amp, delay)]

    def info(self):
        return {"Propagation delay": fmt_si(self.delay, "s")}

    def bom_spec(self):
        # a cord is the same part whichever end is called A
        ends = "–".join(sorted((self.connector_a, self.connector_b)))
        # cords come in lengths like 0.5 m, not 500 mm
        return [("Length", f"{self.length:g} m"), ("Connectors", ends)]


class FiberSpool(FiberConnectors, Component):
    """Long fiber on a spool (delay line / transmission link) with two FC bulkheads."""

    category = "passive"
    prefix = "SPL"
    label = "Fiber spool"
    description = "1–100 km SMF-28 delay line"
    inputs = ("p1",)
    outputs = ("p2",)

    bom_params = ("length", "splice_loss_db", "connector")

    length = Param(
        10e3,
        unit="m",
        min=1.0,
        max=500e3,
        presets=(1e3, 2e3, 5e3, 10e3, 25e3, 50e3, 100e3),
    )
    splice_loss_db = Param(0.2, unit="dB", label="Splice loss", min=0.0, max=10.0)

    def _build(self):
        self.add_port("p1")
        self.add_port("p2")

    @property
    def delay(self) -> float:
        """Propagation delay at the room's temperature [s]."""
        return self.length * (FIBER_DELAY + FIBER_TCD * self.thermal_offset)

    def loss_db(self, wavelength: float) -> float:
        return fiber_attenuation(wavelength) * self.length / 1e3 + self.splice_loss_db

    def scatter(self, port, wavelength):
        amp, delay = _span(
            self.length, wavelength, self.splice_loss_db, self.thermal_offset
        )
        other = self.ports["p2"] if port.name == "p1" else self.ports["p1"]
        return [Transfer(other, amp, delay)]

    def info(self):
        return {
            "Delay": fmt_si(self.delay, "s"),
            "Loss @1550 nm": f"{self.loss_db(1550e-9):.2f} dB",
            "Loss @1310 nm": f"{self.loss_db(1310e-9):.2f} dB",
        }


class MatingSleeve(Component):
    """FC–FC mating sleeve (fiber adapter): joins two patch cords end to end.

    It has no polish of its own: the connectors plugged into its sides ``p1`` and ``p2``
    mate with each other inside it, as one mated pair with the loss and reflection of
    their two types — a FC/APC cord against a FC/UPC one leaves an air gap here like
    anywhere else. With one side empty, the other cord's end is an open connector.
    Cascading cords through sleeves shows what every extra connection costs in
    transmitted power and adds in back-reflection.
    """

    category = "passive"
    prefix = "SLV"
    label = "FC mating sleeve"
    description = "FC–FC adapter: joins two patch cords, their connectors mate inside"
    inputs = ("p1",)
    outputs = ("p2",)
    is_adaptor = True

    bom_params = ()

    def _build(self):
        self.add_port("p1", "optical", "bidi", "side 1")
        self.add_port("p2", "optical", "bidi", "side 2")

    def other(self, port: str):
        """The port plugged into the opposite side of ``port`` (None while empty)."""
        return self.ports["p2" if port == "p1" else "p1"].peer

    def connector_of(self, port):
        far = self.other(port)
        return None if far is None or far.component.is_adaptor else far.connector

    def info(self):
        from .units import RETURN_LOSS_DB, mating

        a, b = self.ports["p1"].peer, self.ports["p2"].peer
        if a is None or b is None:
            held = a or b
            return {
                "Mating": (
                    f"{held.path} ({held.connector}) meets an empty side"
                    if held
                    else "empty"
                )
            }
        t, ra, rb = mating(a.connector, b.connector)
        return {
            "Mating": f"{a.path} ({a.connector}) ↔ {b.path} ({b.connector})",
            "Insertion loss": f"{-10 * math.log10(t):.2f} dB",
            "Reflected back": (
                f"{10 * math.log10(ra):.1f} dB into {a.path} ·"
                f" {10 * math.log10(rb):.1f} dB into {b.path}"
            ),
        }


class FiberTerminator(FiberConnectors, Component):
    """Fiber terminator: a cap that plugs straight onto an unused port (or into a mating
    sleeve to end a cord) and absorbs the light it takes in.

    An open port is an unmated connector: a flat FC/UPC end sends 3.6 % back into the
    fiber. Plugged in, the terminator's only reflection is that of the mated pair, by
    the two connector types (:func:`~phoq.units.mating`): an FC/APC cap on an FC/APC
    port, −60 dB; on a flat port the angled face leaves an air gap and the flat side
    gets its 3.6 % back, as with any APC↔UPC pair. Keep the vacuum input of a homodyne
    or the unused output of a coupler capped with the matching type.
    """

    category = "passive"
    prefix = "TRM"
    label = "Fiber terminator"
    description = "Absorbing cap for an unused port: FC/APC or FC/UPC"
    inputs = ("p",)
    is_plug = True

    bom_params = ("connector",)

    connector = Param(
        "FC/APC",
        choices=CONNECTORS,
        label="Connector",
        doc=(
            "End-face polish of the cap: match it to the port it goes on (FC/APC green,"
            " FC/UPC blue)."
        ),
    )

    def _build(self):
        self.add_port("p", "optical", "in", "cap")

    def info(self):
        from .units import mating

        host = self.ports["p"].peer
        if host is not None and host.component.is_adaptor:
            host = host.component.other(host.name)
        if host is None:
            return {"Plugged into": "nothing"}
        _, back, _ = mating(host.connector, self.connector)
        return {
            "Plugged into": f"{host.path} ({host.connector})",
            "Reflected back": f"{10 * math.log10(back):.1f} dB into {host.path}",
        }


class Attenuator(FiberConnectors, Component):
    """Variable optical attenuator."""

    category = "passive"
    prefix = "VOA"
    label = "Variable attenuator"
    description = "0–80 dB, bidirectional"
    inputs = ("p1",)
    outputs = ("p2",)

    bom_params = ("insertion_loss_db", "connector")

    attenuation_db = Param(10.0, unit="dB", label="Attenuation", min=0.0, max=80.0)
    insertion_loss_db = Param(0.6, unit="dB", label="Insertion loss", min=0.0, max=10.0)

    def _build(self):
        self.add_port("p1")
        self.add_port("p2")

    def scatter(self, port, wavelength):
        other = self.ports["p2"] if port.name == "p1" else self.ports["p1"]
        return [
            Transfer(
                other, math.sqrt(db_to_t(self.attenuation_db + self.insertion_loss_db))
            )
        ]

    def info(self):
        return {"Total loss": f"{self.attenuation_db + self.insertion_loss_db:.1f} dB"}


class Coupler(FiberConnectors, Component):
    """2×2 fused fiber coupler. ``ratio`` is the bar-port power fraction (a1→b1).

    The cross port picks up i, as in any directional coupler. It used to be called
    ``BeamSplitter``: that name still works, with a deprecation warning, and saved
    setups and presets that use it load as a Coupler.

    Field transfer: b1 = √r·a1 + i√(1−r)·a2,  b2 = i√(1−r)·a1 + √r·a2 (and the reverse).
    """

    category = "passive"
    prefix = "CPL"
    label = "2×2 fiber coupler"
    description = "Fiber beam splitter, adjustable ratio"
    inputs = ("a1", "a2")
    outputs = ("b1", "b2")

    bom_params = ("ratio", "excess_loss_db", "connector")

    ratio = Param(0.5, label="Split ratio (bar)", min=0.0, max=1.0)
    excess_loss_db = Param(0.15, unit="dB", label="Excess loss", min=0.0, max=10.0)

    def _build(self):
        for n in ("a1", "a2", "b1", "b2"):
            self.add_port(n)

    def scatter(self, port, wavelength):
        t = math.sqrt(db_to_t(self.excess_loss_db))
        bar, cross = math.sqrt(self.ratio) * t, 1j * math.sqrt(1 - self.ratio) * t
        p = self.ports
        pairs = {
            "a1": ("b1", "b2"),
            "a2": ("b2", "b1"),
            "b1": ("a1", "a2"),
            "b2": ("a2", "a1"),
        }[port.name]
        return [Transfer(p[pairs[0]], bar), Transfer(p[pairs[1]], cross)]

    def info(self):
        return {"Split": f"{self.ratio * 100:.0f} : {(1 - self.ratio) * 100:.0f}"}


Component.aliases["BeamSplitter"] = "Coupler"
RENAMED = (
    "BeamSplitter is now Coupler (a 2×2 fused fiber coupler); the old name will go"
)


def __getattr__(name: str):
    if name == "BeamSplitter":  # the old name of Coupler
        warnings.warn(RENAMED, DeprecationWarning, stacklevel=2)
        return Coupler
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class PhaseShifter(FiberConnectors, Component):
    """Static phase shift (e.g. a fiber stretcher or thermal tuner)."""

    category = "passive"
    prefix = "PS"
    label = "Phase shifter"
    description = "Static, tunable phase"
    inputs = ("p1",)
    outputs = ("p2",)

    bom_params = ("insertion_loss_db", "connector")

    phase = Param(0.0, unit="rad", min=-100.0, max=100.0)
    insertion_loss_db = Param(0.1, unit="dB", label="Insertion loss", min=0.0, max=10.0)

    def _build(self):
        self.add_port("p1")
        self.add_port("p2")

    def scatter(self, port, wavelength):
        other = self.ports["p2"] if port.name == "p1" else self.ports["p1"]
        return [
            Transfer(
                other,
                math.sqrt(db_to_t(self.insertion_loss_db)) * cmath.exp(1j * self.phase),
            )
        ]


class OpticalDelayLine(FiberConnectors, Component):
    """Variable optical delay line: collimator → air gap set by a translation stage →
    collimator.

    The dial ``delay`` τ adds to the fixed ``insertion_delay`` τ₀ (internal fiber and
    the shortest gap). Air is nearly dispersionless, so one τ sets both the group delay
    and the carrier phase 2πν·τ: a fringe per optical period, 5.17 fs at 1550 nm. The
    line sets *timing*; a phase shifter sets the phase. The collimated Gaussian beam
    (1/e² radius ``beam_waist``, Rayleigh range z_R = πw₀²/λ) couples into the output
    fiber best at mid-travel; a gap d away from that couples 1/[1 + (d/2z_R)²], so the
    loss grows toward both ends of the travel. A dial set beyond ``max_delay`` stops at
    the end of the travel, and ``resolution`` (0: continuous) is the step. A room warmer
    than the reference lengthens the fixed part as fiber and thins the air in the gap
    (``thermal_delay``).
    """

    category = "passive"
    prefix = "ODL"
    label = "Optical delay line"
    description = "Variable free-space delay, 0–330 ps"
    inputs = ("p1",)
    outputs = ("p2",)

    bom_params = (
        "max_delay",
        "insertion_delay",
        "resolution",
        "insertion_loss_db",
        "connector",
    )
    bom_if_set = ("resolution",)

    delay = Param(
        0.0,
        unit="s",
        label="Delay",
        min=0.0,
        max=10e-9,
        display=("ps", 1e12),
        doc="Dial setting: the delay added to the delay at zero",
    )
    max_delay = Param(
        330e-12,
        unit="s",
        label="Delay range",
        min=1e-12,
        max=10e-9,
        display=("ps", 1e12),
        doc="Full travel of the stage, as delay",
    )
    insertion_delay = Param(
        100e-12,
        unit="s",
        label="Delay at zero",
        min=0.0,
        max=100e-9,
        display=("ps", 1e12),
        doc=(
            "Connector-to-connector delay at the zero setting (internal fiber and"
            " shortest gap)"
        ),
    )
    resolution = Param(
        0.0,
        unit="s",
        label="Resolution",
        min=0.0,
        max=10e-12,
        display=("fs", 1e15),
        doc="Smallest delay step of the stage (0 = continuous)",
    )
    insertion_loss_db = Param(
        1.0,
        unit="dB",
        label="Insertion loss",
        min=0.0,
        max=10.0,
        doc="Loss at the best-coupled gap (mid-travel)",
    )
    beam_waist = Param(
        0.25e-3,
        unit="m",
        label="Beam waist",
        min=10e-6,
        max=5e-3,
        display=("µm", 1e6),
        doc="1/e² radius of the collimated beam between the collimators",
    )

    def _build(self):
        self.add_port("p1")
        self.add_port("p2")

    @property
    def setting(self) -> float:
        """The delay the stage reaches: the dial on the step grid, stopped at the end of
        travel."""
        tau = self.delay
        if self.resolution > 0:
            tau = round(tau / self.resolution) * self.resolution
        return min(tau, self.max_delay)

    @property
    def total_delay(self) -> float:
        """Delay through the line at the room's temperature [s]."""
        return self.insertion_delay + self.setting + self.thermal_delay()

    def thermal_delay(self) -> float:
        """What the room's temperature adds to the delay [s]: the fixed part counts as
        fiber (FIBER_TCD), and the air path's index n − 1 falls as 1/T, the density of
        air at constant pressure. The stage's own expansion is not modeled."""
        warming = self.thermal_offset
        if warming == 0.0:
            return 0.0
        fiber = FIBER_TCD * warming * self.insertion_delay / FIBER_DELAY
        gap = C0 * self.setting / N_AIR  # the air gap the dial opens, in meters
        kelvin = REFERENCE_TEMPERATURE + ZERO_CELSIUS
        air = gap * (N_AIR - 1) * (kelvin / (kelvin + warming) - 1) / C0
        return fiber + air

    def coupling(self, wavelength: float, setting: float | None = None) -> float:
        """Gaussian mode overlap with the output fiber (1 at mid-travel), now or at
        ``setting``."""
        tau = self.setting if setting is None else setting
        z_r = math.pi * self.beam_waist**2 / wavelength
        d = C0 * (tau - self.max_delay / 2) / N_AIR  # air gap away from the best one
        return 1.0 / (1.0 + (d / (2 * z_r)) ** 2)

    def loss_db(self, wavelength: float, setting: float | None = None) -> float:
        return self.insertion_loss_db - 10 * math.log10(
            self.coupling(wavelength, setting)
        )

    def scatter(self, port, wavelength):
        # The fixed part counts as fiber of the same delay; the air path adds 2πν·τ, and
        # the room's temperature 2πν times what it adds to the delay.
        cycles = (
            N_EFF * self.insertion_delay / FIBER_DELAY
            + C0 * (self.setting + self.thermal_delay())
        ) / wavelength
        amp = math.sqrt(db_to_t(self.loss_db(wavelength))) * cmath.exp(
            -2j * math.pi * (cycles % 1.0)
        )
        other = self.ports["p2"] if port.name == "p1" else self.ports["p1"]
        return [Transfer(other, amp, self.total_delay)]

    def info(self):
        wl = 1550e-9
        out = {
            "Total delay": fmt_si(self.total_delay, "s"),
            "Air path added": fmt_si(C0 * self.setting / N_AIR, "m"),
            "Loss @1550 nm": (
                f"{self.loss_db(wl):.2f} dB (ends of travel"
                f" {self.loss_db(wl, 0.0):.2f} dB)"
            ),
            "Fringe period @1550 nm": fmt_si(wl / C0, "s"),
        }
        if self.delay > self.max_delay:
            out["Stage"] = f"at the end stop ({fmt_si(self.max_delay, 's')})"
        return out


class Isolator(FiberConnectors, Component):
    """Optical isolator: passes p1 → p2 at its insertion loss and blocks the reverse
    direction by its isolation.

    A generic isolator has the same ``isolation_db`` at every wavelength. A preset's
    datasheet curve makes the isolation depend on it: ``isolation_db`` then holds at
    ``ref_wavelength``, and the curve gives the difference from there. Outside the curve
    the datasheet shows no isolation and phoq counts none: light entering the output
    passes backward at the insertion loss, and the report warns of it.
    """

    category = "passive"
    prefix = "ISO"
    label = "Isolator"
    description = "One-way, 40 dB isolation"
    inputs = ("p1",)
    outputs = ("p2",)
    spectral_curves = {"isolation_db": "dB"}

    bom_params = ("isolation_db", "insertion_loss_db", "connector")

    insertion_loss_db = Param(0.5, unit="dB", label="Insertion loss", min=0.0, max=10.0)
    isolation_db = Param(40.0, unit="dB", label="Isolation", min=0.0, max=100.0)
    ref_wavelength = Param(
        1550e-9,
        unit="m",
        label="Reference wavelength λ_ref",
        min=200e-9,
        max=2500e-9,
        presets=COMMON_WAVELENGTHS,
        display=("nm", 1e9),
        doc=(
            "Wavelength at which the isolation is quoted; with a preset's spectral"
            " curve the isolation at other wavelengths follows the curve"
        ),
    )

    def _build(self):
        self.add_port("p1", "optical", "in")
        self.add_port("p2", "optical", "out")

    def ui_fields(self):
        fields = super().ui_fields()
        if self.curve("isolation_db") is None:
            fields.remove("ref_wavelength")
        return fields

    def bom_spec(self):
        out = super().bom_spec()
        if self.curve("isolation_db") is None:
            return out
        # at λ_ref when a datasheet curve gives the rest
        label = type(self).isolation_db.label
        at = type(self).ref_wavelength.format(self.ref_wavelength)
        return [(k, f"{v} at {at}" if k == label else v) for k, v in out]

    def info(self):
        return self._curve_info("isolation_db", "Spectral isolation")

    def isolation_at(self, wavelength: float) -> float:
        """Isolation at a wavelength [dB], the loss of the reverse direction. A generic
        isolator has ``isolation_db`` everywhere, one with a datasheet curve
        ``isolation_db + curve(λ) − curve(λ_ref)``, but no less than the insertion loss,
        which is all that is left outside the curve."""
        c = self.curve("isolation_db")
        if c is None:
            return self.isolation_db
        if not c.covers(wavelength):
            return self.insertion_loss_db
        # λ_ref outside the curve: anchor at its peak
        at_ref = c.covers(self.ref_wavelength)
        ref = c(self.ref_wavelength) if at_ref else c.peak
        return max(self.insertion_loss_db, self.isolation_db + c(wavelength) - ref)

    def scatter(self, port, wavelength):
        if port.name == "p1":
            other, loss = self.ports["p2"], self.insertion_loss_db
        else:
            other, loss = self.ports["p1"], self.isolation_at(wavelength)
        return [Transfer(other, math.sqrt(db_to_t(loss)))]
