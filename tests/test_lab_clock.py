"""One time for the whole bench, the lab clock: every record is a stretch of it, an
instrument's records follow one another, ``rewind()`` goes back to look again, and a
protocol's blocks start where the clock says."""

from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    Coupler,
    IntensityModulator,
    Laser,
    Oscilloscope,
    Photodiode,
    PhotonCounter,
    PowerMeter,
    RoomTemperatureController,
    Runner,
    Setup,
    SinglePhotonDetector,
    SpectrumAnalyzer,
    server,
)
from phoq.engine import trace
from phoq.parties import Experiment, load_protocol

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
INSTRUMENTS = ("OSC", "ESA", "CNT")


def bench(**scope) -> Setup:
    """10 MHz pulses on a photodiode with a scope and, dimmed, on a detector that is
    dead for long with a time tagger. Beside them a CW laser on a photodiode with an
    analyzer."""
    s = Setup("clock", seed=1)
    split = s.add(Coupler("BS"))
    s.connect(s.add(Laser("LD", rep_rate=10e6, pulse_width=2e-9)).out, split.a1)
    s.connect(split.b1, s.add(Photodiode("PD")).inp)
    s.connect(s["PD"].rf, s.add(Oscilloscope("OSC", **scope)).ch1)
    dim = [Attenuator(f"V{k}", attenuation_db=40.0) for k in (1, 2)]
    spd = SinglePhotonDetector("SPD", dead_time=2.5e-6, timing_jitter=1e-10)
    s.chain(*dim, spd, PhotonCounter("CNT", slots=2_000))
    s.connect(split.b2, dim[0].p1)
    esa = SpectrumAnalyzer("ESA", stop_freq=50e6, rbw=1e6, points=101)
    s.chain(Laser("CW", mode="cw"), Photodiode("PD-2"), esa)
    return s


def numbers(res) -> np.ndarray:
    """All that a result holds in numbers, but not when it was taken."""
    if hasattr(res, "channels"):
        return np.append(res.t, res["ch1"].data)
    if hasattr(res, "level"):
        return np.append(res.level, res.bin_power)
    return res.timestamps("ch1", since=res.t0)


def stretch(res) -> tuple[float, float]:
    """The lab times at which a record starts and ends."""
    if hasattr(res, "channels"):
        return res.lab_time + res.t[0], res.lab_time + res.t[-1] + res.dt
    if hasattr(res, "level"):
        return res.lab_time, res.lab_time + 1.5 / res.rbw
    return res.t0, res.t0 + res.duration


# ---- records follow one another ------------------------------------------------------
@pytest.mark.parametrize(
    "scope",
    [
        dict(trigger="free"),
        dict(),
        dict(h_position=3e-7),
        dict(h_position=-3e-7),
        dict(trigger="edge", trigger_level=1e-3),
        dict(trigger="edge", trigger_level=1e-3, h_position=3e-3),
        dict(trigger="edge", trigger_level=1e-3, h_position=-3e-3),
        dict(trigger="edge", trigger_level=10.0),
    ],
    ids=lambda d: "-".join(f"{v:g}" if v != str(v) else v for v in d.values())
    or "sync",
)
def test_a_scopes_records_follow_one_another(scope):
    """At any trigger, with the record far from it on either side, and with no edge."""
    s = bench(**scope)
    runner, last, triggers = Runner(s, seed=2), 0.0, []
    for _ in range(3):
        res = runner.acquire("OSC")
        begins, ends = stretch(res)
        assert begins >= last - 1e-15 and res.triggered == (
            res.trigger != "free" and res.trigger_level < 1.0
        )
        triggers.append(res.lab_time)
        last = ends
    # it waits for a trigger as long as it takes the light to give one, not longer
    waits = np.diff(triggers)
    longest = 2.5e-5 if scope.get("trigger_level", 0) > 1 else 6.1e-3
    assert np.all(waits > 0) and np.all(waits < longest)


def test_free_records_leave_no_gap():
    s = bench(trigger="free")
    runner = Runner(s, seed=2)
    for name in INSTRUMENTS:
        records = [stretch(runner.acquire(name)) for _ in range(4)]
        assert records[0][0] == 0.0
        for (_, ended), (begins, _) in zip(records, records[1:]):
            assert begins == pytest.approx(ended, rel=1e-9)


