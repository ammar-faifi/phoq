"""The oscilloscope's trigger: Normal mode and a single shot wait for it without missing
any signal, however rare the edges are, and Auto draws a sweep all the same."""

import time
import types
from fractions import Fraction

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    Laser,
    Oscilloscope,
    Photodiode,
    Runner,
    Setup,
    SinglePhotonDetector,
    instruments,
    server,
)
from phoq.detectors import ClickOutput
from phoq.engine import report, trace
from phoq.labtime import LabTimes

PERIOD = 50e-6
"""Between two of the bench's pulses [s]: about twice as long as one sweep searches at
20 ns/div."""


def pulses(period: float = PERIOD, **scope) -> Setup:
    """2 ns pulses of 1 mW on a photodiode, and a scope that triggers on their edges."""
    s = Setup("pulses", seed=1)
    mean = 10 * np.log10(2e-9 / period)  # [dBm]
    s.chain(
        Laser("LD", rep_rate=1 / period, pulse_width=2e-9, power_dbm=mean),
        Photodiode("PD"),
        Oscilloscope("OSC", **dict(trigger="edge", trigger_level=0.4e-3) | scope),
    )
    return s


def warnings(setup: Setup) -> str:
    return "\n".join(w["text"] for w in report(setup)["warnings"])


# ---- in a script ---------------------------------------------------------------------
@pytest.mark.parametrize("h_position", [0.0, 3e-7, 40e-6, -40e-6])
def test_normal_mode_misses_no_edge(h_position):
    """Every pulse triggers a sweep, also where H-pos takes the record further from its
    trigger than one sweep searches."""
    s = pulses(trigger_mode="normal", h_position=h_position)
    assert instruments.EDGE_SEARCH * 1e-10 < 0.6 * PERIOD  # two points per sample
    runner = Runner(s, seed=2)
    sweeps = [runner.acquire("OSC") for _ in range(5)]
    assert np.diff([r.lab_time for r in sweeps]) == pytest.approx(PERIOD, abs=1e-9)
    assert all(r.triggered for r in sweeps) and s["OSC"].screen is sweeps[-1]
    assert sweeps[0].t[0] == pytest.approx(h_position - 1e-7, abs=1e-9)


@pytest.mark.parametrize("h_position", [0.0, 3e-7, 30e-6, -3e-7])
def test_only_the_screen_before_the_trigger_fills_first(h_position):
    """Nothing before it is on the screen beyond H-pos 5 div, so there the scope takes
    the very first pulse. Else that comes too soon, and the scope takes the second."""
    s = pulses(h_position=h_position)
    fills = max(0.0, 1e-7 - h_position)  # 5 div of 20 ns
    s["LD"].set(rep_rate=1 / (fills + 1e-7), power_dbm=0.0)
    res = Runner(s, seed=2).acquire("OSC")
    assert res.lab_time == pytest.approx(fills + 1e-7 if fills else 0.0, abs=5e-9)


def test_auto_mode_draws_a_sweep_all_the_same():
    s = pulses()
    runner = Runner(s, seed=2)
    sweeps = [runner.acquire("OSC") for _ in range(6)]
    assert {r.triggered for r in sweeps} == {True, False}
    assert all((r.t[0] == 0) is not r.triggered for r in sweeps)
    assert s["OSC"].screen is sweeps[-1] and s["OSC"].waiting_since is None


def test_normal_mode_waits_for_rare_clicks():
    """Dark counts every 100 µs on average, some four times what one sweep searches."""
    s = Setup("dark", seed=1)
    spd = SinglePhotonDetector("SPD", dark_count_rate=10e3)
    osc = Oscilloscope("OSC", trigger="edge", trigger_level=0.5, trigger_mode="normal")
    s.chain(spd, osc)
    runner = Runner(s, seed=2)
    sweeps = [runner.acquire("OSC") for _ in range(12)]
    assert all(r.triggered and r["ch1"].data.max() >= 1 for r in sweeps)
    assert 0.4e-3 < sweeps[-1].lab_time < 2.2e-3  # 1.2 ms, give or take three sigma


