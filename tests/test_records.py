"""Every record is a look at one bench, which goes on between them. The room, the
generators and the lasers' phases are at a lab time what they are, whoever looks, in
however many pieces. Each record used to draw new phases and to start free-running
generators anew, and so did each chunk of a time tagger's."""

import math

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    Coupler,
    FiberSpool,
    IntensityModulator,
    Laser,
    Oscilloscope,
    PhaseModulator,
    Photodiode,
    PhotonCounter,
    PowerMeter,
    RoomTemperatureController,
    Runner,
    Setup,
    SinglePhotonDetector,
    SpectrumAnalyzer,
    engine,
)
from phoq import instruments as ins
from phoq.engine import synthesize, trace
from phoq.labtime import LabTimes

KINDS = ("room", "driven", "beat", "walk")
WL = 1550e-9


class _Hum(ArbitraryWaveformGenerator):
    """A source of the user's own: a sine whose phase its history draws."""

    def is_static(self, channel):
        return False

    def voltage(self, channel, t_mod, t_emit=None):
        turn = 2 * math.pi * (self.ch1_freq * t_mod + self.history.uniform("turn"))
        return 2 + 1.6 * np.sin(turn)


class _Still(Laser):
    """A laser of the user's own whose phase is one number."""

    def phase(self, t):
        return 0.0


def bench(light: str, freq: float, linewidth: float = 0.0, source=None, arm=11.0):
    """Light that changes ``freq`` times a second, on both outputs of the coupler C:
    behind an interferometer with 1 m and ``arm`` [m] in its arms, in a "room" that
    swings by 20 mK or with a laser whose phase "walk"s; "driven" by a free-running
    generator; or the "beat" of two lasers."""
    s = Setup("record", seed=1)
    c = s.add(Coupler("C"))
    if light == "walk":
        linewidth = freq
    laser = dict(mode="cw", power_dbm=0.0, linewidth=linewidth)
    out = s.add(Laser("L1", **laser)).out
    if light == "beat":
        s.connect(out, c.a1)
        s.connect(s.add(Laser("L2", detuning=freq, **laser)).out, c.a2)
        return s, c
    fg = s.add((source or ArbitraryWaveformGenerator)("FG", ch1_shape="sine"))
    fg.set(ch1_freq=freq, trigger="free" if light == "driven" else "laser")
    if light == "driven":
        im = s.add(IntensityModulator("IM"))
        fg.set(ch1_vpp=0.8 * im.v_pi, ch1_offset=im.v_pi / 2, jitter=1e-12)
        s.connect(out, im.p1)
        s.connect(fg.ch1, im.rf)
        s.connect(im.p2, c.a1)
        return s, c
    first = s.add(Coupler("C1"))
    if light == "room":
        room = s.add(RoomTemperatureController("RTC"))
        fg.set(ch1_vpp=0.02, ch1_offset=0.0)
        s.connect(fg.ch1, room.mod)
    s.connect(out, first.a1)
    s.connect(first.b1, c.a1, length=1.0)
    if arm <= 100.0:
        s.connect(first.b2, c.a2, length=arm)
    else:
        spool = s.add(FiberSpool("SPL", length=arm - 2.0))
        s.connect(first.b2, spool.p1, length=1.0)
        s.connect(spool.p2, c.a2, length=1.0)
    return s, c


def photodiode(s: Setup, port) -> Photodiode:
    s.connect(port, s.add(Photodiode("PD")).inp)
    s.terminate_spares()
    return s["PD"]


def clicker(s: Setup, port, dim: float) -> SinglePhotonDetector:
    """A detector without dead time and dark counts behind ``dim`` dB."""
    v, w = s.add(Attenuator("V1", attenuation_db=60.0), Attenuator("V2"))
    w.attenuation_db = dim - 60
    s.connect(port, v.p1)
    s.connect(v.p2, w.p1)
    d = s.add(SinglePhotonDetector("SPD", dead_time=0.0, dark_count_rate=0.0))
    s.connect(w.p2, d.inp)
    s.terminate_spares()
    return d


