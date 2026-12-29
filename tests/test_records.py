"""A record that takes several calls of ``synthesize()`` is still one record: the room,
the generators and the lasers' phases run on from each call to the next. A time tagger's
chunks used to put the room back to the lab clock, start free-running generators anew
and draw new laser phases, and so did other instruments in their own ways."""

import math

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    Coupler,
    IntensityModulator,
    Laser,
    Oscilloscope,
    PhaseModulator,
    Photodiode,
    PhotonCounter,
    PowerMeter,
    RoomTemperatureController,
    Setup,
    SinglePhotonDetector,
)
from phoq import instruments as ins
from phoq.engine import synthesize, trace

KINDS = ("room", "driven", "beat")


class _Hum(ArbitraryWaveformGenerator):
    """A source of the user's own: a sine whose phase its ``start()`` draws."""

    def start(self, rng):
        self.turn = rng.uniform(0, 2 * math.pi)

    def is_static(self, channel):
        return False

    def voltage(self, channel, t_mod, t_emit=None):
        return 2 + 1.6 * np.sin(2 * math.pi * self.ch1_freq * t_mod + self.turn)


class _Still(Laser):
    """A laser of the user's own whose phase is one number."""

    def phase(self, t, rng):
        return 0.0


def bench(light: str, freq: float, linewidth: float = 0.0, source=None):
    """Light that changes ``freq`` times a second, on both outputs of the coupler C:
    behind an interferometer with 10 m between its arms, in a "room" that swings by
    20 mK; "driven" by a free-running generator; or the "beat" of two lasers."""
    s = Setup("record", seed=1)
    c = s.add(Coupler("C"))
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
    first, room = s.add(Coupler("C1"), RoomTemperatureController("RTC"))
    fg.set(ch1_vpp=0.02, ch1_offset=0.0)
    s.connect(fg.ch1, room.mod)
    s.connect(out, first.a1)
    s.connect(first.b1, c.a1, length=1.0)
    s.connect(first.b2, c.a2, length=11.0)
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


def power(s: Setup, t, carry=None, seed: int = 1, between=None) -> np.ndarray:
    """The power on PD at the times t, in one call or, given a ``carry``, in four."""
    rng, out, net = np.random.default_rng(seed), [], trace(s)
    for part in np.split(t, 4) if carry is not None else [t]:
        fields = synthesize(net, [s["PD"]], part, t[1] - t[0], rng, carry=carry)
        out.append(sum(np.abs(E) ** 2 for E in fields[s["PD"]].values()))
        if between:
            between()
    return np.concatenate(out)


# ---- the engine ----------------------------------------------------------------------
@pytest.mark.parametrize("light, source", [*zip(KINDS, [None] * 3), ("driven", _Hum)])
def test_a_record_in_several_calls_is_one_record(light, source):
    """The light is the same as in one call, whatever happens in between: another
    instrument starts the generator for a record of its own, and the lab clock moves
    on. Without a ``carry`` every call is a record of its own: a free-running generator
    starts anew, and so do the phases of two lasers. The room is what it is at that
    time, whoever asks."""
    s, c = bench(light, 1e3, source=source)
    photodiode(s, c.b1)
    t = 5e-4 + np.arange(400) * 5e-6  # 2 ms
    whole = power(s, t)
    assert np.ptp(whole) > 0.3 * whole.mean()

    def meanwhile():
        s.clock += 0.0123
        power(s, t[:50], seed=9)

    parts = power(s, t, {}, between=meanwhile)
    assert np.allclose(parts, whole, rtol=1e-6)
    s.clock = 0.0
    alone = [power(s, part, seed=k) for k, part in enumerate(np.split(t, 4))]
    alike = np.allclose(
        np.concatenate(alone), whole, rtol=1e-6 if light == "room" else 0.1
    )
    assert alike == (light == "room")


