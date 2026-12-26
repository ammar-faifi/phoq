"""A protocol's blocks beside the lab's frames, and the copies of the bench they are
computed on: the same clicks as on the bench itself, while frames, edits and restarts go
on; what the run gets over: parties that fail, leave and come back, taggers that are
switched off; and the averages over the parties' patterns, which every frame needs."""

import asyncio
import gc
import json
import math
import pickle
import queue
import socket
import subprocess
import sys
import textwrap
import threading
import time
import types
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from multiprocessing.connection import Client, Listener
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
    parties,
    server,
)
from phoq.core import kept
from phoq.engine import report
from phoq.loading import import_source
from phoq.parties import (
    HOST,
    ClassicalChannel,
    Experiment,
    Message,
    Party,
    PartyWorker,
    load_parties,
    load_protocol,
)
from phoq.server import LabSession, create_app

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
PROTOCOLS = sorted(
    init.parent.name
    for init in EXAMPLES.glob("*/__init__.py")
    if "PARTIES" in init.read_text(encoding="utf-8")
)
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


KEY = b"sixteen bytes ok"
"""What the parties of a test authenticate one another with."""


def script_parties(tmp_path: Path, script: str) -> list[type[Party]]:
    """The parties of a script, whose processes load it from a file."""
    path = tmp_path / "script.py"
    path.write_text(
        "import time\nfrom pathlib import Path\nfrom phoq.parties import Party\n"
        + textwrap.dedent(script)
    )
    return load_parties(path)


@contextmanager
def playing(tmp_path: Path, script: str):
    """A lab on the click bench with the parties of ``script``: the lab, its run and
    their workers."""
    classes = script_parties(tmp_path, script)
    lab = LabSession(click_bench(2_000), parties=classes, seed=1)
    lab.experiment.start()
    try:
        yield lab, lab.experiment, lab.experiment.party_workers
    finally:
        lab.experiment.stop()


def play(run: Experiment, blocks: int) -> None:
    """Go on to block ``blocks``, at 20 s per block at most."""
    while run.block < blocks:
        until(run.poll, 20, f"stalled at block {run.block}")


def until(true, seconds: float = 20, otherwise: str = "it never came") -> None:
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, otherwise
        time.sleep(0.01)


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
    assert lab.experiment.poll() is None  # the next one waits for a time tagger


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


# ---- a seed repeats a run ------------------------------------------------------------
QUICK = {
    "bb84": lambda m: m.build(pulses=20_000, eve=False),
    "cow": lambda m: m.build(slots=60_000, eve=False),
    "cow_vacuum": lambda m: m.build(m.COWParams(mu=0.5), slots=60_000),
    "mpqkd": lambda m: m.build(m.MPQKDParams(distance=10e3), rounds=100_000),
}
"""Small benches on which every block still has something to sift. A protocol that is
not here runs on its own ``build()``."""


@pytest.mark.parametrize("name", PROTOCOLS)
def test_a_seed_repeats_a_run_whenever_the_messages_come(name):
    """A party prepares the next block before it hears about the last one, as when the
    lab runs straight on, or after it, as when the others are quicker. It must say the
    same in both: see ``Party.post_rng`` if a new protocol fails here."""
    protocol, said = load_protocol(EXAMPLES / name), []
    for heard_first in (False, True):
        setup = QUICK.get(name, lambda m: m.build())(protocol)
        run = Experiment(setup, protocol.PARTIES, seed=8)
        run.start()
        try:
            for block in (1, 2, 3):
                play(run, block)
                if heard_first or block == 3:
                    assert all(w.wait_idle() for w in run.workers)
                    assert run.wait_quiet(0.4)
        finally:
            run.stop()
        said.append(
            {
                w.name: sorted(
                    line for line in w.lines if not line.startswith(("──", "listening"))
                )
                for w in run.party_workers
            }
        )
    assert min(map(len, said[0].values())) > 3
    assert said[0] == said[1]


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
    script = """
    class Counting(Party):
        name = 'COUNTING'; instruments = ('CNT-1',)
        def measure(self, batch):
            self.report(last=batch.seq)
    """
    with playing(tmp_path, script) as (lab, run, (party,)):
        play(run, 5)
        gate = Gate(monkeypatch)
        with ThreadPoolExecutor(1) as beside:
            rest = beside.submit(play, run, 9)
            try:
                assert gate.reached.wait(30)
                with edit(lab):
                    party.restart()
            finally:
                gate.open.set()
            rest.result(60)
        assert party.wait_idle(10) and party.result == {"last": 8}


