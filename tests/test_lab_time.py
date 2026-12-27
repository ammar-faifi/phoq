"""Whatever the lab clock says, every part and instrument reads the same. After a day
``float64`` (IEEE 754 double precision) rounds a time to the nearest 15 ps, more than a
period of a 100 GHz beat: a record counts from a start kept as a fraction instead."""

import copy
import itertools
import math
import pickle
from fractions import Fraction

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    CounterResult,
    Coupler,
    IntensityModulator,
    Laser,
    Oscilloscope,
    Photodiode,
    PhotonCounter,
    PowerMeter,
    RoomTemperatureController,
    Setup,
    SinglePhotonDetector,
    SpectrumAnalyzer,
)
from phoq import instruments as ins
from phoq.engine import synthesize, trace
from phoq.labtime import LabTimes

DAY = 100_000
"""A late lab time [s]: a whole number of periods of all that repeats on ``bench()``."""

X = np.random.default_rng(1).uniform(-2e-8, 2e-8, (3, 400))
"""Moments around the start of a record [s]."""


def bench() -> Setup:
    """1 GHz pulses of 60 ps through a pattern, beating with a laser 100 GHz away, on a
    photodiode and a single-photon detector."""
    s = Setup("late", seed=1)
    pulses = s.add(Laser("L1", rep_rate=1e9, pulse_width=60e-12, power_dbm=0.0))
    cw = s.add(Laser("L2", mode="cw", detuning=100e9, power_dbm=0.0))
    im, c = s.add(IntensityModulator("IM"), Coupler("C"))
    fg = s.add(ArbitraryWaveformGenerator("FG", rise_time=80e-12, ch2_shape="square"))
    fg.set_pattern("ch1", np.random.default_rng(2).uniform(0, im.v_pi, 640), rate=1e9)
    s.connect(pulses.out, im.p1)
    s.connect(fg.ch1, im.rf)
    s.connect(im.p2, c.a1, length=3.3)
    s.connect(cw.out, c.a2)
    s.connect(c.b1, s.add(Photodiode("PD", bandwidth=20e9)).inp)
    dim = [s.add(Attenuator(f"V{k}", attenuation_db=40.0)) for k in (1, 2)]
    spd = s.add(SinglePhotonDetector("SPD", dead_time=3e-8, timing_jitter=5e-11))
    s.connect(c.b2, dim[0].p1)
    s.connect(dim[0].p2, dim[1].p1)
    s.connect(dim[1].p2, spd.inp)
    return s


# ---- the times themselves ------------------------------------------------------------
def test_periods_keep_their_precision_at_any_time():
    """Against unrounded fractions, also for a frequency below zero (a detuning)."""
    g = np.random.default_rng(3)
    for _ in range(2000):
        start, f = Fraction(10 ** g.uniform(-3, 9)), 10 ** g.uniform(-6, 11.5)
        f, after = f * g.choice([-1, 1]), 10 ** g.uniform(-12, -4)
        n, x = LabTimes(start, after).periods(f)
        off = float((start + Fraction(after)) * Fraction(f) - n) - x * f
        assert abs(off) < 1e-15 * max(1.0, abs(after * f))
    # a whole number of them leaves nothing to round, in numpy's integers too
    assert LabTimes(np.int64(10**14), 0.0).periods(5e10) == (5 * 10**24, 0.0)


@pytest.mark.parametrize("start", [0, DAY + Fraction(1, 7)])
def test_to_other_code_they_are_an_array_of_absolute_times(start):
    t = LabTimes(start, X)
    a = np.asarray(t)
    assert type(a) is np.ndarray and np.array_equal(a, float(start) + X)
    for do in (
        lambda t: np.sin(2 * np.pi * 1e9 * t), lambda t: t % 1e-9, lambda t: t / 3,
        lambda t: 5 - t, lambda t: -t, lambda t: t > start, lambda t: np.floor(t * 1e9),
        lambda t: np.where(t > start, t, 0.0), lambda t: np.interp(t, [0, 2e5], [0, 1]),
        lambda t: np.searchsorted([0.0, start], t), lambda t: np.zeros_like(t),
        lambda t: np.diff(t), lambda t: np.concatenate((t, t)), lambda t: t.max(),
        lambda t: t.ravel(), lambda t: np.multiply.outer(t, [1, 2]), lambda t: t[1, 2],
        lambda t: next(iter(t)), lambda t: t.shape, lambda t: np.ndim(t), len,
        lambda t: np.add(X, t, out=np.empty(X.shape)),
    ):  # fmt: skip
        got, want = do(t), do(a)
        assert type(got) is type(want) and np.array_equal(got, want)