def test_a_free_running_generator_runs_on_while_the_scope_waits():
    """Its edge comes once per period. If it started again at random with every sweep,
    a third of the waits would pass over one."""
    s = Setup("generator", seed=1)
    awg = s.add(
        ArbitraryWaveformGenerator(
            "AWG", trigger="free", ch1_shape="pulse", ch1_freq=2e3, ch1_vpp=2.0
        )
    )
    osc = Oscilloscope("OSC", trigger="edge", trigger_level=0.2, trigger_mode="normal")
    s.connect(awg.ch1, s.add(osc).ch1)
    runner, waits = Runner(s, seed=2), []
    for _ in range(20):
        began = float(osc.next_start())
        waits.append(runner.acquire(osc).lab_time - began)
    assert max(waits) < 0.5e-3 + 1e-6 and max(waits) > 2 * min(waits)


def click_gaps(rate, dead, timebase, n, jitter=0.0, **scope) -> np.ndarray:
    """The times between ``n`` triggers on the clicks of a detector with a dead time
    [s]: in steady light that a live one clicks ``rate`` times a second in or, without a
    rate, behind bright 10 MHz pulses of which each makes it click."""
    s = Setup("clicks", seed=1)
    ld = Laser("LD", power_dbm=-30.0, pulse_width=5e-9)
    voa = Attenuator("VOA", attenuation_db=0.0)
    spd = SinglePhotonDetector("SPD", dead_time=dead, timing_jitter=jitter)
    osc = Oscilloscope("OSC", trigger="edge", trigger_level=0.5, timebase=timebase)
    s.chain(ld, voa, spd.set(dark_count_rate=0.0), osc.set(**scope))
    if rate:
        ld.mode, voa.attenuation_db = "cw", 60.0
        photons = (
            trace(s).mean_powers(spd)[1.55e-6] * 1.55e-6 / 6.62607015e-34 / 2.998e8
        )
        spd.efficiency = rate / photons
    runner = Runner(s, seed=3)
    sweeps = [runner.acquire(osc) for _ in range(n)]
    assert all(r.triggered for r in sweeps)
    return np.diff([r.lab_time for r in sweeps])


@pytest.mark.parametrize("mode", ["auto", "normal"])
@pytest.mark.parametrize("timebase", [2e-8, 1e-7, 5e-7])
def test_every_click_of_a_blinded_detector_triggers(timebase, mode):
    """Each pulse of the laser would make it click, but it is dead for 100 of them. When
    every stretch of a search started with a live detector, it clicked at once, before
    the search began, and was dead for the rest of the stretch: no trigger at all."""
    gaps = click_gaps(None, 1e-5, timebase, 6, trigger_mode=mode)
    assert gaps == pytest.approx(1e-5, abs=5e-9)


@pytest.mark.parametrize("h_position, jitter", [(0.0, 3e-10), (-5e-7, 3e-9)])
def test_a_click_on_the_end_of_a_search_keeps_its_place(h_position, jitter):
    """The dead time ends just where the first stretch of every search does. The next
    stretch has the click again, and its jitter must not take it to the other side. With
    the trigger on the right edge of the screen the stretch ends there too, and a click
    behind its end may show in it."""
    scope = dict(trigger_mode="normal", h_position=h_position)
    gaps = click_gaps(None, 2e-6, 1e-7, 60, jitter=jitter, **scope)
    assert gaps == pytest.approx(2e-6, abs=5e-9 + 10 * jitter / 2.355)


def test_the_scope_triggers_as_often_as_a_detector_clicks():
    """In steady light a click comes at random, once the dead time is over."""
    gaps = click_gaps(5e6, 1e-6, 5e-8, 300, trigger_mode="normal")
    assert gaps.min() >= 1e-6 - 2e-9
    assert gaps.mean() == pytest.approx(1e-6 + 1 / 5e6, abs=4 * 2e-7 / np.sqrt(299))


def between_samples(source: str, timebase: float, beside: bool) -> Setup:
    """Pulses far shorter than the time from one sample to the next: clicks, or light on
    a photodiode; perhaps a slow voltage on CH2 too."""
    s = Setup("between", seed=1)
    osc = Oscilloscope("OSC", trigger="edge", timebase=timebase, trigger_level=0.5)
    laser = Laser("LD", rep_rate=1e4, pulse_width=1e-9, power_dbm=-30.0)
    if source == "clicks":
        s.chain(laser, SinglePhotonDetector("D", dark_count_rate=0.0), osc)
    else:
        laser.set(rep_rate=4e5, pulse_width=2e-10, power_dbm=-41.0)
        s.chain(laser, Photodiode("D", bandwidth=5e9), osc.set(trigger_level=2e-4))
    if beside:
        s.add(ArbitraryWaveformGenerator("AWG", ch1_shape="sine", ch1_freq=1e3))
        s.connect(s["AWG"].ch1, osc.ch2)
    return s


