"""COW with a vacuum decoy sequence (examples/cow_vacuum): the paper's arithmetic
against first principles and its figures, the calibrated hardware, counted gains against
the theory, what wrong settings do to the bound, and the two parties sifting over the
classical channel."""

import math
import warnings
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from scipy.optimize import minimize_scalar

from phoq.engine import trace
from phoq.modulators import PhaseModulator
from phoq.parties import Experiment, load_protocol
from phoq.runner import Runner

cv = load_protocol(Path(__file__).resolve().parents[1] / "examples" / "cow_vacuum")
bound = cv.bound

BENCH = dict(distance=5e3, mu=7.21e-4, t_b=0.29)
"""The README's bench: the μ and the tap ``COWParams()`` picks over its 5 km (``mu = 0``
and ``t_b = 0``, see ``test_t_b_zero_takes_best_tap``), held fixed, so that a bench
with one field changed keeps them."""


def bench(**fields):
    """``COWParams`` on the README's bench, with ``fields`` changed."""
    return cv.COWParams(**(BENCH | fields))


# enough counts on every gain within a few blocks, which a hold-off would cap
BRIGHT = bench(mu=0.5, dead_time=0.0)
# the detectors of the paper's simulation: η_d, p_d = 10⁻⁸ per window, no hold-off
PAPER_DETECTORS = dict(
    efficiency=0.8, dark_count_rate=10.0, dead_time=0.0, timing_jitter=0.0
)
ID281 = dict(detector="idq/id281-standard-1550", dead_time=30e-9)
"""IDQ's SNSPD at its 50 % recovery time, a bench with key."""
POINTS = [
    (0.02, 0.8, 0.5, 1e-8),
    (0.2, 0.25, 0.3, 1e-6),
    (0.5, 0.05, 0.7, 1e-5),
    (1.0, 0.5, 0.5, 1e-3),
]


# ---- the paper's arithmetic ----------------------------------------------------------
def no_click(a, b, mode, kappa, p_d):
    """⟨a| (1 − p_d) :e^{−κ n}: |b⟩ / ⟨a|b⟩ for coherent pairs and the mode
    mode·(a₁, a₂)."""
    return (1 - p_d) * np.exp(-kappa * np.conj(np.dot(mode, a)) * np.dot(mode, b))


def element(a, b, eta, t_b, p_d, port):
    """⟨a|M†M|b⟩ from first principles: D_T quiet in both windows, the other monitoring
    detector quiet, D_M``port`` clicking."""
    a, b = np.asarray(a, dtype=complex), np.asarray(b, dtype=complex)
    overlap = np.exp(-(abs(a) ** 2).sum() / 2 - (abs(b) ** 2).sum() / 2 + np.vdot(a, b))
    tau, rho = t_b * eta, (1 - t_b) * eta
    plus, minus = np.array([1, 1]) / math.sqrt(2), np.array([1, -1]) / math.sqrt(2)
    click, quiet = (plus, minus) if port == 0 else (minus, plus)
    data = no_click(a, b, [1, 0], tau, p_d) * no_click(a, b, [0, 1], tau, p_d)
    return (
        overlap
        * data
        * no_click(a, b, quiet, rho, p_d)
        * (1 - no_click(a, b, click, rho, p_d))
    ).real


def x_basis_gain(sign, mu, eta, t_b, p_d, port):
    """Q_0x (sign +1) or Q_1x (sign −1) at a monitoring detector, from the coherent
    pairs |0,α⟩ and |α,0⟩."""
    al = math.sqrt(mu)
    pairs = (((0, al), 1), ((al, 0), sign))
    norm = bound.normalization(mu)[0 if sign > 0 else 1]
    return (
        sum(
            sa * sb * element(a, b, eta, t_b, p_d, port)
            for a, sa in pairs
            for b, sb in pairs
        )
        / norm
    )


@pytest.mark.parametrize("mu, eta, t_b, p_d", POINTS)
def test_appendix_a_matches_first_principles(mu, eta, t_b, p_d):
    al = math.sqrt(mu)
    g = bound.paper_model(mu, eta, t_b, p_d)[0]
    for port in (0, 1):
        want = {
            "q0a": ((0, al), (0, al)),
            "qa0": ((al, 0), (al, 0)),
            "qaa": ((al, al), (al, al)),
            "q00": ((0, 0), (0, 0)),
        }
        for name, (a, b) in want.items():
            assert getattr(g, name)[port] == pytest.approx(
                element(a, b, eta, t_b, p_d, port), rel=1e-10
            )
    closed = bound.nonclassical_gains(mu, eta, t_b, p_d)
    np_, nm = bound.normalization(mu)
    for port in (0, 1):
        q0x = x_basis_gain(+1, mu, eta, t_b, p_d, port)
        q1x = x_basis_gain(-1, mu, eta, t_b, p_d, port)
        assert closed[port] == pytest.approx(q0x, rel=1e-10)
        # the relation behind Eq. (5), from Eq. (3)
        assert np_ * q0x + nm * q1x == pytest.approx(
            2 * (g.q0a[port] + g.qa0[port]), rel=1e-10
        )


@pytest.mark.parametrize("mu", [1e-3, 0.02, 0.2, 0.5, 1.0])
@pytest.mark.parametrize("eta", [0.01, 0.1, 0.8])
@pytest.mark.parametrize("t_b", [0.2, 0.5, 0.8])
@pytest.mark.parametrize("p_d", [1e-8, 1e-5])
def test_the_bound_brackets_the_true_gains(mu, eta, t_b, p_d):
    g = bound.paper_model(mu, eta, t_b, p_d)[0]
    upper, lower = bound.nonclassical_bounds(mu, g)
    m0, m1 = bound.nonclassical_gains(mu, eta, t_b, p_d)
    assert m1 <= upper and m0 >= lower
    assert bound.true_phase_error(mu, eta, t_b, p_d) <= bound.phase_error(mu, g)
    assert sum(bound.terms(mu, g).values()) == pytest.approx(bound.phase_error(mu, g))


def test_the_bound_stands_far_above_the_true_error():
    g = bound.paper_model(0.02, 0.8)[0]
    assert bound.true_phase_error(0.02, 0.8) == pytest.approx(0.0030, abs=1e-4)
    assert bound.phase_error(0.02, g) == pytest.approx(0.169, abs=1e-3)


def eta_at(km, eta_d=0.8):
    return eta_d * 10 ** (-0.02 * km)


def test_the_papers_phase_error_curve():
    """Fig. 3, active basis choice, e_a = 2 %, read off its axis."""
    for km, read in ((0, 0.17), (100, 0.24)):
        o = bound.optimum(eta_at(km), e_a=0.02, active=True)
        assert o["E_p"] == pytest.approx(read, abs=0.01)


def test_the_papers_key_rate_scales_as_eta_squared():
    """ "The key rate scales linearly with 0.005η²" at e_a = 0."""
    for km in (0, 25):
        o = bound.optimum(eta_at(km))
        assert o["R"] / eta_at(km) ** 2 == pytest.approx(0.005, abs=4e-4)
        assert o["t_b"] == pytest.approx(0.5, abs=0.05)


