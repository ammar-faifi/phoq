"""The time grids of the oscilloscope and the spectrum analyzer: a reading does not
depend on the time base, nor on how slow the detector is. A cap on the simulated points
used to average fast signals away on slow time bases, and two others cut short the time
a slow detector needs to settle."""

import itertools
import math
import types

import numpy as np
import pytest
from scipy.signal import cont2discrete, fftconvolve, lfilter

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    BalancedPhotodetector,
    Coupler,
    IntensityModulator,
    Laser,
    Oscilloscope,
    Photodiode,
    RoomTemperatureController,
    Setup,
    SinglePhotonDetector,
    SpectrumAnalyzer,
)
from phoq import instruments as ins
from phoq import server
from phoq.detectors import one_pole, two_poles
from phoq.engine import report, trace
from phoq.units import K_B, Q_E, photon_energy

SLOW = (20e-6, 1e-3, 10e-3)


def on_scope(laser: dict, detector, **scope):
    """Laser → detector → scope, and what CH1 reads at a time base from the start of the
    lab clock on: sweep after sweep would go on from the last one's clicks."""
    s = Setup("scope", seed=1)
    s.add(Laser("LD", **laser), detector, Oscilloscope("OSC", **scope))
    s.connect(s["LD"].out, detector.ports["inp"])
    s.connect(detector.ports[detector.outputs[0]], s["OSC"].ch1)
    net = trace(s)

    def read(timebase: float, seed: int = 3) -> np.ndarray:
        s.rewind()
        s["OSC"].timebase = timebase
        return s["OSC"].acquire(net, np.random.default_rng(seed))["ch1"].data

    return s, read


def test_noise_reads_the_same_on_every_time_base():
    """A scope samples the instantaneous signal, so the noise of CW light has one RMS
    whatever the time base: what passes the photodiode's pole and the front end's two.
    It used to read 0.55 µA at 20 µs/div and 0.08 µA at 1 ms/div, and later 9 % too much
    everywhere."""
    pd = Photodiode("PD")
    _, read = on_scope(dict(mode="cw", power_dbm=0.0), pd)
    f = np.linspace(0, 100e9, 1_000_001)
    passed = 1 / (1 + (f / pd.bandwidth) ** 2) / (1 + (f / 1.554e9) ** 2) ** 2
    density = 2 * Q_E * read(1e-6).mean() + 4 * K_B * pd.temperature / pd.load
    rms = math.sqrt(density * passed.sum() * f[1])
    for tb in (1e-6, *SLOW):
        assert read(tb).std() == pytest.approx(rms, rel=0.03)


def test_the_bandwidth_is_where_a_sine_is_3_db_down():
    """On every time base, also with the fewest bins per period. It used to read 2.3 dB
    down there."""
    s = Setup("bandwidth", seed=1)
    fg = s.add(ArbitraryWaveformGenerator("FG", ch1_freq=1.0007e9, ch1_vpp=2.0))
    osc = s.add(Oscilloscope("OSC", trigger="free"))
    s.connect(fg.ch1, osc.ch1)
    net = trace(s)
    for osc.timebase in (400e-9, 1e-6, 100e-6):
        v = osc.acquire(net, np.random.default_rng(4))["ch1"].data
        assert v.std() * math.sqrt(2) == pytest.approx(math.sqrt(0.5), rel=0.03)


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
    """At 200 µs/div the samples are 100 ns apart, so most 10 ns click pulses fall
    between them, and the ones that are hit read 1 V. The share of samples that reads
    high is the click rate times the pulse width, from a tenth of the dead-time limit to
    far beyond it. Without a dead time, pulses run into one another, and the output is
    high whenever the last 10 ns held a click. A click blinds whole time bins of 1 ns,
    which makes the dead time half a bin shorter than 22 ns on average."""
    spd = SinglePhotonDetector("SPD", dead_time=dead_time, pulse_width=10e-9)
    light = dict(mode="cw", power_dbm=power_dbm)
    s, read = on_scope(light, spd, trigger="free")
    v = np.concatenate([read(200e-6, seed) for seed in range(6)])
    seen = spd.efficiency * report(s)["detectors"]["SPD"]["power"]
    rate = seen / photon_energy(1550e-9) + spd.dark_count_rate
    share = rate / (1 + rate * (dead_time - 0.5e-9)) * spd.pulse_width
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


