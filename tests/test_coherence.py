"""The steady state's interference (Network.mean_powers, read by the power meter and by
report()) against the time average of the simulated light, for every laser mode, any
delay between the paths and any offset of the laser's frequency."""

import math

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Coupler,
    IntensityModulator,
    Laser,
    PowerMeter,
    Setup,
)
from phoq.engine import coherence, synthesize, trace

RATE = 1e9
LIGHT = {
    "cw": dict(mode="cw"),
    "sine": dict(mode="sine", mod_depth=1.0),
    "ook 40 %": dict(mode="ook", duty=0.4),
    "ook 80 %": dict(mode="ook", duty=0.8),
    "short pulses": dict(mode="pulsed", pulse_width=80e-12),
    "wide pulses": dict(mode="pulsed", pulse_width=400e-12),
}


def interferometer(periods: float, **laser):
    """Laser → two couplers whose arms differ by ``periods`` of the laser's 1 GHz → a
    power meter on each output."""
    s = Setup("mzi", seed=1)
    laser = dict(rep_rate=RATE, linewidth=0.0, power_dbm=0.0) | laser
    s.add(Laser("LD", **laser), Coupler("IN"), Coupler("OUT"))
    s.add(PowerMeter("M1"), PowerMeter("M2"))
    s.connect(s["LD"].out, s["IN"].a1)
    s.connect(s["IN"].b1, s["OUT"].a1, length=1.0)
    s.connect(s["IN"].b2, s["OUT"].a2, length=1.0 + periods / RATE * 2.04e8)
    s.connect(s["OUT"].b1, s["M1"].inp)
    s.connect(s["OUT"].b2, s["M2"].inp)
    s.terminate_spares()
    return s


def readings(s) -> np.ndarray:
    net = trace(s)
    return np.array([sum(net.mean_powers(s[m]).values()) for m in ("M1", "M2")])


def light(s, n: int = 20_000) -> np.ndarray:
    """The simulated light's mean power at both meters, over one period."""
    meters = [s["M1"], s["M2"]]
    t = np.arange(n) / (n * RATE)
    fields = synthesize(trace(s), meters, t, 1 / (n * RATE), np.random.default_rng(1))
    return np.array([np.mean(np.abs(fields[m][1550e-9]) ** 2) for m in meters])


def arms_apart(s) -> float:
    short, long = sorted(trace(s).delays(s["M1"]))
    return long - short


@pytest.mark.parametrize("offset", [0.0, 340e6], ids=["", "340 MHz off"])
@pytest.mark.parametrize("kind", LIGHT)
def test_the_power_meter_reads_the_mean_of_the_light(kind, offset):
    """The meter used to treat a sine as CW light, to count only the nearest of two
    pulses or on-windows, and to ignore the laser's frequency offset: with 80 % OOK half
    a period apart it kept half of the fringe, with an offset it put it elsewhere."""
    for periods in (0.3, 0.5, 1.0, 1.4):
        s = interferometer(periods, detuning=offset, **LIGHT[kind])
        assert readings(s) == pytest.approx(light(s), abs=1e-7)  # 0.01 % of 1 mW


def test_every_pair_of_paths_interferes():
    """Two unbalanced interferometers in a row: four paths, six pairs, each with a delay
    of its own."""
    s = interferometer(0.7, detuning=210e6, **LIGHT["wide pulses"])
    last = s["OUT"]
    cords = last.b1.peer, last.b2.peer
    s.disconnect(last.b1)
    s.disconnect(last.b2)
    end = s.add(Coupler("END"))
    s.connect(last.b1, end.a1, length=1.0)
    s.connect(last.b2, end.a2, length=1.0 + 0.45 / RATE * 2.04e8)
    s.connect(end.b1, cords[0])
    s.connect(end.b2, cords[1])
    assert len(trace(s).delays(s["M1"])) == 4
    assert readings(s) == pytest.approx(light(s), abs=1e-7)


