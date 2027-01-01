"""Parties — the computers of Alice, Bob, Charlie … — each in its own process.

A :class:`Party` has two links, which is how the lab separates the physical layer from
the classical network:

* ``self.hw`` — the **hardware link** to the instruments its own station owns
  (``instruments``): program its AWG, read its own parameters, call methods such as
  ``voltage_for``. This is the local USB/PCIe-style connection of a real station, not a
  public channel, and a party cannot reach another station's hardware through it. The
  light itself is simulated in the lab, because the fields of several stations interfere
  at the same beam splitter.
* ``self.net`` — the **classical channel** to the other parties: real TCP sockets on
  localhost (``multiprocessing.connection``), one listening port per party, messages
  pickled, every connection authenticated with a pre-shared key
  (HMAC challenge/response). That is what QKD assumes: an *authenticated but public*
  channel — nothing is encrypted.

The framework drives the parties block by block (:class:`Experiment`): every party's
``prepare(block, n)`` programs its transmitter for the next ``n`` pulses, the lab then
records the block, hands the time-tagger batch to the party owning the tagger
(``measure(batch)``), and whatever the parties say to each other arrives through
``receive(message)``. Printed output goes to the party's laptop console in the virtual
lab; ``report(**values)`` shows live read-outs.

A party has two random generators, so that a seed repeats a run: ``self.rng`` for what
it draws in ``prepare`` and ``measure``, and ``self.post_rng`` for what it draws in
``receive``, such as a check sample. Messages come sooner in one run and later in
another, and must not shift the random numbers of the pulses. ``tests/test_blocks.py``
checks this for every protocol in ``examples``.

Write each party in its own file and load them with ``--party alice.py``, or bundle a
protocol as a package exposing ``PARTIES`` and ``build()`` and use ``--protocol
examples/mpqkd``.
"""

from __future__ import annotations

import math
import pickle
import queue
import secrets
import sys
import threading
import time
import traceback
import warnings
from collections.abc import Callable
from dataclasses import dataclass, field
from fractions import Fraction
from multiprocessing.connection import Client, Listener
from pathlib import Path
from typing import Any, ClassVar

import numpy as np

from .analysis import ProcessWorker, QueueWriter, TaskWorker, echo_lines
from .core import Component, Setup
from .engine import trace
from .instruments import CounterResult, PhotonCounter
from .loading import import_source, locate
from .units import fmt_si, fmt_time

PARTY_REGISTRY: list[type[Party]] = []
BASE_PORT = 5550
HOST = "127.0.0.1"

START_WAIT = 20.0
"""How long a message waits at most for a party whose process is starting [s]."""

TAGGER_WAIT = 5.0
"""How long ``Experiment.run`` goes on while no time tagger records [s]: a party may have
stopped its own for a moment."""


def _joined(names: list[str]) -> str:
    """Names as a sentence lists them: "A", "A and B", "A, B and C"."""
    if len(names) < 2:
        return "".join(names)
    return f"{', '.join(names[:-1])} and {names[-1]}"


def running_counters(setup: Setup) -> list[PhotonCounter]:
    """The time taggers that record in a protocol run: running, with a cable in."""
    return [
        c
        for c in setup.of_type(PhotonCounter)
        if c.running and any(p.peer for p in c.ports.values())
    ]


def _record_length(setup: Setup, net) -> tuple[Fraction, str]:
    """How long the running time taggers record per block [s], the longest if they
    differ, and which of them do."""
    records = {c.name: c.record_time(net) for c in running_counters(setup)}
    length = max(records.values(), default=Fraction(0))
    return length, _joined([n for n, r in records.items() if math.isclose(r, length)])


def _block_step(period: float, length: Fraction, longest: str) -> tuple[Fraction, str]:
    """How far apart the blocks start with a block ``period`` [s]: a whole number of
    records of ``length``, to a thousandth of one. Or 0, and why the period can't be
    kept."""
    if not length:
        return Fraction(period), ""
    records = period / length
    if round(records) and abs(records - round(records)) < 1e-3:
        return round(records) * length, ""
    record = fmt_si(length, "s")
    if records < 1:
        why = (
            f"is shorter than {longest}'s record of {record}: the blocks would overlap"
        )
        return Fraction(0), f"{why} in time"
    fit = [f"{float(n * length):.9g} s" for n in (int(records), int(records) + 1)]
    return Fraction(0), (
        f"is not a whole number of {longest}'s records of {record}. An AWG's pattern"
        " repeats with every record, so a block would start in the middle of it: take"
        f" {' or '.join(fit)}"
    )