def test_two_poles_over_bins_of_different_widths():
    """A step comes out as 1 − (1 + t/τ)·e^(−t/τ). Bins cut in two change nothing: the
    input holds one value in each. One pole run twice fails both."""
    tau, t = 1 / (2 * math.pi * 80e6), np.cumsum(WIDTHS)
    step = two_poles(np.ones(t.size), 80e6, WIDTHS, 0.0)
    assert np.allclose(step, 1 - (1 + t / tau) * np.exp(-t / tau), rtol=0, atol=1e-12)
    x = np.random.default_rng(2).normal(1.0, 1.0, WIDTHS.size)
    halves = two_poles(np.repeat(x, 2), 80e6, np.repeat(WIDTHS / 2, 2), 0.3)
    whole = two_poles(x, 80e6, WIDTHS, 0.3)
    assert np.allclose(halves[1::2], whole, rtol=0, atol=1e-12)
    same = two_poles(x, 80e6, np.full(x.size, 1e-10), 0.3)
    assert np.allclose(same, two_poles(x, 80e6, 1e-10, 0.3), rtol=0, atol=1e-12)


def test_two_poles_are_scipys_zero_order_hold():
    """An independent check on equal bins. SciPy gives the output at the start of a
    sample and phoq at its end: hence its first coefficient, a zero, is left out."""
    x, w = np.random.default_rng(3).normal(size=2000), 2 * math.pi * 80e6
    b, a, _ = cont2discrete(([w**2], [1, 2 * w, w**2]), 1e-9, method="zoh")
    want = lfilter(b[0][1:], a, x)
    assert np.allclose(two_poles(x, 80e6, 1e-9, 0.0), want, rtol=0, atol=1e-12)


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


# ---- the clicks of a single-photon detector ------------------------------------------
def photons_at(s: Setup) -> float:
    """How many photons per second reach the detector SPD."""
    return report(s)["detectors"]["SPD"]["power"] / photon_energy(1550e-9)


def clicks_on_scope(rate, period, dead_time, pulse_width, sweeps=3, **settings):
    """The mean and RMS voltage of a detector that would see ``rate`` detections per
    second without its dead time, in steady light or in 100 ps pulses ``period`` apart,
    and the mean by exact statistics. ``settings`` are the detector's and the scope's.
    """
    laser = dict(mode="cw", power_dbm=-70.0, linewidth=0.0)
    if period:
        laser |= dict(mode="pulsed", rep_rate=1 / period, pulse_width=100e-12)
    edges = {
        k: settings.pop(k) for k in ("timing_jitter", "rise_time") & settings.keys()
    }
    spd = SinglePhotonDetector("SPD", dark_count_rate=0.0, dead_time=dead_time, **edges)
    spd.pulse_width = pulse_width
    timebase = settings.pop("timebase", 200e-6)
    s, read = on_scope(laser, spd, trigger="free", adc_bits=0, **settings)
    spd.efficiency = rate / photons_at(s)
    v = np.array([read(timebase, seed) for seed in range(sweeps)])
    if not period:
        share = pulse_width / (dead_time + 1 / rate)
        want = share if dead_time else 1 - math.exp(-rate * pulse_width)
    else:
        # a click at one light pulse, then at a later one that finds the detector live
        p, later = 1 - math.exp(-rate * period), max(1, math.ceil(dead_time / period))
        want = pulse_width / (period * (later + 1 / p - 1))
    return v.mean(), v.std(), want


@pytest.mark.parametrize("bandwidth", [1e6, 1e9])
@pytest.mark.parametrize("per_pulse", [None, 1.0, 10.0])
def test_no_clicks_are_lost_on_a_slow_time_base(per_pulse, bandwidth):
    """At 200 µs/div the output is high for the share of the time that the click rate
    and the pulse width give, behind any front end, in steady light and in light pulses.
    Bins longer than the dead time once kept one click at most, which lost most of them.
    """
    period = None if per_pulse is None else 1 / 9.7321e6
    rate = 1e7 if per_pulse is None else per_pulse / period
    mean, _, want = clicks_on_scope(
        rate, period, 22e-9, 10e-9, 8 if bandwidth > 1e8 else 1, bandwidth=bandwidth
    )
    assert mean == pytest.approx(want, rel=0.03)


