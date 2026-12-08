"""The room's temperature against the delay-line interferometer: odl_validation.py's
benches in a room that a RoomTemperatureController sets, checked against theory.

    # every check: theory against phoq
    uv run phoq run examples/odl_temperature.py
    # the DLI in a drifting room: an AWG swings it ±25 mK every 20 s
    uv run phoq serve examples/odl_temperature.py

SMF-28's phase and group delay grow by FIBER_TCD = 37.4 fs per meter and kelvin (Slavík
et al., Sci. Rep. 5, 15447 (2015)), 2πν·37.4 fs = 45.5 rad per meter and kelvin at 1550
nm, and air's index n − 1 falls as 1/T. The DLI's arms differ by ΔL = 2 m of cord plus
the delay line's fixed part (100 ps, counted as 2.04 cm of fiber), and by the 3.15 cm of
air its dial opens (g), so its phase θ walks as

    dθ/dT = 2π/λ·[c·FIBER_TCD·ΔL − g·(n_air − 1)/T]  ≈ 91.7 rad/K, a fringe every 68.5 mK

1. drift rate    dθ/dT of the DLI from the traced arms, against the line above
2. fringe        PD-C through a fringe as the room warms: its period in temperature
3. visibility    four-step V at +1 K: the arms' group delays part by only 75 fs/K
4. balanced MZI  arms that differ by the delay line alone drift a hundred times slower
5. drift         an AWG sine on MOD IN: PD-C along the lab clock, against
                 P(0)·[1 + V·cos(dθ/dT·ΔT(t))]/(1 + V) with V from check 3

The lab clock, ``setup.clock``, says when the room is read: a script sets it, as check 5
does, and the lab server runs it with the wall clock. ``report()`` reads the room at
that instant. A record's first sample is taken at the clock and every later sample sees
the room at its own time, so θ follows the room within a record too, though by less
than 10 nrad over the scope's 10 ns record at this swing.
"""

import cmath
import math
import sys
from pathlib import Path

import numpy as np

from phoq import ArbitraryWaveformGenerator, RoomTemperatureController, Setup
from phoq.engine import report
from phoq.units import (
    C0,
    FIBER_DELAY,
    FIBER_TCD,
    N_AIR,
    REFERENCE_TEMPERATURE,
    ZERO_CELSIUS,
    fmt_si,
)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from dli import arms  # noqa: E402
from odl_validation import build as dli_bench, mzi, steady, visibility  # noqa: E402

WAVELENGTH = 1550e-9
"""The benches' laser."""

GAIN = 0.01
"""The controller's modulation gain [K/V]: 10 mK per volt."""

SWING = 25e-3
"""How far the AWG swings the room either way [K] in the drifting bench."""

PERIOD = 20.0
"""Period of that swing [s]."""


# ---- benches -------------------------------------------------------------------------
def with_room(setup: Setup) -> RoomTemperatureController:
    """Put a room temperature controller (10 mK/V) in ``setup``."""
    return setup.add(RoomTemperatureController("RTC-1", gain=GAIN))


def build(swing: float = SWING, period: float = PERIOD) -> Setup:
    """odl_validation.py's DLI (100 ps pulses, 20 GHz photodiodes, a scope at 1 ns/div)
    in a room that AWG-1 swings ±``swing`` [K] every ``period`` [s]: PD-C's and PD-D's
    pulses trade places as θ swings ±2.3 rad."""
    setup = dli_bench()
    setup.name = "DLI in a drifting room"
    room = with_room(setup)
    awg = setup.add(
        ArbitraryWaveformGenerator(
            "AWG-1",
            ch1_shape="sine",
            ch1_freq=1 / period,
            ch1_vpp=2 * swing / GAIN,
            ch2_enabled=False,
        )
    )
    setup.connect(awg.ch1, room.mod)
    return setup


# ---- theory --------------------------------------------------------------------------
def theory_rate(setup: Setup, laser: str, detector: str, odl: str) -> float:
    """dθ/dT [rad/K] from the arms' geometry at the reference temperature: the extra
    fiber is the arms' delay difference less the delay line's dial, over FIBER_DELAY."""
    short, long_ = arms(setup, laser, detector)
    line = setup[odl]
    fiber = (long_.delay - short.delay - line.setting) / FIBER_DELAY
    gap = C0 * line.setting / N_AIR
    kelvin = REFERENCE_TEMPERATURE + ZERO_CELSIUS
    return (
        2 * math.pi / WAVELENGTH * (C0 * FIBER_TCD * fiber - gap * (N_AIR - 1) / kelvin)
    )


def traced_rate(
    setup: Setup, room, laser: str, detector: str, step: float = 0.5e-3
) -> float:
    """dθ/dT [rad/K] of the traced arms: their phase difference at ±``step``."""

    def theta(warming):
        room.setpoint = REFERENCE_TEMPERATURE + warming
        short, long_ = arms(setup, laser, detector)
        return cmath.phase(long_.amp / short.amp)

    up, down = theta(step), theta(-step)
    room.setpoint = REFERENCE_TEMPERATURE
    # the phase factor is e^{−iφ}: a longer path lags
    return -((up - down + math.pi) % (2 * math.pi) - math.pi) / (2 * step)