@pytest.mark.parametrize(
    "p_d, eta_d, e_a, active, read",
    [
        (1e-8, 0.8, 0.05, False, 68),  # Fig. 2
        (1e-8, 0.8, 0.02, False, 90),  # Fig. 3
        (1e-8, 0.8, 0.02, True, 102),  # Fig. 3
        (1e-7, 0.99, 0.01, False, 76),  # Fig. 5
        (1e-7, 0.99, 0.01, True, 88),  # Fig. 5
    ],
)
def test_the_papers_curves_end_where_it_shows(p_d, eta_d, e_a, active, read):
    """The distance where the rate falls off the figures' axis, 10⁻⁸."""
    a, b = 30.0, 130.0
    while b - a > 0.25:
        km = (a + b) / 2
        rate = bound.optimum(eta_at(km, eta_d), p_d, e_a, active)["R"]
        a, b = (km, b) if rate > 1e-8 else (a, km)
    assert a == pytest.approx(read, abs=2.5)


# ---- the hardware --------------------------------------------------------------------
def test_hardware_is_calibrated():
    p = bench()
    setup = cv.build(p)
    assert cv.pulse_photons(setup, p) == pytest.approx(p.mu, rel=1e-9)
    assert 0.0 < setup["ALICE-VOA"].attenuation_db < 80.0
    for name in ("DT", "DM0", "DM1"):
        spd = setup[name]  # the preset's PDE and dark counts, the hold-off set here
        assert spd.efficiency_at(p.wavelength) == pytest.approx(0.25)
        assert (spd.dark_count_rate, spd.dead_time) == (250.0, 40e-6)
    arms = cv.common.arms
    short, long_ = arms(setup)
    # the tagger: two bins per slot of a default block, each one symbol of the modulator
    tagger = setup["TAGGER"]
    assert (tagger.slots, tagger.bin_rate) == (2 * 1_000_000, 2 * p.rate)
    # the DLI: one slot, balanced by BOB-VOA, the delay line within its travel
    assert long_.delay - short.delay == pytest.approx(p.slot, abs=1e-15)
    assert setup["BOB-ODL"].setting == pytest.approx(124e-12, abs=1e-12)
    assert abs(long_.amp) == pytest.approx(abs(short.amp), rel=1e-9)
    a, b = (cv.common.static_amplitude(q) for q in (short, long_))
    assert abs(np.angle(a / b)) < 1e-9  # a pair's pulses add on D_M0
    th = cv.theory(setup, p)
    assert th["ports"][0].cross > 0 > th["ports"][1].cross
    net, src = trace(setup), setup["ALICE-LD"]
    dt, dm0 = (min(net.delays(setup[d], src)) for d in ("DT", "DM0"))
    # slot j is pulse j
    assert dt + setup["TAGGER"].ch1_delay == pytest.approx(dm0, abs=1e-15)


@pytest.mark.parametrize("rate", [434e6, 2e9])
def test_a_slot_beyond_the_delay_lines_travel_is_refused(rate):
    with pytest.raises(ValueError, match="BOB-ODL"):
        cv.build(bench(rate=rate))


def test_the_four_states():
    kind = np.array([cv.BIT0, cv.BIT1, cv.DECOY1, cv.DECOY2])
    occ = cv.occupied(kind)
    assert occ.tolist() == [0, 1, 1, 0, 1, 1, 0, 0]  # bit 0: |0⟩|α⟩, as the paper
    assert cv.carving(occ)[:4].tolist() == [0, 0, 1, 0]
    assert cv.params.probabilities == pytest.approx((0.25, 0.25, 0.25, 0.25))
    p = bench(decoy1=0.1, decoy2=0.2)
    assert p.probabilities == pytest.approx((0.35, 0.35, 0.1, 0.2))
    drawn = np.bincount(cv.draw(np.random.default_rng(0), 100_000, p), minlength=4)
    assert drawn / 100_000 == pytest.approx(p.probabilities, abs=0.01)


def clicks_of(pairs, dt=(), dm0=(), dm1=()):
    """Bob's reading of a block with clicks in the given slots."""
    out = {ch: np.zeros(2 * pairs, dtype=bool) for ch in (cv.DT, cv.DM0, cv.DM1)}
    for ch, slots in ((cv.DT, dt), (cv.DM0, dm0), (cv.DM1, dm1)):
        out[ch][np.array(slots, dtype=int)] = True
    return out


def test_time_stamps_fold_onto_the_slots():
    """A pulse fills the first half of its slot, from a quarter slot before its center
    to a quarter after; the slot runs on to the next pulse's half. Stamps outside the
    block are dropped."""
    tau, start = 1e-9, 3.7e-6  # where Bob's clock puts the center of the first pulse

    def read(offset, window=True):
        """One stamp ``offset`` slots after the first pulse's center."""
        t = np.array([start + offset * tau])
        return cv.slot_clicks(t, start, 4, tau, window).tolist()

    first, second = [True, False, False, False], [False, True, False, False]
    assert read(-0.24) == read(0.24) == first
    assert read(0.26) == read(0.74) == [False] * 4
    assert read(0.26, False) == read(0.74, False) == first
    assert read(0.76) == read(1.0) == second
    assert read(-0.26, False) == read(3.76) == [False] * 4


def test_a_second_run_on_one_setup_reads_its_clicks():
    """The tagger's clock runs on from one run to the next. Each run's session starts
    where it stands, so a second run on the same setup reads as many clicks."""
    setup = cv.build(BRIGHT, 40_000)
    first, second = (cv.run(BRIGHT, blocks=1, seed=s, setup=setup) for s in (1, 2))
    assert first.tally.detected > 200
    assert second.tally.detected == pytest.approx(first.tally.detected, rel=0.2)


def test_one_event_per_pair():
    rng = np.random.default_rng(1)
    # pair 0: the second slot on D_T; pair 1: the first; pairs 2, 3: the monitoring
    # detectors in the pair's second slot; pair 4: D_M0 in its first slot, which is not
    # used; pair 5: nothing
    clicks = clicks_of(6, dt=(1, 2), dm0=(5, 8), dm1=(7,))
    event, multi = cv.events(clicks, rng)
    assert event.tolist() == [cv.T0, cv.T1, cv.M0, cv.M1, cv.NONE, cv.NONE]
    assert multi == 0
    idx, bits, mon, det = cv.announcements(event)
    assert idx.tolist() == [0, 1] and bits.tolist() == [0, 1]
    assert mon.tolist() == [2, 3] and det.tolist() == [0, 1]
    kind = np.array([0, 1, 2, 3, 0, 0])
    table = cv.monitor_table(kind, mon, det)
    assert table[cv.DECOY1].tolist() == [1, 0, 1, 1]
    assert table[cv.DECOY2].tolist() == [0, 1, 1, 1]
    assert table[cv.BIT0].tolist() == [0, 0, 3, 3]
    # pairs Bob announced as dropped leave the pairs kept, not the pairs sent
    dropped = np.array([False] * 4 + [True] * 2)
    assert cv.monitor_table(kind, mon, det, dropped)[cv.BIT0].tolist() == [0, 0, 3, 1]