def test_a_search_for_an_edge_goes_on_in_the_next_sweep():
    """A pulse every 100 µs, of which a sweep searches some 25: the sweeps find it one
    after the other, and do not start over."""
    s = bench(trigger="edge", trigger_level=1e-3)
    s["LD"].set(rep_rate=1e4, power_dbm=-30.0)  # the same energy per pulse
    runner = Runner(s, seed=2)
    sweeps = [runner.acquire("OSC") for _ in range(20)]
    late = np.array([r.lab_time for r in sweeps if r.triggered]) * 1e4  # in periods
    assert len(late) >= 3 and np.array_equal(
        np.diff(np.rint(late)), [1] * (len(late) - 1)
    )
    assert np.abs(late - np.rint(late)).max() < 1e-3


def test_records_start_at_the_lab_clock_once_it_is_past_the_last():
    s = bench(trigger="free")
    runner = Runner(s, seed=2)
    for clock in (0.0, 1.0, 1.0, 123.456):
        s.clock = clock
        for name in INSTRUMENTS:
            before, begins = s[name].recorded_until, stretch(runner.acquire(name))[0]
            due = clock if before is None else max(clock, float(before))
            assert due - 6e-8 <= begins < due + 6e-8  # a tagger's bin holds the time


def test_every_instrument_says_when_it_looked():
    """One symbol in a thousand of a 1 ms pattern lets light through: the scope sees it,
    the tagger counts it and the analyzer has a DC, at the same lab times."""
    s = Setup("when", seed=1)
    laser, im, split = s.add(
        Laser("LD", mode="cw", power_dbm=0.0),
        IntensityModulator("IM", extinction_db=60.0),
        Coupler("BS"),
    )
    awg = s.add(ArbitraryWaveformGenerator("AWG"))
    lit = np.zeros(1000)
    lit[700] = 1.0
    awg.set_pattern("ch1", im.voltage_for(lit), rate=1e6)
    s.connect(laser.out, im.p1)
    s.connect(awg.ch1, im.rf)
    s.connect(im.p2, split.a1)
    voa, spd = s.add(
        Attenuator("VOA", attenuation_db=60.0),
        SinglePhotonDetector("SPD", dead_time=0.0),
    )
    s.connect(split.b1, voa.p1)
    s.connect(voa.p2, spd.inp)
    pd, esa = s.add(Photodiode("PD"), SpectrumAnalyzer("ESA", stop_freq=1e9, rbw=1e7))
    s.connect(split.b2, pd.inp)
    osc = s.add(Oscilloscope("OSC", trigger="free", timebase=2e-4))
    tagger = s.add(PhotonCounter("CNT", bin_rate=1e8, slots=200_000))
    s.connect(pd.rf, osc.ch1)
    s.connect(spd.out, tagger.ch1)
    runner, delay = Runner(s, seed=3), min(trace(s).delays(pd))
    s.clock = 7.0004
    scope, counter = runner.acquire("OSC"), runner.acquire("CNT")
    shown = scope.lab_time + scope.t[scope["ch1"].data > 0.5 * scope["ch1"].data.max()]
    stamps = counter.timestamps("ch1")
    stamps = stamps[np.abs(stamps % 1e-3 - 7e-4 - delay) < 2e-6]
    assert stamps.size > 50
    for seen in (shown, stamps):
        in_pattern = (seen - delay) % 1e-3 * 1e6
        assert in_pattern.min() > 699.4 and in_pattern.max() < 700.6
        assert np.unique(np.floor(seen * 1e3)).tolist() == [7000.0, 7001.0]
    s.disconnect(pd.rf)
    s.connect(pd.rf, esa.inp)
    dc = []
    for s.clock in (8.0005, 8.0007 + delay, 8.0009):
        res = runner.acquire("ESA")
        assert res.lab_time == s.clock
        dc.append(res.dc_power)
    assert dc[1] > 1e3 * max(dc[0], dc[2], 1e-30)