@pytest.mark.parametrize("beside", [False, True])
@pytest.mark.parametrize("source, timebase", [("clicks", 1e-4), ("light", 2e-6)])
def test_a_pulse_between_two_samples_triggers(source, timebase, beside):
    """The trigger sees every sample of the ADC, also those that the memory does not
    keep, and the samples kept sit where one falls on it. The clicks come every 100 µs
    here, in step with samples 50 ns apart: a trigger that looked at the samples kept
    never saw one, unless it began at a lucky time such as lab time 0."""
    clocks = np.random.default_rng(7).uniform(1, 2, 3 if source == "clicks" else 12)
    for clock in clocks:
        s = between_samples(source, timebase, beside)
        s.clock, osc = clock, s["OSC"]
        r = Runner(s, seed=2).acquire(osc)
        y, i = r["ch1"].data, int(np.argmin(np.abs(r.t)))
        assert r.triggered and abs(r.t[i]) < 1e-3 * r.dt
        assert y[i - 1] < osc.trigger_level <= y[i]
        waited = r.lab_time - clock - 5 * timebase
        assert -1e-9 < waited < 1 / s["LD"].rep_rate + 3e-8  # it took the first one
        if beside:  # CH2 has its samples at the same times: 25 ns are 0.2 mV here
            slow = s["AWG"].voltage("ch1", r.lab_time + r.t)
            assert np.abs(r["ch2"].data - slow).max() < 5e-6


def test_the_scope_says_when_a_pulse_may_have_gone_by_unseen():
    """On a slow time base light is simulated only next to the samples kept. If the
    trigger then finds nothing, the report and the timeout say how rarely it looked."""
    s = between_samples("light", 1e-4, False)
    s.clock, osc, runner = 1.23456789, s["OSC"], Runner(s, seed=2)
    assert "shorter pulses" not in warnings(s)
    assert not runner.acquire(osc).triggered
    seldom = "it looked at its input only every 50 ns: shorter pulses may have gone by"
    assert seldom in warnings(s)
    osc.trigger_mode, runner.timeout = "normal", 0.05
    with pytest.raises(
        TimeoutError, match="looked at only every 50 ns. Check the level"
    ):
        runner.acquire(osc)
    osc.set(timebase=2e-6, trigger_mode="auto")  # here it sees them all
    assert "shorter pulses" not in warnings(s) and runner.acquire(osc).triggered
    osc.trigger_level = 1.0
    assert not runner.acquire(osc).triggered and "shorter pulses" not in warnings(s)


def test_a_click_output_goes_on_from_an_earlier_one():
    """The bins that both have keep their clicks, and the dead time runs on. One that
    begins before the other, or long after it, knows nothing of it."""
    spd = SinglePhotonDetector("SPD", dead_time=50e-9, efficiency=1.0)
    light = {1.55e-6: np.full(4_000, np.sqrt(0.02 * 1.28e-19 / 1e-9))}  # 0.02 per ns
    rng, start = np.random.default_rng(4), Fraction(1, 3)

    def output(after: float, width: float = 1e-9) -> ClickOutput:
        return ClickOutput(spd, width, rng, LabTimes(start, after))

    first, second, coarse = output(0.0), output(3e-6), output(3e-6, width=2e-9)
    first.piece(light, 4_000)
    for out in (second, coarse):
        out.go_on(first)
        out.piece(light, 4_000)
    hits = [np.concatenate([h for h, _ in o.hits]) for o in (first, second, coarse)]
    shared = hits[0][hits[0] >= 3_000] - 3_000
    assert shared.size > 5 and np.array_equal(shared, hits[1][1 : shared.size + 1])
    assert hits[1][0] == hits[0][hits[0] < 3_000][-1] - 3_000  # the one before it began
    assert np.diff(hits[1]).min() >= 50 and hits[1].size > 40
    assert np.abs(2 * hits[2][1 : shared.size + 1] - shared).max() <= 1
    for after in (-1e-9, 1.0):
        out = output(after)
        out.go_on(first)
        assert out.blind == 0 and not out.known.size


