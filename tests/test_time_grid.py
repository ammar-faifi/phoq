"""The time grids of the oscilloscope and the spectrum analyzer: a reading does not
depend on the time base, nor on how slow the detector is. A cap on the simulated points
used to average fast signals away on slow time bases, and two others cut short the time
a slow detector needs to settle."""

import math

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    BalancedPhotodetector,
    Laser,
    Oscilloscope,
    Photodiode,
    Setup,
    SinglePhotonDetector,
    SpectrumAnalyzer,
)
from phoq import instruments as ins
from phoq.detectors import one_pole
from phoq.engine import report, trace
from phoq.units import photon_energy

SLOW = (20e-6, 1e-3, 10e-3)


def on_scope(laser: dict, detector, **scope):
    """Laser → detector → scope, and what CH1 reads at a time base."""
    s = Setup("scope", seed=1)
    s.add(Laser("LD", **laser), detector, Oscilloscope("OSC", **scope))
    s.connect(s["LD"].out, detector.ports["inp"])
    s.connect(detector.ports[detector.outputs[0]], s["OSC"].ch1)
    net = trace(s)

    def read(timebase: float, seed: int = 3) -> np.ndarray:
        s["OSC"].timebase = timebase
        return s["OSC"].acquire(net, np.random.default_rng(seed))["ch1"].data

    return s, read


def test_noise_reads_the_same_on_every_time_base():
    """A scope samples the instantaneous signal, so the noise of CW light has one RMS
    whatever the time base: 0.73 µA here. It used to read 0.55 µA at 20 µs/div and
    0.08 µA at 1 ms/div."""
    _, read = on_scope(dict(mode="cw", power_dbm=0.0), Photodiode("PD"))
    rms = read(1e-6).std()
    assert rms == pytest.approx(0.73e-6, rel=0.03)
    for tb in SLOW:
        assert read(tb).std() == pytest.approx(rms, rel=0.03)


def test_fast_light_keeps_its_swing_on_a_slow_time_base():
    """A 130.7 MHz sine sampled every 50 ns or 500 ns aliases, at its full swing. It
    used to shrink to 44 % at 100 µs/div and to 5 % at 1 ms/div."""
    sine = dict(mode="sine", rep_rate=130.7e6, power_dbm=0.0, linewidth=0.0)
    _, read = on_scope(sine, Photodiode("PD"), trigger="free")
    swing = np.ptp(read(1e-6))
    for tb in (20e-6, 100e-6, 1e-3):
        assert np.ptp(read(tb)) == pytest.approx(swing, rel=0.02)


def test_a_generators_output_keeps_its_swing_on_a_slow_time_base():
    """Straight into the scope, no detector: a 700 MHz sine goes through the 1 GHz front
    end the same way on every time base. At 10 µs/div and slower it used to skip it."""
    s = Setup("awg", seed=1)
    fg = s.add(ArbitraryWaveformGenerator("FG", ch1_freq=700.3e6, ch1_vpp=2.0))
    osc = s.add(Oscilloscope("OSC", trigger="free"))
    s.connect(fg.ch1, osc.ch1)
    net, swing = trace(s), []
    for tb in (1e-6, *SLOW[:2]):
        osc.timebase = tb
        swing.append(np.ptp(osc.acquire(net, np.random.default_rng(4))["ch1"].data))
    assert swing[0] < 1.8
    assert swing[1:] == pytest.approx([swing[0]] * 2, rel=0.01)


def test_a_balanced_detectors_outputs_keep_their_own_noise_side_by_side():
    """RF OUTPUT at 30 MHz and a 1 MHz monitor on one screen, in the dark: each reads its
    datasheet noise through its own pole, although one forgets 30 times faster than the
    other."""
    bpd = BalancedPhotodetector("BPD", gain=1e4)
    s = Setup("dark", seed=1)
    s.add(bpd, Oscilloscope("OSC", trigger="free"))
    s.connect(bpd.rf, s["OSC"].ch1)
    s.connect(bpd.mon_plus, s["OSC"].ch2)
    bandwidth, nep, _ = bpd.setting()
    rf = bpd.gain * nep * bpd.peak_responsivity() * math.sqrt(bandwidth * math.pi / 2)
    net = trace(s)
    for tb in SLOW[1:]:
        s["OSC"].timebase = tb
        r = s["OSC"].acquire(net, np.random.default_rng(5))
        assert r["ch1"].data.std() == pytest.approx(rf, rel=0.03)
        assert r["ch2"].data.std() == pytest.approx(bpd.monitor_noise, rel=0.03)