# ---- parties that fail, leave and come back ------------------------------------------
def test_a_party_that_fails_shows_it_and_the_run_goes_on(tmp_path):
    """Whatever fails, and in a relay (stage 1) too, whose every block waits for it."""
    script = """
    class Fails(Party):
        name = 'FAILS'; instruments = ('CNT-1',); stage = STAGE
        def prepare(self, block, n):
            if block == 1:
                raise RuntimeError('no pattern')
        def measure(self, batch):
            if batch.seq < 5:
                raise RuntimeError(f'no luck with {batch.seq}')
            self.report(last=batch.seq)
    """
    for stage in "01":
        with playing(tmp_path, script.replace("STAGE", stage)) as (_, run, (party,)):
            play(run, 7)
            assert party.wait_idle(10) and party.result == {"last": 6}
            told = [line for line in party.lines if line.startswith("RuntimeError")]
        assert told[1] == "RuntimeError: no pattern" and len(told) == 6


def test_a_message_that_fails_doesnt_take_the_next_ones_with_it(tmp_path):
    """Those waiting behind it, that is: here while the first keeps B busy."""
    script = """
    class A(Party):
        name = 'A'; instruments = ('CNT-1',)
        def measure(self, batch):
            for topic in ('wait', 'bad', 'one', 'two'):
                self.net.send('B', topic)
    class B(Party):
        name = 'B'
        def receive(self, msg):
            if msg.topic == 'wait':
                time.sleep(0.4)
            elif msg.topic == 'bad':
                raise RuntimeError('what?')
            else:
                self.report(last=msg.topic)
    """
    with playing(tmp_path, script) as (_, run, (_, b)):
        play(run, 1)
        until(lambda: b.result == {"last": "two"})
        assert "RuntimeError: what?" in b.lines


def test_a_party_restarted_while_it_prepares_is_asked_again(tmp_path):
    script = """
    class Stuck(Party):
        name = 'STUCK'; instruments = ('CNT-1',)
        def prepare(self, block, n):
            mark = Path(__file__).with_suffix('.mark')
            if block == 2 and not mark.exists():
                mark.touch()
                time.sleep(60)
            self.report(block=block, pulses=n)
    """
    with playing(tmp_path, script) as (_, run, (party,)):
        play(run, 2)
        until(lambda: run.poll() or (tmp_path / "script.mark").exists())
        party.restart()
        play(run, 4)
        assert party.result == {"block": 3, "pulses": 2_000}


def test_the_others_go_on_without_a_party_and_with_it_again(tmp_path):
    """They hear that it comes from a new process before they get its first message."""
    script = """
    class Ping(Party):
        name = 'PING'; instruments = ('CNT-1',)
        def setup(self):
            self.heard = []
        def measure(self, batch):
            self.net.send('PONG', 'ball', block=batch.seq)
        def restarted(self, peer):
            self.heard.append(f'{peer} anew')
        def receive(self, msg):
            self.heard.append(msg.block)
            self.report(heard=str(self.heard))
    class Pong(Party):
        name = 'PONG'
        def receive(self, msg):
            self.net.send('PING', 'back', block=msg.block)
    """
    with playing(tmp_path, script) as (_, run, (ping, pong)):
        play(run, 2)
        until(lambda: ping.result == {"heard": "[0, 1]"})
        pong.stop()
        play(run, 5)
        until(lambda: ping.done == 5)
        told = [line for line in ping.lines if line.startswith("ConnectionError")]
        assert len(told) == 3 and "PONG is not listening" in told[0]
        # another program takes its port meanwhile, so it comes back on a new one
        before = pong.address
        with socket.create_server(before):
            pong.start()
            play(run, 7)
            until(lambda: ping.result == {"heard": "[0, 1, 'PONG anew', 5, 6]"})
        assert pong.address != before