def test_moving_them_and_taking_differences_keeps_the_precision():
    start = Fraction(DAY) + Fraction(1, 3)
    t = LabTimes(start, X)
    for moved, after in ((t + 1e-9, X + 1e-9), (X + t, X + X), (t - X, X - X)):
        assert moved.start == start and np.array_equal(moved.after, after)
    kept = t
    t += 1e-9
    assert np.array_equal(t.after, X + 1e-9) and np.array_equal(kept.after, X)
    assert np.array_equal(kept[1:, ::2].after, X[1:, ::2])
    other = LabTimes(start - Fraction(1, 2**40), X[0])
    assert np.array_equal(kept - other, X + 2.0**-40 - X[0])
    assert np.array_equal(kept.since(DAY + 0.25), X + float(Fraction(1, 12)))
    for twin in (copy.deepcopy(kept), pickle.loads(pickle.dumps(kept))):
        assert twin.start == start and np.array_equal(twin.after, X)


# ---- the parts -----------------------------------------------------------------------
def generators():
    """One of each shape and time base, with ideal and with slow, jittering edges."""
    specs = ArbitraryWaveformGenerator.param_specs()
    for shape, trigger, edges in itertools.product(
        specs["ch1_shape"].choices, specs["trigger"].choices, (0.0, 4e-11)
    ):
        fg = ArbitraryWaveformGenerator(trigger=trigger, rise_time=edges, jitter=edges)
        fg.set_pattern("ch1", np.random.default_rng(5).normal(size=997), rate=5e9)
        fg.set(ch1_shape=shape, ch1_duty=0.3, ch1_phase=77.0, ch1_delay=3e-11)
        fg.start(np.random.default_rng(6))
        yield fg


def lasers():
    for mode in Laser.param_specs()["mode"].choices:
        yield Laser(mode=mode, rep_rate=5e9, pulse_width=40e-12, detuning=-100e9)


def test_a_part_reads_a_day_later_as_at_the_clocks_zero():
    """To the last bit, since a day is a whole number of periods. An edge of a generator
    has a time error of its own, so those of other edges are left out here."""
    late = LabTimes(DAY, X)
    for fg in generators():
        fg.jitter = 0.0
        now, then = fg.voltage("ch1", X, X), fg.voltage("ch1", late, late)
        if fg.ch1_shape == "pattern":  # 997 symbols do not fit a day
            at = LabTimes(997 * 10**11 / Fraction(5 * 10**9), X)
            then = fg.voltage("ch1", at, at)
        assert np.array_equal(now, then)
    for ld in lasers():
        for dt in (3e-12, np.linspace(1e-12, 9e-12, X.shape[1])):
            assert np.array_equal(ld.envelope(X, dt), ld.envelope(late, dt))
        now, then = (ld.phase(t, np.random.default_rng(7)) for t in (X, late))
        assert np.array_equal(now, then)


@pytest.mark.parametrize("start", [0, DAY + Fraction(1, 7), 10**9])
def test_a_moment_is_the_same_whichever_start_it_is_counted_from(start):
    """The pulse, symbol and edge numbers come out alike, and with them each edge's own
    time error, so two records see one bench. Moving X by 2⁻³⁰ s rounds it by 2·10⁻²⁴ s
    at most."""
    one = LabTimes(start, X)
    two = LabTimes(Fraction(start) - Fraction(1, 2**30), X + 2.0**-30)
    for fg in generators():
        a, b = fg.voltage("ch1", one, one), fg.voltage("ch1", two, two)
        assert np.ptp(a) > 0 or fg.ch1_shape == "dc"
        # a symbol of an ideal pattern or wave may change right at one of the moments
        assert np.mean(np.abs(a - b) > 1e-5) < 2e-3
    for ld in lasers():
        a, b = ld.envelope(one, 3e-12), ld.envelope(two, 3e-12)
        assert np.allclose(a, b, rtol=0, atol=1e-6 * math.sqrt(ld.peak_power))
        a, b = (ld.phase(t, np.random.default_rng(7)) for t in (one, two))
        ld.linewidth = 0.0
        a, b = (ld.phase(t, np.random.default_rng(7)) for t in (one, two))
        assert np.allclose(np.exp(1j * (a - b)), 1.0, rtol=0, atol=1e-6)


