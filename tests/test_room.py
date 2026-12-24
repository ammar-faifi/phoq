"""The room temperature controller: one per setup, read at the lab clock, and what the
room's temperature does to fibers, the delay line and a photodiode's load
(examples/odl_temperature.py has the checks against theory)."""

import cmath
import math
from pathlib import Path
from runpy import run_path

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Coupler,
    DCPowerSupply,
    Fiber,
    FiberSpool,
    IntensityModulator,
    Laser,
    OpticalDelayLine,
    PhotonCounter,
    Photodiode,
    RoomTemperatureController,
    Runner,
    Setup,
    SinglePhotonDetector,
)
from phoq.engine import report, synthesize, trace
from phoq.units import (
    C0,
    FIBER_DELAY,
    FIBER_TCD,
    N_AIR,
    REFERENCE_TEMPERATURE,
    ZERO_CELSIUS,
)

EX = run_path(
    str(Path(__file__).resolve().parents[1] / "examples" / "odl_temperature.py")
)


def link(part) -> Setup:
    """Laser → part → photodiode, each joined by a 1 m cord."""
    setup = Setup("link")
    laser, pd = setup.add(Laser("LD-1"), Photodiode("PD-1"))
    setup.add(part)
    setup.connect(laser.out, part.ports[next(iter(part.ports))])
    setup.connect(list(part.ports.values())[1], pd.inp)
    return setup


def routes(setup: Setup, detector: str = "PD-1") -> list:
    return sorted(
        (p.delay, p.amp)
        for p in trace(setup).paths[setup[detector]]
        if not p.reflections
    )


def test_one_controller_per_setup():
    setup = Setup("room")
    setup.add(RoomTemperatureController("RTC-1"))
    with pytest.raises(ValueError, match="one room temperature controller"):
        setup.add(RoomTemperatureController("RTC-2"))
    data = setup.to_dict()
    data["components"].append({"name": "RTC-2", "type": "RoomTemperatureController"})
    with pytest.raises(ValueError, match="RTC-1 is already in"):
        Setup.from_dict(data)
    # removed, the room goes back to the reference
    setup.remove("RTC-1")
    assert setup.room is None
    assert setup.room_temperature() == REFERENCE_TEMPERATURE


def test_no_room_and_the_setpoint_change_nothing():
    bare = EX["dli_bench"]()
    with_room = EX["dli_bench"]()
    EX["with_room"](with_room)
    assert routes(bare, "PD-C") == routes(with_room, "PD-C")


def test_a_kilometer_of_fiber_moves_the_tcd_per_kelvin():
    spool = FiberSpool("SPL-1", length=1e3)
    setup = link(spool)
    room = setup.add(RoomTemperatureController("RTC-1"))
    before = routes(setup)[0][0]
    room.setpoint = REFERENCE_TEMPERATURE + 1.0
    after = routes(setup)[0][0]
    # the spool and its two 1 m cords
    assert after - before == pytest.approx(FIBER_TCD * 1002.0, rel=1e-9)
    assert spool.delay == pytest.approx(1e3 * (FIBER_DELAY + FIBER_TCD), rel=1e-12)


def test_a_meter_of_cord_turns_its_phase_by_2_pi_nu_tcd_per_kelvin():
    setup = Setup("cord")
    laser, pd = setup.add(Laser("LD-1", wavelength=1550e-9), Photodiode("PD-1"))
    setup.connect(laser.out, pd.inp, length=1.0)
    room = setup.add(RoomTemperatureController("RTC-1"))

    def phase(warming):
        room.setpoint = REFERENCE_TEMPERATURE + warming
        return cmath.phase(routes(setup)[0][1])

    turned = -((phase(1e-3) - phase(-1e-3) + math.pi) % (2 * math.pi) - math.pi)
    want = 2 * math.pi * C0 / 1550e-9 * FIBER_TCD  # 45.5 rad per meter and kelvin
    assert turned / 2e-3 == pytest.approx(want, rel=1e-6)
    assert want == pytest.approx(45.45, abs=0.01)


