"""The lab's environment: the room temperature every part sits at."""

from __future__ import annotations

from typing import ClassVar

import numpy as np

from .core import Component, Param
from .units import REFERENCE_TEMPERATURE, fmt_si

FAST_DRIVE = 1.0
"""[Hz] A drive faster than this is no room drift: the lab reads the room once per trace
of the network (15 times a second in the lab), so the report warns."""

ROOM_RANGE = (-20.0, 60.0)
"""[°C] What the room can reach, whatever MOD IN asks for: the setpoint's own range. The
report warns when the room stops at an end."""


class RoomTemperatureController(Component):
    """The room's temperature: one per setup, and every part sits at it at once, with
    no thermal lag.

    The room is at ``setpoint`` plus ``gain`` times the voltage on ``mod``, a BNC input
    for an AWG channel: a slow sine, triangle or ramp there makes the room drift, and a
    loaded pattern steps through a profile, one temperature per symbol. The drive is
    read at the lab's clock ``setup.clock`` [s], once for each trace of the network, so
    it is meant for drifts slower than a record: within one acquisition the room holds
    still. The lab server runs the clock with the wall clock; a script sets it::

        room = setup.add(RoomTemperatureController(gain=0.1))  # 0.1 K per volt
        awg = setup.add(ArbitraryWaveformGenerator(ch1_shape="sine", ch1_freq=0.01))
        setup.connect(awg.ch1, room.mod)
        for t in range(0, 100, 5):
            setup.clock = t
            print(room.temperature, report(setup)["detectors"]["PD-1"]["power"])

    Whatever MOD IN asks for, the room stops at −20 °C and 60 °C (ROOM_RANGE), and the
    report warns when it does.

    What the room acts on: patch cords and fiber spools (their phase and group delay,
    ``phoq.units.FIBER_TCD`` per meter and kelvin), an optical delay line (its fixed
    part as fiber, its air path through air's index) and a photodiode's load (its
    thermal noise). Everything else is modeled as unaffected: a modulator's bias point,
    a laser's wavelength and power, a detector's efficiency and dark counts, a coupler's
    ratio, the delay line's stage.
    """

    category = "instrument"
    prefix = "RTC"
    label = "Room temperature controller"
    description = "The lab's temperature, for every part; BNC modulation input"
    inputs = ("mod",)
    singleton = True
    is_room: ClassVar[bool] = True
    """The setup reads the room temperature from it."""

    setpoint = Param(
        REFERENCE_TEMPERATURE,
        unit="°C",
        label="Setpoint",
        min=ROOM_RANGE[0],
        max=ROOM_RANGE[1],
        # a typed value, not a slider: rooms are set to the millikelvin
        display=("°C", 1.0),
        doc=(
            "The room's temperature with 0 V on MOD IN. At 23 °C, the reference, every"
            " part has its nominal values"
        ),
    )
    gain = Param(
        1.0,
        unit="K/V",
        label="Modulation gain",
        min=-100.0,
        max=100.0,
        display=("K/V", 1.0),
        doc="How far the room moves per volt on MOD IN",
    )

    def _build(self):
        self.add_port("mod", "electrical", "in", "MOD IN")

    def drive(self):
        """(source, channel) on the modulation input, or None."""
        peer = self.ports["mod"].peer
        if peer is None or not callable(getattr(peer.component, "voltage", None)):
            return None
        return peer.component, peer.name

    def voltage_at(self, t: float) -> float:
        """The voltage on MOD IN at lab time ``t`` [s]."""
        src = self.drive()
        if src is None:
            return 0.0
        gen, ch = src
        if gen.is_static(ch):
            return float(gen.static_voltage(ch))
        return float(np.asarray(gen.voltage(ch, np.array([float(t)])))[0])

    def asked_at(self, t: float) -> float:
        """What setpoint and MOD IN ask of the room at lab time ``t`` [s], in °C."""
        return self.setpoint + self.gain * self.voltage_at(t)

    def temperature_at(self, t: float) -> float:
        """The room's temperature [°C] at lab time ``t`` [s]: what is asked, within
        ROOM_RANGE."""
        lo, hi = ROOM_RANGE
        return min(max(self.asked_at(t), lo), hi)

    @property
    def temperature(self) -> float:
        """The room's temperature now [°C]: at the setup's clock."""
        if self.setup is not None and self.setup.room is self:
            return self.setup.room_temperature()
        return self.temperature_at(0.0)

    def drive_rate(self) -> float:
        """Frequency of a time-varying drive on MOD IN [Hz], 0 for a steady one."""
        src = self.drive()
        if src is None or src[0].is_static(src[1]):
            return 0.0
        return float(getattr(src[0], f"{src[1]}_freq", 0.0))

    def acts_on(self) -> dict[str, int]:
        """How many parts of each kind the room's temperature changes."""
        from .detectors import Photodiode
        from .passive import Fiber, FiberSpool, OpticalDelayLine

        kinds = (
            ("patch cord", Fiber),
            ("fiber spool", FiberSpool),
            ("delay line", OpticalDelayLine),
            ("photodiode", Photodiode),
        )
        if self.setup is None:
            return {}
        counts = {name: len(self.setup.of_type(cls)) for name, cls in kinds}
        return {name: n for name, n in counts.items() if n}

    def info(self):
        out = {"Room temperature": f"{self.temperature:.3f} °C"}
        src = self.drive()
        if src is None:
            out["MOD IN"] = "none: the room stays at the setpoint"
        else:
            gen, ch = src
            out["MOD IN"] = f"{gen.name} {ch.upper()} · {gen.describe(ch)}"
            if not gen.is_static(ch) and self.setup is not None:
                out["Lab clock"] = fmt_si(self.setup.clock, "s")
        acts = self.acts_on()
        out["Acts on"] = (
            ", ".join(f"{n} {name}{'' if n == 1 else 's'}" for name, n in acts.items())
            or "nothing yet: cords, spools, delay lines and photodiodes"
        )
        return out