@pytest.mark.parametrize(
    "power_dbm, dead_time", [(-85, 22e-9), (-70, 22e-9), (-55, 22e-9), (-72, 0.0)]
)
def test_click_pulses_keep_their_height_and_share_of_the_time(power_dbm, dead_time):
    """At 1 ms/div the samples are 500 ns apart, so most 10 ns click pulses fall between
    them, and the ones that are hit read 1 V (they used to be 0.2 V tall). The share of
    samples that reads high is the click rate times the pulse width, from a tenth of
    the dead-time limit to far beyond it. Without a dead time, pulses run into one
    another, and the output is high whenever the last 10 ns held a click."""
    spd = SinglePhotonDetector("SPD", dead_time=dead_time, pulse_width=10e-9)
    light = dict(mode="cw", power_dbm=power_dbm)
    s, read = on_scope(light, spd, trigger="free")
    v = np.concatenate([read(1e-3, seed) for seed in range(6)])
    seen = spd.efficiency * report(s)["detectors"]["SPD"]["power"]
    rate = seen / photon_energy(1550e-9) + spd.dark_count_rate
    share = rate / (1 + rate * dead_time) * spd.pulse_width
    if not dead_time:
        share = 1 - math.exp(-rate * spd.pulse_width)
    assert v.max() == pytest.approx(1.0)
    assert abs(v.mean() - share) < 4 * math.sqrt(share / v.size)


def test_a_slow_detector_has_settled_when_the_record_starts():
    """A 300 kHz balanced detector behind 10 MHz pulses, and a 10 kHz photodiode, whose
    six time constants are 0.1 ms. The first used to read 18 % high at the default
    20 ns/div, the second to creep up over a 1 µs/div screen from a twentieth of its
    level."""
    slow = BalancedPhotodetector("BPD", gain=1e6)
    s = Setup("slow", seed=1)
    s.add(Laser("LD", power_dbm=-35.0), slow, Oscilloscope("OSC"))
    s.connect(s["LD"].out, slow.inp_plus)
    s.connect(slow.rf, s["OSC"].ch1)
    s.terminate_spares()
    level = report(s)["detectors"]["BPD"]["rf"]
    assert s.run()["OSC"]["ch1"].meas["mean"] == pytest.approx(level, rel=0.01)

    s, read = on_scope({}, Photodiode("PD", bandwidth=10e3))
    v = read(1e-6)
    level = report(s)["detectors"]["PD"]["current"]
    assert v[:500].mean() == pytest.approx(level, rel=0.01)
    assert v[-500:].mean() == pytest.approx(level, rel=0.01)


def test_the_analyzer_waits_for_a_slow_detector_too(monkeypatch):
    """A 100 kHz photodiode behind 10 MHz pulses, swept to 1 GHz: near 0 Hz the trace
    reads what it does after a settling time simulated in full. It used to read 16 dB
    higher there, the detector still settling during the record."""
    s = Setup("esa", seed=1)
    s.add(Laser("LD", power_dbm=0.0, linewidth=0.0), Photodiode("PD", bandwidth=100e3))
    s.add(SpectrumAnalyzer("ESA", start_freq=0.0, stop_freq=1e9, rbw=1e6))
    s.connect(s["LD"].out, s["PD"].inp)
    s.connect(s["PD"].rf, s["ESA"].inp)
    net = trace(s)

    def near_zero() -> float:
        sweeps = [s["ESA"].acquire(net, np.random.default_rng(i)) for i in range(25)]
        return np.median([r.level[r.freq < 2e6].max() for r in sweeps])

    level = near_zero()
    assert level == pytest.approx(-78.0, abs=3.0)
    full = lambda settle, dts, fine=0: np.full(
        math.ceil(settle / dts), dts
    )  # noqa: E731
    monkeypatch.setattr(ins, "_warm_up", full)
    assert level == pytest.approx(near_zero(), abs=3.0)


@pytest.mark.parametrize("bandwidth", [1e9, 50e6, 1e6])
@pytest.mark.parametrize(
    "light",
    [
        dict(mode="pulsed", rep_rate=13.37e6, pulse_width=300e-12, rin_db_hz=-130.0),
        dict(mode="ook", rep_rate=47.11e6, duty=0.4),
    ],
    ids=["pulsed", "ook"],
)
def test_the_coarse_grid_reads_as_full_resolution_does(monkeypatch, light, bandwidth):
    """The same samples of the same light, resolved throughout and only where a sample
    depends on it, as coarsely as that ever gets: 600 bins from each to the next against
    about 15."""
    detector = Photodiode("PD", bandwidth=bandwidth, saturation=1.0)
    light = dict(power_dbm=0.0, linewidth=0.0) | light
    s, read = on_scope(light, detector, max_points=1000, trigger="free")
    bins = lambda: s["OSC"]._bins({"ch1": (detector, "rf")}, 1000, 100e-9)  # noqa: E731
    monkeypatch.setattr(ins, "FULL_GRID", 0)
    assert bins().size < 20
    coarse = read(10e-6)
    monkeypatch.setattr(ins, "FULL_GRID", 10**9)
    assert bins().size == 600
    full = read(10e-6)
    peak = full.max()
    assert abs(coarse.mean() - full.mean()) < 0.01 * peak
    assert abs(coarse.std() - full.std()) < 0.01 * peak
    assert (coarse - full).std() < 0.02 * peak