def test_the_delay_line_warms_as_fiber_and_air():
    odl = OpticalDelayLine("ODL-1", delay=330e-12)
    setup = link(odl)
    setup.add(RoomTemperatureController("RTC-1", setpoint=REFERENCE_TEMPERATURE + 10))
    fiber = FIBER_TCD * 10 * odl.insertion_delay / FIBER_DELAY
    kelvin = REFERENCE_TEMPERATURE + ZERO_CELSIUS
    gap = C0 * 330e-12 / N_AIR
    air = gap * (N_AIR - 1) * (kelvin / (kelvin + 10) - 1) / C0
    assert odl.thermal_delay() == pytest.approx(fiber + air, rel=1e-12)
    assert air < 0 < fiber  # the warmer air is thinner
    assert odl.total_delay == pytest.approx(100e-12 + 330e-12 + fiber + air, rel=1e-12)


def test_a_photodiode_load_moves_with_the_room():
    setup = link(Fiber("FIB-X"))
    pd = setup["PD-1"]
    assert pd.load_temperature == pd.temperature == 300.0
    room = setup.add(RoomTemperatureController("RTC-1"))
    assert pd.load_temperature == 300.0  # the reference room: nothing moves
    room.setpoint = 30.0
    assert pd.load_temperature == pytest.approx(307.0)


def test_mod_in_sets_the_room_at_the_lab_clock():
    setup = Setup("drive")
    room = setup.add(RoomTemperatureController("RTC-1", gain=0.5))
    awg = setup.add(
        ArbitraryWaveformGenerator(
            "AWG-1", ch1_shape="sine", ch1_freq=0.01, ch1_vpp=2.0, ch1_offset=0.4
        )
    )
    setup.connect(awg.ch1, room.mod)
    for t in (0.0, 12.5, 25.0, 60.0):
        setup.clock = t
        want = REFERENCE_TEMPERATURE + 0.5 * (0.4 + math.sin(2 * math.pi * 0.01 * t))
        assert room.temperature == pytest.approx(want, abs=1e-12)
        assert setup["AWG-1"].ports["ch1"].peer is room.ports["mod"]
    # an edit reads the drive again at the same clock
    awg.ch1_offset = 0.0
    assert room.temperature == pytest.approx(
        REFERENCE_TEMPERATURE + 0.5 * math.sin(2 * math.pi * 0.6), abs=1e-12
    )
    # a loaded pattern steps through a profile, one temperature per symbol
    awg.set_pattern("ch1", [0.0, 1.0, 2.0, 3.0], rate=0.1)
    for k in range(4):
        setup.clock = 10.0 * k
        assert room.temperature == pytest.approx(REFERENCE_TEMPERATURE + 0.5 * k)


def test_a_supply_on_mod_in_offsets_the_room():
    setup = Setup("supply")
    room = setup.add(RoomTemperatureController("RTC-1", gain=2.0))
    psu = setup.add(DCPowerSupply("PSU-1", ch1_voltage=1.5))
    setup.connect(psu.ch1, room.mod)
    assert room.temperature == pytest.approx(REFERENCE_TEMPERATURE + 3.0)
    assert room.drive_rate() == 0.0


def test_a_fast_drive_warns():
    setup = Setup("fast")
    room = setup.add(RoomTemperatureController("RTC-1"))
    awg = setup.add(ArbitraryWaveformGenerator("AWG-1", ch1_freq=0.01))
    setup.connect(awg.ch1, room.mod)
    assert not any("RTC-1" in w["text"] for w in report(setup)["warnings"])
    awg.ch1_freq = 10.0
    out = report(setup)
    assert any("faster than any room drifts" in w["text"] for w in out["warnings"])
    assert out["room"]["driven"] and out["room"]["name"] == "RTC-1"


def test_time_lapse_runs_the_drive_faster_than_the_clock():
    setup = Setup("lapse")
    room = setup.add(RoomTemperatureController("RTC-1", gain=0.5, time_lapse=100.0))
    awg = setup.add(
        ArbitraryWaveformGenerator("AWG-1", ch1_shape="sine", ch1_freq=0.01)
    )
    setup.connect(awg.ch1, room.mod)
    for t in (0.0, 0.25, 0.5, 1.7):
        setup.clock = t
        want = REFERENCE_TEMPERATURE + 0.5 * math.sin(2 * math.pi * 0.01 * 100 * t)
        assert room.temperature == pytest.approx(want, abs=1e-12)
        assert room.time == 100 * t and setup.clock == t  # the lab clock stays