def field(s: Setup, t, pieces: int = 1, between=None) -> np.ndarray:
    """The field on PD at the lab times t, in so many calls."""
    out, dt = [], float(t.after[1] - t.after[0])
    for part in np.array_split(t.after, pieces):
        at = LabTimes(t.start, part)
        out.append(synthesize(trace(s), [s["PD"]], at, dt)[s["PD"]])
        if between:
            between()
    return np.concatenate([sum(f.values()) for f in out])


# ---- the engine ----------------------------------------------------------------------
@pytest.mark.parametrize("start", [5e-4, -3e-7, 777_777.7])
@pytest.mark.parametrize(
    "light, source", [*((k, None) for k in KINDS), ("driven", _Hum)]
)
def test_a_record_in_pieces_is_one_record(light, source, start):
    """To the last bit, whatever happens in between: another instrument looks, at
    another time and with other bins, and the lab clock moves on. (Each call traces the
    bench at the room's temperature of its own moment, which turns all of the field.)"""
    s, c = bench(light, 1e3, source=source, arm=40e3 if light == "walk" else 11.0)
    photodiode(s, c.b1)
    t = LabTimes(start, np.arange(400) * 5e-6)  # 2 ms
    whole = field(s, t)
    power = np.abs(whole) ** 2
    assert np.ptp(power) > 0.3 * power.mean()

    def meanwhile():
        s.clock += 0.0123
        field(s, LabTimes(s.clock, np.arange(50) * 1.3e-9))

    pieces = field(s, t, 7, meanwhile)
    if light == "room":
        assert np.allclose(np.abs(pieces) ** 2, power, rtol=1e-6)
    else:
        assert np.array_equal(pieces, whole)


@pytest.mark.parametrize("arm", [1.0, 2.0, 1001.0])
def test_a_lasers_phase_goes_on_behind_any_interferometer(arm):
    """Over the end of a piece as within one: with arms alike, 1 m and 1 km apart."""
    s, c = bench("walk", 1e6, arm=arm)
    photodiode(s, c.b1)
    t = LabTimes(12.5, np.arange(3000) * 1e-9)
    assert np.array_equal(field(s, t, 5), field(s, t))


def test_a_laser_may_give_one_phase_for_all_times():
    s = Setup("still")
    s.add(_Still("L1", mode="cw", power_dbm=0.0), Photodiode("PD"))
    s.connect(s["L1"].out, s["PD"].inp)
    got = np.abs(field(s, LabTimes(0, np.arange(40) * 1e-9), 4))
    assert np.allclose(got, got[0]) and got[0] > 0


def test_paths_that_are_equally_late_carry_the_same_light():
    """It is computed once for them, and paths that differ get their own."""
    s, c = bench("walk", 1e7, arm=3.0)
    spy, laser = [], s["L1"]
    real = type(laser).phase
    s.connect(c.b1, s.add(Photodiode("PD")).inp)
    s.connect(c.b2, s.add(Photodiode("PD2")).inp)
    s.terminate_spares()
    with pytest.MonkeyPatch.context() as m:
        m.setattr(Laser, "phase", lambda self, t: spy.append(t.shape) or real(self, t))
        t = np.arange(500) * 1e-9
        out = synthesize(trace(s), [s["PD"], s["PD2"]], t, 1e-9)
    assert spy == [(2, 500)]  # four paths, two lengths
    power = sum(np.abs(out[d][WL]) ** 2 for d in (s["PD"], s["PD2"]))
    assert np.ptp(power) < 1e-9 * power.mean() and np.ptp(np.abs(out[s["PD"]][WL])) > 0


# ---- instruments beside each other ---------------------------------------------------
def trace_delays(s: Setup, d) -> list[float]:
    return trace(s).delays(d)


def watched(s: Setup, monkeypatch) -> list:
    """What the instruments look at from now on: (lab times, the power there)."""
    seen = []

    def spy(net, dets, t, dt, offsets=None, *args):
        out = synthesize(net, dets, t, dt, offsets, *args)
        for d in dets:
            at = LabTimes.of(t) + dt / 2 + (offsets or {}).get(d, 0.0)
            seen.append((at, np.abs(sum(out[d].values())) ** 2))
        return out

    for module in (ins, engine):
        monkeypatch.setattr(module, "synthesize", spy)
    return seen