def check_block_period(setup: Setup, block_period: float | None) -> None:
    """Refuse a block period that is not a time > 0 or not a whole number of the time
    taggers' records."""
    if block_period is None:
        return
    if not block_period > 0:
        raise ValueError(f"a block period is a time > 0 s, not {block_period!r}")
    why = _block_step(block_period, *_record_length(setup, trace(setup)))[1]
    if why:
        raise ValueError(f"a block period of {fmt_si(block_period, 's')} {why}")


# ---- messages on the classical channel -----------------------------------------------
@dataclass
class Message:
    sender: str
    topic: str
    payload: dict = field(default_factory=dict)
    seq: int = 0
    _restarted: ClassVar[bool] = False
    """True for the first message of a sender that was restarted; set where it arrives,
    never sent."""

    @property
    def block(self):
        return self.payload.get("block")

    def __getattr__(self, item):
        # absent while pickle rebuilds the object
        payload = self.__dict__.get("payload")
        if payload is None or item.startswith("_") or item not in payload:
            raise AttributeError(item)
        return payload[item]

    def __repr__(self):
        return f"<{self.sender} {self.topic} #{self.seq} {sorted(self.payload)}>"


class ClassicalChannel:
    """Authenticated public channel between the parties: TCP sockets on localhost.

    ``send(to, topic, **payload)`` / ``broadcast(topic, **payload)``; incoming messages
    are queued and handed to the party's ``receive``. Everything is sent in clear and
    counted in ``stats``.

    A party listens on ``port`` or, when another program has it, such as a second run of
    the same protocol, on any free one. So nobody knows a party's port before it
    listens: whoever has a message for it asks the lab (``find``).

    A message waits for a party that is starting, or starting again. To one that is
    stopped it raises ``ConnectionError``, until that party is back.
    """

    def __init__(
        self,
        me: str,
        peers: tuple[str, ...],
        authkey: bytes,
        port: int,
        find: Callable[[str], tuple[bool, tuple[str, int] | None]],
    ):
        self.me = me
        self.peers = peers
        """Every party of the run by name, this one too."""

        self.authkey = authkey
        self.find = find
        """Whether a party has a process, and the address that it listens on, if it does
        yet."""

        self.inbox: queue.Queue = queue.Queue()
        self.conns: dict[str, Any] = {}
        self.heard: set[str] = set()
        """Parties that have connected before. A party connects once in its life, so the
        next connection comes from a new process."""

        self.closed = False
        self.seq = 0
        self.stats = {
            "sent": 0,
            "recv": 0,
            "bytes_out": 0,
            "bytes_in": 0,
            "peers": {p: {"sent": 0, "recv": 0} for p in peers if p != me},
        }
        self.lock = threading.Lock()
        try:
            self.listener = Listener((HOST, port), family="AF_INET", authkey=authkey)
        except OSError:
            self.listener = Listener((HOST, 0), family="AF_INET", authkey=authkey)
        threading.Thread(
            target=self._accept_loop, name=f"{me}-listener", daemon=True
        ).start()

    @property
    def address(self) -> tuple[str, int]:
        return self.listener.address

    def _accept_loop(self) -> None:
        while not self.closed:
            try:
                conn = self.listener.accept()
            except Exception:
                # no party, or one that was stopped as it connected: go on for the others
                time.sleep(0.01)
                continue
            threading.Thread(target=self._reader, args=(conn,), daemon=True).start()

    def _reader(self, conn) -> None:
        sender = None
        while True:
            try:
                raw = conn.recv_bytes()
            except EOFError, OSError:
                return
            try:
                msg = pickle.loads(raw)
            except Exception:  # say so on the laptop, and go on with the next one
                traceback.print_exc()
                continue
            with self.lock:
                if sender is None:
                    sender = msg.sender
                    msg._restarted = sender in self.heard
                    self.heard.add(sender)
                self.stats["recv"] += 1
                self.stats["bytes_in"] += len(raw)
                if msg.sender in self.stats["peers"]:
                    self.stats["peers"][msg.sender]["recv"] += 1
            self.inbox.put(msg)

    def _conn(self, peer: str):
        conn = self.conns.get(peer)
        # Nothing is ever sent back on it, so something to read means that the other end
        # has closed; the next message would be lost without an error.
        if conn is not None and conn.poll():
            self._drop(peer)
            conn = None
        if conn is None:
            if peer not in self.peers:
                raise KeyError(
                    f"{self.me}: unknown party {peer!r} (known: {sorted(self.peers)})"
                )
            conn = self.conns[peer] = self._connect(peer)
        return conn

    def _connect(self, peer: str):
        deadline, stopped = time.monotonic() + START_WAIT, 0
        while True:
            running, address = self.find(peer)
            if running and address:
                try:
                    return Client(address, family="AF_INET", authkey=self.authkey)
                except OSError, EOFError:
                    pass  # it is just leaving
            # a restart is between two processes for a moment, so ask twice
            stopped = 0 if running else stopped + 1
            if stopped > 1 or time.monotonic() > deadline:
                raise ConnectionError(f"{self.me}: {peer} is not listening")
            time.sleep(0.1)

    def _drop(self, peer: str) -> None:
        self.conns.pop(peer).close()

    def send(self, to: str, topic: str, **payload) -> int:
        """Send one message; returns its size in bytes."""
        self.seq += 1
        raw = pickle.dumps(
            Message(self.me, topic, payload, self.seq), protocol=pickle.HIGHEST_PROTOCOL
        )
        try:
            self._conn(to).send_bytes(raw)
        except BrokenPipeError, ConnectionResetError:  # gone this very moment
            self._drop(to)
            self._conn(to).send_bytes(raw)
        with self.lock:
            self.stats["sent"] += 1
            self.stats["bytes_out"] += len(raw)
            self.stats["peers"][to]["sent"] += 1
        return len(raw)

    def broadcast(self, topic: str, **payload) -> int:
        """Send one message to every other party; returns the size of all of them in
        bytes. One that isn't there raises only after the others have theirs."""
        size, missing = 0, None
        for peer in self.peers:
            if peer != self.me:
                try:
                    size += self.send(peer, topic, **payload)
                except ConnectionError as exc:
                    missing = missing or exc
        if missing:
            raise missing
        return size

    def poll(self) -> list[Message]:
        out = []
        while True:
            try:
                out.append(self.inbox.get_nowait())
            except queue.Empty:
                return out

    def close(self) -> None:
        self.closed = True
        for c in self.conns.values():
            try:
                c.close()
            except Exception:
                pass
        try:
            self.listener.close()
        except Exception:
            pass