def test_a_record_ahead_of_the_clock_sees_the_room_of_its_own_time():
    """The scope's fifth record is 40 ms after the lab clock, and the room has moved on:
    the interferometer gives what it gives with the clock there."""
    s = Setup("room", seed=1)
    laser, a, b = s.add(
        Laser("LD", mode="cw", linewidth=0.0), Coupler("A"), Coupler("B")
    )
    pd, osc = s.add(
        Photodiode("PD"), Oscilloscope("OSC", trigger="free", timebase=1e-3)
    )
    s.connect(laser.out, a.a1)
    s.connect(a.b1, b.a1, length=1.0)
    s.connect(a.b2, b.a2, length=3.0)
    s.connect(b.b1, pd.inp)
    s.connect(pd.rf, osc.ch1)
    room = s.add(RoomTemperatureController("RTC", gain=0.02))
    fg = s.add(ArbitraryWaveformGenerator("FG", ch1_shape="sine", ch1_freq=5.0))
    s.connect(fg.ch1, room.mod)
    runner, seen, want = Runner(s, seed=1), [], []
    for _ in range(5):
        res = runner.acquire("OSC")
        seen.append(res["ch1"].data.mean())
    assert res.lab_time == pytest.approx(0.04)
    for k in range(5):
        s.clock = k * 0.01 + 0.005
        want.append(sum(trace(s).mean_powers(pd).values()) * pd.responsivity(1550e-9))
    assert np.ptp(want) > 0.3 * max(want)
    assert np.allclose(seen, want, atol=0.03 * max(want))


# ---- going back ----------------------------------------------------------------------
@pytest.mark.parametrize("back_to", [0.0, 2.0])
def test_after_a_rewind_an_instrument_takes_the_same_record_again(back_to):
    """With the same random numbers, whatever it has recorded in between."""
    s = bench()
    s["ESA"].trace = "average"
    s.clock = back_to
    first = {name: Runner(s, seed=4).acquire(name) for name in INSTRUMENTS}
    meanwhile = Runner(s, seed=9)
    for name in INSTRUMENTS:
        for _ in range(3):
            meanwhile.acquire(name)
        assert not np.array_equal(
            numbers(meanwhile.acquire(name)), numbers(first[name])
        )
    s.clock = 5.0
    s.rewind(back_to)
    assert s.clock == back_to
    for name in INSTRUMENTS:
        again = Runner(s, seed=4).acquire(name)
        assert np.array_equal(numbers(again), numbers(first[name]))
        assert stretch(again) == stretch(first[name])


def test_a_rewind_forgets_a_running_dead_time():
    """The record before ended with a dead detector, and the new one starts where that
    one did."""
    s = bench()
    runner = Runner(s, seed=4)
    while not any(s["CNT"]._blind.values()):
        res = runner.acquire("CNT")
    s.rewind(res.t0 + res.duration)
    assert not s["CNT"]._blind
    assert runner.acquire("CNT").start == res.start + res.slots


def test_a_rewind_only_goes_back():
    s = bench(trigger="free")
    Runner(s, seed=1).acquire("CNT")  # 200 µs, ahead of the clock
    with pytest.raises(ValueError, match="until 0.0002 s of lab time, not yet 0.1 s"):
        s.rewind(0.1)
    s.rewind(1e-4)  # behind the tagger, if not behind the clock
    assert s.clock == 1e-4
    for name in INSTRUMENTS:
        assert stretch(Runner(s, seed=1).acquire(name))[0] == pytest.approx(1e-4)


def test_a_clock_set_back_takes_the_instruments_with_it():
    s = bench(trigger="free")
    runner = Runner(s, seed=1)
    s.clock = 3.0
    runner.acquire("OSC")
    s.clock = 1.0
    assert (
        runner.acquire("OSC").lab_time == 1.0 and s.clock_source == "set by the script"
    )


@pytest.mark.parametrize("units", ["dBm", "dBc/Hz"])
def test_a_run_repeats(units):
    """Also with an averaged trace, and with levels relative to the DC, which the last
    sweep has measured."""
    s = bench()
    s["ESA"].set(trace="average", units=units)
    s.clock = 0.5
    first, second = s.run(), s.run()
    for name in INSTRUMENTS:
        assert np.array_equal(numbers(first[name]), numbers(second[name]))
        assert stretch(first[name])[0] == pytest.approx(0.5, abs=2e-7)
    assert second["ESA"].sweeps == 1 and s.clock == 0.5


def test_a_power_meter_repeats_after_a_rewind():
    s = Setup("meter", seed=1)
    im, fg = s.add(
        IntensityModulator("IM"), ArbitraryWaveformGenerator("FG", ch1_freq=3e6)
    )
    s.chain(Laser("LD", mode="cw"), im, PowerMeter("M"))
    s.connect(fg.ch1, im.rf)
    s.averaging_time = 0.01
    read = lambda: s.run()["M"].power  # noqa: E731
    first = read()
    s.clock = 4.0
    assert read() != first
    s.rewind()
    assert read() == first