def test_detections_in_one_light_pulse_make_one_click_behind_a_slow_front_end():
    """Without a dead time three detections in a light pulse are one click pulse, and in
    steady light three, however long the front end averages over them."""
    mean, _, want = clicks_on_scope(5.19e6, 1 / 1.73e6, 0.0, 20e-9, bandwidth=5e6)
    assert mean == pytest.approx(want, rel=0.03)


def test_pulses_that_run_into_one_another_keep_their_share_of_the_time():
    """At 1e8 detections per second and without a dead time the output is high for 39 %
    of the time."""
    mean, _, want = clicks_on_scope(1e8, None, 0.0, 5e-9, bandwidth=20e6)
    assert mean == pytest.approx(want, rel=0.01)


@pytest.mark.parametrize(
    "f, per_pulse, dead_time, pulse_width",
    [
        (7.341e6, 20.0, 1e-6, 5e-9),  # blind for 7.3 periods: every eighth pulse
        (7.341e6, 1.0, 1e-6, 5e-9),
        (31.41e6, 3.0, 100e-9, 5e-9),  # live 27 ns before every fourth
        (0.734e6, 20.0, 10e-6, 20e-9),
    ],
)
def test_a_saturated_detector_clicks_in_step_with_the_light_pulses(
    f, per_pulse, dead_time, pulse_width
):
    """It misses the light pulses that come while it is blind, and catches the next. In
    steady light as strong it would be live for less of the time than that."""
    mean, _, want = clicks_on_scope(
        per_pulse * f, 1 / f, dead_time, pulse_width, bandwidth=1e6
    )
    assert mean == pytest.approx(want, rel=0.02)


@pytest.mark.parametrize(
    "edges", [dict(timing_jitter=10e-9), dict(rise_time=1e-6)], ids=["jitter", "rise"]
)
def test_what_moves_or_spreads_pulses_keeps_their_share_of_the_time(edges):
    """Jitter longer than the pulse, and a rise time far longer than it."""
    mean, _, want = clicks_on_scope(5e6, None, 50e-9, 2e-9, bandwidth=1e6, **edges)
    assert mean == pytest.approx(want, rel=0.03)


@pytest.mark.parametrize("dead_time", [0.0, 22e-9])
def test_the_noise_of_many_clicks_reads_the_same_on_every_time_base(dead_time):
    """Behind a 1 MHz front end a sample averages over many clicks. Their noise, which
    a dead time makes smaller, does not depend on the time base."""
    slow, fast = (
        clicks_on_scope(3e7, None, dead_time, 10e-9, bandwidth=1e6, timebase=tb)
        for tb in (200e-6, 20e-6)
    )
    assert slow[0] == pytest.approx(fast[0], rel=0.02)
    assert slow[1] == pytest.approx(fast[1], rel=0.05)


@pytest.mark.parametrize("rate, f", [(1e7, None), (1e8, None), (3 * 1.73e6, 1.73e6)])
def test_the_analyzer_counts_every_click_at_a_low_stop_frequency(rate, f, monkeypatch):
    """The noise of the clicks far below 1/dead time: 2·w²·r/(1 + r·τ)³ V²/Hz in steady
    light, 2·w²·f·p(1 − p) in pulses that click with the chance p. With a stop of 1 MHz
    the analyzer's samples are 98 ns apart, and once held one click each at most."""
    monkeypatch.setattr(ins, "PIECE", 1_001)  # pieces end in the middle of samples
    s = Setup("analyzer", seed=1)
    light = dict(mode="pulsed", rep_rate=f, pulse_width=100e-12)
    light = light if f else dict(mode="cw")
    ld = s.add(Laser("LD", power_dbm=-70.0, linewidth=0.0, **light))
    spd = s.add(SinglePhotonDetector("SPD", dead_time=22e-9, pulse_width=10e-9))
    esa = s.add(SpectrumAnalyzer("ESA", start_freq=0.0, stop_freq=1e6, rbw=10e3))
    s.connect(ld.out, spd.inp)
    s.connect(spd.out, esa.inp)
    spd.efficiency = rate / photons_at(s)
    net = trace(s)
    sweeps = [esa.acquire(net, np.random.default_rng(seed)) for seed in range(36)]
    here = (sweeps[0].freq > 1e5) & (sweeps[0].freq < 4e5)
    power = np.mean([10 ** (r.level[here] / 10) for r in sweeps]) * 1e-3  # W
    seen = power / esa.rbw * esa.input_impedance
    want = 2 * 10e-9**2 * rate / (1 + rate * 22e-9) ** 3
    if f:
        p = 1 - math.exp(-rate / f)
        want = 2 * 10e-9**2 * f * p * (1 - p)
    assert 10 * math.log10(seen / want) == pytest.approx(0.0, abs=0.8)