def test_two_scopes_behind_one_laser_see_the_same_light(monkeypatch):
    """With the same settings to the last bit. In bins ten times as long it is the same
    light too, as near as the centers of their bins lie together."""
    s, c = bench("walk", 1e6, arm=101.0)
    pd = photodiode(s, c.b1)
    seen, slow = watched(s, monkeypatch), dict(bandwidth=1e8, sample_rate=1e9)
    for k, settings in enumerate(({}, {}, slow)):
        osc = s.add(Oscilloscope(f"OSC-{k}", trigger="free", timebase=1e-7))
        s.disconnect(pd.rf)
        s.connect(pd.rf, osc.set(**settings).ch1)
        osc.acquire(trace(s), np.random.default_rng(k))
    (t, first), (_, second), (coarse, third) = seen
    assert np.array_equal(first, second) and np.ptp(first) > 0.5 * first.max()
    inside = (coarse.after > 0) & (coarse.after < 1e-6)
    near = np.searchsorted(t.after, coarse.after[inside])
    assert near.size == 999 and np.std(third[inside] - first[near]) < 0.03 * np.ptp(
        first
    )


def test_the_phase_goes_on_from_sweep_to_sweep():
    """20 km between the arms and 3 kHz of linewidth take the light through its fringe
    in 0.1 ms, and only some 0.2 rad further in the 1 µs from one sweep to the next. The
    phase used to jump anywhere."""
    s, c = bench("walk", 3e3, arm=20e3)
    pd = photodiode(s, c.b1)
    osc = s.add(Oscilloscope("OSC", trigger="free", timebase=1e-7, adc_bits=0))
    s.connect(pd.rf, osc.ch1)
    runner, means, light = Runner(s, seed=3), [], []
    for k in range(200):
        means.append(runner.acquire(osc)["ch1"].data.mean())
        t = LabTimes(k * 1e-6, np.arange(20) * 5e-8)
        light.append(np.mean(np.abs(field(s, t)) ** 2))
    assert np.ptp(means) > 0.5 * max(means)
    assert np.std(np.diff(means)) < 0.12 * np.ptp(means)
    assert np.corrcoef(means, light)[0, 1] > 0.999  # as the light does without a scope


def test_a_scope_and_an_analyzer_see_one_intensity_noise(monkeypatch):
    """Two instruments on one photodiode's light, at the same lab time."""
    s = Setup("rin", seed=5)
    ld = s.add(Laser("LD", mode="cw", power_dbm=0.0, rin_db_hz=-110.0))
    pd = s.add(Photodiode("PD"))
    s.connect(ld.out, pd.inp)
    esa = s.add(SpectrumAnalyzer("ESA", start_freq=0.0, stop_freq=1e9, rbw=1e6))
    s.connect(pd.rf, esa.inp)
    seen = watched(s, monkeypatch)
    esa.acquire(trace(s), np.random.default_rng(1))
    s.disconnect(pd.rf)
    osc = s.add(Oscilloscope("OSC", trigger="free", timebase=1e-7, adc_bits=0))
    s.connect(pd.rf, osc.ch1)
    osc.acquire(trace(s), np.random.default_rng(2))
    (t1, p1), (t2, p2) = seen
    grid = np.arange(0.0, 9e-7, 4e-9)
    both = [
        np.array([p[(a <= x) & (x < a + 4e-9)].mean() for a in grid])
        for x, p in ((np.asarray(t1), p1), (np.asarray(t2), p2))
    ]
    assert np.std(both[0]) > 0.005 * both[0].mean()
    assert np.corrcoef(both)[0, 1] > 0.9


def test_a_rewound_bench_shows_the_same_light(monkeypatch):
    s, c = bench("walk", 1e6, arm=101.0)
    pd = photodiode(s, c.b1)
    osc = s.add(Oscilloscope("OSC", trigger="free", timebase=1e-7))
    s.connect(pd.rf, osc.ch1)
    runner, seen = Runner(s), watched(s, monkeypatch)
    for _ in range(3):
        runner.acquire(osc)
    s.rewind()
    for _ in range(3):
        runner.acquire(osc)
    first, again = seen[:3], seen[3:]
    for (_, p), (_, q) in zip(first, again, strict=True):
        assert np.array_equal(p, q)
    assert not np.allclose(first[0][1], first[1][1])


