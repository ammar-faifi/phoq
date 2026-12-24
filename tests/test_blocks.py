"""A protocol's blocks beside the lab's frames, and the copies of the bench they are
computed on: the same clicks as on the bench itself, while frames, edits and restarts go
on; and the averages over the parties' patterns, which every frame needs."""

import asyncio
import gc
import json
import threading
import time
import types
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    Coupler,
    DCPowerSupply,
    IntensityModulator,
    IQModulator,
    Laser,
    MatingSleeve,
    OpticalSwitch,
    Oscilloscope,
    Photodiode,
    PhotonCounter,
    RoomTemperatureController,
    Setup,
    SinglePhotonDetector,
    server,
)
from phoq.engine import report
from phoq.loading import import_source
from phoq.parties import Experiment, load_parties
from phoq.server import LabSession

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
PROTOCOLS = ("mpqkd", "bb84", "cow", "cow_vacuum")
OPAQUE = (
    type,
    types.ModuleType,
    types.FunctionType,
    types.BuiltinFunctionType,
    types.MethodType,
)


def click_bench(slots: int = 20_000) -> Setup:
    """A pulsed laser on two detectors that are dead and jitter for long, through an
    attenuator an edit can turn, with a scope on a photodiode beside them."""
    setup = Setup("clicks", seed=5)
    laser = setup.add(Laser(power_dbm=-62, rep_rate=100e6, pulse_width=100e-12))
    split, tap = setup.add(Coupler("BS-1"), Coupler("BS-2"))
    setup.connect(laser.out, split.a1)
    setup.connect(split.b1, tap.a1)
    voa = setup.add(Attenuator("VOA-1", attenuation_db=0.0))
    setup.connect(tap.b1, voa.p1)
    tagger = setup.add(PhotonCounter("CNT-1", slots=slots))
    spd = dict(efficiency=0.5, dead_time=3e-6, timing_jitter=200e-12)
    for k, out in enumerate((voa.p2, tap.b2), start=1):
        det = setup.add(SinglePhotonDetector(f"SPD-{k}", **spd))
        setup.connect(out, det.inp)
        setup.connect(det.out, tagger.ports[f"ch{k}"])
    pd, scope = setup.add(Photodiode("PD-1"), Oscilloscope("OSC-1"))
    setup.connect(split.b2, pd.inp)
    setup.connect(pd.rf, scope.ch1)
    return setup


def lab_on(setup: Setup) -> LabSession:
    """A lab whose protocol has no parties to wait for: a block whenever it is asked."""
    lab = LabSession(setup)
    lab.experiment = Experiment(setup, parties=[], seed=1, lock=lab.lock)
    return lab


@contextmanager
def edit(lab: LabSession):
    """The bench for an edit from the page, which has to get its turn."""
    assert lab.lock.acquire(timeout=10), "an edit waits for the block"
    try:
        yield lab.setup
    finally:
        lab.lock.release()


class Gate:
    """Stops every time tagger as it begins a record, until ``open`` is set."""

    def __init__(self, monkeypatch):
        self.reached, self.open = threading.Event(), threading.Event()
        record = PhotonCounter.acquire

        def acquire(*args, **kw):
            self.reached.set()
            assert self.open.wait(30), "the gate stayed shut"
            return record(*args, **kw)

        monkeypatch.setattr(PhotonCounter, "acquire", acquire)


# ---- the copy ------------------------------------------------------------------------
def reachable(root) -> dict[int, object]:
    """Everything one gets to from ``root``: parts, ports, settings, patterns …"""
    found, todo = {}, [root]
    while todo:
        x = todo.pop()
        if id(x) not in found and not isinstance(x, OPAQUE):
            found[id(x)] = x
            todo += gc.get_referents(x)
    return found


def check_independent(setup: Setup) -> Setup:
    """Copy ``setup``, check that the copy is the same bench and leads to no part or
    port of ``setup``, and return it."""
    twin = setup.copy()
    assert twin.to_dict(full=True) == setup.to_dict(full=True)
    assert [type(c) for c in twin] == [type(c) for c in setup]
    found = reachable(twin)
    ours = [setup, *setup, *(p for c in setup for p in c.ports.values())]
    assert not [x for x in ours if id(x) in found]
    assert all(c.setup is twin for c in twin)
    return twin


@pytest.mark.parametrize(
    "path",
    [*sorted(EXAMPLES.glob("*.py")), *(EXAMPLES / p for p in PROTOCOLS)],
    ids=lambda p: p.stem,
)
def test_a_copy_leads_to_no_part_of_the_bench(path):
    if path.suffix:
        try:
            setup = Setup.load(path)
        except ValueError:
            pytest.skip("defines no bench")
    else:
        setup = import_source(path).build()
    check_independent(setup)