def test_a_lasers_phase_steps_over_the_end_of_a_call_as_within_it():
    """Its random walk goes on: over 1 µs its variance grows by 2π·Δν·1 µs, 0.126 rad²
    for a linewidth of 20 kHz, and its mean by the detuning."""
    s = Setup("walk", seed=1)
    s.add(Laser("L1", mode="cw", linewidth=20e3, detuning=1e5), Photodiode("PD"))
    s.connect(s["L1"].out, s["PD"].inp)
    net, rng, steps = trace(s), np.random.default_rng(1), []
    for _ in range(300):
        carry, last = {}, None
        for k in range(4):
            t = (10 * k + np.arange(10)) * 1e-6
            E = synthesize(net, [s["PD"]], t, 1e-6, rng, carry=carry)[s["PD"]]
            E = next(iter(E.values()))
            if last is not None:
                steps.append(np.angle(E[0] / last))
            last = E[-1]
    assert np.mean(steps) == pytest.approx(2 * math.pi * 0.1, abs=0.05)
    assert np.var(steps) == pytest.approx(2 * math.pi * 0.02, rel=0.15)


def test_a_laser_may_give_one_phase_for_all_times():
    s = Setup("still")
    s.add(_Still("L1", mode="cw", power_dbm=0.0), Photodiode("PD"))
    s.connect(s["L1"].out, s["PD"].inp)
    got = power(s, np.arange(40) * 1e-9, {})
    assert np.allclose(got, got[0]) and got[0] > 0


def test_running_on_draws_no_random_numbers_of_the_record():
    """So a record in which no two lasers interfere has the same clicks as ever."""
    s, c = bench("driven", 1e3, linewidth=1e5)
    s["FG"].set(trigger="laser", jitter=0.0)
    photodiode(s, c.b1)
    net, t, states = trace(s), np.arange(100) * 1e-6, []
    for carry in (None, {}):
        rng = np.random.default_rng(1)
        for k in range(3):
            synthesize(net, [s["PD"]], t + k * 1e-4, 1e-6, rng, carry=carry)
        seeds = rng.bit_generator.seed_seq
        states.append((rng.bit_generator.state, seeds.n_children_spawned))
    assert states[0] == states[1]


# ---- the time tagger -----------------------------------------------------------------
@pytest.mark.parametrize("light", KINDS)
def test_a_time_tagger_reads_the_same_in_chunks(light):
    """4 ms of light that changes twice a millisecond, in chunks of 0.1 ms."""
    s, c = bench(light, 500.0)
    d = clicker(s, c.b2, 77.0)
    tagger = s.add(PhotonCounter("T", bin_rate=1e7, slots=40_000))
    s.connect(d.out, tagger.ch1)

    def clicks(chunk: int) -> np.ndarray:
        """Clicks per bin in every 0.1 ms."""
        tagger.chunk = chunk
        res = tagger.acquire(trace(s), np.random.default_rng(1), at=0)
        return res.clicks["ch1"].reshape(40, -1).mean(axis=1)

    whole, parts = clicks(10**6), clicks(1_000)
    assert np.ptp(whole) > 0.1 and abs(parts - whole).max() < 0.08
    assert np.corrcoef(whole, parts)[0, 1] > 0.98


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


def test_a_search_for_the_edge_starts_a_generator_once(monkeypatch):
    """The scope waits on through one stretch of signal after the other."""
    s = Setup("search", seed=1)
    fg = s.add(ArbitraryWaveformGenerator("FG", trigger="free", ch1_shape="square"))
    osc = s.add(Oscilloscope("OSC", timebase=1e-8, trigger="edge", trigger_level=0.0))
    s.connect(fg.ch1, osc.ch1)
    fg.ch1_freq = 5e4  # an edge every 20 µs
    starts, stretches, real = [], [], Oscilloscope._simulate
    monkeypatch.setattr(
        ArbitraryWaveformGenerator,
        "start",
        lambda self, rng: starts.append(self) or setattr(self, "_epoch", 1e-6),
    )
    monkeypatch.setattr(
        Oscilloscope,
        "_simulate",
        lambda self, *args: stretches.append(1) or real(self, *args),
    )
    osc.acquire(trace(s), np.random.default_rng(3))
    assert len(stretches) > 2 and len(starts) == 1


@pytest.mark.parametrize("light", KINDS)
def test_a_sweep_that_pauses_shows_the_same(light, monkeypatch):
    """In the lab a long sweep of clicks goes on frame after frame. In between, another
    scope starts the generator for a record of its own, and the lab clock moves on."""
    monkeypatch.setattr(ins, "PIECE", 20_000)
    s, c = bench(light, 2e4)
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