def test_bins_between_two_samples():
    """Equal as long as that is affordable. Then fine just before each sample, as long
    as the front end averages over, and wider further back, but never wider than equal
    bins would be where a detector still remembers the light."""
    osc = Oscilloscope("OSC")  # 1 GHz: 1/6 ns at full resolution
    fast, slow = Photodiode("PD"), BalancedPhotodetector("BPD", gain=1e4)
    inputs = {"ch1": (fast, "rf")}
    assert np.allclose(osc._bins(inputs, 20_000, 0.5e-9), 0.5e-9 / 3, rtol=1e-12)
    for n, dt in ((20_000, 2.5e-9), (20_000, 50e-9), (2_000, 5e-6)):
        few = osc._bins(inputs, n, dt)
        many = osc._bins(
            inputs | {"ch2": (slow, "rf"), "ch3": (slow, "mon_plus")}, n, dt
        )
        for bins in (few, many):
            # the sample's own bin comes first, those just before the next sample last,
            # and the oldest, cut short by the sample before, second
            assert bins.sum() == pytest.approx(dt, rel=1e-12)
            assert np.allclose(bins[[0, -1, -2, -3, -4, -5]], 1e-9 / 6)
            assert np.all(np.diff(bins[2:]) < 1e-20)
        assert few.size <= 10 and few.size <= many.size <= 40
    # 1 MHz remembers all of the 50 ns between two samples: ten equal bins take 5 ns
    slowest = osc._bins({"ch1": (slow, "mon_plus")}, 20_000, 50e-9)
    assert slowest.max() < 5.001e-9
    # a record that needs two points per sample takes them, however long it is
    assert osc._bins(inputs, 200_000, 0.2e-9).size == 2


def test_an_edge_trigger_locks_on_a_slow_time_base():
    s = Setup("edge", seed=1)
    fg = s.add(ArbitraryWaveformGenerator("FG", ch1_shape="square", ch1_freq=300.0))
    osc = s.add(Oscilloscope("OSC", timebase=1e-3, trigger="edge", trigger_level=0.0))
    s.connect(fg.ch1, osc.ch1)
    r = osc.acquire(trace(s), np.random.default_rng(2))
    v, mid = r["ch1"].data, np.argmin(np.abs(r.t))
    assert r.triggered and r.t[mid] == 0 and v[mid - 1] < 0 <= v[mid]


# ---- the parts' models on bins of different widths -----------------------------------
WIDTHS = np.random.default_rng(1).choice([1e-10, 7e-10, 3e-9, 2e-7], 4000)


def test_a_pole_over_bins_of_different_widths():
    x = np.random.default_rng(2).normal(1.0, 1.0, WIDTHS.size)
    tau, y, state = 1 / (2 * math.pi * 80e6), one_pole(x, 80e6, WIDTHS, 0.3), 0.3
    for i, (dt, v) in enumerate(zip(WIDTHS, x, strict=True)):
        state = v + (state - v) * math.exp(-dt / tau)
        assert y[i] == pytest.approx(state, abs=1e-12)
    same = one_pole(x, 80e6, np.full(x.size, 1e-10), 0.3)
    assert np.allclose(same, one_pole(x, 80e6, 1e-10, 0.3), rtol=0, atol=1e-12)


@pytest.mark.parametrize("mode", ["cw", "pulsed", "sine", "ook"])
def test_bins_of_different_widths_hold_all_the_light(mode):
    laser = Laser("LD", mode=mode, rep_rate=1e7, power_dbm=0.0)
    start = np.cumsum(WIDTHS) - WIDTHS
    energy = np.sum(laser.envelope(start, WIDTHS) ** 2 * WIDTHS)
    whole = laser.envelope(np.zeros(1), WIDTHS.sum())[0] ** 2 * WIDTHS.sum()
    assert energy == pytest.approx(whole, rel=1e-9)


def test_a_sines_average_over_a_bin():
    """Over a quarter of its period it is (cos ωt₀ − cos ωt₁)/ω(t₁ − t₀). At 1 Hz on 3 ps
    bins that is a small difference of two large numbers, and the sine at the bin."""
    laser = Laser("LD", mode="sine", rep_rate=1.0, mod_depth=0.8, power_dbm=0.0)
    t = np.linspace(0, 1, 11)
    turn = 2 * np.pi * t
    mean = (np.cos(turn) - np.cos(turn + np.pi / 2)) / (np.pi / 2)
    assert np.allclose(laser.envelope(t, 0.25) ** 2, 1e-3 * (1 + 0.8 * mean))
    want = 1e-3 * (1 + 0.8 * np.sin(turn))
    assert np.allclose(laser.envelope(t, 3e-12) ** 2, want, rtol=1e-10, atol=0)


def test_intensity_noise_on_bins_of_different_widths():
    """White: its average over a bin has the variance S/2Δt, and two paths that leave
    the laser together carry the same."""
    laser = Laser("LD", mode="cw", rin_db_hz=-120.0)
    widths = np.tile([1e-9, 4e-9, 25e-9], 20_000)
    t = np.cumsum(widths) - widths
    delta = laser.intensity_factor(np.stack((t, t)), widths, np.random.default_rng(1))
    delta = delta**2 - 1
    assert np.allclose(delta[0], delta[1], atol=1e-9)
    for i, dt in enumerate(widths[:3]):
        assert delta[0, i::3].var() == pytest.approx(1e-12 / (2 * dt), rel=0.05)