def test_late_messages_of_the_old_process_dont_count_for_the_new_one():
    class Nobody(Party):
        abstract = True
        name = "NOBODY"

    class Ended:
        is_alive = staticmethod(lambda: False)

    asked = []
    worker = PartyWorker(Nobody, ("NOBODY",), 0, KEY, lambda *a: asked.append(a))
    worker.out_q, worker.reply_q, worker.status = queue.Queue(), queue.Queue(), "idle"
    late = queue.Queue()
    for q in (late, worker.out_q):
        q.put(("line", "last words"))
        q.put(("hw", 1, "set", "VOA-1", (), {"attenuation_db": 3.0}))
        q.put(("prepared", 7, 100))
        q.put(("listening", (HOST, 5551)))
        q.put(("result", {"key": 5}))
        q.put(("done", 6, None, "error"))
    worker._drain(Ended, late)
    assert list(worker.lines) == ["last words"] and not asked
    assert (worker.prepared, worker.result, worker.done) == (None, None, 0)
    assert worker.address is None
    assert worker.status == "idle" and worker.reply_q.empty()
    worker._drain(Ended, worker.out_q)  # the new one's do
    assert len(asked) == 1 and worker.reply_q.get_nowait()[:2] == (1, True)
    assert (worker.prepared, worker.result, worker.done) == ((7, 100), {"key": 5}, 1)
    assert worker.address == (HOST, 5551)
    worker.reset()  # and nothing of this counts for the one after it
    assert (worker.prepared, worker.result, worker.done) == (None, None, 0)
    assert worker.address is None


def test_a_restart_lets_the_party_finish_and_the_lab_go_on(tmp_path):
    """The party needs its instruments to finish, so nobody may hold the bench while
    the page waits for the party's end."""
    from fastapi.testclient import TestClient

    script = """
    class Busy(Party):
        name = 'BUSY'; instruments = ('CNT-1',)
        def prepare(self, block, n):
            Path(__file__).with_suffix('.mark').touch()
            end = time.monotonic() + 0.3
            while time.monotonic() < end:
                self.hw.get('CNT-1', 'slots')
    """
    classes = script_parties(tmp_path, script)
    with TestClient(create_app(click_bench(2_000), parties=classes)) as client:
        lab = client.app.state.session
        with client.websocket_connect("/ws"):
            until((tmp_path / "script.mark").exists)
            with ThreadPoolExecutor(1) as beside:
                answer = beside.submit(client.post, "/api/tasks/BUSY/restart")
                while not answer.done():
                    assert lab.lock.acquire(timeout=0.5), "the lab waits for the party"
                    lab.lock.release()
                    time.sleep(0.02)
        assert answer.result().json() == {"status": "starting"}
        lines = list(lab.worker("BUSY").lines)
        assert sum("started" in line for line in lines) == 2
        assert not any("killed" in line for line in lines)
        with ThreadPoolExecutor(2) as beside:  # a double click
            restart = client.post, "/api/tasks/BUSY/restart"
            answers = [beside.submit(*restart) for _ in range(2)]
            while not all(a.done() for a in answers):
                assert lab.lock.acquire(timeout=0.5), "the lab waits for the party"
                lab.lock.release()
                time.sleep(0.02)
        assert lab.worker("BUSY").alive


@pytest.mark.parametrize("party", ["ALICE", "BOB"])
def test_mpqkd_makes_a_key_with_a_restarted_station(party):
    """Its bits waiting for error correction are gone, so the two begin a new key
    instead of waiting for them, and both get the same one."""
    mpqkd = load_protocol(EXAMPLES / "mpqkd")
    # a short link: every block fills a chunk
    setup = mpqkd.build(mpqkd.MPQKDParams(distance=10e3), rounds=100_000)
    lab = LabSession(setup, parties=mpqkd.PARTIES, seed=8)
    run, by_name = lab.experiment, {w.name: w for w in lab.experiment.party_workers}
    alice, bob = by_name["ALICE"], by_name["BOB"]
    run.start()
    try:
        play(run, 4)
        by_name[party].restart()
        play(run, 12)
        until(lambda: run.wait_quiet(0.5, 1.0))
        assert alice.result["final key bits"] > 200
        for shown in ("final key bits", "final key sha256", "corrected bits", "blocks"):
            assert alice.result[shown] == bob.result[shown], shown
        other = bob if party == "ALICE" else alice
        assert any(f"{party} was restarted: a new key" in line for line in other.lines)
    finally:
        run.stop()


def test_mpqkd_ignores_chunks_begun_before_a_restart():
    mpqkd = load_protocol(EXAMPLES / "mpqkd")
    net = types.SimpleNamespace(send=None)  # nothing may be answered
    for cls, partner in ((mpqkd.Alice, "BOB"), (mpqkd.Bob, "ALICE")):
        station = cls(None, net, np.random.default_rng(1), print)
        station.setup()
        for topic in ("ec-query", "ec-parity", "ec-done", "verified"):
            station.receive(Message(partner, topic, {"chunk": 3, "blocks": []}))
        station.receive(Message(partner, "pa", {"chunks": [3], "seed": 1, "length": 9}))


