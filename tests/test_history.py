"""What lasers and generators do at random belongs to them, for all lab time: whoever
looks at a moment sees the same there. Each record used to draw a new phase and new
intensity noise, so two instruments behind one laser saw different light."""

import math
from fractions import Fraction
from functools import partial

import numpy as np
import pytest
from scipy.special import ndtri

from phoq import (
    ArbitraryWaveformGenerator,
    IntensityModulator,
    Laser,
    Oscilloscope,
    Photodiode,
    Runner,
    Setup,
    history,
)
from phoq.engine import report, synthesize, trace
from phoq.history import FINEST, SPAN, History
from phoq.labtime import LabTimes

DAY = 86_400.0
STARTS = (-3e-6, 0.37, 12_345.678, 40 * DAY)
"""Lab times at which the records of these tests start: across 0, and after weeks."""


FS = 2.0**-FINEST
"""Times closer together than that count as one [s]."""


def weights(look, monkeypatch) -> np.ndarray:
    """What the values of ``look()`` are made of: a row for each random number, a column
    for each value. They add up independent normal numbers of variance 1, so these
    weights say all about them, exactly and without statistics. Each row is a look with
    that number at 1 and all others at 0."""
    used = {}

    def one_by_one(key, k, number=None):
        which = k.astype(np.uint64) + np.uint64(key % 2**64)
        if number is None:
            used.update(dict.fromkeys(which.ravel().tolist()))
        return 1.0 * (which == np.uint64(number or 0)) * (number is not None)

    with monkeypatch.context() as patch:
        patch.setattr(history, "_normal", one_by_one)
        assert not np.any(look())  # it is made of nothing else
        rows = []
        for number in used:
            patch.setattr(history, "_normal", partial(one_by_one, number=number))
            rows.append(np.ravel(look()))
    return np.array(rows)


# ---- the random walk -----------------------------------------------------------------
@pytest.mark.parametrize("case", range(18))
def test_a_walk_goes_as_far_as_the_time_is_long(case, monkeypatch):
    """Exactly, between any two moments: of one path or of three, late by less than a
    bin or by several, in bins of 0.1 ps to 1 ms, alike or not, and when another look,
    minutes or days later, brings the rest of them."""
    rng = np.random.default_rng(case)
    bins = 10 ** rng.uniform(-13, -3)
    t = bins * (np.arange(4) if case % 2 else np.cumsum(rng.uniform(0.1, 3, 4)))
    late = bins * np.append(0, rng.integers(0, 4, 2) + 10 ** rng.uniform(-3, 0, 2))
    rows = np.subtract.outer(-late, -t)
    pause = (0.0, 100.0, 5 * DAY)[case % 3]
    looks = [(0, rows[:, :2]), (0, rows[:, 2:3]), (pause, rows[:, 3:])]
    h, start = History(case, "LD"), Fraction(rng.uniform(-40, 40) * DAY)
    w = weights(
        lambda: np.concatenate(
            [h.walk("phase", LabTimes(start + p, x)).ravel() for p, x in looks]
        ),
        monkeypatch,
    )
    at = [Fraction(p) + Fraction(x) for p, part in looks for x in part.ravel()]
    apart = np.array([[float(abs(a - b)) for a in at] for b in at])
    spread = np.sum((w[:, :, None] - w[:, None, :]) ** 2, axis=0)
    off = np.abs(spread - apart * (1 - apart / 2.0**SPAN))
    assert np.all(off <= np.where(apart < FS, FS, 1e-6 * apart))


def test_every_number_in_a_walk_is_normal():
    """So are its steps then, out to the rarest. Counting can hardly show that: sums of
    64 coin tosses made steps beyond 4σ rarer by 5 %, which takes a billion to see."""
    k = np.arange(10**6)
    z = history._normal(3, k)
    assert np.abs(z - ndtri(history._uniform(3, k))).max() < 1e-6
    far = np.array([0, 1, 2**62, 2**64 - 1], np.uint64)  # the first and last of them
    assert np.all(np.isfinite(history._normal(0, far)))


@pytest.mark.parametrize("bins", [1e-12, 1.7e-10, 1e-3])
def test_a_walks_steps_have_nothing_in_common(bins):
    """The law above holds if the numbers are independent. A million steps of a walk
    show nothing else."""
    at = (LabTimes(start, np.arange(50_000) * bins) for start in STARTS)
    steps = [np.diff(History(k, "LD").walk("phase", t)) for k, t in enumerate(at)]
    steps = np.concatenate(steps) / math.sqrt(bins)
    few = 1 / math.sqrt(steps.size)
    assert abs(steps.mean()) < 5 * few
    assert np.var(steps) == pytest.approx(1.0, abs=5 * math.sqrt(2) * few)
    assert all(abs(np.mean(steps[k:] * steps[:-k])) < 5 * few for k in (1, 2, 7))