# ---- the time tagger -----------------------------------------------------------------
@pytest.mark.parametrize("light", KINDS)
def test_a_time_tagger_reads_the_same_in_chunks(light, monkeypatch):
    """4 ms of light that changes twice a millisecond, in chunks of 0.1 ms."""
    s, c = bench(light, 500.0, arm=40e3 if light == "walk" else 11.0)
    d = clicker(s, c.b2, 77.0)
    tagger = s.add(PhotonCounter("T", bin_rate=1e7, slots=40_000))
    s.connect(d.out, tagger.ch1)
    seen = watched(s, monkeypatch)
    for tagger.chunk in (10**6, 1_000):
        tagger.acquire(trace(s), np.random.default_rng(1), at=0)
    (_, whole), *parts = seen
    assert len(parts) == 40 and np.ptp(whole) > 0.3 * whole.max()
    assert np.array_equal(np.concatenate([p for _, p in parts]), whole)


def test_a_protocols_tagger_sees_the_phase_that_the_labs_scope_sees(monkeypatch):
    """It works on a copy of the bench, in one bin of 1 µs per pulse, and the scope in
    bins of 0.2 ns. Both look at a 1 MHz laser behind arms five pulses apart, one at
    each output of the last coupler: where a pulse is bright for one, it is dark for the
    other."""
    s, c = bench("walk", 1e6, arm=1021.0)
    early, late = sorted(trace_delays(s, photodiode(s, c.b1)))
    rate = 5 / (late - early)
    s["L1"].set(mode="pulsed", rep_rate=rate, pulse_width=10e-9)
    s.disconnect(c.b2)
    d = clicker(s, c.b2, 77.0)
    tagger = s.add(PhotonCounter("T", slots=60, compensate_delay=True))
    osc = s.add(Oscilloscope("OSC", trigger="free", timebase=1e-6, adc_bits=0))
    s.connect(d.out, tagger.ch1)
    s.connect(s["PD"].rf, osc.ch1)
    seen, twin = watched(s, monkeypatch), s.copy()
    twin["T"].acquire(trace(twin), np.random.default_rng(1), at=0)
    runner = Runner(s)
    for _ in range(5):
        runner.acquire(osc)
    (pulses, tagged), *shown = seen
    later = min(trace_delays(s, s["PD"])) - min(trace_delays(s, d))
    at, power = (
        np.concatenate(x) for x in zip(*((np.asarray(t), p) for t, p in shown))
    )
    near = [np.argmin(np.abs(at - x - later)) for x in np.asarray(pulses)[10:45]]
    scoped, tagged = power[near], tagged[10:45]
    assert np.ptp(scoped) > 0.5 * scoped.max()
    assert np.corrcoef(tagged, scoped)[0, 1] < -0.998


# ---- the oscilloscope ----------------------------------------------------------------
def test_a_record_far_from_its_trigger_sees_the_room_of_its_own_time():
    """Milliseconds after the edge on CH2 the room has moved on. The light is what the
    bench gives with the lab clock at that time."""
    s, c = bench("room", 50.0)
    pd = photodiode(s, c.b1)
    fg = s.add(ArbitraryWaveformGenerator("SYNC", ch1_shape="square", ch1_freq=1e5))
    osc = s.add(Oscilloscope("OSC", timebase=1e-6, trigger="edge", bandwidth=1e6))
    osc.set(trigger_source="ch2", trigger_level=0.0, adc_bits=0)
    s.connect(pd.rf, osc.ch1)
    s.connect(fg.ch1, osc.ch2)
    seen, want = [], []
    for after in (0.0, 2e-3, 5e-3, 8e-3):
        osc.h_position, s.clock = after, 0.0
        res = osc.acquire(trace(s), np.random.default_rng(1))
        assert res.triggered
        seen.append(res["ch1"].data.mean())
        s.clock = after
        want.append(sum(trace(s).mean_powers(pd).values()) * pd.responsivity(1550e-9))
    assert np.ptp(want) > 0.5 * max(want)
    assert np.allclose(seen, want, atol=0.03 * max(want))