def test_boundary_clicks_stay_away_from_the_key():
    # D_T in pair 2. On D_M0, in first slots: pair 0 (a block's first, whose earlier pulse
    # came in the block before), pair 2 (its own data-line event), pair 3 (the pair before
    # has one) and pair 5; on D_M1: pair 6. A second slot, pair 4's, is an event instead.
    clicks = clicks_of(7, dt=(5,), dm0=(0, 4, 6, 9, 10), dm1=(12,))
    event, _ = cv.events(clicks, np.random.default_rng(1))
    assert event.tolist() == [cv.NONE, cv.NONE, cv.T0, cv.NONE, cv.M0, cv.NONE, cv.NONE]
    at_m0, at_m1 = cv.boundary_clicks(clicks, event)
    assert at_m0.tolist() == [5] and at_m1.tolist() == [6]
    # Alice counts those where both pulses were sent. Pair 5 is |α,α⟩, so both meet at its
    # two boundaries; as |0,0⟩ it leaves both with one pulse; as a bit 0, only the later
    kind = np.array([0, 0, 0, 0, cv.BIT0, cv.DECOY1, cv.BIT1])
    assert cv.boundary_counts(kind, at_m0, at_m1).tolist() == [1, 1]
    kind[5] = cv.DECOY2
    assert cv.boundary_counts(kind, at_m0, at_m1).tolist() == [0, 0]
    kind[5] = cv.BIT0
    assert cv.boundary_counts(kind, at_m0, at_m1).tolist() == [0, 1]


def test_the_click_window_reads_half_of_each_slot():
    # stamps in the other half of pair 0's first slot and of pair 1's second, on D_T,
    # and of pair 2's second on D_M0
    tau, start = 1e-9, 3.7e-6
    stamps = {
        cv.DT: start + tau * np.array([0.3, 3.7]),
        cv.DM0: start + tau * np.array([5.5]),
        cv.DM1: np.array([]),
    }

    def clicked(window):
        return {
            ch: cv.slot_clicks(t, start, 6, tau, window) for ch, t in stamps.items()
        }

    rng = np.random.default_rng(1)
    assert cv.events(clicked(True), rng)[0].tolist() == [cv.NONE] * 3
    event, multi = cv.events(clicked(False), rng)
    assert event.tolist() == [cv.T1, cv.T0, cv.M0] and multi == 0


def test_several_clicks_give_one_at_random():
    n = 20_000
    second = 2 * np.arange(n) + 1
    event, multi = cv.events(
        clicks_of(n, dt=second, dm0=second), np.random.default_rng(2)
    )
    assert multi == n
    assert set(event.tolist()) == {cv.T0, cv.M0}
    assert np.mean(event == cv.T0) == pytest.approx(0.5, abs=0.02)
    # the theory's rule is the same one
    assert cv.one_event([1.0, 0.0, 1.0, 0.0]) == [0.5, 0.0, 0.5, 0.0]
    assert sum(cv.one_event([0.3, 0.2, 0.1, 0.4])) == pytest.approx(
        1 - 0.7 * 0.8 * 0.9 * 0.6
    )


class Stamps:
    """A tagger's batch as Bob reads it: when its record starts, how long it lasts and
    each channel's stamps."""

    def __init__(self, slots, tau, first=0, **stamps):
        self.t0, self.duration = first * tau, slots * tau
        """One block [s], from slot ``first`` on."""

        self.stamps = stamps
        """Time stamps [s] per channel, slot n's pulse centered on n·τ from t0 on."""

    def timestamps(self, ch, since=0.0):
        return np.asarray(self.stamps.get(ch, ()), dtype=float) + (self.t0 - since)


def test_all_open_drops_the_pairs_a_blind_detector_would_miss():
    """A hold-off of three slots, which Bob takes as two pairs after a click's own, and
    hand-placed clicks. Under all_open every click, read or not, drops those pairs, one
    more after D_T, on all three detectors and into the next block. Bob announces them,
    and Alice's gains divide by the pairs left."""
    tau = 1e-9
    p = bench(dead_time=3 * tau, all_open=True)
    assert cv.veto_pairs(p) == (3, 2)
    # D_M0 in slot 3, pair 1's monitoring window; D_T in slot 4, pair 2's T_1, after it;
    # D_T in slot 12, pair 6's T_1, alone; D_M1 in the dark half of slot 21, outside the
    # click window; D_T in slot 23, pair 11's T_0, after it; D_T in slot 39, pair 19's
    # T_0, the block's last
    stamps = Stamps(
        40,
        tau,
        **{
            cv.DT: tau * np.array([4.0, 12.0, 23.0, 39.0]),
            cv.DM0: [3 * tau],
            cv.DM1: [21.5 * tau],
        },
    )
    open_ = (0, 0)  # his last record ended at pair 0, with every detector open
    blind, seen = cv.blind_pairs(stamps, p, open_)
    assert np.flatnonzero(blind).tolist() == [2, 3, 4, 5, 7, 8, 9, 11, 12, 13, 14]
    assert seen == (20, 23)  # the last click's pairs run on into the next block
    clicked = {
        ch: cv.slot_clicks(stamps.timestamps(ch), 0.0, 40, tau)
        for ch in (cv.DT, cv.DM0, cv.DM1)
    }

    def found(event):
        return {k: e for k, e in enumerate(event.tolist()) if e != cv.NONE}

    rng = np.random.default_rng(1)
    # a T_1 blinds D_T for its pair's second slot, yet the pair began open and stays
    kept = found(cv.events(cv.without(clicked, blind), rng)[0])
    assert kept == {1: cv.M0, 6: cv.T1, 19: cv.T0}
    assert found(cv.events(clicked, rng)[0]) == kept | {2: cv.T1, 11: cv.T0}
    # Bob announces the runs, and Alice's table divides by the pairs left
    spans = cv.spans_of(blind)
    assert spans.tolist() == [[2, 6], [7, 10], [11, 15]]
    assert np.array_equal(cv.flags_of(spans, 20), blind)
    table = cv.monitor_table(np.zeros(20, dtype=np.int8), [], [], blind)
    assert table[cv.BIT0, 2:].tolist() == [20, 9]
    # a monitoring click at the boundary after a bit depends on that bit, and leaves
    # what Bob announces as it was: the bit's own click already drops those pairs
    after_bit = Stamps(40, tau, **{cv.DT: [12 * tau], cv.DM0: [14 * tau]})
    alone = Stamps(40, tau, **{cv.DT: [12 * tau]})
    for told in (after_bit, alone):
        flags = cv.blind_pairs(told, p, open_)[0]
        assert cv.spans_of(flags).tolist() == [[7, 10]]
    # the next block begins with the pairs that last click drops; a session, and a block
    # after a gap, with the most that a click can drop, since Bob has not seen one
    after_monitor = (20, 22)
    for first, before, dropped in (
        (40, seen, [0, 1, 2]),
        (40, after_monitor, [0, 1]),
        (40, (20, 0), []),
        (120, (20, 0), [0, 1, 2]),
        (0, None, [0, 1, 2]),
    ):
        flags, now = cv.blind_pairs(Stamps(40, tau, first), p, before)
        assert np.flatnonzero(flags).tolist() == dropped
        assert now[0] == first // 2 + 20
    # off, or with no hold-off, nothing is dropped
    for q in (
        bench(dead_time=3 * tau),
        bench(dead_time=0.0, all_open=True),
    ):
        assert cv.veto_pairs(q) == (0, 0)
        flags, carried = cv.blind_pairs(stamps, q, seen)
        assert flags.size == 20 and not flags.any() and carried == seen
        assert cv.spans_of(flags).size == 0
    assert cv.without(clicked, np.zeros(20, dtype=bool)) is clicked