# ---- a protocol's blocks -------------------------------------------------------------
def tagged(*slots: int) -> Setup:
    """10 MHz pulses on a detector per time tagger, which records ``slots`` bins."""
    s = Setup("blocks", seed=1)
    laser, split = s.add(Laser("LD", rep_rate=1e7, power_dbm=-70.0), Coupler("BS"))
    s.connect(laser.out, split.a1)
    for k, n in enumerate(slots, start=1):
        spd = s.add(SinglePhotonDetector(f"SPD-{k}", dead_time=3e-6))
        s.connect(split.ports[f"b{k}"], spd.inp)
        s.connect(spd.out, s.add(PhotonCounter(f"T{k}", slots=n)).ch1)
    return s


@pytest.mark.parametrize("period, starts", [(None, 1e-3), (1e-3, 1e-3), (0.05, 0.05)])
def test_a_block_is_recorded_when_the_lab_clock_says(period, starts):
    s = tagged(10_000)
    s.clock = 7.0  # what the bench did before the run does not count
    Runner(s, seed=1).acquire("T1")
    run = Experiment(s, parties=[], seed=1, block_period=period)
    run.start()
    try:
        for k in range(4):
            batch = run.poll()["T1"]
            assert batch.t0 == s.clock == pytest.approx(k * starts)
            assert batch.start == round(k * starts * 1e7)
            assert s["T1"].recorded_until == Fraction(batch.start + 10_000, 10**7)
            # a record that someone takes in between, as "run all" in the lab does,
            # leaves the next block where it belongs
            Runner(s, seed=k).acquire("T1")
        with pytest.raises(RuntimeError, match="stop it to rewind"):
            s.rewind()
    finally:
        run.stop()
    s.rewind()
    assert s.clock == 0.0


def test_a_shorter_record_starts_with_its_block():
    """Two taggers, one of which records for less long: both start with the block, and
    their stamps stay on one clock."""
    s = tagged(10_000, 4_000)
    run = Experiment(s, parties=[], seed=1)
    for k in range(3):
        a, b = run.poll().values()
        assert (a.start, b.start) == (k * 10_000, k * 10_000)
    assert s.clock_warning is None and s.clock_source == "2 blocks × 1 ms, T1's stream"


def test_a_block_period_is_a_whole_number_of_records():
    s = tagged(10_000)
    with pytest.raises(
        ValueError, match="not a whole number of T1's records of 1 ms"
    ) as e:
        Experiment(s, parties=[], block_period=2.5e-3)
    assert str(e.value).endswith("take 0.002 s or 0.003 s")
    # typed to a few digits, it is taken as what it means
    s["LD"].rep_rate = 312_507_312.5
    length = 10_000 / 312_507_312.5
    run = Experiment(s, parties=[], block_period=float(f"{137 * length:.6g}"))
    run.block = 3
    run.poll()
    assert s["T1"].recorded_until == Fraction(3 * 137 + 1) * 10_000 / Fraction(
        312_507_312.5
    )


def test_an_edit_that_ends_the_period_steps_by_the_record():
    s = tagged(10_000)
    run = Experiment(s, parties=[], seed=1, block_period=3e-3)
    run.poll()
    s["T1"].slots = 20_000
    batch = run.poll()["T1"]
    assert batch.t0 == s.clock == pytest.approx(2e-3)
    assert "is not a whole number of T1's records of 2 ms" in s.clock_warning