# ---- the hardware link ---------------------------------------------------------------
class Hardware:
    """Proxy to this station's instruments in the lab (request/reply over the worker's
    pipe). The lab also answers on it where the other parties are."""

    def __init__(self, out_q, reply_q, allowed: tuple[str, ...]):
        self.out_q, self.reply_q, self.allowed = out_q, reply_q, tuple(allowed)
        self._rid = 0

    def _request(self, op: str, instrument: str, *args, **kw):
        if instrument not in self.allowed:
            raise PermissionError(
                f"{instrument} is not part of this station (owns:"
                f" {', '.join(self.allowed) or 'nothing'})"
            )
        return self._ask(op, instrument, *args, **kw)

    def _ask(self, op: str, instrument: str, *args, **kw):
        self._rid += 1
        self.out_q.put(("hw", self._rid, op, instrument, args, kw))
        while True:
            rid, ok, value = self.reply_q.get(timeout=60)
            if rid == self._rid:
                break
        if not ok:
            raise RuntimeError(f"{instrument}.{op}: {value}")
        return value

    def get(self, instrument: str, param: str):
        """Read a parameter or property, e.g. ``hw.get("ALICE-LD", "rep_rate")``."""
        return self._request("get", instrument, param)

    def set(self, instrument: str, **params):
        return self._request("set", instrument, **params)

    def call(self, instrument: str, method: str, *args, **kw):
        """Call a method, e.g. ``hw.call("ALICE-AWG", "set_pattern", "ch1", volts,
        rate)``."""
        return self._request("call", instrument, method, *args, **kw)

    def find(self, party: str) -> tuple[bool, tuple[str, int] | None]:
        """Whether a party's process is running or starting, and the address of its
        classical channel, None before it listens."""
        return self._ask("find", party)