def test_the_controller_shows_the_rooms_own_time():
    """The inspector's Room time is the lab clock's reading times the time lapse, with
    or without a drive, and the report carries it for the lab's page."""
    setup = Setup("room time")
    room = setup.add(RoomTemperatureController("RTC-1", time_lapse=1e6))
    setup.clock = 2.56e-3
    assert room.info()["Room time"] == "00:42:40 · 1,000,000 × lab time"
    out = report(setup)["room"]
    assert out["clock"] == 2.56e-3 and out["time"] == pytest.approx(2560)
    assert out["readouts"].items() <= room.info().items()
    assert set(out["readouts"]) == {"Room temperature", "Room time"}
    # a controller on no bench yet
    assert RoomTemperatureController().info()["Room time"] == "0 s · 1 × lab time"


def unbalanced_mzi(lapse: float = 1e5):
    """A CW MZI whose arms differ by 2 m of cord, in a room that AWG-1 ramps by 1 K per
    volt, from −1 V, over 10 s of the room's time: 100 µs of the lab's at 10⁵×."""
    setup = Setup("unbalanced MZI", seed=1)
    laser = setup.add(Laser("LD-1", mode="cw", power_dbm=0.0, linewidth=0.0))
    bs1, bs2 = setup.add(Coupler("BS-1"), Coupler("BS-2"))
    pd = setup.add(Photodiode("PD-1"))
    setup.connect(laser.out, bs1.a1)
    setup.connect(bs1.b1, bs2.a1, length=1.0)
    setup.connect(bs1.b2, bs2.a2, length=3.0)
    setup.connect(bs2.b1, pd.inp)
    setup.terminate_spares()
    room = setup.add(RoomTemperatureController("RTC-1", time_lapse=lapse))
    awg = setup.add(
        ArbitraryWaveformGenerator(
            "AWG-1", ch1_shape="ramp", ch1_freq=0.1, ch1_vpp=2.0, ch2_enabled=False
        )
    )
    setup.connect(awg.ch1, room.mod)
    return setup


def powers(setup: Setup, t: np.ndarray, dt: float) -> np.ndarray:
    """PD-1's power over the record t, synthesized."""
    pd = setup["PD-1"]
    fields = synthesize(trace(setup), [pd], t, dt, np.random.default_rng(2))[pd]
    return sum(np.abs(E) ** 2 for E in fields.values())


def test_within_a_record_each_sample_sees_the_room_at_its_own_time():
    """Over 10 µs the room warms by 0.2 K: the arms' phase walks 18 rad, about three
    fringes, and every sample matches the steady state with the room held at its
    temperature at that sample."""
    setup = unbalanced_mzi()
    dt, room = 10e-9, setup["RTC-1"]
    t = np.arange(1000) * dt
    got = powers(setup, t, dt)
    for k in (0, 137, 500, 868, 999):
        with setup.held_at(room.temperature_at(t[k])):
            want = report(setup)["detectors"]["PD-1"]["power"]
        assert got[k] == pytest.approx(want, rel=2e-3, abs=1e-6 * want + 1e-12)
    crossings = np.flatnonzero(np.diff(np.sign(got - got.mean())))
    assert 4 <= len(crossings) <= 8  # three fringes


def test_how_the_stream_is_cut_into_records_changes_nothing():
    """One record of 20 µs, or two of 10 µs with the clock at each one's start: the
    same powers sample by sample."""
    setup = unbalanced_mzi()
    dt = 10e-9
    t = np.arange(2000) * dt
    whole = powers(setup, t, dt)
    setup.clock = 0.0
    first = powers(setup, t[:1000], dt)
    setup.clock = t[1000]
    second = powers(setup, t[1000:], dt)
    # the arms' phases run to 10⁷ rad before the modulo 2π: 10⁻⁹ of rounding
    both = np.concatenate([first, second])
    assert np.abs(both - whole).max() < 1e-8 * whole.max()