@pytest.mark.parametrize("start", STARTS)
def test_a_walk_is_the_same_however_it_is_read(start):
    """In one look, in pieces, in any order, and counted from another start."""
    h, t = History(5, "LD"), np.arange(5000) * 1.7e-10
    whole = h.walk("phase", LabTimes(start, t))
    pieces = [h.walk("phase", LabTimes(start, p)) for p in np.split(t, (7, 9, 3000))]
    assert np.array_equal(np.concatenate(pieces), whole)
    mixed = np.random.default_rng(2).permutation(t.size)
    assert np.array_equal(h.walk("phase", LabTimes(start, t[mixed])), whole[mixed])
    moved = h.walk("phase", LabTimes(Fraction(start) - Fraction(3e-7), t + 3e-7))
    assert np.allclose(moved, whole, rtol=0, atol=1e-10)


def test_a_moment_has_one_value_whoever_looks():
    """Alone, among others 1 µs apart, or among those of a path 3 ps behind."""
    h, t = History(5, "LD"), np.arange(300) * 1e-6
    alone = np.array([h.walk("phase", LabTimes(77.7, x)) for x in t])
    for rows in (t, np.stack((t, t - 3e-12)), np.stack((t, t + 1.5e-9))):
        seen = h.walk("phase", LabTimes(77.7, rows)).reshape(-1, t.size)[0]
        assert np.allclose(seen, alone, rtol=0, atol=1e-10)


def test_a_walk_can_be_read_anywhere():
    h = History(5, "LD")
    assert h.walk("phase", 1.0).shape == () and h.walk("phase", np.zeros(0)).shape == (
        0,
    )
    assert h.walk("phase", np.zeros((2, 3, 0))).shape == (2, 3, 0)
    for far in (-1e11, -1e9, 1e9, 1e11):  # outside the 68 years it spans at a time
        near = h.walk("phase", LabTimes(far, np.arange(2000) * 1e-9))
        assert np.var(np.diff(near)) == pytest.approx(1e-9, rel=0.2)


# ---- white noise, events -------------------------------------------------------------
def test_bins_share_as_much_white_noise_as_they_overlap(monkeypatch):
    """Exactly: bins that follow one another, leave gaps, are of different widths, or
    belong to a path that is a bit late or to another instrument."""
    h, t = History(5, "LD"), np.arange(4) * 1e-10
    uneven = np.array([0.0, 0.7, 1.1, 3.1]) * 1e-10
    looks = [
        (t, 1e-10),
        (t, 0.3e-10),
        (uneven[:-1], np.diff(uneven)),
        (np.stack((t, t - 1.3e-10)), 1e-10),
        (t[:2] + 0.4e-10, 2.7e-10),
    ]
    w = weights(
        lambda: np.concatenate(
            [h.white("intensity", LabTimes(5.5, x), dt).ravel() for x, dt in looks]
        ),
        monkeypatch,
    )
    lo = np.concatenate([np.ravel(x) for x, _ in looks])
    width = np.concatenate(
        [np.broadcast_to(dt, np.shape(x)).ravel() for x, dt in looks]
    )
    hi = lo + width
    both = np.minimum.outer(hi, hi) - np.maximum.outer(lo, lo)
    want = np.clip(both, 0, None) / np.multiply.outer(width, width)
    assert np.allclose(w.T @ w, want, rtol=0, atol=1e-4 * want.max())


def test_white_noise_of_a_long_bin_is_the_mean_of_the_short_ones_in_it():
    h, t = History(5, "LD"), LabTimes(5.5, np.arange(40_000) * 1e-10)
    short = h.white("intensity", t, 1e-10).reshape(-1, 40).mean(axis=1)
    long = h.white("intensity", LabTimes(5.5, np.arange(1000) * 4e-9), 4e-9)
    assert np.allclose(short, long, rtol=0, atol=1e-5 * np.std(long))


def test_an_event_has_one_number_however_it_is_counted():
    h, k = History(5, "AWG"), np.arange(-4, 6)
    for draw in (h.uniform, h.normal):
        at_once = draw("edge", k)
        assert np.array_equal(draw("edge", k + 9, start=-9), at_once)
        assert [draw("edge", 0, start=int(n)) for n in k] == at_once.tolist()
        assert draw("edge", k, start=10**30).shape == k.shape
    u, z = h.uniform("edge", np.arange(10**5)), h.normal("edge", np.arange(10**5))
    assert np.ptp(np.histogram(u, 10, (0, 1))[0]) < 700  # 10,000 in each, ± 95
    assert np.var(z) == pytest.approx(1.0, abs=0.03) and abs(z.mean()) < 0.02