def test_a_copy_keeps_what_the_parts_hold():
    setup = click_bench()
    awg, switch, sleeve, _ = setup.add(
        ArbitraryWaveformGenerator("AWG-1"),
        OpticalSwitch("SW-1"),
        MatingSleeve("SLV-1"),
        RoomTemperatureController("RTC-1", setpoint=30.0),
    )
    setup.connect(awg.ch1, switch.ctrl)
    setup.connect(switch.b1, sleeve.p1)
    awg.set_pattern("ch1", [0.0, 5.0, 0.0], rate=1e6)
    setup.run()
    setup["OSC-1"].held = held = setup.run()["OSC-1"]
    setup.clock = 12.5
    twin = check_independent(setup)
    assert (twin.clock, twin.room) == (12.5, twin["RTC-1"])
    assert twin.room_temperature() == setup.room_temperature() == 30.0
    mine, its = awg.patterns["ch1"], twin["AWG-1"].patterns["ch1"]
    assert np.array_equal(mine, its) and mine is not its
    assert twin["CNT-1"].position == setup["CNT-1"].position == 40_000
    assert np.array_equal(twin["OSC-1"].held["ch1"].data, held["ch1"].data)
    assert twin["SW-1"].drivers() == [(twin["AWG-1"], "ch1")]
    # the same light, and the same random numbers, give the same record
    a, b = (s.run(seed=9)["CNT-1"] for s in (setup, twin))
    assert a.counts["ch1"] > 0 and same(a, b)


def test_a_change_to_one_bench_leaves_the_other():
    setup = click_bench()
    heard = []
    setup.on_change(lambda *event: heard.append(event))
    twin = setup.copy()
    twin["VOA-1"].attenuation_db = 20.0
    twin.remove("SPD-2")
    assert not heard
    assert setup["VOA-1"].attenuation_db == 0.0 and "SPD-2" in setup
    setup["LD-1"].power_dbm = -70
    assert heard and twin["LD-1"].power_dbm == -62


def test_a_long_chain_copies_while_a_lab_listens():
    """Following 200 parts from port to port would go deeper than Python can, and the
    lab that listens to the bench holds a lock, which nothing can copy."""
    vias = [Attenuator() for _ in range(100)]
    setup = Setup.from_chain(Laser(), *vias, Photodiode())
    LabSession(setup)
    assert len(check_independent(setup)) == len(setup) == 203


def test_a_part_that_cant_be_copied_is_named():
    setup = click_bench()
    setup["VOA-1"].link = threading.Lock()
    with pytest.raises(TypeError, match="VOA-1 can't be copied, because of its 'link'"):
        setup.copy()


# ---- the blocks ----------------------------------------------------------------------
def same(a, b) -> bool:
    """The same record to the last bit: every click and its time stamp."""
    return (
        (a.start, a.seq, a.rate, a.clicks.keys(), a.fine.keys())
        == (b.start, b.seq, b.rate, b.clicks.keys(), b.fine.keys())
        and all(np.array_equal(a.clicks[ch], b.clicks[ch]) for ch in a.clicks)
        and all(np.array_equal(a.fine[ch], b.fine[ch]) for ch in a.fine)
    )


def test_a_block_beside_the_lab_is_the_block_of_a_script():
    """Computed on a copy or on the bench itself, a run records the same clicks, and a
    detector that is dead at the end of a block is still dead in the next."""
    script, lab = click_bench(), click_bench()
    runs = [
        Experiment(script, parties=[], seed=3),
        Experiment(lab, parties=[], seed=3, lock=threading.RLock()),
    ]
    assert [r.shared for r in runs] == [False, True]
    for k in range(4):
        a, b = (r.poll()["CNT-1"] for r in runs)
        assert a.seq == k and a.fine["ch1"].size > 20 and same(a, b)
        assert script["CNT-1"]._blind == lab["CNT-1"]._blind
        assert lab["CNT-1"].position == (k + 1) * 20_000
    assert any(script["CNT-1"]._blind[1].values())


def test_frames_and_edits_go_on_while_a_block_is_computed(monkeypatch):
    """The block sees the bench as it was when it began, the next one the edit."""
    lab, gate = lab_on(click_bench()), Gate(monkeypatch)
    with ThreadPoolExecutor(1) as beside:
        block = beside.submit(lab.experiment.poll)
        try:
            assert gate.reached.wait(30)
            with edit(lab) as setup:
                setup["VOA-1"].attenuation_db = 60.0
            sent = lab.tick(False)
            assert "frame" in [m["type"] for m in sent] and not block.done()
        finally:
            gate.open.set()
        before = block.result(30)["CNT-1"]
    after = lab.experiment.poll()["CNT-1"]
    assert before.counts["ch1"] > 20 and after.counts["ch1"] < 5
    assert after.counts["ch2"] > 20