def test_a_script_waits_no_longer_than_its_timeout():
    s = pulses(trigger_mode="normal", trigger_level=1.0)  # far above the pulses
    osc, runner = s["OSC"], Runner(s, seed=2)
    assert runner.timeout == 2.0  # seconds, as PyVISA's default
    runner.timeout, stops, began = 0.02, [], time.perf_counter()
    for _ in range(2):
        with pytest.raises(TimeoutError, match="OSC: no trigger. CH1 did not rise"):
            runner.acquire(osc)
        stops.append(osc.recorded_until)
    assert time.perf_counter() - began < 2  # and one search more, some 25 ms
    assert 0 < stops[0] < stops[1] and osc.screen is None
    osc.trigger_level, runner.timeout = 0.4e-3, 2.0
    gap = runner.acquire(osc).lab_time - float(stops[1])  # it went on from there
    assert 0 < gap < PERIOD + 2e-7


@pytest.mark.parametrize(
    "scope, why",
    [
        (dict(trigger_source="ch3"), "CH3 has no input to trigger on"),
        (dict(trigger="sync"), "No pulsed laser lights its inputs"),
    ],
)
def test_a_trigger_that_cannot_come_is_said_at_once(scope, why):
    s = pulses(trigger_mode="normal", **scope)
    osc, s["LD"].mode = s["OSC"], "cw"
    for take in (Runner(s, seed=1).acquire, Runner(s, seed=1).single):
        with pytest.raises(TimeoutError, match=why):
            take(osc)
    assert osc.recorded_until is None  # without a search
    assert f"OSC waits for a trigger that won't come. {why}" in warnings(s)
    osc.set(running=True, trigger_mode="auto")  # RUN cancels the single shot
    assert why not in warnings(s) and not Runner(s, seed=1).acquire(osc).triggered


@pytest.mark.parametrize("mode", ["auto", "normal"])
def test_a_single_shot_waits_in_either_mode(mode):
    s = pulses(trigger_mode=mode)
    osc, runner = s["OSC"], Runner(s, seed=2)
    at = [runner.single(osc).lab_time for _ in range(4)]
    assert np.diff(at) == pytest.approx(PERIOD, abs=1e-9)
    assert osc.held is osc.screen and not osc.armed and not osc.running
    osc.trigger_level, runner.timeout = 1.0, 0.02
    with pytest.raises(TimeoutError):
        runner.single(osc)
    assert osc.armed and osc.held is None  # it still waits, and the next call goes on
    osc.trigger_level, runner.timeout = 0.4e-3, 2.0
    assert runner.acquire(osc) is osc.held and not osc.armed


def test_a_wait_repeats_after_a_rewind():
    s = pulses(trigger_mode="normal")
    first, again = (s.run("OSC", seed=3)["OSC"] for _ in range(2))
    assert first.lab_time == again.lab_time
    assert np.array_equal(first["ch1"].data, again["ch1"].data)
    s["OSC"].waiting_since = Fraction(1, 3)
    s.rewind()
    assert s["OSC"].waiting_since is None and s["OSC"].next_start() == 0


def test_a_search_lets_others_work_between_its_stretches():
    s = pulses(trigger_level=1.0)
    assert sum(1 for _ in s["OSC"].sweep(trace(s), np.random.default_rng(1))) >= 5


# ---- in the lab ----------------------------------------------------------------------
RARE = 200e-6
"""Between two of the lab's pulses [s]: several searches."""


@pytest.fixture
def opened(monkeypatch):
    """Opens a lab on a bench. It simulates one stretch of a search, or one piece of a
    long record, per frame, on a wall clock that ``lab.wall.now`` sets."""
    clock = types.SimpleNamespace(now=100.0)
    monkeypatch.setattr(server, "SWEEPING", 0.0)
    monkeypatch.setattr(
        server, "time", types.SimpleNamespace(monotonic=lambda: clock.now)
    )

    def lab(setup: Setup) -> server.LabSession:
        session = server.LabSession(setup, seed=1)
        session.wall = clock
        return session

    return lab


@pytest.fixture
def lab(opened):
    """A lab with a scope that waits for rare pulses."""
    return opened(pulses(RARE, trigger_mode="normal"))


def frame(lab, after: float = 1 / 15) -> dict:
    """The next frame's messages by type, ``after`` seconds later."""
    lab.wall.now += after
    return {m["type"]: m.get(m["type"]) for m in lab.tick(False)}


def until(lab, kind: str, after: float = 1 / 15) -> dict:
    """The next message of a kind."""
    return next(m[kind] for m in (frame(lab, after) for _ in range(200)) if kind in m)