# ---- the party -----------------------------------------------------------------------
class Party:
    """Base class for a participant. Subclass it in a file of its own and override the
    hooks. One that raises an exception prints it on the party's laptop; the run goes
    on."""

    name: ClassVar[str] = "PARTY"
    port: ClassVar[int] = 0
    """Classical-channel port that the party asks for (0: BASE_PORT + index). When
    another program has it, the party gets a free one. Its laptop shows which."""

    instruments: ClassVar[tuple[str, ...]] = ()
    """Lab instruments this station owns."""

    abstract: ClassVar[bool] = False
    seed: ClassVar[int | None] = None
    stage: ClassVar[int] = 0
    """Where the station sits along the light path when it re-encodes what it detects.

    A relay, a trusted node or an eavesdropper detects the block *before* the stations
    further down the line see it and re-programs its own transmitter from the result — a
    feed-forward with some latency that a real receiver's clock calibration absorbs.
    Give such a station ``stage = 1`` (2 for a relay behind it, …): the lab records its
    counters first, hands it the batch, waits for its ``measure`` to return (that is
    where it programs its transmitter) and only then records the next stage and, last,
    the plain stations (stage 0).
    """

    def __init_subclass__(cls, **kw):
        super().__init_subclass__(**kw)
        if not cls.__dict__.get("abstract", False):
            PARTY_REGISTRY.append(cls)

    def __init__(
        self, hw: Hardware, net: ClassicalChannel, rng: np.random.Generator, report
    ):
        self.hw = hw
        self.net = net
        self.rng = rng
        """Random numbers for ``prepare`` and ``measure``. These come block by block, so
        with a seed they draw the same numbers in every run."""

        self.post_rng = rng.spawn(1)[0]
        """Random numbers for the post-processing, in ``receive``. A message comes
        before or after the next ``prepare``, depending on how busy the computer is.
        Drawing from ``rng`` it would shift the next block's pulses in one run and not
        in another, and a seed would no longer repeat a run."""

        self._report = report

    # ---- hooks -----------------------------------------------------------------------
    def setup(self) -> None:
        """Once, in the party's process, before its first block.

        After a restart, or on a bench that was saved during a run, its instruments
        stand as the party left them. So don't read a calibration off a knob that the
        party also turns: the Eves of BB84 and COW go by a fixed mark on their
        attenuator."""

    def prepare(self, block: int, n: int) -> None:
        """Physical layer: program this station's transmitter for block ``block`` of
        ``n`` pulses."""

    def measure(self, batch: CounterResult) -> None:
        """Physical layer: a time-tagger batch recorded by this station's
        instruments."""

    def receive(self, msg: Message) -> None:
        """Classical channel: a message from another party. Draw random numbers from
        ``self.post_rng`` here, never from ``self.rng``."""

    def restarted(self, peer: str) -> None:
        """Classical channel: another party has been started again, and this is called
        before its first message. Its new process knows nothing of the run so far: drop
        what the two of you had begun together, or you wait for it forever."""

    def idle(self) -> None:
        """Called regularly when nothing else is pending. How often differs from run to
        run, so a seed can't repeat what is drawn at random here."""

    # ---- helpers ---------------------------------------------------------------------
    def report(self, **readouts) -> None:
        """Live read-outs shown on this party's laptop."""
        self._report(readouts)

    @classmethod
    def owns(cls, instrument: str) -> bool:
        return instrument in cls.instruments


def load_parties(source: str | Path) -> list[type[Party]]:
    """Import a party file (or module) and return the Party classes it defines."""
    before = len(PARTY_REGISTRY)
    module = import_source(source)
    found = PARTY_REGISTRY[before:]
    if not found:
        found = [
            c
            for c in vars(module).values()
            if isinstance(c, type)
            and issubclass(c, Party)
            and c is not Party
            and not c.__dict__.get("abstract")
        ]
    if not found:
        raise ValueError(f"{source} defines no Party subclass")
    found = list(dict.fromkeys(found))
    text = str(source)
    for cls in found:  # the worker re-imports the same source
        cls.source = (
            str(Path(text).resolve())
            if Path(text).suffix == ".py" or Path(text).exists()
            else text
        )
    return found


def load_protocol(name: str):
    """A protocol package exposing ``PARTIES`` and ``build()``.

    ``name`` is a directory or ``.py`` path, the name of a directory under ``./examples``
    (so ``--protocol mpqkd`` works from the repository root), or a dotted module name.
    """
    module, locator = locate(name)
    if not hasattr(module, "PARTIES") or not callable(getattr(module, "build", None)):
        raise ValueError(f"{name} must define PARTIES and build()")
    for cls in module.PARTIES:
        cls.source = locator  # a party's process re-imports the protocol the same way
    return module