def test_seeds_parts_and_kinds_have_nothing_in_common():
    t = LabTimes(3.3, np.arange(40_000) * 1e-10)
    seen = [
        np.diff(History(seed, name).walk(what, t))
        for seed, name, what in (
            (1, "LD-1", "phase"),
            (2, "LD-1", "phase"),
            (1, "LD-2", "phase"),
            (1, "LD-1", "intensity"),
        )
    ]
    shared = np.corrcoef(seen) - np.eye(4)
    assert np.abs(shared).max() < 5 / math.sqrt(t.size)


# ---- the bench's seed ----------------------------------------------------------------
def bench(seed=None, **laser) -> Setup:
    s = Setup("seeds", seed=seed)
    osc = Oscilloscope("OSC", trigger="free", timebase=1e-8)
    s.chain(Laser("LD", mode="cw", rin_db_hz=-110.0, **laser), Photodiode("PD"), osc)
    return s


def light(s: Setup, start=0.0) -> np.ndarray:
    """The field at the photodiode over 100 ns from ``start`` on."""
    t = LabTimes(start, np.arange(1000) * 1e-10)
    return next(iter(synthesize(trace(s), [s["PD"]], t, 1e-10)[s["PD"]].values()))


def test_a_benchs_seed_fixes_its_light():
    a, b, other = light(bench(7)), light(bench(7)), light(bench(8))
    assert np.array_equal(a, b) and not np.allclose(a, other)
    assert np.array_equal(light(bench(np.int64(7))), a)


def test_without_a_seed_every_bench_and_every_run_draws_new_noise():
    s = bench()
    assert not np.allclose(light(s), light(bench()))
    first, trace_1 = light(s), s.run()["OSC"]["ch1"].data
    second, trace_2 = light(s), s.run()["OSC"]["ch1"].data
    assert not np.allclose(first, second) and not np.allclose(trace_1, trace_2)
    assert s.seed is None


def test_with_a_seed_a_run_repeats():
    s = bench(7)
    first = s.run()["OSC"]["ch1"].data
    assert np.array_equal(s.run()["OSC"]["ch1"].data, first)
    assert np.array_equal(bench().run(seed=7)["OSC"]["ch1"].data, first)
    assert not np.allclose(s.run(seed=8)["OSC"]["ch1"].data, first)
    assert np.array_equal(s.run()["OSC"]["ch1"].data, first)  # the bench's own again


def test_a_seed_given_to_a_run_fixes_the_bench_from_then_on():
    s, want = bench(7), light(bench(8))
    Runner(s)
    assert np.array_equal(light(s), light(bench(7)))
    Runner(s, seed=8)
    assert np.array_equal(light(s), want) and s.seed == 7
    s.seed = 8
    assert np.array_equal(light(s), want)


def test_a_bench_that_is_rewound_shows_the_same_light_again():
    """Without a seed too: only a new run draws new noise."""
    s = bench()
    s.run()
    seen = light(s, s.clock)
    s.clock = 5.0
    assert not np.allclose(light(s, s.clock), seen)
    s.rewind()
    assert np.array_equal(light(s, s.clock), seen)


def test_a_copy_of_the_bench_has_its_history():
    s = bench()
    assert np.array_equal(light(s.copy()), light(s))


def test_a_saved_bench_keeps_its_seed_and_not_a_drawn_one():
    for s in (bench(7), bench()):
        again = Setup.from_dict(s.to_dict())
        assert again.seed == s.seed
        assert np.array_equal(light(again), light(s)) == (s.seed is not None)


def test_a_part_on_no_bench_has_a_history_of_its_own():
    a, b = Laser(linewidth=1e6), Laser(linewidth=1e6)  # not even a name
    t = np.arange(100) * 1e-9
    assert np.array_equal(a.phase(t), a.phase(t)) and not np.allclose(
        a.phase(t), b.phase(t)
    )


# ---- what the parts draw from it -----------------------------------------------------
@pytest.mark.parametrize("linewidth", [1e3, 1e5, 1e7])
def test_any_two_looks_agree_on_a_lasers_phase(linewidth):
    """A tagger with one bin per pulse, 1 µs apart, and a scope with its fine bins."""
    ld = bench(3, linewidth=linewidth)["LD"]
    pulses = LabTimes(9.9, np.arange(200) * 1e-6)
    coarse = ld.phase(pulses)
    fine = [
        ld.phase(LabTimes(9.9, k * 1e-6 + np.arange(-3, 4) * 1e-10))[3]
        for k in range(200)
    ]
    assert np.allclose(coarse, fine, rtol=0, atol=1e-5)