def test_the_lab_misses_no_edge_while_the_scope_waits(lab):
    """It takes the first pulse after it was armed, however far the lab clock has run on
    by then, and is armed again at the lab clock."""
    osc = lab.setup["OSC"]
    for _ in range(4):
        assert osc.waiting_since is None
        armed = until(lab, "wait") and osc.waiting_since
        assert float(armed) == pytest.approx(lab.setup.clock, abs=1.0)
        sweep = until(lab, "frame")
        assert sweep["triggered"] and lab.setup.clock - sweep["lab_time"] > 0.1
        assert 0 < sweep["lab_time"] - float(armed) < RARE + 2e-7


def test_the_last_sweep_stays_while_the_scope_waits(lab):
    """Nothing new is drawn, the page hears how the wait goes on, and one that opens in
    the middle of it gets the sweep too."""
    until(lab, "frame")
    waits = []
    while (now := frame(lab)) and "frame" not in now:
        waits += [now["wait"]] if "wait" in now else []
    assert len(waits) > 3 and {w["instrument"] for w in waits} == {"OSC"}
    searched, behind = ([w[key] for w in waits] for key in ("searched", "behind"))
    assert searched == sorted(searched) and 0 < searched[0] < searched[-1] < RARE
    assert np.all(np.diff(behind) > -1e-4) and behind[-1] > behind[0] > 0
    shown = now["frame"]
    until(lab, "wait")
    lab.sent.clear()  # a page connects
    assert frame(lab)["frame"] == shown


def test_what_starts_a_wait_again(lab):
    """The scope's own settings do, at the lab clock. Its scales and the other parts do
    not: the scope still waits for the same trigger."""
    osc = lab.setup["OSC"]
    osc.trigger_level = 1.0
    until(lab, "wait")
    since = osc.waiting_since
    for change in (
        lambda: osc.set(ch1_scale=2e-3, ch1_offset=1.0),
        lambda: setattr(lab.setup["LD"], "power_dbm", -60.0),
    ):
        change()
        until(lab, "wait")
        assert osc.waiting_since == since
    for change in (
        lambda: setattr(osc, "trigger_level", 2.0),
        lambda: setattr(osc, "h_position", 1e-7),
        lambda: osc.arm(),
    ):
        change()
        now = lab.setup.clock
        until(lab, "wait")
        assert now <= osc.waiting_since < now + 1


def test_a_search_does_not_run_ahead_of_the_lab_clock(lab):
    """At 10 ms/div one search covers 0.1 s and more, faster than real time. The next
    waits until the lab clock is there, unless the bench changes: that shows at once."""
    osc = lab.setup["OSC"]
    osc.set(timebase=10e-3, trigger_level=1.0)
    until(lab, "wait")
    ends, since = osc.recorded_until, osc.waiting_since
    assert ends > lab.setup.clock
    for _ in range(3):
        assert frame(lab, after=1e-3)["wait"]["behind"] == 0
    assert (osc.recorded_until, osc.waiting_since) == (ends, since)
    lab.setup["LD"].power_dbm = -60.0
    until(lab, "wait")
    assert since < osc.waiting_since < ends
    frame(lab, after=float(ends))
    until(lab, "wait")
    assert osc.recorded_until > ends


def test_a_change_shows_though_the_clicks_ahead_were_known(opened):
    """The record goes on beyond the lab clock. When the light goes out, the next one
    starts at the clock, and nobody sees the clicks that would have come."""
    s = Setup("long", seed=1)
    spd = SinglePhotonDetector("SPD", dead_time=1e-6, dark_count_rate=0.0)
    spd.pulse_width = 1e-7  # longer than from sample to sample
    s.chain(Laser("LD"), spd, Oscilloscope("OSC", timebase=1e-4, trigger="free"))
    lab, osc = opened(s), s["OSC"]
    until(lab, "frame", after=1e-5)
    assert osc.recorded_until > s.clock and osc.screen["ch1"].data.max() > 0.9
    s["LD"].enabled = False
    until(lab, "frame", after=1e-5)
    assert osc.screen["ch1"].data.max() == 0


def test_the_lab_draws_every_sweep_in_auto_mode(lab):
    """Also those that found no trigger, and it never says that it waits."""
    lab.setup["OSC"].trigger_mode = "auto"
    lab.setup["LD"].set(rep_rate=1 / PERIOD, power_dbm=-44.0)
    sweeps = [until(lab, "frame") for _ in range(8)]
    assert {f["triggered"] for f in sweeps} == {True, False}
    assert all("wait" not in frame(lab) for _ in range(5))