@pytest.mark.parametrize("compensated", [True, False])
@pytest.mark.parametrize("name", ["bb84", "cow", "cow_vacuum", "mpqkd"])
def test_stations_find_their_slots_with_a_gap_between_the_blocks(name, compensated):
    """Alice's pattern repeats with every record. In a block that starts three records
    after the last one, the clicks still fall in the slots she filled. So they do when
    the tagger compensates no delay, once the station has found where it stamps the
    first pulse of a block: a whole fiber late."""
    proto = load_protocol(EXAMPLES / name)
    size = {"bb84": dict(pulses=60_000, eve=False), "mpqkd": dict(rounds=300_000)}
    s = proto.build(**size.get(name, dict(slots=60_000)))
    im, tagger, p = s["ALICE-IM"], s["TAGGER"], proto.params
    s["ALICE-LD"].power_dbm += 30.0 if name == "cow_vacuum" else 10.0
    for d in s.of_type(SinglePhotonDetector):
        d.dead_time = 0.0
    if name == "mpqkd":
        s["BOB-LD"].power_dbm = -90.0  # Alice's light alone
    net, t0 = trace(s), 0.0
    if not compensated:
        tagger.compensate_delay = False
        wired = {ch: tagger.ports[ch].peer for ch in tagger.inputs}
        t0 = min(
            t + getattr(tagger, f"{ch}_delay")
            for ch, port in wired.items()
            if port is not None
            for t in net.delays(port.component, s["ALICE-LD"])
        )
        assert t0 > 1e-5  # thousands of slots, within a record
    length = tagger.record_time(net)
    # Alice fills the slots of the first third of a block. COW's are two symbols long,
    # the pulse and then dark.
    symbols, rate = (2, p.rate) if name.startswith("cow") else (1, p.rep_rate)
    slots = round(length * Fraction(rate))
    drive = np.zeros(slots * symbols)
    drive[: slots * symbols // 3 : symbols] = 1.0
    s["ALICE-AWG"].set_pattern("ch1", im.voltage_for(drive), symbols * rate)
    runner = Runner(s, seed=1)
    for block in (0, 3, 6):
        s.clock = float(block * length)
        clicked = proto.read_tagger(runner.acquire("TAGGER"), p, t0)
        at = np.concatenate([np.flatnonzero(c) for c in clicked.values()])
        assert at.size > 40 and np.mean(at <= slots // 3) > 0.9, (block, at.size)


# ---- the lab -------------------------------------------------------------------------
@pytest.fixture
def lab(monkeypatch):
    """A lab whose wall clock the test turns: ``lab.wait(seconds)``."""
    now = [1000.0]
    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])
    s = bench(trigger="free", timebase=0.1)  # a record of 1 s
    s["OSC"].set(bandwidth=1e6, max_points=1_000)
    s["CNT"].set(slots=20_000)  # 2 ms
    lab = server.LabSession(s)
    lab.wait = lambda t: now.__setitem__(0, now[0] + t)
    return lab


def frames(lab, name: str) -> list[dict]:
    msgs = lab.tick(True)
    return [
        m[m["type"]]
        for m in msgs
        if m["type"] in ("frame", "counter") and m[m["type"]]["instrument"] == name
    ]


def test_a_record_of_a_second_takes_a_second_in_the_lab(lab):
    """So the scope never runs ahead of the lab clock, which all other parts are at."""
    seen = []
    for _ in range(30):
        seen += frames(lab, "OSC")
        lab.wait(0.125)
    assert [f["lab_time"] for f in seen] == pytest.approx([0.0, 1.0, 2.0, 3.0])
    assert len(frames(lab, "CNT")) == 1  # a short record is long over


@pytest.mark.parametrize(
    "change",
    [
        lambda s: s["LD"].set(power_dbm=-5.0),
        lambda s: s["OSC"].set(timebase=1e-6),
        lambda s: s["OSC"].set(ch1_scale=0.5),
    ],
    ids=["another part's", "its own", "a scale"],
)
def test_a_change_shows_at_once(lab, change):
    """And from the lab clock on, not after a record that is a second long."""
    assert len(frames(lab, "OSC")) == 1
    lab.wait(0.125)
    assert not frames(lab, "OSC")
    change(lab.setup)
    (frame,) = frames(lab, "OSC")
    assert frame["lab_time"] == pytest.approx(0.125)


def test_a_scope_beside_a_protocol_goes_back_to_the_clock_with_every_block():
    """The blocks take the lab far longer than they last, so the scope does not wait. It
    looks further into the block with every frame, and starts again when the parties
    load the next patterns."""
    s = bench(trigger="free", timebase=2e-6)
    lab = server.LabSession(s, parties=[])
    lab.experiment = Experiment(s, parties=[], seed=1, lock=lab.lock)
    begins = [frames(lab, "OSC")[0]["lab_time"] for _ in range(3)]
    assert begins == pytest.approx([0.0, 2e-5, 4e-5])
    s["LD"].power_dbm = -1.0
    assert frames(lab, "OSC")[0]["lab_time"] == 0.0
    blinds = s["CNT"].recorded_until
    s["LD"].power_dbm = -2.0
    assert s["CNT"].recorded_until is blinds  # a time tagger goes by the blocks
