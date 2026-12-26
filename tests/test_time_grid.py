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


# ---- the clicks of a single-photon detector on bins that may hold several ------------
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
    timebase = settings.pop("timebase", 1e-3)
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


@pytest.mark.parametrize("bandwidth", [1e6, 20e6, 1e9])
@pytest.mark.parametrize("per_pulse", [None, 1.0, 10.0])
def test_no_clicks_are_lost_on_a_slow_time_base(per_pulse, bandwidth):
    """At 1 ms/div the output is high for the share of the time that the click rate and
    the pulse width give, behind any front end, in steady light and in light pulses.
    Bins longer than the dead time used to keep one click at most, which lost 87 % of
    them at 1 MHz, and more than half of those in bright pulses even at 1 GHz."""
    period = None if per_pulse is None else 1 / 9.7321e6
    rate = 1e7 if per_pulse is None else per_pulse / period
    mean, _, want = clicks_on_scope(
        rate, period, 22e-9, 10e-9, 8 if bandwidth > 1e8 else 3, bandwidth=bandwidth
    )
    assert mean == pytest.approx(want, rel=0.05)


def test_detections_in_one_light_pulse_make_one_click_behind_a_slow_front_end():
    """Without a dead time three detections in a light pulse are one click pulse, and in
    steady light three, however long the front end averages over them."""
    mean, _, want = clicks_on_scope(5.19e6, 1 / 1.73e6, 0.0, 1e-9, bandwidth=5e6)
    assert mean == pytest.approx(want, rel=0.1)


def test_pulses_that_run_into_one_another_keep_their_share_of_the_time():
    """At 1e8 detections per second and without a dead time the output is high for 39 %
    of the time. A bin little longer than a pulse then holds an average that swings
    over most of 0 to 1 V, and must not be cut off there."""
    mean, _, want = clicks_on_scope(1e8, None, 0.0, 5e-9, bandwidth=20e6)
    assert mean == pytest.approx(want, rel=0.02)


@pytest.mark.parametrize(
    "f, per_pulse, dead_time, pulse_width",
    [
        (7.341e6, 4.0, 1e-6, 5e-9),  # blind for 7.3 periods: every eighth pulse
        (7.341e6, 1.0, 1e-6, 5e-9),
        (0.734e6, 20.0, 10e-6, 20e-9),
    ],
)
def test_a_saturated_detector_clicks_in_step_with_the_light_pulses(
    f, per_pulse, dead_time, pulse_width
):
    """It misses the light pulses that come while it is blind, and catches the next. In
    steady light as strong it would be live for less of the time than that."""
    mean, _, want = clicks_on_scope(
        per_pulse * f, 1 / f, dead_time, pulse_width, sweeps=20
    )
    assert mean == pytest.approx(want, rel=0.12)


@pytest.mark.parametrize("rate, jitter", [(3e6, 3e-9), (3e7, 10e-9)])
def test_jitter_longer_than_the_pulse_keeps_its_share_of_the_time(rate, jitter):
    """Jitter takes clicks from bin to bin: as many come as go, also next to bins that
    hold only the average of theirs."""
    mean, _, want = clicks_on_scope(
        rate, None, 0.0, 1e-9, sweeps=12, bandwidth=5e9, timing_jitter=jitter
    )
    assert mean == pytest.approx(want, rel=0.08 if rate < 1e7 else 0.04)


def test_a_rise_time_far_longer_than_the_pulse_keeps_its_share_of_the_time():
    """It spreads each pulse over several samples, and what bins hold of their clicks'
    average with it."""
    mean, _, want = clicks_on_scope(5e6, None, 50e-9, 20e-9, rise_time=1e-6)
    assert mean == pytest.approx(want, rel=0.05)


@pytest.mark.parametrize("dead_time", [0.0, 22e-9])
def test_the_noise_of_many_clicks_reads_the_same_on_every_time_base(dead_time):
    """Behind a 1 MHz front end a bin holds many clicks. Their noise, which a dead time
    makes smaller, is that of the clicks one by one, as they come on a fast time base.
    """
    slow, fast = (
        clicks_on_scope(3e7, None, dead_time, 10e-9, bandwidth=1e6, timebase=tb)
        for tb in (1e-3, 20e-6)
    )
    assert slow[0] == pytest.approx(fast[0], rel=0.02)
    assert slow[1] == pytest.approx(fast[1], rel=0.05)


@pytest.mark.parametrize("rate, f", [(1e7, None), (1e8, None), (3 * 1.73e6, 1.73e6)])
def test_the_analyzer_counts_every_click_at_a_low_stop_frequency(rate, f):
    """The noise of the clicks far below 1/dead time: 2·w²·r/(1 + r·τ)³ V²/Hz in steady
    light, 2·w²·f·p(1 − p) in pulses that click with the chance p. With a stop of 1 MHz
    the analyzer's bins are 98 ns long, and used to hold one click each at most."""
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
    sweeps = [esa.acquire(net, np.random.default_rng(seed)) for seed in range(12)]
    here = (sweeps[0].freq > 1e5) & (sweeps[0].freq < 4e5)
    power = np.mean([10 ** (r.level[here] / 10) for r in sweeps]) * 1e-3  # W
    seen = power / esa.rbw * esa.input_impedance
    want = 2 * 10e-9**2 * rate / (1 + rate * 22e-9) ** 3
    if f:
        p = 1 - math.exp(-rate / f)
        want = 2 * 10e-9**2 * f * p * (1 - p)
    assert 10 * math.log10(seen / want) == pytest.approx(0.0, abs=0.5)


def test_bins_are_cut_only_for_clicks_and_within_a_limit():
    """The clicks of a detector need bins no longer than its dead time as far back as
    one can matter. No other detector's bins change, nor does the sample's own bin."""
    s, _ = on_scope(dict(power_dbm=-60.0), SinglePhotonDetector("SPD", dead_time=22e-9))
    osc, n, dt = s["OSC"], 20_000, 500e-9
    inputs = {"ch1": (s["SPD"], "out")}
    bins = osc._bins(inputs, n, dt)
    cut = osc._click_bins(inputs, bins, n, dt)
    assert cut.sum() == pytest.approx(dt) and cut[0] == bins[0]
    ages = np.cumsum(cut[:0:-1])  # where bins end, back from the sample
    assert np.diff(ages[ages < 2.5 * 22e-9]).max() <= 22e-9 * (1 + 1e-9)
    osc.bandwidth = 1e6
    many = osc._click_bins(inputs, osc._bins(inputs, n, dt), n, dt)
    assert ins.CLICK_GRID / 2 < many.size * n < 2 * ins.CLICK_GRID
    other = {"ch1": (Photodiode("PD"), "rf")}
    assert osc._click_bins(other, bins, n, dt) is bins


def test_the_light_is_looked_at_no_more_often_than_the_limit_allows(monkeypatch):
    """However many bins are bright, a record looks at LOOKS places at most. The bins
    that are left out are taken to be like most of the others."""
    from phoq import detectors

    monkeypatch.setattr(detectors, "LOOKS", 40_000)
    looks, real = [], ins.synthesize

    def counting(net, dets, t, *args, **kwargs):
        if kwargs.get("restart") is False:
            looks.append(t.size)
        return real(net, dets, t, *args, **kwargs)

    monkeypatch.setattr(ins, "synthesize", counting)
    f = 9.7321e6
    mean, _, want = clicks_on_scope(3 * f, 1 / f, 0.0, 1e-9, bandwidth=5e6)
    assert len(looks) == 3 and max(looks) <= 40_000
    assert mean == pytest.approx(want, rel=0.1)