class _Afterpulsing(SinglePhotonDetector):
    """A detector of the user's own: every other click brings a second one 60 ns later."""

    def detect(self, fields, dt, rng, n, sub=1, blind=0):
        clicks = super().detect(fields, dt, rng, n, sub, blind)
        later = np.flatnonzero(clicks) + round(60e-9 / dt)
        later = later[(rng.random(later.size) < 0.5) & (later < n)]
        clicks[later] = True
        return clicks


class _Decaying(SinglePhotonDetector):
    """Its pulses decay over 50 ns."""

    def waveform(self, clicks, dt, width=None, offsets=None):
        shape = np.exp(-np.arange(int(400e-9 / dt)) * dt / 50e-9)
        return fftconvolve(clicks.astype(float), shape)[: clicks.size]

    reach = 400e-9


@pytest.mark.parametrize("kind, area", [(_Afterpulsing, 15e-9), (_Decaying, 50e-9)])
def test_a_detector_with_methods_of_its_own_works_on_every_time_base(kind, area):
    """A scope draws every click with the detector's own ``detect()`` and
    ``waveform()``, however slow the sweep. 1e6 clicks per second, of ``area`` V s."""
    spd = kind("SPD", dark_count_rate=0.0, dead_time=0.0, pulse_width=10e-9)
    light = dict(mode="cw", power_dbm=-70.0, linewidth=0.0)
    s, read = on_scope(light, spd, trigger="free", bandwidth=1e6)
    s["OSC"].adc_bits = 0
    spd.efficiency = 1e6 / photons_at(s)
    for tb in (2e-6, 200e-6):
        mean = np.mean(
            [read(tb, seed).mean() for seed in range(2 if tb > 1e-5 else 60)]
        )
        assert mean == pytest.approx(1e6 * area, rel=0.08)


# ---- one record in pieces ------------------------------------------------------------
def blinded(piece: int, monkeypatch, **settings) -> np.ndarray:
    """What the scope reads of a detector that clicks as soon as it is live, simulated
    ``piece`` bins of 1 ns at a time."""
    monkeypatch.setattr(ins, "PIECE", piece)
    spd = SinglePhotonDetector("SPD", dead_time=622e-9, pulse_width=310e-9)
    light = dict(mode="cw", power_dbm=10.0)
    s, read = on_scope(light, spd, trigger="free", adc_bits=0)
    for name, value in settings.items():
        setattr(spd if name == "timing_jitter" else s["OSC"], name, value)
    return read(20e-6)


def test_dead_time_and_pulses_run_on_from_piece_to_piece(monkeypatch):
    """Pieces shorter than the dead time and the pulses, and one for the whole record,
    show the same: a click every 622 ns, and nothing else. The front end's output runs
    on as well."""
    for bandwidth in (1e9, 1e6):
        whole = blinded(10**7, monkeypatch, bandwidth=bandwidth)
        parts = blinded(97, monkeypatch, bandwidth=bandwidth)
        assert whole.std() > 0.1 and whole.mean() == pytest.approx(310 / 622, rel=0.01)
        assert np.allclose(parts, whole, rtol=0, atol=2e-3)