# ---- the checks ----------------------------------------------------------------------
def check_rate() -> tuple[float, float, float]:
    """The DLI's dθ/dT, traced and in theory, and how far the arms' group delays part
    per kelvin."""
    setup = dli_bench()
    room = with_room(setup)
    want = theory_rate(setup, "LD-1", "PD-C", "DLI-ODL")
    got = traced_rate(setup, room, "LD-1", "PD-C")
    short, long_ = arms(setup, "LD-1", "PD-C")
    room.setpoint = REFERENCE_TEMPERATURE + 1.0
    s1, l1 = arms(setup, "LD-1", "PD-C")
    parting = (l1.delay - s1.delay) - (long_.delay - short.delay)
    return got, want, parting


def check_fringe(span: float = 0.2, step: float = 0.5e-3) -> tuple[float, float]:
    """The fringe period in temperature of PD-C's power as the room warms through
    ``span`` [K], from its rising zero crossings, against 2π/(dθ/dT)."""
    setup = dli_bench()
    room = with_room(setup)
    want = 2 * math.pi / theory_rate(setup, "LD-1", "PD-C", "DLI-ODL")
    warm = np.arange(0.0, span, step)
    p = []
    for w in warm:
        room.setpoint = REFERENCE_TEMPERATURE + float(w)
        p.append(report(setup)["detectors"]["PD-C"]["power"])
    p = np.array(p) - np.mean(p)
    k = np.flatnonzero((p[:-1] < 0) & (p[1:] >= 0))
    cross = warm[k] - p[k] * (warm[k + 1] - warm[k]) / (p[k + 1] - p[k])
    return (cross[-1] - cross[0]) / (len(cross) - 1), want


def check_visibility() -> tuple[float, float]:
    """Four-step visibility of the DLI at the reference temperature and 1 K above."""
    setup = dli_bench()
    room = with_room(setup)
    v = []
    for warming in (0.0, 1.0):
        room.setpoint = REFERENCE_TEMPERATURE + warming
        v.append(visibility(setup, "DLI-PS", steady(setup, "PD-C")))
    return v[0], v[1]


def check_mzi() -> tuple[float, float]:
    """dθ/dT of odl_validation.py's balanced MZI, whose arms differ by the delay line
    alone (its dial at 0: no air), traced and in theory."""
    setup = mzi()
    room = with_room(setup)
    want = theory_rate(setup, "LD-1", "PD-1", "ODL-1")
    return traced_rate(setup, room, "LD-1", "PD-1"), want


def check_drift(samples: int = 41) -> tuple[list[tuple], float]:
    """PD-C along one period of the AWG's swing, against P(0)·[1 + V·cos θ]/(1 + V)
    with θ = dθ/dT·ΔT(t); returns the rows and the largest error relative to P(0)."""
    setup = build()
    room = setup["RTC-1"]
    setup.clock = 0.0
    rate = theory_rate(setup, "LD-1", "PD-C", "DLI-ODL")
    v = visibility(setup, "DLI-PS", steady(setup, "PD-C"))
    p0 = report(setup)["detectors"]["PD-C"]["power"]
    rows, worst = [], 0.0
    for t in np.linspace(0.0, PERIOD, samples):
        setup.clock = float(t)
        warming = SWING * math.sin(2 * math.pi * t / PERIOD)
        got = report(setup)["detectors"]["PD-C"]["power"]
        want = p0 * (1 + v * math.cos(rate * warming)) / (1 + v)
        rows.append((t, room.temperature, got, want))
        worst = max(worst, abs(got - want) / p0)
    return rows, worst


if __name__ == "__main__":
    print("1. Drift rate of the DLI's phase")
    got, want, parting = check_rate()
    print(
        f"   traced {got:.3f} rad/K  expected {want:.3f} rad/K: a fringe every"
        f" {2e3 * math.pi / want:.2f} mK"
    )
    print(f"   the arms' group delays part by {fmt_si(parting, 's', 4)}/K")

    print("\n2. Fringe period of PD-C as the room warms")
    got, want = check_fringe()
    print(f"   {got * 1e3:.3f} mK  expected 2π/(dθ/dT) = {want * 1e3:.3f} mK")

    print("\n3. Visibility (four-step, steady state)")
    v0, v1 = check_visibility()
    print(f"   at {REFERENCE_TEMPERATURE:g} °C: {v0:.5f}   1 K warmer: {v1:.5f}")

    print("\n4. Balanced MZI: arms that differ by the delay line alone")
    got, want = check_mzi()
    print(f"   traced {got:.4f} rad/K  expected {want:.4f} rad/K")

    print(
        f"\n5. Drift: AWG-1 swings the room ±{SWING * 1e3:g} mK every {PERIOD:g} s"
        f" ({GAIN * 1e3:g} mK/V on MOD IN)"
    )
    rows, worst = check_drift()
    print(f"   {'t':>6} {'room':>11} {'PD-C':>10} {'theory':>10}")
    for t, temp, got, want in rows[::5]:
        print(
            f"   {t:5.1f}s {temp:8.4f} °C {fmt_si(got, 'W'):>10}"
            f" {fmt_si(want, 'W'):>10}"
        )
    print(f"   largest error over {len(rows)} samples: {worst:.2e} of P(0)")