# ---- counted against expected --------------------------------------------------------
def assert_gains_match(tally, expected, sigmas=4.0):
    for s, want in zip(cv.STATES, expected):
        kept = tally.monitor[s, 3]
        for d in (0, 1):
            n, mean = tally.monitor[s, d], kept * want[d]
            assert abs(n - mean) <= sigmas * math.sqrt(mean) + 1, (s, d, n, mean)


def test_reference_run_matches_theory():
    res = cv.run(BRIGHT, blocks=16, seed=3)
    t, e = res.tally, res.expected
    assert_gains_match(t, e["gains"])
    assert t.q == pytest.approx(e["Q"], rel=0.02)
    assert res.alice_key.size == res.bob_key.size == t.sifted
    assert res.e_b == pytest.approx(e["E_b"], abs=6e-4)
    assert t.multi > 0  # at this μ the rule is at work
    assert t.phase_error(0.5) == pytest.approx(
        e["E_p^u"], abs=4 * t.counting_error(0.5)
    )
    assert t.visibility == pytest.approx(e["V"], abs=0.005)
    # healthy, the boundaries read what the pairs read, from as many clicks but those
    # beside a data-line event, which Bob leaves out: 6 % of them at this μ
    assert e["V at boundaries"] == pytest.approx(e["V"], abs=2e-3)
    assert t.boundary_visibility == pytest.approx(e["V at boundaries"], abs=0.005)
    assert t.boundary.sum() == pytest.approx(t.monitor[cv.DECOY1, :2].sum(), rel=0.1)
    assert "E_p^u" in res.summary() and "not in the bound" in res.summary()


def test_one_sample_per_bin_reads_as_its_model():
    """A bin is one symbol of the modulator. With one sample per bin instead of the
    bench's two sub-bins, every click sits at its bin's center, a quarter slot from the
    window's edges, and the jitter's tail alone leaves it."""
    setup = cv.build(BRIGHT)
    setup["TAGGER"].oversample = 1
    res = cv.run(BRIGHT, blocks=8, seed=4, setup=setup)
    assert res.expected["spill"][0].beyond == pytest.approx(0.0016, abs=1e-4)
    assert_gains_match(res.tally, res.expected["gains"])
    assert res.tally.q == pytest.approx(res.expected["Q"], rel=0.03)


def test_the_jitter_spills_a_pulse_over_its_half_slot():
    """The PDM-IR's 200 ps FWHM on a flat-topped 0.5 ns half slot: 6.8 % of its clicks
    land beyond each end, and a 500 ps jitter reaches the next window."""
    assert cv.SUB_BINS == 2 and cv.build().components  # the bench resolves the half
    spill = cv.jitter_spill(200e-12, 0.5e-9)
    assert spill.beyond == pytest.approx(0.0678, abs=1e-4)
    assert spill.far < 1e-9
    rng = np.random.default_rng(1)
    for fwhm in (200e-12, 500e-12):
        got = cv.jitter_spill(fwhm, 0.5e-9)
        x = rng.uniform(0, 0.5e-9, 2_000_000)
        x = x + rng.normal(0, fwhm / 2.3548200450309493, x.size)
        assert got.beyond == pytest.approx((x < 0).mean(), abs=1e-3)
        far = ((x >= -1e-9) & (x < -0.5e-9)).mean()
        assert got.far == pytest.approx(far, abs=1e-4)
    assert cv.jitter_spill(0.0, 0.5e-9) == cv.Spill()


@pytest.mark.parametrize("window", [True, False])
def test_a_wide_jitter_counts_as_expected(window):
    """500 ps FWHM: 17 % of a pulse's clicks beyond each end of its half slot. In the
    click window they are lost, and a few reach the neighboring windows; read whole, the
    early ones land in the slot before, the other bit's."""
    p = bench(mu=0.5, dead_time=0.0, click_window=window)
    setup = cv.build(p)
    for d in ("DT", "DM0", "DM1"):
        setup[d].timing_jitter = 500e-12
    res = cv.run(p, blocks=12, seed=3, setup=setup)
    assert_gains_match(res.tally, res.expected["gains"])
    assert res.tally.q == pytest.approx(res.expected["Q"], rel=0.03)
    errors = res.expected["E_b"] * res.tally.sifted
    assert abs(res.e_b * res.tally.sifted - errors) < 4 * math.sqrt(errors)
    assert res.expected["E_b"] > (0.10 if not window else 0.004)


def test_the_default_link_reads_near_its_expected_bound():
    res = cv.run(blocks=12, seed=6)
    t, e = res.tally, res.expected
    assert_gains_match(t, e["gains"])
    sifted = 12 * 200_000 * e["sifted / pair"]
    assert abs(t.sifted - sifted) < 4 * math.sqrt(sifted)
    assert abs(t.phase_error(cv.params.mu) - e["E_p^u"]) < 2 * t.counting_error(
        cv.params.mu
    )


def test_the_default_operating_point():
    """The README's bench is what ``COWParams()`` picks: 5 km, μ = 7.21·10⁻⁴ and a
    29 % tap, where Eq. (6) peaks."""
    picked = cv.with_best(cv.COWParams())
    assert (picked.distance, picked.t_b) == (BENCH["distance"], BENCH["t_b"])
    assert picked.mu == pytest.approx(BENCH["mu"], rel=1e-3)
    p = bench()
    th = cv.theory(cv.build(p), p)
    assert th["E_p^u"] == pytest.approx(0.310, abs=0.001)
    assert th["E_b"] == pytest.approx(0.0060, abs=1e-4)
    assert th["Q"] == pytest.approx(1.606e-5, rel=0.01)
    # 193 bit/s at the clock's 2.5·10⁸ bit pairs a second
    rate = bound.key_rate(th["Q"], th["E_p^u"], th["E_b"])
    assert rate == pytest.approx(7.71e-7, rel=0.01)
    assert th["terms"]["beta"] == pytest.approx(0.162, abs=0.001)
    assert th["terms"]["M0"] == pytest.approx(0.111, abs=0.001)
    assert th["terms"]["M1"] == pytest.approx(0.038, abs=0.001)
    assert th["spill"] == (cv.jitter_spill(200e-12, 0.5e-9),) * 3
    assert th["coherence"] == pytest.approx(math.exp(-math.pi * 1e6 / 1e9))
    assert th["sifted / pair"] == pytest.approx(th["Q"] / 2)
    assert th["open"] == pytest.approx([0.625, 0.681, 0.869], abs=0.001)