def tagged(*slots: int) -> Setup:
    """A 100 MHz pulsed laser on a detector per time tagger, each tagger recording
    ``slots`` bins of 10 ns per block, and a room that an AWG drives."""
    setup = Setup("stream")
    laser = setup.add(Laser("LD-1", mode="pulsed", rep_rate=100e6, power_dbm=-70))
    split = setup.add(Coupler("BS-1"))
    setup.connect(laser.out, split.a1)
    for k, n in enumerate(slots, start=1):
        spd = setup.add(SinglePhotonDetector(f"SPD-{k}"))
        cnt = setup.add(PhotonCounter(f"CNT-{k}", slots=n, sync_source="LD-1"))
        setup.connect(split.ports[f"b{k}"], spd.inp)
        setup.connect(spd.out, cnt.ch1)
    room = setup.add(RoomTemperatureController("RTC-1", gain=0.01))
    awg = setup.add(ArbitraryWaveformGenerator("AWG-1", ch1_freq=0.01))
    setup.connect(awg.ch1, room.mod)
    return setup


def record_block(setup: Setup, block: int, **kw):
    """Record block ``block`` of a protocol run with no parties; returns it."""
    from phoq.parties import Experiment

    exp = Experiment(setup, parties=[], **kw)
    exp.block, exp._results = block, {}
    exp._record(exp.counters())
    return exp


def test_a_protocol_block_sets_the_clock_on_the_taggers_stream():
    """Block k of a protocol run starts k blocks into the stream: 3 × 1000 bins of
    10 ns."""
    setup = tagged(1000)
    record_block(setup, 3)
    assert setup.clock == pytest.approx(3 * 1000 * 10e-9)
    assert setup.clock_source == "3 blocks × 10 µs, CNT-1's stream"
    assert setup["RTC-1"].info()["Room time"] == "30 µs · 1 × lab time"


def test_a_block_period_spaces_the_blocks_on_the_lab_clock():
    """With a block period the clock steps by it, whatever the taggers record: the
    room drifts through the dead time between records too."""
    setup = tagged(1000)
    record_block(setup, 100, block_period=0.05)
    assert setup.clock == pytest.approx(5.0)
    assert setup.clock_source == "100 blocks × 50 ms block period"
    assert setup["RTC-1"].temperature == pytest.approx(
        REFERENCE_TEMPERATURE + 0.01 * math.sin(2 * math.pi * 0.01 * 5.0), abs=1e-12
    )


def test_a_block_period_shorter_than_a_record_is_refused():
    from phoq.parties import Experiment

    setup = tagged(1000)
    with pytest.raises(ValueError, match="shorter than CNT-1's record of 10 µs"):
        Experiment(setup, parties=[], block_period=1e-6)
    with pytest.raises(ValueError, match="time > 0 s"):
        Experiment(setup, parties=[], block_period=0.0)
    record_block(setup, 1, block_period=10e-6)  # a record without dead time is fine


def test_a_record_outgrowing_the_block_period_steps_the_clock_and_warns():
    """An edit during the run (more slots in the lab) can't stop the blocks: the clock
    steps by the record, and the report says so."""
    setup = tagged(1000)
    exp = record_block(setup, 1, block_period=10e-6)
    setup["CNT-1"].slots = 4000
    exp.block = 3
    with pytest.warns(RuntimeWarning, match="shorter than CNT-1's record of 40 µs"):
        exp._record(exp.counters())
    assert setup.clock == pytest.approx(3 * 40e-6)
    assert setup.clock_source == "3 blocks × 40 µs, CNT-1's stream"
    assert any("steps by the record" in w["text"] for w in report(setup)["warnings"])


def test_the_lab_clock_says_where_it_comes_from():
    """The script until a run takes over; setting the clock by hand hands it back."""
    from phoq.parties import Experiment
    from phoq.server import LabSession

    setup = tagged(1000)
    assert setup.clock_source == "set by the script"
    Experiment(setup, parties=[]).start()  # named before the first block
    assert setup.clock_source == "0 blocks × 10 µs, CNT-1's stream"
    record_block(setup, 2)
    assert setup.clock_source.endswith("CNT-1's stream")
    setup.clock = 7.0
    assert setup.clock_source == "set by the script"
    assert report(setup)["room"]["clock_source"] == "set by the script"
    LabSession(setup).tick(with_counters=False)
    assert setup.clock_source == "wall clock"