def test_a_changed_setting_leaves_the_rest_of_the_history():
    """Another linewidth stretches the phase's walk and leaves the intensity noise, and
    another power leaves both."""
    s, t = bench(3, linewidth=1e6), np.arange(1000) * 1e-9
    ld = s["LD"]
    phase, noise = ld.phase(t), ld.intensity_factor(t, 1e-9)
    ld.power_dbm = -20.0
    assert np.array_equal(ld.phase(t), phase)
    ld.linewidth = 4e6
    assert np.array_equal(ld.intensity_factor(t, 1e-9), noise)
    assert np.allclose(np.diff(ld.phase(t)), 2 * np.diff(phase), rtol=0, atol=1e-6)


# ---- a generator's own clock ---------------------------------------------------------
def counting(**settings) -> ArbitraryWaveformGenerator:
    """At 1 GBd its output counts the symbols in steps of 10 mV, 0 to 999 and over."""
    fg = Setup("clock", seed=4) << ArbitraryWaveformGenerator("FG", **settings)
    return fg.set_pattern("ch1", np.arange(1000) / 100, rate=1e9)


def symbol(fg, t) -> int:
    """The symbol that ``counting`` is at."""
    return round(100 * float(fg.voltage("ch1", t)[0]))


@pytest.mark.parametrize("error", [0.0, 1.0, -30.0])
def test_a_free_running_generator_drifts_by_its_frequency_error(error):
    """At 1 GBd each ppm gains it a symbol per millisecond, over days as well."""
    fg = counting(trigger="free", freq_error=error)
    for start in (0.0, 3 * DAY):
        at = [LabTimes(start + k * Fraction(1, 1000), [0.0]) for k in range(20)]
        assert np.all(np.diff([symbol(fg, t) for t in at]) % 1000 == error % 1000)
    for fg.trigger in ("aligned", "laser"):  # on the laser's clock
        assert symbol(fg, LabTimes(Fraction(1, 200), [3e-9])) == 3


def test_a_free_running_generator_starts_once_at_random():
    """At another point of its pattern on every bench, and its two outputs together."""
    fg, starts = counting(trigger="free", ch2_shape="ramp", ch2_freq=1e6), []
    for fg.setup.seed in range(200):
        start = symbol(fg, [0.0])
        assert symbol(fg, [0.0]) == start
        phase = (fg.voltage("ch2", [0.0])[0] + 1) / 2  # a ramp takes 1000 symbols
        assert abs((1000 * phase - start + 500) % 1000 - 500) < 0.51
        starts.append(start)
    assert 430 < np.mean(starts) < 570 and np.ptp(starts) > 950


def test_the_report_warns_of_a_clock_that_never_drifts():
    s = Setup("clocks", seed=1)
    ld, im = s.add(Laser("LD-1"), IntensityModulator("IM"))
    fg = s.add(ArbitraryWaveformGenerator("FG-1", trigger="free"))
    s.chain(ld, im, Photodiode("PD"))
    told = lambda: [  # noqa: E731
        w["text"] for w in report(s)["warnings"] if "clock" in w["text"]
    ]
    assert not told()  # it drives nothing yet
    s.connect(fg.ch1, im.rf)
    assert told() == [
        "FG-1 runs free with a frequency error of 0 ppm, so its clock stands still"
        " against LD-1's. Two clocks on a bench drift apart: set its Frequency error."
    ]
    fg.freq_error = 2.0
    assert not told()
    other = s.add(ArbitraryWaveformGenerator("FG-2", trigger="free", freq_error=2.0))
    s.connect(other.ch1, s.add(Oscilloscope("OSC")).ch1)
    assert len(told()) == 2 and "error of 2 ppm" in told()[0] and "FG-2's" in told()[0]
    other.trigger, fg.freq_error, ld.mode = "laser", 0.0, "cw"
    assert len(told()) == 1 and "against FG-2's." in told()[0]
    other.ch1_shape = "dc"
    assert not told()  # CW light and a DC voltage need no clock
    ld.mode, fg.trigger = "pulsed", "aligned"
    assert not told()


def test_the_lab_offers_the_frequency_error_of_a_free_running_generator():
    fg = ArbitraryWaveformGenerator("FG")
    assert "freq_error" not in fg.ui_fields()
    fg.trigger = "free"
    assert fg.ui_fields()[:2] == ["trigger", "freq_error"]
    spec = fg.param_specs()["freq_error"].spec()
    assert (spec["label"], spec["unit"], spec["default"]) == (
        "Frequency error",
        "ppm",
        0,
    )


def test_a_part_written_for_an_earlier_phoq_says_what_to_change():
    class Old(ArbitraryWaveformGenerator):
        def start(self, rng):
            self.turn = rng.uniform()

    class OldLaser(Laser):
        def phase(self, t, rng):
            return rng.uniform() * np.ones(np.shape(t))

    with pytest.warns(UserWarning, match=r"Old\.start\(\) takes an rng.*self\.history"):
        Setup("old").add(Old("FG"))
    with pytest.warns(UserWarning, match=r"OldLaser\.phase\(\) takes an rng"):
        Setup("old").add(OldLaser("LD"))