def test_what_all_open_costs():
    """The package README's figures. Counted over the pairs kept, the gains are those of a
    bench with no hold-off, and so is the bound; the cost is in the key. At the ID281's
    30 ns hold-off there is next to nothing to drop."""
    P = bench
    base, kept, free = (
        cv.theory(cv.build(p), p) for p in (P(), P(all_open=True), P(dead_time=0.0))
    )
    assert kept["kept"] == pytest.approx(0.370, abs=0.001)
    assert kept["kept"] == pytest.approx(math.prod(base["open"]), rel=1e-3)
    assert kept["gains"] == free["gains"]
    assert kept["E_p^u"] == free["E_p^u"] == pytest.approx(0.304, abs=0.001)
    assert kept["Q"] == pytest.approx(kept["kept"] * free["Q"])
    assert kept["Q"] == pytest.approx(9.50e-6, rel=0.01)
    assert free["Q"] == pytest.approx(2.57e-5, rel=0.01)  # per bit pair kept
    assert kept["E_b"] == pytest.approx(base["E_b"], abs=1e-4)
    assert kept["V at boundaries"] == base["V at boundaries"]
    # Eq. (6) takes the share
    rates = [bound.key_rate(t["Q"], t["E_p^u"], t["E_b"]) for t in (base, kept)]
    assert rates == pytest.approx([7.71e-7, 5.32e-7], rel=0.01)
    # the lowest bound lies where it lies with no hold-off
    lowest = lowest_mu(P(all_open=True))
    assert lowest == pytest.approx(lowest_mu(P(dead_time=0.0)), rel=0.01)
    assert lowest == pytest.approx(4.1e-4, rel=0.02)
    snspd = dict(detector="idq/id281-standard-1550", dead_time=30e-9)
    off, on = (
        cv.theory(cv.build(p), p)
        for p in (bench(**snspd), bench(**snspd, all_open=True))
    )
    assert on["kept"] > 0.996
    assert on["E_p^u"] == pytest.approx(off["E_p^u"], abs=1e-3)
    assert on["E_p^u"] == pytest.approx(0.142, abs=0.001)


def with_detectors(setup, **values):
    for name in ("DT", "DM0", "DM1"):
        setup[name].set(**values)
    return setup


def cost_rows(paper, th):
    """The steps from the paper's model to this bench, as in the package's README: (tau,
    ports, leak, coherence, p_d, hold, click window). The paper's monitoring line takes
    (1 − t_B)/t_B of the data line's light, at this bench's tap."""
    tau, bench, p_d = paper["tau"], paper["ports"], paper["p_d"]
    m = tau * (1 - th["t_b"]) / th["t_b"]
    lossless = (m / 2, m / 2, m / 2)
    side = (m / 4, m / 4, m / 4)
    ports = lambda a: (cv.Port(*a), cv.Port(a[0], a[1], -a[2]))  # noqa: E731
    v = th["coherence"]
    spads = (th["tau"], th["ports"], 1e-3, v)
    return [
        (tau, ports(lossless), 0.0, 1.0, p_d, 0, False),
        (tau, ports(side), 0.0, 1.0, p_d, 0, False),
        (tau, bench, 0.0, 1.0, p_d, 0, False),
        (tau, bench, 0.0, v, p_d, 0, False),
        (tau, bench, 1e-4, v, p_d, 0, False),
        (tau, bench, 1e-3, v, p_d, 0, False),
        (*spads, p_d, 0, False),
        (*spads, th["p_d"], 0, False),
        (*spads, th["p_d"], th["hold"], False),
        (*spads, th["p_d"], th["hold"], False, th["spill"]),
        (*spads, th["p_d"], th["hold"], True, th["spill"]),
    ]


def test_what_the_real_bench_costs():
    p = bench()
    th = cv.theory(cv.build(p), p)
    paper = cv.theory(with_detectors(cv.build(p), **PAPER_DETECTORS), p)
    expected = [
        (3.01e-2, 0.234, 3.90e-3),
        (1.46e-2, 0.235, 1.90e-3),
        (5.92e-3, 0.237, 7.72e-4),
        (5.57e-3, 0.239, 7.26e-4),
        (4.96e-3, 0.248, 6.46e-4),
        (3.39e-3, 0.264, 4.44e-4),
        (1.05e-3, 0.269, 4.30e-5),  # 25 % PDE
        (1.01e-3, 0.341, 4.20e-5),  # 250 Hz: a key, only just …
        (5.11e-4, 0.328, 1.50e-5),  # … which the hold-off ends
        (4.11e-4, 0.401, 1.29e-5),  # 200 ps of jitter: clicks in the other bit's slot
        (7.21e-4, 0.310, 1.61e-5),  # the click window: half the dark counts, the key
    ]
    rows = cost_rows(paper, th)
    for i, (row, (mu_want, e_want, q_want)) in enumerate(zip(rows, expected)):
        model = lambda m: cv.pair_gains(
            m, *row[:5], p.probabilities, *row[5:]
        )  # noqa: E731
        mu, rate = bound.best_mu(model)
        g, q, _ = model(mu)
        assert mu == pytest.approx(mu_want, rel=0.02)
        assert bound.phase_error(mu, g) == pytest.approx(e_want, abs=0.002)
        assert q == pytest.approx(q_want, rel=0.02)
        assert (rate > 0) == (i not in (8, 9))
        if rate < 0:  # nothing to maximize: the lowest bound instead
            for other in (mu / 1.5, mu * 1.5):
                assert bound.phase_error(other, model(other)[0]) > bound.phase_error(
                    mu, g
                )
    # the bench's μ is its own best_mu's
    assert cv.best_mu(cv.build(p), p) == pytest.approx(p.mu, rel=0.01)
    # with key to maximize, the best μ falls with the transmittance
    near, far = (
        cv.best_mu(with_detectors(cv.build(q), **PAPER_DETECTORS), q)
        for q in (p, bench(distance=50e3))
    )
    assert far < near / 2


class Dropped:
    """A classical channel that drops what it is given."""

    stats = {"bytes_out": 0, "bytes_in": 0}

    def send(self, to, topic, **payload):
        return 0


def settled_by_parties(p):
    """The COWParams Alice and Bob each settle from ``p`` in their setup()."""
    out = []
    for station in (cv.Alice, cv.Bob):
        party = station(None, Dropped(), np.random.default_rng(1), lambda r: None)
        party.params = p
        party.setup()
        out.append(party.params)
    return out


def rate_of(p):
    """Eq. (6) per bit pair sent, from theory() on the bench ``p`` builds."""
    th = cv.theory(cv.build(p), p)
    return bound.key_rate(th["Q"], th["E_p^u"], th["E_b"])


def lowest_mu(p):
    """The μ of the lowest E_p^u on the bench ``p`` builds, which ``best_mu`` gives only
    where no μ gives a key."""
    setup = cv.build(p)
    r = minimize_scalar(
        lambda x: cv.theory(setup, replace(p, mu=10.0**x))["E_p^u"],
        bounds=(-4.5, -2.5),
        method="bounded",
        options=dict(xatol=1e-3),
    )
    return 10.0**r.x