def test_a_run_ends_with_the_lab_time_and_the_room_time(capsys):
    from phoq.parties import Experiment

    setup = tagged(1000)
    setup["RTC-1"].time_lapse = 1e3
    exp = Experiment(setup, parties=[], block_period=0.25)
    exp.block = 3
    exp.run(blocks=4)
    out = capsys.readouterr().out
    assert "lab time at the last block: 750 ms · 3 blocks × 250 ms block period" in out
    assert "RTC-1's room time: 00:12:30 · 1,000 × lab time" in out


def test_taggers_recording_different_lengths_warn():
    """Their streams part block by block, and the clock follows the longest record."""
    setup = tagged(1000, 400)
    with pytest.warns(RuntimeWarning, match="different lengths per block"):
        record_block(setup, 2)
    assert setup.clock == pytest.approx(2 * 1000 * 10e-9)
    assert setup.clock_source == "2 blocks × 10 µs, CNT-1's stream"
    texts = [w["text"] for w in report(setup)["warnings"]]
    assert any("CNT-1 10 µs, CNT-2 4 µs" in t and "CNT-1's." in t for t in texts)
    # with a block period no tagger sets the clock, so nothing to warn about
    record_block(setup, 2, block_period=1e-3)
    assert not any("different lengths" in w["text"] for w in report(setup)["warnings"])


def test_the_room_stops_at_the_ends_of_its_range():
    setup = Setup("clamp")
    room = setup.add(RoomTemperatureController("RTC-1", setpoint=55.0, gain=10.0))
    psu = setup.add(DCPowerSupply("PSU-1", ch1_voltage=2.0))
    setup.connect(psu.ch1, room.mod)
    assert room.asked_at(0.0) == pytest.approx(75.0)
    assert room.temperature == 60.0
    out = report(setup)
    assert out["room"]["temperature"] == 60.0
    assert any("RTC-1 stops at 60 °C" in w["text"] for w in out["warnings"])
    psu.ch1_voltage = -10.0  # 55 − 100 °C asked: no room goes below −20 °C, nor 0 K
    assert room.temperature == -20.0


def test_mod_in_wants_a_voltage_source():
    setup = Setup("not a source")
    room = setup.add(RoomTemperatureController("RTC-1"))
    pd = setup.add(Photodiode("PD-1"))
    setup.connect(pd.rf, room.mod)
    assert room.drive() is None and room.temperature == REFERENCE_TEMPERATURE
    assert any(
        "MOD IN takes a voltage source" in w["text"] for w in report(setup)["warnings"]
    )


@pytest.mark.parametrize("compensate", [True, False])
def test_a_time_tagger_sees_a_warming_spool_whatever_it_compensates(compensate):
    """10 km warmed by 1 K: 374 ps later, about four of the tagger's 100 ps bins. The
    delay compensation is the time of flight at the reference temperature: the drift
    is the user's to see and correct."""

    def bins(warming):
        setup = Setup("tagger", seed=1)
        laser = setup.add(
            Laser(
                "LD-1",
                mode="pulsed",
                rep_rate=100e6,
                pulse_width=50e-12,
                power_dbm=-60.0,
            )
        )
        spool = setup.add(FiberSpool("SPL-1", length=10e3))
        spd = setup.add(
            SinglePhotonDetector(
                "SPD-1", efficiency=0.9, dark_count_rate=0.0, dead_time=0.0
            )
        )
        cnt = setup.add(
            PhotonCounter(
                "CNT-1", slots=500, bin_rate=10e9, compensate_delay=compensate
            )
        )
        setup.connect(laser.out, spool.p1)
        setup.connect(spool.p2, spd.inp)
        setup.connect(spd.out, cnt.ch1)
        setup.add(RoomTemperatureController("RTC-1", setpoint=23.0 + warming))
        k = np.flatnonzero(Runner(setup, seed=2).acquire("CNT-1").clicks["ch1"])
        # the bin within each 10 ns period where most clicks fall
        return int(np.bincount(k % 100, minlength=100).argmax())

    shift = (bins(1.0) - bins(0.0)) % 100
    assert shift in (3, 4)  # 3.74 bins