@pytest.mark.parametrize("piece", [10**7, 1_000])
def test_jitter_moves_whole_pulses_in_pieces_too(piece, monkeypatch):
    """Half of all pieces of 1 µs end in a pulse, whose rest is in the next one. Each
    pulse keeps its place there. Only what jitter takes back into a piece that is
    through is lost."""
    high = blinded(piece, monkeypatch, timing_jitter=100e-9) > 0.5  # every 10 ns
    edges = np.flatnonzero(np.diff(high.astype(int)))
    up, down = edges[~high[edges]], edges[high[edges]]
    down = down[down > up[0]]
    up = up[: down.size]
    assert abs(up.size - 200e-6 / 622e-9) < 3
    length = down - up
    assert length.max() <= 32 and np.mean(length >= 30) > 0.95
    late = up * 10e-9 - np.arange(up.size) * 622e-9
    assert late.std() == pytest.approx(100e-9 / 2.355, rel=0.2)


def two_outputs(light: str, **scope) -> tuple[Setup, Oscilloscope]:
    """A coupler with a single-photon detector at one output, on CH1, and a photodiode
    at the other, on CH2. Its ``light`` changes at 20 kHz: a "beat" of two lasers, light
    that a free-running AWG drives through a modulator, or an interferometer in a "room"
    whose temperature swings by 10 mK."""
    s = Setup("slow", seed=1)
    c, osc = s.add(Coupler("C")), s.add(Oscilloscope("OSC", **scope))
    laser = dict(mode="cw", linewidth=0.0, power_dbm=-30.0)
    out = s.add(Laser("L1", **laser)).out
    fg = ArbitraryWaveformGenerator("FG", trigger="free", ch1_shape="sine")
    fg.ch1_freq = 20e3
    if light == "beat":
        s.connect(out, c.a1)
        s.connect(s.add(Laser("L2", detuning=20e3, **laser)).out, c.a2)
    elif light == "driven":
        im = s.add(IntensityModulator("IM"))
        s.add(fg).set(ch1_vpp=0.8 * im.v_pi, ch1_offset=im.v_pi / 2)
        s.connect(out, im.p1)
        s.connect(fg.ch1, im.rf)
        s.connect(im.p2, c.a1)
    else:
        first, room = s.add(Coupler("C1"), RoomTemperatureController("RTC"))
        s.add(fg).set(ch1_vpp=0.01, ch1_offset=0.0)
        s.connect(fg.ch1, room.mod)
        s.connect(out, first.a1)
        s.connect(first.b1, c.a1, length=1.0)
        s.connect(first.b2, c.a2, length=11.0)
    spd = SinglePhotonDetector("SPD", efficiency=1e-3, dead_time=0.0, pulse_width=5e-9)
    voa = s.add(Attenuator("VOA", attenuation_db=20.0))
    s.connect(c.b1, voa.p1)
    s.connect(voa.p2, s.add(spd).inp)
    s.connect(c.b2, s.add(Photodiode("PD")).inp)
    s.connect(spd.out, osc.ch1)
    s.connect(s["PD"].rf, osc.ch2)
    return s, osc


@pytest.mark.parametrize("light, sign", [("beat", -1), ("driven", 1), ("room", -1)])
def test_light_runs_on_and_is_the_same_for_all_detectors(light, sign, monkeypatch):
    """Light that changes far more slowly than a piece lasts: the clicks follow it as in
    one piece, and so does a photodiode, which has a time grid of its own. The outputs
    of a coupler share a beat or an interference in opposite phase."""
    scope = dict(timebase=20e-6, trigger="free", bandwidth=1e6, adc_bits=0)
    s, osc = two_outputs(light, **scope)
    alike = lambda a, b: np.corrcoef(a, b)[0, 1]  # noqa: E731
    for seed in range(3):
        shown = []
        for piece in (10**7, 10_000):
            monkeypatch.setattr(ins, "PIECE", piece)
            res = osc.acquire(trace(s), np.random.default_rng(seed))
            smooth = [
                res[ch].data.reshape(100, -1).mean(axis=1) for ch in ("ch1", "ch2")
            ]
            assert np.ptp(smooth[1]) > 0.5 * smooth[1].mean()
            assert sign * alike(*smooth) > 0.85
            shown.append(smooth)
        whole, parts = shown
        assert alike(whole[0], parts[0]) > 0.85 and alike(whole[1], parts[1]) > 0.95