def test_a_tagger_taken_off_the_bench_finishes_its_block(monkeypatch):
    lab, gate = lab_on(click_bench()), Gate(monkeypatch)
    with ThreadPoolExecutor(1) as beside:
        block = beside.submit(lab.experiment.poll)
        try:
            assert gate.reached.wait(30)
            with edit(lab) as setup:
                setup.remove("CNT-1")
        finally:
            gate.open.set()
        assert block.result(30)["CNT-1"].counts["ch1"] > 20
    assert lab.experiment.poll() == {}  # the run goes on without it


def test_a_tagger_taken_off_the_bench_just_before_its_block():
    lab = lab_on(click_bench())
    due = lab.experiment._due

    def taken_off_meanwhile():
        counters = due()
        if "CNT-1" in lab.setup:
            lab.setup.remove("CNT-1")
        return counters

    lab.experiment._due = taken_off_meanwhile
    assert lab.experiment.poll() == {}


def test_a_blocks_copy_is_let_go_at_once(monkeypatch):
    """With its patterns, which may be long, not whenever Python next looks for parts
    and ports that only point at each other."""
    setup = click_bench()
    awg = setup.add(ArbitraryWaveformGenerator("AWG-1"))
    awg.set_pattern("ch1", [0.0, 1.0])
    patterns, take = [], Setup.copy

    def copy(self):
        bench = take(self)
        patterns.append(weakref.ref(bench["AWG-1"].patterns["ch1"]))
        return bench

    monkeypatch.setattr(Setup, "copy", copy)
    gc.disable()
    try:
        lab_on(setup).experiment.poll()
        assert patterns and all(ref() is None for ref in patterns)
    finally:
        gc.enable()


def test_a_bench_that_cant_be_copied_waits_for_its_blocks_and_says_so():
    lab = lab_on(click_bench())
    script = Experiment(click_bench(), parties=[], seed=1)
    lab.setup["VOA-1"].link = threading.Lock()
    assert same(lab.experiment.poll()["CNT-1"], script.poll()["CNT-1"])

    def warnings():
        (report,) = [m["report"] for m in lab.tick(False) if m["type"] == "report"]
        return [w["text"] for w in report["warnings"]]

    assert warnings()[0].startswith(
        "The lab waits for every block: VOA-1 can't be copied, because of its 'link'"
    )
    del lab.setup["VOA-1"].link
    lab.experiment.poll()
    assert not any("waits for every block" in text for text in warnings())


# ---- the lab's loops -----------------------------------------------------------------
class Page:
    """Stands in for a browser's socket."""

    def __init__(self):
        self.got = []

    async def send_text(self, text):
        self.got.append(json.loads(text))

    async def until(self, kind: str, count: int = 1):
        """Wait until ``count`` messages of a kind have come."""
        async with asyncio.timeout(30):
            while sum(m["type"] == kind for m in self.got) < count:
                await asyncio.sleep(0.01)


def test_the_page_hears_of_a_failed_block_and_the_run_goes_on(monkeypatch):
    monkeypatch.setattr(server, "BLOCK_PAUSE", 0.05)
    lab, page = lab_on(click_bench()), Page()
    poll, asked = lab.experiment.poll, []

    def failing_first():
        asked.append(len(page.got))
        if len(asked) == 1:
            raise RuntimeError("no light")
        return poll()

    lab.experiment.poll = failing_first

    async def watch():
        loops = asyncio.create_task(lab.stream())
        await asyncio.sleep(0.2)
        assert not asked  # nobody is watching
        lab.clients.add(page)
        await page.until("counter", 2)
        await page.until("time", 3)
        loops.cancel()

    asyncio.run(watch())
    problems = [m["message"] for m in page.got if m["type"] == "error"]
    assert problems == ["RuntimeError: no light"]
    blocks = [m["counter"]["seq"] for m in page.got if m["type"] == "counter"]
    assert blocks[:2] == [0, 1]


def test_a_restarted_party_goes_on_with_the_run(tmp_path, monkeypatch):
    """Even in the middle of a block: the tagger's owner starts over, its count of
    batches too, and gets the next blocks."""
    script = tmp_path / "counting.py"
    script.write_text(
        "from phoq.parties import Party\n"
        "class Counting(Party):\n"
        "    name = 'COUNTING'; instruments = ('CNT-1',)\n"
        "    def measure(self, batch):\n"
        "        self.report(last=batch.seq)\n"
    )
    lab = LabSession(click_bench(2_000), parties=load_parties(script), seed=1)
    run, (party,) = lab.experiment, lab.experiment.party_workers

    def play(blocks):
        end = time.monotonic() + 30
        while run.block < blocks and time.monotonic() < end:
            if run.poll() is None:
                time.sleep(0.01)
        assert run.block == blocks, f"stalled at block {run.block}"

    run.start()
    try:
        play(5)
        gate = Gate(monkeypatch)
        with ThreadPoolExecutor(1) as beside:
            rest = beside.submit(play, 9)
            try:
                assert gate.reached.wait(30)
                with edit(lab):
                    party.restart()
            finally:
                gate.open.set()
            rest.result(60)
        assert party.wait_idle(10) and party.result == {"last": 8}
    finally:
        run.stop()