@pytest.mark.parametrize(
    "name, size", [("bb84", {"pulses": 10_000}), ("cow", {"slots": 100_000})]
)
def test_eve_stays_as_bright_as_she_was(name, size, monkeypatch):
    """After a restart, and on a bench saved in the middle of her attack: both leave her
    attenuator where her old process had turned it."""
    # keep her out of other tests
    monkeypatch.setattr(parties, "PARTY_REGISTRY", list(parties.PARTY_REGISTRY))
    protocol = load_protocol(EXAMPLES / name)
    (eve,) = load_parties(EXAMPLES / name / "eve.py")

    @contextmanager
    def attack(bench: Setup):
        run = Experiment(bench, [*protocol.PARTIES, eve], seed=8)
        run.start()
        try:
            yield run
        finally:
            run.stop()

    def bobs_clicks(run: Experiment) -> int:
        """In the next three blocks: all her light, since she takes every pulse."""
        counts = []

        def three_blocks() -> bool:
            if batches := run.poll():
                counts.append(sum(batches["TAGGER"].counts.values()))
            return len(counts) == 3

        until(three_blocks, 60)
        return sum(counts)

    setup = protocol.build(eve=True, **size)
    with attack(setup) as run:
        before = bobs_clicks(run)
        saved = Setup.from_dict(setup.to_dict())
        run.party_workers[-1].restart()
        restarted = bobs_clicks(run)
    with attack(saved) as run:
        reopened = bobs_clicks(run)
    # five standard deviations of the counts: far from the factors of 7 (BB84) and 2.5
    # (COW) she was off by when she took the attenuator's setting for her calibration
    margin = 5 * (2 / before) ** 0.5
    assert before > 500 and margin < 0.35
    assert [restarted / before, reopened / before] == pytest.approx([1, 1], abs=margin)


# ---- time taggers that don't record --------------------------------------------------
def test_the_run_waits_for_a_tagger_and_says_so(tmp_path):
    """Nobody is asked for a block of no pulses, and a new record length for the block
    already prepared has it prepared again."""
    script = """
    class Asked(Party):
        name = 'ASKED'; instruments = ('CNT-1',)
        def setup(self):
            self.sizes = []
        def prepare(self, block, n):
            self.sizes.append((block, n))
            self.report(sizes=str(self.sizes))
    """
    with playing(tmp_path, script) as (lab, run, (party,)):
        play(run, 1)
        assert run.poll() is None  # which asks for block 1
        tagger = lab.setup["CNT-1"]
        tagger.running = False
        for _ in range(20):
            assert run.poll() is None
            time.sleep(0.01)
        (sent,) = [m["report"] for m in lab.tick(False) if m["type"] == "report"]
        assert sent["warnings"][0]["text"] == (
            "The run waits for a time tagger to record: CNT-1 is stopped."
        )
        tagger.set(slots=3_000, running=True)
        play(run, 3)
        assert not run.notes()
        until(lambda: party.done == 3)
        assert party.result["sizes"] == str(
            [(0, 2_000), (1, 2_000), (1, 3_000), (2, 3_000)]
        )


def test_why_no_tagger_records():
    setup = click_bench()
    run = Experiment(setup, parties=[])
    assert run.waits_for() is None and run.poll()["CNT-1"].seq == 0
    setup.add(PhotonCounter("CNT-2", running=False))
    for channel in ("ch1", "ch2"):
        setup.disconnect(f"CNT-1.{channel}")
    assert run.waits_for() == "CNT-2 is stopped, CNT-1 has no cable in"
    setup["CNT-1"].running = False
    assert run.waits_for() == "CNT-1 and CNT-2 are stopped"
    setup.remove("CNT-1")
    setup.remove("CNT-2")
    assert run.waits_for() == "there is none on the bench" and run.poll() is None
    # a bench that never had one has nothing to wait for: its parties may only talk
    talk = Experiment(Setup("talk"), parties=[])
    assert [talk.poll(), talk.poll()] == [{}, {}] and talk.block == 2