def test_a_photodiode_reads_the_same_with_and_without_clicks_beside_it():
    """It keeps the bins that it needs: its noise at 100 µs/div would be 26 % lower in
    those of the clicks. A slower one averages light pulses over wider bins."""
    s, osc = two_outputs("beat", timebase=100e-6, trigger="free", adc_bits=0)
    beside = osc.acquire(trace(s), np.random.default_rng(1))["ch2"].data
    s.disconnect(osc.ch1)
    alone = osc.acquire(trace(s), np.random.default_rng(1))["ch2"].data
    fast = lambda v: np.diff(v).std()  # noqa: E731  the noise without the slow beat
    assert fast(beside) == pytest.approx(fast(alone), rel=0.03)
    s["L1"].set(mode="pulsed", rep_rate=47.11e6, pulse_width=100e-12, power_dbm=0.0)
    s["L2"].enabled = False
    s["PD"].bandwidth = 5e6
    alone = osc.acquire(trace(s), np.random.default_rng(1))["ch2"].data
    s.connect(s["SPD"].out, osc.ch1)
    beside = osc.acquire(trace(s), np.random.default_rng(1))["ch2"].data
    assert beside.std() == pytest.approx(alone.std(), rel=0.05)


def test_a_pulse_that_began_before_the_record_shows():
    """In a record of 200 ns the output is high from its first sample on as often as in
    any other: 1 µs pulses, 1e5 per second."""
    spd = SinglePhotonDetector("SPD", dark_count_rate=1e5, dead_time=0.0)
    spd.pulse_width = 1e-6
    spd.efficiency = 0.0
    _, read = on_scope(dict(mode="cw"), spd, trigger="free")
    high = sum(read(20e-9, seed)[0] > 0.5 for seed in range(400))
    want = 400 * (1 - math.exp(-0.1))
    assert abs(high - want) < 4 * math.sqrt(want)


def test_the_fastest_time_base_simulates_no_more_than_it_needs(monkeypatch):
    """At 1 ps/div the samples are 0.1 ps apart, and 1 µs of clicks before the record
    would take 10 million bins as short. Samples then share bins, and read the same."""
    bins, real = [], ins.synthesize

    def counting(net, dets, t, *args, **kwargs):
        bins.append(t.size)
        return real(net, dets, t, *args, **kwargs)

    monkeypatch.setattr(ins, "synthesize", counting)
    spd = SinglePhotonDetector("SPD", dark_count_rate=1e6, dead_time=0.0)
    spd.set(efficiency=0.0, pulse_width=1e-6)
    _, read = on_scope(dict(mode="cw"), spd, trigger="free")
    assert read(1e-12).shape == (100,) and sum(bins) <= ins.FULL_GRID + 2
    mean = np.mean([read(1e-12, seed) for seed in range(100)])
    assert abs(mean - (1 - math.exp(-1))) < 4 * 0.5 / math.sqrt(100)


def test_an_edge_trigger_finds_a_click_on_a_slow_time_base():
    light = dict(mode="cw", power_dbm=-70.0)
    s, _ = on_scope(light, SinglePhotonDetector("SPD"))
    osc, s["SPD"].efficiency = s["OSC"], 1e5 / photons_at(s)
    osc.set(timebase=20e-6, trigger="edge", trigger_level=0.5, adc_bits=0)
    res = osc.acquire(trace(s), np.random.default_rng(2))
    v, mid = res["ch1"].data, np.argmin(np.abs(res.t))
    assert res.triggered and v[mid - 1] < 0.5 <= v[mid]


# ---- how long the bins are, and what the report says of them -------------------------
def told(s: Setup) -> str:
    return " ".join(
        w["text"] for w in report(s)["warnings"] if "time bins" in w["text"]
    )