def test_a_part_of_ones_own_gets_absolute_times():
    """Rounded to ``float64``, whatever its code does with them."""
    asked = []

    class Own(ArbitraryWaveformGenerator):
        def voltage(self, channel, t_mod, t_emit=None):
            asked.append(np.asarray(t_mod))
            return 2.0 + np.sin(2 * np.pi * 1e3 * t_mod)

        def is_static(self, channel):
            return False

    s, im = Setup("own"), IntensityModulator("IM")
    s.chain(Laser("LD", mode="cw"), im, Photodiode("PD"))
    s.connect(s.add(Own("FG")).ch1, im.rf)
    t = np.arange(100) * 1e-5
    fields = [
        synthesize(trace(s), [s["PD"]], at, 1e-9, np.random.default_rng(1))[s["PD"]]
        for at in (t, LabTimes(DAY, t))
    ]
    now, then = (np.abs(f[1550e-9]) ** 2 for f in fields)
    assert np.ptp(now) > 0.1 * now.max() and np.allclose(now, then, rtol=1e-6)
    assert np.allclose(asked[1] - asked[0], DAY, rtol=0, atol=2e-11)


# ---- the engine and the instruments --------------------------------------------------
def test_a_bench_shines_a_day_later_as_at_the_clocks_zero():
    s, t = bench(), np.arange(2000) * 3e-12
    seen = []
    for at in (t, LabTimes(0, t), LabTimes(DAY, t)):
        rng, carry = np.random.default_rng(1), {}
        fields = [
            synthesize(trace(s), [s["PD"]], part, 3e-12, rng, carry=carry)[s["PD"]]
            for part in (at[:900], at[900:])
        ]
        seen.append(np.concatenate([f[1550e-9] for f in fields]))
    power = np.abs(seen[0]) ** 2
    turns = np.exp(-2j * np.pi * 100e9 * t)
    assert abs(np.mean(power * turns)) > 0.05 * power.mean()  # the beat is there
    assert np.array_equal(seen[0], seen[1]) and np.array_equal(seen[0], seen[2])


def test_a_room_swings_a_day_later_as_at_the_clocks_zero():
    s = Setup("room")
    ld, a, b = s.add(Laser("LD", mode="cw"), Coupler("A"), Coupler("B"))
    pd = s.add(Photodiode("PD"))
    s.connect(ld.out, a.a1)
    s.connect(a.b1, b.a1, length=1.0)
    s.connect(a.b2, b.a2, length=11.0)
    s.connect(b.b1, pd.inp)
    room = s.add(RoomTemperatureController(time_lapse=1e3))
    fg = s.add(ArbitraryWaveformGenerator(ch1_shape="sine", ch1_freq=0.5, ch1_vpp=0.02))
    s.connect(fg.ch1, room.mod)
    t, seen = np.arange(500) * 1e-5, []
    for s.clock in (0.0, float(DAY)):
        rng = np.random.default_rng(1)
        fields = synthesize(trace(s), [pd], LabTimes(s.clock, t), 1e-9, rng)[pd]
        seen.append(np.abs(fields[1550e-9]) ** 2)
    assert np.ptp(seen[0]) > 0.3 * seen[0].max()
    assert np.allclose(*seen, rtol=0, atol=1e-6 * seen[0].max())


def test_a_power_meter_reads_a_day_later_as_at_the_clocks_zero():
    s = bench()
    s.disconnect(s["PD"].inp)
    fiber = next(p for p in s["C"].ports.values() if p.name == "b1").peer.component
    s.connect(fiber.b, s.add(PowerMeter("M")).inp)
    s.averaging_time, seen = 0.01, []
    for s.clock in (0.0, float(DAY)):
        s.changes += 1  # both start afresh, with the same looks
        seen.append(sum(trace(s).mean_powers(s["M"]).values()))
    assert seen[0] > 0 and seen[0] == seen[1]