def test_mu_zero_takes_best_mu():
    """``mu = 0`` stands for best_mu's μ on the bench the other fields build: build()
    sets Alice's VOA for it, theory() and run() use it, and so does each party, from its
    own COWParams."""
    auto = bench(mu=0.0, t_b=0.5, **ID281)
    best = cv.best_mu(cv.build(auto), auto)
    # this bench has key, so best_mu finds the peak of Eq. (6)
    assert best == pytest.approx(3.18e-3, rel=0.01)
    fixed = bench(mu=best, t_b=0.5, **ID281)
    setup = cv.build(auto)
    assert setup["ALICE-VOA"].attenuation_db == pytest.approx(
        cv.build(fixed)["ALICE-VOA"].attenuation_db
    )
    th, want = cv.theory(setup, auto), cv.theory(cv.build(fixed), fixed)
    assert th["mu"] == pytest.approx(best)
    assert th["E_p^u"] == pytest.approx(want["E_p^u"])
    assert th["Q"] == pytest.approx(want["Q"])
    assert cv.run(auto, blocks=1, slots=20_000, seed=1).params.mu == pytest.approx(best)
    # on the PDM-IR bench at 25 km, with no key at any μ: the lowest bound
    lowest = cv.with_best(bench(mu=0.0, t_b=0.5, distance=25e3)).mu
    assert lowest == pytest.approx(3.71e-4, rel=0.01)
    for q in settled_by_parties(auto):
        assert q.mu == pytest.approx(best)


def test_t_b_zero_takes_best_tap():
    """``t_b = 0`` stands for best_tap's t_B, in whole percent: build() puts that
    coupler in, and theory(), run() and each party read it back before they settle μ.
    Near the end of the link it gives the monitoring line more light."""
    at_25 = dict(distance=25e3, **ID281)
    auto = bench(mu=0.0, t_b=0.0, **at_25)
    setup = cv.build(auto)
    assert setup["BOB-TAP"].ratio == 0.48
    p = cv.with_best(auto, setup)
    assert p.t_b == 0.48
    assert p.mu == pytest.approx(cv.best_mu(setup, p))
    th = cv.theory(setup, auto)
    assert th["t_b"] == 0.48
    assert th["mu"] == pytest.approx(p.mu)
    assert cv.run(auto, blocks=1, slots=20_000, seed=1).params.t_b == 0.48
    for q in settled_by_parties(auto):
        assert q.t_b == 0.48
        assert q.mu == pytest.approx(p.mu)
    # each tap at its own best μ, 48 % beats the taps beside it and the 50/50 coupler
    at = {t: rate_of(bench(mu=0.0, t_b=t, **at_25)) for t in (0.47, 0.49, 0.5)}
    assert rate_of(p) > max(at.values())
    # 75 km: a 50/50 tap gives no key, 27 % does
    far = bench(mu=0.0, t_b=0.0, distance=75e3, **ID281)
    assert cv.best_tap(far) == 0.27
    assert rate_of(replace(far, t_b=0.5)) < 0 < rate_of(replace(far, t_b=0.27))
    # μ held at 4·10⁻⁴: each tap at that μ
    assert cv.best_tap(bench(mu=4e-4, t_b=0.0, **at_25)) == 0.63
    # the PDM-IR bench: 29 % at 5 km, and at 25 km, with no key at any tap, the 50/50
    # coupler
    assert cv.best_tap(bench(mu=0.0, t_b=0.0)) == 0.29
    assert cv.best_tap(bench(mu=0.0, t_b=0.0, distance=25e3)) == 0.5


def test_best_mu_warns_where_no_mu_helps():
    """A Si SPAD at 650 nm, where the bench's 5 km of fiber lose 37 dB: no μ gives a
    key, and E_p^u is lowest at the edge of best_mu's search, where Alice sends next to
    no light. best_mu warns, and so does each party as it settles μ, in its console in
    the lab. At 25 km on the PDM-IR bench there is no key either, but the lowest E_p^u
    lies inside the search, and best_mu stays quiet."""
    si = dict(detector="excelitas/spcm-aqrh-16-fc", wavelength=650e-9, dead_time=22e-9)
    dark = bench(mu=0.0, t_b=0.5, **si)
    with pytest.warns(RuntimeWarning, match="edge of best_mu's search"):
        setup = cv.build(dark)
    with pytest.warns(RuntimeWarning, match="Alice sends next to no light"):
        mu = cv.best_mu(setup, dark)
    assert bound.at_edge(mu)
    assert mu == pytest.approx(bound.MU_RANGE[0], rel=1e-3)
    with pytest.warns(RuntimeWarning, match="edge of best_mu's search"):
        settled_by_parties(dark)
    quiet = bench(mu=0.0, t_b=0.5, distance=25e3)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        lowest = cv.best_mu(cv.build(quiet), quiet)
    assert lowest == pytest.approx(3.71e-4, rel=0.01)
    assert not bound.at_edge(lowest)


def test_the_lossless_model_is_the_papers():
    """pair_gains with all of the light in the window is Appendix A, but for the rule
    for several clicks, which matters little at small μ."""
    tau, p_d = 0.09, 1e-8
    ports = (cv.Port(tau / 2, tau / 2, tau / 2), cv.Port(tau / 2, tau / 2, -tau / 2))
    for mu in (1e-3, 1e-2):
        ours, q, e_b = cv.pair_gains(mu, tau, ports, p_d=p_d)
        theirs, q_p, e_p = bound.paper_model(mu, 2 * tau, 0.5, p_d)
        assert q == pytest.approx(q_p, rel=0.01)
        assert e_b == pytest.approx(e_p, rel=0.01)
        assert bound.phase_error(mu, ours) == pytest.approx(
            bound.phase_error(mu, theirs), rel=0.01
        )


# ---- what wrong settings do to the bound ---------------------------------------------
def expected(p=None, detune=0.0, **detectors):
    p = p or bench()
    setup = with_detectors(cv.build(p), **detectors)
    setup["BOB-PS"].phase = setup["BOB-PS"].phase + detune
    return cv.theory(setup, p)