def test_an_aligned_awg_is_calibrated_at_the_reference():
    """A pattern lets every other pulse through an IM behind 10 km of fiber. Warmed by
    enough to delay the pulses one period, the pulses meet the next symbol: the odd
    ones pass. An aligned AWG does not follow the drift."""
    setup = Setup("aligned")
    laser = setup.add(
        Laser("LD-1", mode="pulsed", rep_rate=100e6, pulse_width=100e-12, power_dbm=-30)
    )
    spool = setup.add(FiberSpool("SPL-1", length=10e3))
    im = setup.add(IntensityModulator("IM-1"))
    awg = setup.add(ArbitraryWaveformGenerator("AWG-1"))
    pd = setup.add(Photodiode("PD-1"))
    setup.connect(laser.out, spool.p1)
    setup.connect(spool.p2, im.p1)
    setup.connect(im.p2, pd.inp)
    setup.connect(awg.ch1, im.rf)
    awg.set_pattern("ch1", im.voltage_for([1.0, 0.0]), rate=100e6)
    room = setup.add(RoomTemperatureController("RTC-1"))

    def passed(warming):
        """Energy of each of four pulses at the photodiode, in pulse order."""
        room.setpoint = REFERENCE_TEMPERATURE + warming
        net = trace(setup)
        t0, dt = min(net.delays(pd)) - 2e-9, 50e-12
        t = t0 + np.arange(800) * dt
        rng = np.random.default_rng(1)
        e = np.abs(synthesize(net, [pd], t, dt, rng)[pd][laser.wavelength]) ** 2
        return e.reshape(4, 200).sum(axis=1)

    period = 1e-8 / (FIBER_TCD * 10_002)  # the spool and the cord in front of it
    cold, warm = passed(0.0), passed(period)
    assert cold[0] > 100 * cold[1] and cold[2] > 100 * cold[3]
    assert warm[1] > 100 * warm[0] and warm[3] > 100 * warm[2]


def test_a_reference_room_changes_no_example():
    """With the controller at its setpoint, every number stays: the QRNG's homodyne,
    a photodiode's thermal noise, the DLI's scope."""
    examples = Path(__file__).resolve().parents[1] / "examples"
    for name in ("vacuum_noise_qrng.py", "modulated_link.py", "odl_validation.py"):
        runs = []
        for room in (False, True):
            setup = Setup.load(examples / name)
            if setup.room is not None:
                setup.remove(setup.room)  # modulated_link.py's own, which an AWG drives
            if room:
                setup.add(RoomTemperatureController("RTC-9"))
            results = Runner(setup, seed=3).run()
            runs.append({n: r.to_json() for n, r in results.items()})
        assert runs[0] == runs[1], name


def test_the_controller_round_trips():
    setup = EX["build"]()
    again = Setup.from_dict(setup.to_dict())
    assert again.room is again["RTC-1"]
    assert again["RTC-1"].gain == pytest.approx(0.01)
    assert again["RTC-1"].ports["mod"].peer.path == "AWG-1.ch1"
    namespace = {}
    exec(setup.to_python(), namespace)
    rebuilt = namespace["setup"]
    assert rebuilt.room is not None and rebuilt.room.name == "RTC-1"


# ---- examples/odl_temperature.py: the DLI against theory -------------------------------
def test_dli_phase_walks_45_rad_per_meter_and_kelvin():
    got, want, parting = EX["check_rate"]()
    assert got == pytest.approx(want, rel=1e-6)
    assert want == pytest.approx(91.71, abs=0.01)
    assert parting == pytest.approx(75.47e-15, rel=1e-3)


def test_dli_fringe_period_in_temperature():
    got, want = EX["check_fringe"](span=0.15, step=1e-3)
    assert got == pytest.approx(want, rel=1e-3)


def test_visibility_stays_while_the_fringe_walks():
    v0, v1 = EX["check_visibility"]()
    assert v1 == pytest.approx(v0, abs=1e-6)


def test_balanced_mzi_drifts_a_hundred_times_slower():
    got, want = EX["check_mzi"]()
    assert got == pytest.approx(want, rel=1e-6)
    dli, _, _ = EX["check_rate"]()
    assert 90 < dli / got < 110


def test_an_awg_drift_follows_theory_along_the_clock():
    rows, worst = EX["check_drift"](samples=21)
    assert worst < 1e-6
    temps = np.array([r[1] for r in rows])
    assert temps.max() == pytest.approx(REFERENCE_TEMPERATURE + 0.025, abs=1e-9)
    assert temps.min() == pytest.approx(REFERENCE_TEMPERATURE - 0.025, abs=1e-9)