def test_a_script_doesnt_wait_long_for_a_tagger(tmp_path, monkeypatch):
    monkeypatch.setattr(parties, "TAGGER_WAIT", 0.2)
    setup = click_bench(2_000)
    setup["CNT-1"].running = False
    idle = "class Idle(Party):\n    name = 'IDLE'\n"
    run = Experiment(setup, script_parties(tmp_path, idle))
    note = r"after 0 of 3 blocks: no time tagger records \(CNT-1 is stopped\)"
    with pytest.warns(RuntimeWarning, match=note):
        run.run(blocks=3, echo=False)


# ---- the classical channel -----------------------------------------------------------
def channel(name: str, book: dict, port: int = 0) -> ClassicalChannel:
    """A party's classical channel, in this process. ``book`` stands in for the lab: who
    listens where."""
    names = ("EVE", "ALICE", "BOB")
    net = ClassicalChannel(name, names, KEY, port, lambda peer: (True, book.get(peer)))
    book[name] = net.address
    return net


def heard(channel: ClassicalChannel, count: int = 1) -> list[tuple]:
    """The next messages: who sent each, its topic, and whether it is the first of a
    new process."""
    got = []
    until(lambda: got.extend(channel.poll()) or len(got) >= count)
    return [(m.sender, m.topic, m._restarted) for m in got]


def test_a_party_gets_the_port_it_asks_for_or_a_free_one():
    with socket.create_server((HOST, 0)) as other:
        port = other.getsockname()[1]
        alice = channel("ALICE", {}, port)
        assert alice.address[0] == HOST and alice.address[1] != port
    bob = channel("BOB", {}, port)
    assert bob.address == (HOST, port)


def test_two_runs_that_start_together_keep_to_themselves(tmp_path):
    """Their parties ask for the same ports in the same moment. Every one gets a port,
    and its messages stay within its run."""
    script = """
    class Ping(Party):
        name = 'PING'; instruments = ('CNT-1',)
        def measure(self, batch):
            self.net.send('PONG', 'ball', block=batch.seq, clicks=batch.counts['ch1'])
        def receive(self, msg):
            self.report(**{str(msg.block): msg.clicks})
    class Pong(Party):
        name = 'PONG'
        def receive(self, msg):
            self.net.send('PING', 'back', block=msg.block, clicks=msg.clicks)
    """
    classes = script_parties(tmp_path, script)
    runs = [Experiment(click_bench(2_000), classes, seed=seed) for seed in (1, 2)]
    try:
        with ThreadPoolExecutor(2) as beside:
            list(beside.map(Experiment.start, runs))
        workers = [w for run in runs for w in run.party_workers]
        assert all(w.alive for w in workers), [list(w.lines) for w in workers]
        assert len({w.port for w in workers}) == 4
        for a, b in zip(*(run.party_workers for run in runs), strict=True):
            assert a.asks_for == b.asks_for  # which one of them can have at most
            assert any("is not free" in line for line in (*a.lines, *b.lines))
        for run in runs:
            clicks = {}
            until(lambda: clicks.update(run.poll() or {}) or run.block == 1)
            ping, _ = run.party_workers
            until(lambda: ping.result is not None)
            assert ping.result == {"0": clicks["CNT-1"].counts["ch1"]}
    finally:
        for run in runs:
            run.stop()


def test_a_restarted_party_gets_every_message():
    """The first one too: a socket takes it without a word although nobody is left to
    read it."""
    old = Listener((HOST, 0), authkey=KEY)
    book = {"ALICE": old.address}
    bob = channel("BOB", book)
    with ThreadPoolExecutor(1) as beside:
        came = beside.submit(old.accept)
        bob.send("ALICE", "one")
        conn = came.result(10)
    assert pickle.loads(conn.recv_bytes()).topic == "one"
    conn.close()
    old.close()
    alice = channel("ALICE", book)
    bob.send("ALICE", "two")
    bob.send("ALICE", "three")
    assert heard(alice, 2) == [("BOB", "two", False), ("BOB", "three", False)]


def test_a_message_gets_through_to_a_party_that_leaves_right_then():
    """As it accepts the connection, and between the look at it and the message."""
    leaving = socket.create_server((HOST, 0))
    book = {"ALICE": leaving.getsockname()}
    bob = channel("BOB", book)
    with ThreadPoolExecutor(1) as beside:
        sent = beside.submit(bob.send, "ALICE", "one")
        leaving.accept()[0].close()
        leaving.close()
        alice = channel("ALICE", book)
        sent.result(10)
    assert heard(alice) == [("BOB", "one", False)]
    bob.conns["ALICE"].send_bytes = broken
    bob.send("ALICE", "two")
    assert [m[:2] for m in heard(alice)] == [("BOB", "two")]