# ---- the party's process -------------------------------------------------------------
def _party_main(
    source: str, clsname: str, peers, port: int, authkey, seed, reply_q, in_q, out_q
) -> None:
    sys.stdout = sys.stderr = QueueWriter(out_q)
    net = None
    try:
        before = len(PARTY_REGISTRY)
        import_source(source)
        pool = PARTY_REGISTRY[before:] or PARTY_REGISTRY
        cls = next(c for c in pool if c.__name__ == clsname or c.name == clsname)
        hw = Hardware(out_q, reply_q, cls.instruments)
        net = ClassicalChannel(cls.name, peers, authkey, port, hw.find)
        out_q.put(("listening", net.address))
        rng = np.random.default_rng(seed)
        party = cls(hw, net, rng, lambda readouts: out_q.put(("result", readouts)))
        party.setup()
    except Exception:
        traceback.print_exc()
        sys.stdout.flush()
        out_q.put(("status", "error"))
        return
    print(
        f"listening on {net.address[0]}:{net.address[1]}"
        + (f" ({port} is not free)" if port not in (0, net.address[1]) else "")
        + f" · peers: {', '.join(p for p in peers if p != cls.name)}"
    )
    sys.stdout.flush()
    out_q.put(("status", "idle"))
    last_stats, last_idle = None, 0.0

    def push_stats():
        nonlocal last_stats
        snap = (net.stats["sent"], net.stats["recv"])
        if snap != last_stats:
            last_stats = snap
            with net.lock:
                out_q.put(
                    (
                        "net",
                        {k: v for k, v in net.stats.items() if k != "peers"}
                        | {
                            "peers": {p: dict(s) for p, s in net.stats["peers"].items()}
                        },
                    )
                )

    def attempt(hook, *args) -> str:
        """Call one of the party's hooks and return the status it ends with. A failure
        shows on the laptop, and the lab still gets the answer it waits for."""
        try:
            hook(*args)
        except Exception:
            traceback.print_exc()
            out_q.put(("status", "error"))
            return "error"
        return "idle"

    while True:
        try:
            msg = in_q.get(timeout=0.02)
        except queue.Empty:
            msg = ()
        if msg is None:
            break
        if msg:
            out_q.put(("status", "running"))
            if msg[0] == "prepare":
                _, block, n = msg
                status = attempt(party.prepare, block, n)
                out_q.put(("prepared", block, n))
                out_q.put(("status", status))
            elif msg[0] == "batch":
                batch = msg[1]
                status = attempt(party.measure, batch)
                out_q.put(("done", batch.seq, None, status))
        for m in net.poll():
            if m._restarted:
                attempt(party.restarted, m.sender)
            attempt(party.receive, m)
        now = time.monotonic()
        if now - last_idle > 0.5:
            last_idle = now
            attempt(party.idle)
        sys.stdout.flush()
        push_stats()
    net.close()
    sys.stdout.flush()
    out_q.put(("status", "stopped"))


class PartyWorker(ProcessWorker):
    """Runs one :class:`Party` in a child process and serves its hardware requests."""

    kind = "party"

    def __init__(
        self,
        cls: type[Party],
        peers: tuple[str, ...],
        port: int,
        authkey: bytes,
        hw_handler,
        source: str | None = None,
        seed=None,
    ):
        super().__init__(cls.name, cls.name)
        self.cls = cls
        self.peers = peers
        self.authkey = authkey
        self.hw_handler = hw_handler
        self.source = source or getattr(cls, "source", None) or cls.__module__
        self.seed = seed
        self.asks_for = port
        """The port its process tries first."""

        self.address: tuple[str, int] | None = None
        """Where its process listens, once it does."""

        self.asked: tuple[int, int] | None = None
        """The block its process was last asked to prepare, and of how many pulses."""

        self.prepared: tuple[int, int] | None = None
        """The last of these it is done with."""

        self.net = None
        self.reply_q = None

    def target(self):
        self.reply_q = self._feed()
        return _party_main, (
            self.source,
            self.cls.__name__,
            self.peers,
            self.asks_for,
            self.authkey,
            self.seed,
            self.reply_q,
        )

    @property
    def port(self) -> int:
        return self.address[1] if self.address else self.asks_for

    def extra(self) -> dict:
        return {
            "port": self.port,
            "host": HOST,
            "instruments": list(self.cls.instruments),
            "net": self.net,
            "prepared": self.prepared[0] + 1 if self.prepared else 0,
            "file": self.source,
        }

    def reset(self) -> None:
        super().reset()
        self.asked = self.prepared = self.address = None

    def handle(self, msg: tuple) -> None:
        kind = msg[0]
        if kind == "hw":
            _, rid, op, instrument, args, kw = msg
            reply_q = self.reply_q  # the next process has another
            try:
                reply = (rid, True, self.hw_handler(op, instrument, args, kw))
            except Exception as exc:
                reply = (rid, False, f"{type(exc).__name__}: {exc}")
            self._put(reply_q, reply)
        elif kind == "prepared":
            self.prepared = msg[1:]
        elif kind == "net":
            self.net = msg[1]
        elif kind == "listening":
            self.address = msg[1]

    def send_prepare(self, block: int, n: int) -> None:
        if self.alive:
            self.asked = (block, n)
            self._put(self.in_q, ("prepare", block, n))