@pytest.mark.parametrize("oversample, chunk", [(1, 10**6), (1, 7_000), (8, 10**6)])
def test_a_time_tagger_reads_a_day_later_as_at_the_clocks_zero(oversample, chunk):
    """Its clicks, and its time stamps counted from the record's start, also in chunks
    and in the next record."""
    s = bench()
    tagger = s.add(PhotonCounter("T", slots=30_000, oversample=oversample, chunk=chunk))
    tagger.sync_source, tagger.ch1_delay = "L1", 2e-10
    s.connect(s["SPD"].out, tagger.ch1)
    seen = []
    for day in (0, DAY):
        rng, net = np.random.default_rng(4), trace(s)
        runs = [tagger.acquire(net, rng, start=day * 10**9), tagger.acquire(net, rng)]
        assert [r.start for r in runs] == [day * 10**9, day * 10**9 + 30_000]
        seen.append([r.timestamps("ch1", since=day) for r in runs])
        assert np.array_equal(runs[1].events(day)["t"], np.sort(seen[-1][1]))
    for now, then in zip(*seen):
        assert now.size > 100 and np.array_equal(now, then)


def test_time_stamps_count_from_any_time():
    clicks = np.zeros(1000, dtype=bool)
    clicks[[0, 17, 999]] = True
    rate, first = 312.5e6 * (1 + 23.4e-6), 31_250_000_000_123
    r = CounterResult("T", rate, 1000, {"ch1": clicks}, {"ch1": "SPD"}, start=first)
    exact = [(first + k) / Fraction(rate) for k in (0, 17, 999)]
    assert r.timestamps("ch1").tolist() == [float(t) for t in exact]
    for since in (r.t0, r.t0 - 1e-3, 1e5):
        want = [float(t - Fraction(since)) for t in exact]
        got = r.timestamps("ch1", since)
        assert np.allclose(got, want, rtol=1e-15, atol=1e-25)


def start_at(monkeypatch, day) -> None:
    """The scope's and the analyzer's records start ``day`` seconds later."""
    real = ins._start
    late = lambda rng, period=None: LabTimes(day, real(rng, period))  # noqa: E731
    monkeypatch.setattr(ins, "_start", late)


@pytest.mark.parametrize(
    "trigger, timebase, h_position",
    [
        ("sync", 2e-10, 0.0),
        ("free", 1e-8, 3e-8),
        ("edge", 1e-8, 0.0),
        ("edge", 1e-7, 1e-4),
    ],
)
@pytest.mark.parametrize("clicks", [False, True])
def test_a_scope_shows_a_day_later_what_it_shows_at_the_clocks_zero(
    trigger, timebase, h_position, clicks, monkeypatch
):
    """Also when it searches on for its edge, when the record is far from it, and when a
    long record of clicks is simulated in pieces."""
    monkeypatch.setattr(ins, "PIECE", 5_000)
    s = bench()
    osc = s.add(Oscilloscope("OSC", trigger=trigger, timebase=timebase))
    osc.set(h_position=h_position, bandwidth=30e9, sample_rate=50e9)
    osc.set(trigger_source="ch3", trigger_level=0.3) if trigger == "edge" else None
    s.connect(s["PD"].rf, osc.ch1)
    s.connect(s["FG"].ch2, osc.ch3)
    if clicks:
        s.connect(s["SPD"].out, osc.ch2)
    seen = []
    for day in (None, 0, DAY):
        with monkeypatch.context() as patch:
            if day is not None:
                start_at(patch, day)
            seen.append(osc.acquire(trace(s), np.random.default_rng(2)))
    first, *others = seen
    assert first.triggered == (trigger != "free") and np.ptp(first["ch1"].data) > 0
    for other in others:
        assert np.array_equal(first.t, other.t)
        for ch in ("ch1", "ch3") + (("ch2",) if clicks else ()):
            assert np.array_equal(first[ch].data, other[ch].data)


@pytest.mark.parametrize("source", ["PD.rf", "SPD.out", "FG.ch2"])
def test_an_analyzer_shows_a_day_later_what_it_shows_at_the_clocks_zero(
    source, monkeypatch
):
    s = bench()
    esa = s.add(SpectrumAnalyzer("ESA", stop_freq=2e9, rbw=5e6))
    s.connect(s[source], esa.inp)
    seen = []
    for day in (None, 0, DAY):
        with monkeypatch.context() as patch:
            if day is not None:
                start_at(patch, day)
            seen.append(esa.acquire(trace(s), np.random.default_rng(2)).level)
    assert np.ptp(seen[0]) > 10
    assert np.array_equal(seen[0], seen[1]) and np.array_equal(seen[0], seen[2])