def broken(*args):
    raise BrokenPipeError


def test_a_message_waits_for_a_party_that_starts_not_for_a_stopped_one():
    """The lab says which it is. A restart looks like a stop for a moment, between its
    two processes, so one "no" isn't enough."""
    bob = channel("BOB", {})
    answers = [(False, None), (False, None)]
    bob.find = lambda peer: answers.pop()
    with pytest.raises(ConnectionError, match="ALICE is not listening"):
        bob.send("ALICE", "hello?")
    assert not answers
    alice = channel("ALICE", {})
    answers += [(True, alice.address), (True, None), (False, None), (True, None)]
    bob.send("ALICE", "hello")
    assert not answers and heard(alice) == [("BOB", "hello", False)]


def test_a_broadcast_reaches_whoever_is_there(monkeypatch):
    monkeypatch.setattr(parties, "START_WAIT", 0.1)
    book = {}
    alice, bob = channel("ALICE", book), channel("BOB", book)
    with pytest.raises(ConnectionError, match="EVE is not listening"):
        bob.broadcast("clicks")
    assert heard(alice) == [("BOB", "clicks", False)]


def test_a_party_listens_on_whatever_touches_its_port():
    """A browser on the port the lab shows, a program with another key, a party that is
    stopped as it connects."""
    book = {}
    alice = channel("ALICE", book)
    with socket.create_connection(alice.address) as browser:
        browser.sendall(b"GET / HTTP/1.1\r\n\r\n")
    socket.create_connection(alice.address).close()
    with pytest.raises(Exception):
        Client(alice.address, authkey=b"another").close()
    bob = channel("BOB", book)
    threading.Thread(target=bob.send, args=("ALICE", "hello"), daemon=True).start()
    assert heard(alice) == [("BOB", "hello", False)]


def test_only_a_new_process_counts_as_restarted(capsys):
    book = {}
    alice, bob = channel("ALICE", book), channel("BOB", book)
    bob.send("ALICE", "one")
    bob._conn("ALICE").send_bytes(b"no message")  # complained about, and that is all
    bob.send("ALICE", "two")
    assert heard(alice, 2) == [("BOB", "one", False), ("BOB", "two", False)]
    assert "UnpicklingError" in capsys.readouterr().err
    bob.close()
    bob = channel("BOB", book)
    bob.send("ALICE", "three")
    bob.send("ALICE", "four")
    assert heard(alice, 2) == [("BOB", "three", True), ("BOB", "four", False)]


# ---- leaving -------------------------------------------------------------------------
@pytest.mark.parametrize("unread", ["in_q", "reply_q"])
def test_what_a_party_never_read_doesnt_keep_the_lab_from_ending(tmp_path, unread):
    """A batch that reaches it as it stops, or an answer from an instrument: Python
    waits at its end until its queues are empty, and nobody reads these any more."""
    (tmp_path / "silent.py").write_text(
        "from phoq.parties import Party\n\n\nclass Silent(Party):\n    name = 'SILENT'\n"
    )
    (tmp_path / "leave.py").write_text(f"""
import numpy as np
from phoq import Setup
from phoq.parties import Experiment, load_parties

if __name__ == "__main__":
    run = Experiment(Setup("left"), load_parties("silent.py"))
    run.start()
    (party,) = run.party_workers
    assert party.alive
    put, late = party.{unread}.put, ("late", np.zeros(1_000_000))
    if "{unread}" == "reply_q":
        put(late)
    else:  # right behind the word to stop
        party.in_q.put = lambda message: (put(message), put(late))
    run.stop()
    print("left")
""")
    done = subprocess.run(
        [sys.executable, "leave.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert (done.returncode, done.stdout, done.stderr) == (0, "left\n", "")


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


def test_a_read_out_that_takes_arguments_is_kept_for_each_set_of_them():
    asked = []

    class _Asked(Attenuator):
        @kept
        def times(self, *factors):
            asked.append(factors)
            return math.prod(factors) * self.attenuation_db

    setup = Setup("asked")
    part = setup.add(_Asked("VOA-1", attenuation_db=1.0))
    for _ in range(3):
        assert (part.times(2), part.times(3), part.times(2, 3)) == (2.0, 3.0, 6.0)
    assert asked == [(2,), (3,), (2, 3)]
    part.attenuation_db = 2.0
    assert (part.times(2), part.times(3)) == (4.0, 6.0)
    assert len(asked) == 5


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