def test_the_time_bin_is_the_users_and_shorter_where_the_front_end_needs_it():
    s, _ = on_scope(dict(power_dbm=-60.0), SinglePhotonDetector("SPD"))
    osc = s["OSC"]  # 1 GHz: at least 6 bins per ns
    for tb, want in ((20e-9, 1e-10), (1e-6, 0.5e-9 / 3), (1e-5, 1e-9), (1e-3, 1e-9)):
        osc.timebase = tb
        k, width = osc._click_bins()
        assert width == pytest.approx(want) and k * width == pytest.approx(
            osc.record()[2]
        )
        assert not told(s)
    osc.set(time_bin=0.3e-9, timebase=1e-4)
    assert osc._click_bins()[1] == pytest.approx(50e-9 / 167)  # whole bins per sample
    osc.timebase = 1e-6
    assert osc._click_bins()[1] == pytest.approx(0.5e-9 / 3)


def test_the_report_warns_of_long_bins():
    """If the limit of 20 million makes them longer than asked for, and if the user made
    them too long for the detector."""
    spd = SinglePhotonDetector("SPD", dead_time=22e-9, pulse_width=10e-9)
    s, _ = on_scope(dict(power_dbm=-60.0), spd, timebase=10e-3)
    osc = s["OSC"]
    assert osc._click_bins()[1] == pytest.approx(5e-9)
    assert "OSC simulates clicks in time bins of 5 ns instead of 1 ns" in told(s)
    assert "faster time base" in told(s)
    osc.time_bin = 5e-9
    assert not told(s)
    osc.time_bin = 6e-9  # the dead time is 22 ns
    osc.timebase = 1e-3
    assert "long for SPD" in told(s) and "Shorten its time bin" in told(s)
    spd.dead_time = 1e-6
    assert not told(s)
    spd.pulse_width = 5e-9
    assert "long for SPD" in told(s)
    s.disconnect(osc.ch1)
    osc.set(time_bin=1e-9, timebase=10e-3)
    assert not told(s)


def test_the_analyzer_warns_as_well():
    s = Setup("analyzer", seed=1)
    s.add(Laser("LD", power_dbm=-60.0), SinglePhotonDetector("SPD"))
    esa = s.add(SpectrumAnalyzer("ESA", stop_freq=1e6, rbw=1e3))
    s.connect(s["LD"].out, s["SPD"].inp)
    s.connect(s["SPD"].out, esa.inp)
    assert esa._click_bins()[1] <= 1e-9 and not told(s)
    esa.rbw = 10.0  # 0.15 s
    assert esa._click_bins()[1] > 5e-9
    assert "ESA simulates clicks" in told(s) and "wider RBW" in told(s)


class _Fussy(Attenuator):
    def report_warnings(self, net):
        return [f"{self.name} is unhappy."]


def test_any_part_can_warn_in_the_report():
    s = Setup("warn")
    s.add(_Fussy("VOA"))
    assert {"level": "warn", "text": "VOA is unhappy."} in report(s)["warnings"]


def test_the_time_bin_is_shown_where_it_matters_and_changes_nothing_else():
    pd, spd = Photodiode("PD"), SinglePhotonDetector("SPD")
    s, read = on_scope(dict(power_dbm=0.0), pd)
    assert "time_bin" not in s["OSC"].ui_fields()
    before = read(1e-3)
    s["OSC"].time_bin = 1e-6
    assert np.array_equal(read(1e-3), before) and not told(s)
    esa = SpectrumAnalyzer("ESA")
    s.add(spd, esa)
    assert "time_bin" not in esa.ui_fields()
    s.connect(spd.out, s["OSC"].ch2)
    assert "time_bin" in s["OSC"].ui_fields()
    s.disconnect(spd.out)
    s.connect(spd.out, esa.inp)
    assert "time_bin" in esa.ui_fields()


# ---- long sweeps in the lab ----------------------------------------------------------
@pytest.fixture
def lab(monkeypatch):
    """A lab that simulates one piece per frame, and a scope whose sweeps take four."""
    monkeypatch.setattr(server, "SWEEPING", 0.0)
    monkeypatch.setattr(ins, "PIECE", 60_000)
    spd = SinglePhotonDetector("SPD", dead_time=22e-9, pulse_width=5e-9)
    s, _ = on_scope(dict(power_dbm=-60.0), spd, timebase=20e-6, trigger="free")
    return server.LabSession(s)


def frames(lab, n: int) -> list[bool]:
    """In which of the next ``n`` frames a trace comes."""
    return [any(m["type"] == "frame" for m in lab.tick(False)) for _ in range(n)]