def test_settings_show_in_the_terms_of_the_bound():
    base = expected()
    # the DLI off its fringe: |α,α⟩ clicks reach D_M1
    off = expected(detune=math.radians(30))
    assert off["E_p^u"] > base["E_p^u"] + 0.05
    assert off["terms"]["M1"] > base["terms"]["M1"] + 0.05
    # a broad laser: no phase shared between the pulses
    broad = expected(bench(linewidth=10e6))
    assert broad["coherence"] < base["coherence"]
    assert broad["terms"]["M1"] > base["terms"]["M1"]
    none = expected(bench(linewidth=10e9))
    assert none["coherence"] < 1e-10
    assert none["E_p^u"] > 0.5  # no key
    # the modulator's leak: a tenth of its power takes far less than nine tenths of the
    # term away, since the leak adds to the pulses in amplitude; quiet detectors show it
    quiet = bench(mu=1e-3, dead_time=0.0)
    leaky = expected(quiet, **PAPER_DETECTORS)
    clean = expected(
        bench(mu=1e-3, dead_time=0.0, extinction_db=40.0), **PAPER_DETECTORS
    )
    assert leaky["terms"]["M0"] / 10 < clean["terms"]["M0"] < leaky["terms"]["M0"] / 2
    assert clean["E_p^u"] == pytest.approx(0.119, abs=0.002)
    # dark counts: the datasheet's maximum, and what the part would need
    dark = expected(dark_count_rate=600.0)
    assert dark["terms"]["M0"] > base["terms"]["M0"] + 0.02
    assert dark["terms"]["M1"] > base["terms"]["M1"] + 0.02
    assert expected(dark_count_rate=10.0)["E_p^u"] < 0.4
    # too high a μ for the transmittance
    bright = expected(bench(mu=2e-3))
    assert bright["terms"]["beta"] > base["terms"]["beta"] + 0.1
    far_too_bright = expected(bench(mu=0.5))
    assert far_too_bright["E_p^u"] > 1
    # the hold-off costs sifted key far more than it moves the bound
    longer = expected(bench(dead_time=100e-6))
    free = expected(bench(dead_time=0.0))
    assert longer["Q"] < base["Q"] < 0.85 * free["Q"]
    assert abs(longer["E_p^u"] - free["E_p^u"]) < 0.02


def test_a_perfect_bench_leaves_only_beta():
    # the modulator at its limit, a laser of no width, quiet and sharp detectors
    p = bench(extinction_db=80.0, linewidth=0.0, dead_time=0.0)
    perfect = expected(p, dark_count_rate=0.0, timing_jitter=0.0)
    assert perfect["terms"]["M0"] == pytest.approx(0.0, abs=1e-3)
    assert perfect["terms"]["M1"] == pytest.approx(0.0, abs=1e-6)
    # the cost of μ at this transmittance
    assert perfect["terms"]["beta"] == pytest.approx(0.141, abs=0.001)


def test_what_the_click_window_buys():
    sharp = dict(timing_jitter=0.0)
    window, whole = (expected(bench(click_window=w), **sharp) for w in (True, False))
    # half of the dark counts and of the leak: half of the data line's errors …
    assert window["E_b"] == pytest.approx(whole["E_b"] / 2, rel=0.05)
    # … with the light that matters all in the window
    assert window["Q"] == pytest.approx(whole["Q"], rel=0.03)
    assert window["E_p^u"] < whole["E_p^u"] - 0.04
    # a click outside it still starts the hold-off
    assert window["open"] == pytest.approx(whole["open"])
    # no window at the μ of that bench: the figures of the whole slot
    p = bench(mu=5.1e-4, click_window=False)
    assert expected(p, **sharp)["E_p^u"] == pytest.approx(0.328, abs=0.001)
    # with the detectors' 200 ps the window also drops the clicks the jitter moves into
    # the other bit's slot, and keeps 1 − 2 × 6.8 % of the signal
    window, whole = (expected(bench(click_window=w)) for w in (True, False))
    assert whole["E_b"] > 5 * window["E_b"]
    assert window["Q"] == pytest.approx(whole["Q"] * (1 - 2 * 0.0678), rel=0.03)
    assert window["E_p^u"] < whole["E_p^u"] - 0.1


def test_a_detuned_dli_counts_as_expected():
    p = BRIGHT
    setup = cv.build(p)
    setup["BOB-PS"].phase = setup["BOB-PS"].phase + math.radians(40)
    res = cv.run(p, blocks=6, seed=9, setup=setup)
    assert res.expected["V"] == pytest.approx(math.cos(math.radians(40)) * 0.9969, 2e-3)
    assert_gains_match(res.tally, res.expected["gains"])
    # the DLI turns both visibilities alike
    assert res.tally.boundary_visibility == pytest.approx(res.expected["V"], abs=0.03)


def test_no_shared_phase_counts_as_expected():
    """A very broad laser: the pair's pulses no longer interfere, as with a
    gain-switched source, and the data line does not change."""
    p = bench(mu=0.5, dead_time=0.0, linewidth=10e9)
    res = cv.run(p, blocks=6, seed=10)
    assert res.expected["V"] == pytest.approx(0.0, abs=1e-9)
    assert abs(res.tally.visibility) < 0.05
    assert abs(res.tally.boundary_visibility) < 0.05
    assert_gains_match(res.tally, res.expected["gains"])
    assert res.e_b == pytest.approx(res.expected["E_b"], abs=1e-3)