def test_sweeping_the_laser_moves_the_fringe():
    """How the free spectral range is measured: one fringe passes per 1/Δτ of the
    laser's frequency. The meters used to stand still."""
    s = interferometer(5.0, mode="cw")
    spacing = 1 / arms_apart(s)
    swept = []
    for df in np.linspace(0, 2 * spacing, 41):
        s["LD"].detuning = float(df)
        swept.append(readings(s))
    p = np.array(swept)
    assert np.ptp(p.sum(axis=1)) < 1e-9 * p.sum()  # what one output loses, one gains
    assert np.ptp(p[:, 0]) > 0.98 * p[:, 0].max()  # through dark and bright
    assert p[20] == pytest.approx(p[0], abs=1e-9)  # one fringe later …
    assert p[40] == pytest.approx(p[0], abs=1e-9)  # … and another
    assert abs(p[10, 0] - p[0, 0]) > 0.1 * p[:, 0].max()


@pytest.mark.parametrize("width", [80e-12, 400e-12])
def test_random_phases_leave_a_pulse_only_itself_to_interfere_with(width):
    """The mean of √(P(t)·P(t − τ)) over the times when both belong to one pulse's slot,
    integrated directly: nothing is left a whole period away. Wide pulses used to lose
    all of it beyond half a period, where 400 ps ones still keep a sixth."""
    laser = Laser("LD", rep_rate=RATE, pulse_width=width, phase_randomized=True)
    n = 40_000
    t = (np.arange(n) + 0.5) / n - 0.5  # periods from the pulse's center
    root = lambda x: laser.envelope(x / RATE, 1e-16)  # noqa: E731
    for tau in (0.0, 0.1, 0.45, 0.55, 0.8, 1.0, 1.1, 3.0):
        both = np.rint(t - tau) == 0
        mean = np.mean(root(t) * root(t - tau) * both) / laser.power
        assert float(laser.overlap(tau / RATE)) == pytest.approx(mean, abs=2e-4)
    if width == 400e-12:
        assert float(laser.overlap(0.55 / RATE)) > 0.15
    assert float(laser.overlap(1 / RATE)) < 1e-12


def test_the_overlap_has_no_step_where_pulses_start_to_touch():
    """Pulses clear of their neighbors have a formula of their own; it meets the general
    one where they stop being clear."""
    fwhm = 2 * math.sqrt(2 * math.log(2)) / 20 / RATE
    tau = np.linspace(-1.2, 1.2, 201) / RATE
    for random in (False, True):
        a, b = (
            Laser("LD", rep_rate=RATE, pulse_width=w * fwhm, phase_randomized=random)
            for w in (0.9999, 1.0001)
        )
        assert np.allclose(a.overlap(tau), b.overlap(tau), rtol=0, atol=2e-4)


def test_the_line_fades_the_fringe_and_the_offset_turns_it():
    laser = Laser("LD", mode="cw", linewidth=2e6, detuning=30e6)
    tau = 40e-9
    g = complex(coherence(laser, tau))
    assert abs(g) == pytest.approx(math.exp(-math.pi * 2e6 * tau))
    turn = -2 * math.pi * 30e6 * tau  # E(t − τ) lags E(t) by it
    assert g == pytest.approx(abs(g) * np.exp(1j * turn))
    assert complex(coherence(laser, -tau)) == pytest.approx(g.conjugate())
    assert complex(coherence(laser, 0.0)) == 1


@pytest.mark.parametrize("periods, coherent", [(0.0, True), (5.0, False)])
def test_a_driven_modulator_before_the_interferometer(periods, coherent):
    """Both paths meet the same drive at the same moment only when the arms are equal;
    otherwise their powers add, as documented."""
    s = interferometer(periods, mode="cw")
    im = s.add(IntensityModulator("IM"))
    fg = s.add(ArbitraryWaveformGenerator("FG", ch1_shape="square", ch1_freq=1e6))
    fg.ch1_vpp = im.v_pi
    cord = s["IN"].a1.peer
    s.disconnect(cord)
    s.connect(cord, im.p1)
    s.connect(im.p2, s["IN"].a1)
    s.connect(fg.ch1, im.rf)
    paths = [p for p in trace(s).paths[s["M1"]] if not p.reflections]
    a = np.array([p.amp for p in paths])
    power = abs(a.sum()) ** 2 if coherent else np.sum(np.abs(a) ** 2)
    assert readings(s)[0] == pytest.approx(power * im.mean_factor() * 1e-3, rel=1e-6)


def test_a_laser_switched_off_overlaps_with_nothing():
    off = Laser("LD", mode="sine", enabled=False)
    assert float(off.overlap(1e-9)) == 0