def test_a_long_sweep_takes_several_frames(lab):
    assert frames(lab, 8) == [False, False, False, True] * 2
    lab.setup["OSC"].timebase = 200e-9  # a short one comes with every frame
    assert all(frames(lab, 3))


def test_long_sweeps_share_the_time_of_a_frame(lab, monkeypatch):
    """A sweep alone gets all of it, two get half each."""
    clock = itertools.count()  # goes on by 1 s with every look at it, once per piece
    monkeypatch.setattr(server, "SWEEPING", 4.0)
    monkeypatch.setattr(ins, "PIECE", 10_000)
    work, real = [], ins.synthesize

    def counting(net, dets, *args, **kwargs):
        work.extend(d.name for d in dets)
        return real(net, dets, *args, **kwargs)

    monkeypatch.setattr(ins, "synthesize", counting)
    monkeypatch.setattr(
        server, "time", types.SimpleNamespace(monotonic=lambda: float(next(clock)))
    )
    lab.tick(False)
    assert work == ["SPD"] * 4
    s = lab.setup
    osc = s.add(Oscilloscope("OSC-2", timebase=20e-6, trigger="free"))
    s.connect(s.add(SinglePhotonDetector("SPD-2")).out, osc.ch1)
    lab.tick(False)
    work.clear()
    lab.tick(False)
    assert sorted(work) == ["SPD"] * 2 + ["SPD-2"] * 2


def test_a_changed_bench_starts_the_sweep_again(lab):
    osc = lab.setup["OSC"]
    for change in (
        lambda: setattr(lab.setup["LD"], "power_dbm", -61.0),
        lambda: setattr(osc, "h_position", 1e-6),
        lambda: lab.setup.add(Attenuator("VOA")),
        lambda: setattr(lab.setup["LD"], "power_dbm", -60.0),
    ):
        assert frames(lab, 3) == [False] * 3
        change()
        assert frames(lab, 4) == [False, False, False, True]


def test_a_bench_that_keeps_changing_does_not_keep_the_sweep_from_its_end(lab):
    """A protocol loads new patterns with every block. The scope's own settings and the
    wiring start a sweep again each time."""
    came = []
    for power in np.linspace(-70, -60, 12):
        lab.setup["LD"].power_dbm = power
        came += frames(lab, 1)
    assert came.count(True) >= 2
    for position in np.linspace(1e-6, 9e-6, 12):
        lab.setup["OSC"].h_position = position
        assert frames(lab, 1) == [False]
    assert frames(lab, 3) == [False, False, True]


def test_what_a_sweep_reads_at_its_end_does_not_start_it_again(lab):
    """The trace comes when it is due, with the scale set in the meantime."""
    osc = lab.setup["OSC"]
    assert set(osc.late_params) <= set(osc.param_specs())
    frames(lab, 2)
    osc.set(ch1_scale=0.5, ch1_offset=-1.0, adc_bits=8)
    assert frames(lab, 1) == [False]
    trace = next(m["frame"] for m in lab.tick(False) if m["type"] == "frame")
    assert trace["channels"][0]["scale"] == 0.5


def test_single_shot_holds_a_long_sweep(lab):
    osc = lab.setup["OSC"]
    osc.arm()
    assert frames(lab, 3) == [False] * 3 and osc.armed
    assert frames(lab, 4) == [True, False, False, False]
    assert not osc.armed and osc.held["ch1"].data.std() > 0


def test_a_sweep_that_fails_says_so_and_starts_afresh(lab, monkeypatch):
    frames(lab, 2)
    with monkeypatch.context() as broken:
        broken.setattr(SinglePhotonDetector, "detect", lambda *a, **k: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            lab.tick(False)
    assert frames(lab, 4) == [False, False, False, True]


def test_the_analyzers_long_sweep_takes_several_frames_too(lab):
    s = lab.setup
    s.disconnect(s["OSC"].ch1)
    esa = s.add(SpectrumAnalyzer("ESA", stop_freq=1e6, rbw=10e3))  # 200 µs
    s.connect(s["SPD"].out, esa.inp)
    s["OSC"].running = False
    came = frames(lab, 4)
    assert came[0] is False and came.count(True) == 1