# ---- the experiment: parties + tasks driven block by block ---------------------------
class Experiment:
    """Runs parties (and analysis tasks) against a setup, one block of pulses at a time.

    Per block: every party prepares, the lab records the block, the batch goes to the
    party owning each counter and to the tasks. ``poll()`` advances at most one block
    and is safe to call repeatedly (the lab server does so beside its frames);
    ``run(blocks)`` drives it headless.

    The run goes on whatever happens to its parties: one that is stopped is left out, one
    that is started again joins at the next block, and one that fails counts as done. It
    waits while no time tagger records (``waits_for``).
    """

    def __init__(
        self,
        setup: Setup,
        parties=None,
        tasks=(),
        seed: int | None = None,
        authkey: bytes | None = None,
        blocks_ahead: int = 2,
        lock=None,
        sources: dict | None = None,
        block_period: float | None = None,
    ):
        check_block_period(setup, block_period)
        self.setup = setup
        self.block_period = block_period
        """Time from one block's start to the next [s], a whole number of records. The
        lab clock steps by it, so a room that an AWG drives also drifts through the dead
        time between records (sifting, processing). None steps by the longest record:
        the time taggers' stream, without gaps."""

        self.begins = Fraction(0)
        """The lab time at which the block being recorded starts [s]."""

        if seed is not None:
            setup.history_seed = seed
        self.rng = np.random.default_rng(seed if seed is not None else setup.seed)
        self.lock = lock or threading.RLock()
        """Held by whoever reads or changes the bench."""

        self.shared = lock is not None
        """Whoever passed the ``lock`` uses the bench beside the blocks: the lab, for its
        frames and edits. A block is then computed on a copy of the bench, so that
        nobody waits for it."""

        self.held_up: str | None = None
        """Why a ``shared`` bench waits for its blocks all the same: the part that can't
        be copied."""

        self.authkey = authkey or secrets.token_bytes(16)
        self.blocks_ahead = blocks_ahead
        classes = list(PARTY_REGISTRY) if parties is None else list(parties)
        peers = tuple(cls.name for cls in classes)
        sources = sources or {}
        self.party_workers = [
            PartyWorker(
                cls,
                peers,
                cls.port or BASE_PORT + i,
                self.authkey,
                self._hw,
                sources.get(cls.name),
                seed=None if seed is None else seed + i + 1,
            )
            for i, cls in enumerate(classes)
        ]
        self.task_workers = [TaskWorker(t) for t in tasks]
        self.block = 0
        self.phase = "prepare"
        self._had_tagger = False
        """A time tagger has been on the bench, which waits for one from then on."""

        self._stage = 1
        """The relay stage being recorded (see Party.stage)."""

        self._recorded: set[int] = set()
        """Relay stages already recorded in this block."""

        self._results: dict[str, CounterResult] = {}
        """This block's batches so far."""

        self.stopped: str | None = None
        """Why run() ended before its last block."""

    @property
    def workers(self) -> list[ProcessWorker]:
        return [*self.party_workers, *self.task_workers]

    def laptops(self) -> list[dict]:
        """One laptop per party, in the declared order, with the instruments its station
        owns (the lab puts each station on a table of its own), plus the lab PC when
        analysis tasks run."""
        out = [
            {
                "name": w.cls.name,
                "kind": "party",
                "port": w.port,
                "host": HOST,
                "instruments": list(w.cls.instruments),
            }
            for w in self.party_workers
        ]
        if any(t.laptop == "LAB" for t in self.task_workers):
            out.append({"name": "LAB", "kind": "lab"})
        return out

    # ---- hardware requests from the parties (run in the readers' threads) ------------
    def _hw(self, op: str, instrument: str, args, kw):
        if op == "find":
            w = next(w for w in self.party_workers if w.name == instrument)
            return w.alive, w.address
        with self.lock:
            comp = self.setup[instrument]
            if op == "get":
                value = getattr(comp, args[0])
            elif op == "set":
                comp.set(**kw)
                value = None
            elif op == "call":
                value = getattr(comp, args[0])(*args[1:], **kw)
            else:
                raise ValueError(f"unknown hardware operation {op!r}")
        # a method returned the instrument itself (fluent API)
        if isinstance(value, Component):
            return value.name
        try:
            pickle.dumps(value)
        except Exception as exc:
            raise TypeError(
                f"result of {instrument}.{args[0] if args else op} cannot be sent to"
                f" the party: {exc}"
            ) from None
        return value

    # ---- lifecycle -------------------------------------------------------------------
    def start(self, timeout: float = 60.0) -> None:
        with self.lock:
            if not (self.block or self.setup.protocol_runs):
                self.setup.rewind()  # it begins at lab time 0, whatever came before
            self.setup.protocol_runs = True
            # the lab clock names its source before the first block
            self._set_clock(trace(self.setup))
        for w in self.workers:
            w.start()
        end = time.monotonic() + timeout
        while time.monotonic() < end and any(
            w.status == "starting" and w.alive for w in self.party_workers
        ):
            time.sleep(0.05)

    def stop(self) -> None:
        for w in self.workers:
            w.stop()
        self.setup.protocol_runs = False

    def counters(self) -> list[PhotonCounter]:
        return running_counters(self.setup)

    def block_size(self) -> int:
        return max([c.slots for c in self.counters()] + [0])

    def waits_for(self) -> str | None:
        """Why no time tagger records, such as "TAGGER is stopped": the next block then
        waits. None while one does, and on a bench that never had one, where a block is
        0 pulses long."""
        with self.lock:
            taggers = self.setup.of_type(PhotonCounter)
            self._had_tagger = self._had_tagger or bool(taggers)
            if self.counters() or not self._had_tagger:
                return None
            stopped = [c.name for c in taggers if not c.running]
            unplugged = [c.name for c in taggers if c.running]
        why = [
            f"{_joined(names)} {one if len(names) == 1 else many}"
            for names, one, many in (
                (stopped, "is stopped", "are stopped"),
                (unplugged, "has no cable in", "have no cable in"),
            )
            if names
        ]
        return ", ".join(why) or "there is none on the bench"

    def notes(self) -> list[str]:
        """What the lab's page has to say about the run."""
        why = self.waits_for()
        waits = f"The run waits for a time tagger to record: {why}." if why else None
        return [text for text in (waits, self.held_up) if text]

    # ---- stepping --------------------------------------------------------------------
    def poll(self) -> dict[str, CounterResult] | None:
        """Advance by at most one block; returns the block's batches when one was
        recorded.

        Relay stations (``Party.stage`` ≥ 1) have their counters recorded first, stage
        by stage, and the block only goes on once their ``measure`` has returned; the
        remaining counters are recorded last.
        """
        while (counters := self._due()) is not None:
            self._record(counters)
            if self.phase == "relay":
                self._recorded.add(self._stage)
                continue
            results, self._results = self._results, {}
            self.block += 1
            self.phase = "prepare"
            return results
        return None

    def _due(self) -> list[PhotonCounter] | None:
        """The counters to record next: a relay stage's or, once the phase is "acquire",
        all that are left. None while a party isn't ready or no time tagger records."""
        with self.lock:  # so that no edit or start of a party comes in between
            if self.waits_for():
                return None
            senders = [w for w in self.party_workers if w.alive]
            if self.phase == "prepare":
                due = (self.block, self.block_size())
                for w in senders:
                    if w.asked != due:  # or started, or the block resized, since then
                        w.send_prepare(*due)
                if any(w.prepared != due for w in senders):
                    return None
                self.phase, self._stage, self._recorded, self._results = (
                    "relay",
                    1,
                    set(),
                    {},
                )
            consumers = [
                w
                for w in self.workers
                if w.alive
                and any(
                    w.laptop == c.name or getattr(w, "cls", None) and w.cls.owns(c.name)
                    for c in self.counters()
                )
            ]
            # let the slowest consumer catch up; one that was restarted counts from 0
            if any(w.sent - w.done > self.blocks_ahead for w in consumers):
                return None
            if self.phase == "relay":
                last = max((w.cls.stage for w in senders), default=0)
                while self._stage <= last:
                    staged = [w for w in senders if w.cls.stage == self._stage]
                    if self._stage not in self._recorded:
                        return [
                            c
                            for c in self.counters()
                            if any(w.cls.owns(c.name) for w in staged)
                        ]
                    if any(w.done < w.sent for w in staged):
                        # their measure() — where they re-encode — must return first
                        return None
                    self._stage += 1
                self.phase = "acquire"
            return [c for c in self.counters() if c.name not in self._results]

    def _record(self, counters) -> None:
        """Record this block on ``counters`` and hand the batches to their owners and
        the tasks.

        A ``shared`` bench is copied as it stands now, and the block computed on the
        copy: the lock is held only to take the copy and to hand the batches over. An
        edit made meanwhile counts from the next record."""
        with self.lock:
            net = trace(self.setup)
            # the lab clock steps block by block, so a room that an AWG drives drifts
            # through the run
            if self._set_clock(net) and self.setup.room is not None:
                net = trace(self.setup)
            # an edit may just have taken one off the bench
            counters = [c for c in counters if c.setup is self.setup]
            bench = self._copy() if self.shared else None
            if bench is None:
                batches = self._acquire(net, counters)
        if bench is not None:
            batches = self._acquire(trace(bench), [bench[c.name] for c in counters])
        with self.lock:
            for cnt, res in zip(counters, batches, strict=True):
                if bench is not None:
                    cnt.resume(bench[cnt.name])
                self._results[cnt.name] = res
                for w in self.party_workers:
                    if w.cls.owns(cnt.name):
                        w.send(res)
                for t in self.task_workers:
                    if t.task.accepts(cnt.name):
                        t.send(res)
        # A part and its ports point at each other, so Python would free the copy only
        # when it next looks for such loops, with every AWG pattern in it.
        for part in bench or ():
            vars(part).clear()

    def _acquire(self, net, counters) -> list[CounterResult]:
        """This block, as ``counters`` record it on the bench ``net`` was traced on."""
        batches = [cnt.acquire(net, self.rng, at=self.begins) for cnt in counters]
        for res in batches:
            res.seq = self.block
        return batches

    def _copy(self) -> Setup | None:
        """The bench as it stands; None when a part of it can't be copied, which
        ``held_up`` then says."""
        try:
            bench, self.held_up = self.setup.copy(), None
        except TypeError as exc:
            bench, self.held_up = None, f"The lab waits for every block: {exc}."
        return bench

    def _set_clock(self, net) -> bool:
        """Set the lab clock to this block's start and say where it comes from; True
        when it moved."""
        before, (self.begins, source, warning) = self.setup.clock, self._clock(net)
        self.setup.set_clock(self.begins, source, warning)
        room = self.setup.room
        if warning and room is not None and room.moving():
            warnings.warn(warning, RuntimeWarning, stacklevel=3)
        return self.setup.clock != before

    def _clock(self, net) -> tuple[Fraction, str, str | None]:
        """The lab time at which this block starts [s], where it comes from, and a
        warning when the block period can't be kept. Block k starts k block periods in
        or, without a period, where the time taggers' stream left off: k times the
        longest record. That also sets the step when an edit in the lab changes the
        records so that the period no longer fits them."""
        length, longest = _record_length(self.setup, net)
        blocks, warning = f"{self.block:,} block{'' if self.block == 1 else 's'}", None
        if self.block_period is not None:
            period = fmt_si(self.block_period, "s")
            step, why = _block_step(self.block_period, length, longest)
            if step:
                return self.block * step, f"{blocks} × {period} block period", None
            warning = f"The block period of {period} {why}. The lab clock steps by the"
            warning += " record instead."
        if not length:
            return length, "no time tagger records, so it stays at 0", None
        source = f"{blocks} × {fmt_si(length, 's')}, {longest}'s stream"
        return self.block * length, source, warning

    def echo(self, stream=None) -> None:
        echo_lines(self.workers, stream)

    def wait_quiet(self, quiet: float = 0.75, timeout: float = 30.0) -> bool:
        """Block until no party has sent or received anything for ``quiet`` seconds (a
        dialogue such as error correction keeps going after the last block); False if
        ``timeout`` ran out first.
        """
        end = time.monotonic() + timeout
        last, since = None, time.monotonic()
        while time.monotonic() < end:
            snap = tuple(
                ((w.net or {}).get("sent", 0), (w.net or {}).get("recv", 0))
                for w in self.party_workers
                if w.alive
            )
            now = time.monotonic()
            if snap != last:
                last, since = snap, now
            elif now - since >= quiet:
                return True
            time.sleep(0.05)
        return False

    def run(
        self, blocks: int = 10, echo: bool = True, timeout: float = 120.0
    ) -> list[ProcessWorker]:
        """Start everything, run ``blocks`` blocks, let the parties finish talking,
        stop.

        ``timeout`` is how long a block may take: a run goes on for as long as its
        blocks keep coming, and gives up only when none has come for ``timeout``
        seconds, a party being stuck, or no time tagger has recorded for
        ``TAGGER_WAIT`` seconds. A run that ends before its last block says why,
        printed with ``echo`` or as a warning, and keeps it in ``stopped``. With
        ``echo`` and a room that an AWG drives, it ends with the lab clock at the last
        block, where it comes from, and the room's time.
        """
        self.start()
        self.stopped = None
        try:
            last = recording = time.monotonic()
            while self.block < blocks:
                came = self.poll() is not None
                why, now = self.waits_for(), time.monotonic()
                if came:
                    last = now
                if not why:
                    recording = now
                if echo:
                    self.echo()
                if not any(w.alive for w in self.party_workers):
                    self.stopped = "every party has stopped"
                elif now - recording > TAGGER_WAIT:
                    self.stopped = f"no time tagger records ({why})"
                elif now - last > timeout:
                    self.stopped = f"no block came for {timeout:g} s"
                if self.stopped:
                    break
                if not came:
                    time.sleep(0.01)
            for w in self.workers:
                w.wait_idle(timeout)
            # the parties' last classical messages
            self.wait_quiet(timeout=min(timeout, 30.0))
            if echo:
                self.echo()
        finally:
            self.stop()
            if echo:
                self.echo()
        room = self.setup.room if echo else None
        if room is not None and room.moving():
            print(
                f"\nlab time at the last block: {fmt_time(self.setup.clock)} ·"
                f" {self.setup.clock_source}"
                f"\n{room.name}'s room time: {room.readouts()['Room time']}"
            )
        if self.stopped:
            note = f"stopped after {self.block:,} of {blocks:,} blocks: {self.stopped}"
            if echo:
                print(f"\n{note}")
            else:
                warnings.warn(note, RuntimeWarning, stacklevel=2)
        return self.workers