def test_a_phase_break_between_pairs_shows_only_at_the_boundaries():
    """A phase modulator at Alice's output gives each pair a new random phase. A pair's
    two pulses keep theirs, so the gains and E_p^u stay; only the boundaries see it."""
    p = BRIGHT
    setup = cv.build(p)
    im, att, awg = setup["ALICE-IM"], setup["ALICE-ATT"], setup["ALICE-AWG"]
    setup.remove(im.ports["p2"].peer.component)
    pm = setup.add(PhaseModulator("ALICE-PM"))
    setup.connect(im.p2, pm.p1)
    setup.connect(pm.p2, att.p1)
    setup.connect(awg.ch2, pm.rf)
    awg.ch2_enabled = True
    cv.calibrate(setup, p)
    runner = Runner(setup, seed=12)
    tagger = setup["TAGGER"]
    tally = cv.Tally()
    for block in range(8):
        kind = cv.draw(runner.rng, tagger.slots // cv.BINS_PER_PAIR, p)
        awg.set_pattern(
            "ch1", im.voltage_for(cv.carving(cv.occupied(kind))), 2 * p.rate
        )
        phase = runner.rng.uniform(0, 2 * math.pi, kind.size)
        # four symbols of the AWG per pair
        awg.set_pattern("ch2", np.repeat(pm.voltage_for(phase), 4), 2 * p.rate)
        clicked = cv.read_tagger(runner.acquire("TAGGER"), p)
        event, _ = cv.events(clicked, runner.rng)
        _, _, mon, det = cv.announcements(event)
        tally.monitor += cv.monitor_table(kind, mon, det)
        tally.boundary += cv.boundary_counts(kind, *cv.boundary_clicks(clicked, event))
    th = cv.theory(setup, p)
    assert_gains_match(tally, th["gains"])
    assert tally.visibility == pytest.approx(th["V"], abs=0.005)
    assert tally.phase_error(p.mu) == pytest.approx(
        th["E_p^u"], abs=4 * tally.counting_error(p.mu)
    )
    assert abs(tally.boundary_visibility) < 0.05


def test_the_hold_off_counts_as_expected():
    """Where it bites: a short hold-off at a high μ, so that every detector is blind most
    of the time and each block still holds hundreds of clicks. Each detector counts all
    its clicks, read or not, so D_M0 is blind more often than D_M1."""
    p = bench(mu=0.5, dead_time=1e-6)
    setup = cv.build(p)
    th = cv.theory(setup, p)
    assert th["open"][0] < th["open"][1] < th["open"][2] < 0.7
    runner = Runner(setup, seed=11)
    im, awg, tagger = setup["ALICE-IM"], setup["ALICE-AWG"], setup["TAGGER"]
    clicks, monitor, blocks = np.zeros(3), np.zeros((4, 4), dtype=np.int64), 8
    for block in range(blocks):
        kind = cv.draw(runner.rng, tagger.slots // cv.BINS_PER_PAIR, p)
        awg.set_pattern(
            "ch1", im.voltage_for(cv.carving(cv.occupied(kind))), 2 * p.rate
        )
        batch = runner.acquire("TAGGER")
        # every click, read or not
        clicks += [batch.timestamps(ch).size for ch in (cv.DT, cv.DM0, cv.DM1)]
        clicked = cv.read_tagger(batch, p)
        _, _, mon, det = cv.announcements(cv.events(clicked, runner.rng)[0])
        monitor += cv.monitor_table(kind, mon, det)
    slots = blocks * tagger.slots / 2
    for n, o in zip(clicks, th["open"]):
        # free clicks per slot (1/o − 1)/hold, of which a share o find the detector open
        mean = (1 / o - 1) / th["hold"] * o * slots
        assert abs(n - mean) < 4 * math.sqrt(mean)
    tally = cv.Tally(monitor=monitor)
    assert_gains_match(tally, th["gains"])


# μ = 0.5 and a 100 ns hold-off: nearly four pairs in five find a detector blind, and
# the open fractions differ (0.50, 0.56 and 0.81), so the rule moves every gain
BLINDING = bench(mu=0.5, dead_time=100e-9, all_open=True)


def test_all_open_counts_as_expected():
    """Where the rule bites. Bob keeps the share of pairs the theory expects, and they
    read its gains, those of a bench with no hold-off, its sifted bits and E_b, with both
    bits alike: the rule settles a pair before it begins."""
    res = cv.run(BLINDING, blocks=8, seed=11)
    t, e = res.tally, res.expected
    assert 0.2 < e["kept"] < 0.25
    # 26 seeds lie 0.7 % above this on average and scatter by 0.9 %
    assert res.kept == pytest.approx(e["kept"], rel=0.035)
    # Alice's gains divide by the pairs Bob kept
    assert t.monitor[:, 3].sum() == t.pairs - res.dropped
    assert_gains_match(t, e["gains"])
    sifted = t.pairs * e["sifted / pair"]
    assert abs(t.sifted - sifted) < 4 * math.sqrt(sifted)
    wrong = t.sifted * e["E_b"]
    assert abs(res.e_b * t.sifted - wrong) < 4 * math.sqrt(wrong) + 1
    ones = res.alice_key.mean()
    assert abs(ones - 0.5) < 4 * math.sqrt(0.25 / res.alice_key.size)
    assert "all three detectors open" in res.summary()


def test_bob_announces_no_pair_a_blind_detector_would_miss():
    """Bob's station under all_open, in this process: nothing he announces lies in a pair
    that begins in a hold-off, the session's first among them, he announces those pairs,
    and his record of the hold-offs runs on from one block to the next."""
    p = BLINDING
    setup = cv.build(p, 40_000)
    runner = Runner(setup, seed=5)
    sent = []

    class Net:
        """The classical channel, keeping what Bob sends."""

        stats = {"bytes_out": 0, "bytes_in": 0}

        def send(self, to, topic, **payload):
            sent.append(payload)
            return 0

    bob = cv.Bob(None, Net(), np.random.default_rng(1), lambda readouts: None)
    bob.params = p
    bob.setup()
    im, awg, tagger = setup["ALICE-IM"], setup["ALICE-AWG"], setup["TAGGER"]
    seen = None
    for block in range(3):
        kind = cv.draw(runner.rng, tagger.slots // cv.BINS_PER_PAIR, p)
        awg.set_pattern(
            "ch1", im.voltage_for(cv.carving(cv.occupied(kind))), 2 * p.rate
        )
        batch = runner.acquire("TAGGER")
        batch.seq = block
        blind, seen = cv.blind_pairs(batch, p, seen)
        bob.measure(batch)
        announced = np.concatenate([sent[-1]["idx"], sent[-1]["mon"]])
        assert announced.size and not blind[announced].any()
        assert 0 < np.count_nonzero(blind) < blind.size
        assert np.array_equal(cv.flags_of(sent[-1]["dropped"], blind.size), blind)
        assert bob.seen == seen
        if block == 0:
            assert blind[: max(cv.veto_pairs(p))].all()


# ---- the counting error --------------------------------------------------------------
def test_counting_error_follows_the_spread():
    p = bench()
    th = cv.theory(cv.build(p), p)
    rng = np.random.default_rng(3)
    share = dict(zip(cv.STATES, p.probabilities))
    for blocks, spread in ((100, 0.088), (1000, 0.028), (5000, 0.013)):
        sent = {s: int(200_000 * blocks * share[s]) for s in cv.STATES}
        readings, errors = [], []
        for _ in range(300):
            m = np.zeros((4, 4), dtype=np.int64)
            for s, g in zip(cv.STATES, th["gains"]):
                m[s] = [
                    rng.poisson(sent[s] * g[0]),
                    rng.poisson(sent[s] * g[1]),
                    sent[s],
                    sent[s],
                ]
            readings.append(cv.phase_error(p.mu, cv.gains_of(m)))
            errors.append(cv.counting_error(m, p.mu))
        # the spread the counts give, and an error bar that is not smaller than it
        assert np.std(readings) == pytest.approx(spread, rel=0.25)
        assert np.median(errors) == pytest.approx(np.std(readings), rel=1.0)
        assert np.median(errors) > 0.8 * np.std(readings)
    # no counts at all on the rare gains: still an error bar, not a clean reading
    m = np.array(
        [
            [100, 90, 80_000, 80_000],
            [100, 90, 80_000, 80_000],
            [400, 0, 20_000, 20_000],
            [0, 0, 20_000, 20_000],
        ]
    )
    assert cv.counting_error(m, 1e-3) > 0.01


def test_no_monitoring_clicks_read_nan():
    t = cv.Tally()
    assert math.isnan(t.phase_error(1e-3)) and math.isnan(t.counting_error(1e-3))
    assert math.isnan(t.e_b) and math.isnan(t.q) and math.isnan(t.visibility)
    assert math.isnan(t.boundary_visibility)
    assert math.isnan(cv.readouts(t, bench())["E_p^u"])


# ---- the two parties -----------------------------------------------------------------
def test_parties_sift_the_same_key():
    setup = cv.build(slots=400_000)
    alice, bob = Experiment(setup, cv.PARTIES, seed=8).run(blocks=12, echo=False)
    assert [w.name for w in (alice, bob)] == ["ALICE", "BOB"] and bob.batches == 12
    for w in (alice, bob):
        assert not any("Traceback" in line for line in w.lines)
        assert w.result["pairs sent"] == 2_400_000
        assert 3 < w.result["sifted bits"] < 30
        assert w.result["E_p^u ±"] > 0
        assert w.result["boundaries at D_M0"] > w.result["boundaries at D_M1"]
    trim = lambda r: {
        k: v for k, v in r.items() if k not in ("sent [kB]", "received [kB]")
    }  # noqa: E731
    assert trim(alice.result) == pytest.approx(trim(bob.result), nan_ok=True)
    # detect + errors per block; sift
    assert bob.net["sent"] == 24 and alice.net["sent"] == 12