def test_a_beat_keeps_its_phase_from_the_trigger_however_far_the_record_is():
    """Lasers 1 MHz apart: 1 ms after the rising edge that triggered, 1000 periods, the
    beat rises again."""
    s, c = bench("beat", 1e6)
    pd = photodiode(s, c.b1)
    osc = s.add(Oscilloscope("OSC", timebase=1e-6, trigger="edge", adc_bits=0))
    osc.trigger_level = sum(trace(s).mean_powers(pd).values()) * pd.responsivity(
        1.55e-6
    )
    s.connect(pd.rf, osc.ch1)
    for after in (0.0, 1e-3):
        osc.h_position = after
        res = osc.acquire(trace(s), np.random.default_rng(2))
        turn = np.mean((res["ch1"].data) * np.exp(-2j * math.pi * 1e6 * res.t))
        assert res.triggered and abs(np.angle(turn * 1j)) < 0.15


@pytest.mark.parametrize("light", KINDS)
def test_a_sweep_that_pauses_shows_the_same(light, monkeypatch):
    """In the lab a long sweep of clicks goes on frame after frame. In between, another
    scope records the bench, and the lab clock moves on."""
    monkeypatch.setattr(ins, "PIECE", 20_000)
    s, c = bench(light, 2e4, arm=1001.0 if light == "walk" else 11.0)
    d = clicker(s, c.b2, 74.0)
    osc = s.add(Oscilloscope("OSC", timebase=2e-5, trigger="free", adc_bits=0))
    s.connect(d.out, osc.ch1)
    s.disconnect(c.b1)
    pd = photodiode(s, c.b1)
    other = s.add(Oscilloscope("OSC-2", timebase=1e-7, trigger="free"))
    s.connect(pd.rf, other.ch1)
    net, traces = trace(s), []
    for disturbed in (False, True):
        s.rewind()
        sweep, rng = osc.sweep(net, np.random.default_rng(1)), np.random.default_rng(2)
        pauses = 0
        while True:
            try:
                next(sweep)
            except StopIteration as end:
                traces.append(end.value["ch1"].data)
                break
            pauses += 1
            if disturbed:
                s.clock += 0.067113  # 1342.26 periods of the light
                other.acquire(net, rng)
        assert pauses == 10
    assert traces[0].std() > 0 and np.array_equal(*traces)


# ---- the power meter -----------------------------------------------------------------
@pytest.mark.parametrize("freq, averaging", [(100.0, 0.1), (3.0, 0.1), (0.5, 2.0)])
def test_a_power_meter_averages_over_a_moving_room(freq, averaging):
    """Its looks go on through the averaging time, and so does the room. A weak drive in
    one arm keeps the light from having a formula."""
    s, c = bench("room", freq)
    s["FG"].ch1_vpp, s.averaging_time = 0.01, averaging
    pm = s.add(PhaseModulator("PM"))
    s.disconnect(s["C1"].b1)
    s.disconnect(c.a1)
    s.connect(s["C1"].b1, pm.p1, length=1.0)
    s.connect(pm.p2, c.a1, length=1.0)
    hum = s.add(ArbitraryWaveformGenerator("HUM", ch1_shape="sine", ch1_freq=7.3e6))
    hum.ch1_vpp = 1e-6
    s.connect(hum.ch1, pm.rf)
    meter = s.add(PowerMeter("M"))
    s.connect(c.b1, meter.inp)
    s.terminate_spares()

    def now(clock: float) -> float:
        s.clock = clock
        paths = trace(s).paths[meter]
        return s["L1"].power * abs(sum(p.amp for p in paths)) ** 2

    want = np.mean([now((k + 0.5) / 300 * averaging) for k in range(300)])
    s.clock = 0.0
    s.add(Attenuator("fresh"))  # a changed bench: the mean starts again
    read = next(iter(trace(s).mean_powers(meter).values()))
    assert abs(read - want) < min(4 * read.error, 0.03 * want)