# ---- the averages over a pattern -----------------------------------------------------
def modulated(kind: str) -> tuple[Setup, object]:
    """A laser through a driven part onto a photodiode: the bench, and what in it has an
    average over the pattern on its RF or control input."""
    setup = Setup(kind)
    awg = setup.add(ArbitraryWaveformGenerator("AWG-1", ch2_enabled=False))
    supply = setup.add(DCPowerSupply("PSU-1", ch1_voltage=0.7))
    awg.set_pattern("ch1", [0.0, 1.0, 3.0, 1.0], rate=1e6)
    part = {
        "intensity": IntensityModulator,
        "iq": IQModulator,
        "switch": OpticalSwitch,
    }[kind]("MOD-1")
    laser, pd = setup.add(Laser(mode="cw"), Photodiode("PD-1"))
    if kind == "switch":
        light, drive, bias = (part.a1, part.b2), part.ctrl, None
    elif kind == "iq":
        light, drive, bias = (part.p1, part.p2), part.rf_i, part.bias_p
    else:
        light, drive, bias = (part.p1, part.p2), part.rf, part.bias
    setup.connect(laser.out, light[0])
    setup.connect(light[1], pd.inp)
    setup.connect(awg.ch1, drive)
    if bias is not None:
        setup.connect(supply.ch1, bias)
    return setup, part._routes[True] if kind == "switch" else part


@pytest.mark.parametrize("kind", ["intensity", "iq", "switch"])
def test_an_average_over_a_pattern_is_taken_once_until_something_changes(
    kind, monkeypatch
):
    """Every frame shows the mean power, and a party's pattern has 100,000 symbols."""
    setup, mod = modulated(kind)
    read, waveform = [], ArbitraryWaveformGenerator.waveform

    def counted(awg, *args):
        read.append(args)
        return waveform(awg, *args)

    monkeypatch.setattr(ArbitraryWaveformGenerator, "waveform", counted)

    def mean_power() -> float:
        """The report's, after checking what it is based on."""
        power = report(setup)["detectors"]["PD-1"]["power"]
        taken = len(read)
        assert report(setup)["detectors"]["PD-1"]["power"] == power
        assert len(read) == taken, "taken again although nothing changed"
        now = type(mod).mean_factor.__wrapped__(mod)
        assert mod.mean_factor() == now
        return power

    awg, seen = setup["AWG-1"], [mean_power()]
    assert read
    awg.set_pattern("ch1", [0.0, 0.0, 3.0, 1.0], rate=1e6)
    seen.append(mean_power())
    awg.ch1_vpp = 0.5
    seen.append(mean_power())
    if kind != "switch":
        setup["PSU-1"].ch1_voltage = 1.9
        seen.append(mean_power())
    setup.disconnect("AWG-1.ch1")
    seen.append(mean_power())
    assert all(a != b for a, b in zip(seen, seen[1:]))


def test_an_average_follows_a_room_that_moves():
    """Without any edit: here a modulator of one's own drifts with the temperature."""

    class _Drifting(IntensityModulator):
        def transmission(self, volts):
            return super().transmission(volts) * (1 - 0.01 * self.thermal_offset)

    setup, _ = modulated("intensity")
    setup.disconnect("AWG-1.ch1")
    mod = setup.add(_Drifting("MOD-2"))
    setup.connect("AWG-1.ch1", mod.rf)
    setup.add(RoomTemperatureController("RTC-1", gain=1.0))
    setup.add(ArbitraryWaveformGenerator("AWG-2", ch1_freq=0.01, ch1_vpp=4.0))
    setup.connect("AWG-2.ch1", "RTC-1.mod")
    before = mod.mean_factor()
    setup.clock = 25.0  # a quarter of the drive's period: 2 V, so 2 K
    assert mod.thermal_offset == pytest.approx(2.0)
    assert mod.mean_factor() == pytest.approx(before * 0.98)


def test_a_copy_keeps_an_average_of_its_own():
    setup, mod = modulated("intensity")
    before = mod.mean_factor()
    twin = setup.copy()
    twin["AWG-1"].set_pattern("ch1", [0.0, 0.0])
    assert twin["MOD-1"].mean_factor() > before == mod.mean_factor()
