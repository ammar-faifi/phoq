"""Simulation engine.

1. :func:`trace` follows light from every laser through connectors, fibers and
   components and records, for each detector, the list of paths (complex amplitude gain,
   delay, modulators).
2. :func:`synthesize` turns those paths into complex fields on a time grid. Each laser's
   phase noise is drawn once per call and shared by all its paths, so interference (e.g.
   in a Mach–Zehnder or at Charlie's beam splitter) and its loss of visibility are
   physical.
3. :func:`report` gives the steady-state picture (mean powers, currents, open fiber
   ends, warnings) that the visualizer shows without running an acquisition.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cached_property

import numpy as np

from .core import Setup
from .detectors import (
    BalancedPhotodetector,
    Photodiode,
    PowerMeter,
    SinglePhotonDetector,
    _Detector,
)
from .environment import FAST_DRIVE, ROOM_RANGE
from .generators import ArbitraryWaveformGenerator
from .labtime import LabTimes
from .modulators import _Modulator, waveform_of
from .passive import Isolator, OpticalDelayLine
from .sources import Laser
from .units import (
    C0,
    FRESNEL,
    MISMATCH_LOSS_DB,
    REFERENCE_TEMPERATURE,
    Measured,
    angled,
    dbm_to_w,
    fmt_power,
    fmt_si,
    mating,
    open_end_reflection,
    photon_energy,
    w_to_dbm,
)

MAX_HOPS = 40
MIN_GAIN = 1e-18
MAX_REFLECTIONS = 2
"""Reflections followed per path."""

MIN_GAIN_TWICE_REFLECTED = 1e-9
"""A path reflected twice is dropped below this power gain (−90 dB): a stray at power
ratio r beats with the light it meets at relative amplitude 2√r, and on the vacuum-noise
QRNG −80 dB is already invisible next to the shot noise. It drops every double bounce
between matching connectors."""


@dataclass
class Path:
    source: Laser
    amp: complex
    delay: float
    mods: tuple = ()
    """((modulator, delay at which the light passes it), ...)."""

    port: str = "inp"
    """The detector input it enters (a balanced detector has two)."""

    reflections: int = 0
    """Connector reflections on the way: 0 for the route itself, 1–2 for a stray."""

    sites: tuple = ()
    """(where it reflected, the open port's path or None), in order."""

    drift: float = 0.0
    """What the room's temperature adds to ``delay`` [s]: 0 at the reference
    temperature. Calibrations made there (a time tagger's delay compensation, an AWG's
    aligned time base) leave it uncorrected, as on a bench."""

    mod_drifts: tuple = ()
    """The same at each modulator of ``mods``, in order (empty: 0 at each)."""

    delay_per_kelvin: float = 0.0
    """How much ``delay`` grows per kelvin the room warms [s/K]: within a record the
    delay and the phase follow the room sample by sample."""

    mod_delay_per_kelvin: tuple = ()
    """The same for the delay at each modulator of ``mods``."""


@dataclass
class Network:
    """Where the light goes in a setup, as :func:`trace` finds it: every path to each
    detector, the power at each port and what returns to the lasers. It is a snapshot:
    trace again after changing the setup."""

    paths: dict = field(default_factory=lambda: defaultdict(list))
    """Detector → [Path]."""

    fibers: dict = field(default_factory=dict)
    """Cord name → flow."""

    open_ends: list = field(default_factory=list)
    """Light leaving open connectors, an entry per path: ``port``, ``power`` [W] and
    ``wavelength`` [m]."""

    port_power: dict = field(default_factory=lambda: defaultdict(float))
    """Power arriving at each port [W], keyed "NAME.port"."""

    port_wavelengths: dict = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(float))
    )
    """``port_power`` by wavelength: "NAME.port" → {wavelength [m]: W}."""

    returned: dict = field(
        default_factory=lambda: defaultdict(lambda: defaultdict(float))
    )
    """Laser → {(own light?, reflection site or other laser's name)
    → W entering its output}."""

    room: float | None = None
    """The room's temperature the network was traced at [°C]; None without a room
    temperature controller."""

    wait: float = math.inf
    """How long measuring the mean powers may take [s]. The lab sets a limit, and goes
    on with them in its next frame."""

    def delays(
        self,
        detector,
        source=None,
        reflected: bool = False,
        nominal: bool = False,
    ) -> list[float]:
        """Propagation delays of the routes reaching ``detector``
        (optionally from one laser); with ``reflected``, also of the stray paths that
        bounced off connectors on the way. ``nominal`` gives them at the reference
        temperature, without what the room adds.
        """
        return [
            p.delay - p.drift if nominal else p.delay
            for p in self.paths.get(detector, [])
            if (source is None or p.source is source)
            and (reflected or not p.reflections)
        ]

    def mean_powers(self, detector, port: str | None = None) -> dict[float, float]:
        """Time-averaged optical power per wavelength at a detector [W].

        Light of phoq's own lasers through parts that stand still has a formula, the
        mutual coherence γ(Δτ) of the paths from one laser to one input
        (:func:`coherence`); lasers and inputs add in power. All other light is
        measured (:class:`Averager`), and the power knows its error.
        """
        if not self.known(detector):
            return self.light.powers(detector, port)
        groups = defaultdict(list)  # (laser, input) → its paths
        for p in self.paths.get(detector, []):
            if port in (None, p.port):
                groups[p.source, p.port].append(p)
        powers: dict[float, float] = defaultdict(float)
        for (src, _), paths in groups.items():
            still = [math.prod(m.static_factor() for m, _ in p.mods) for p in paths]
            amp = np.array([p.amp for p in paths]) * still
            delay = np.array([p.delay for p in paths])
            meet = coherence(src, delay[:, None] - delay)
            total = np.sum((amp[:, None] * amp.conj() * meet).real)
            powers[src.wavelength] += max(float(total), 0.0) * src.power
        return dict(powers)

    def known(self, detector) -> bool:
        """Whether the mean powers at a detector have a formula."""
        return all(
            type(p.source) is Laser and all(mod.is_static() for mod, _ in p.mods)
            for p in self.paths.get(detector, [])
        )

    @cached_property
    def light(self) -> Averager:
        """The mean powers without a formula, measured. The bench keeps them until it
        changes, or its clock is set back."""
        setup = next(iter(self.paths)).setup
        kept = setup._light
        if kept is None or kept.changes != setup.changes or kept.clock > setup.clock:
            setup._light = Averager(setup.changes)
        setup._light.run(self, setup)
        return setup._light


LOOK = 2.0**-40
"""How long a power meter's look at the light lasts [s], 0.9 ps: shorter than anything
the light does. A power of two, which ``float64`` adds to a time without rounding."""

WORK = 1 << 13
"""How many looks it takes at a time, summed over the paths: a millisecond or two of
work."""


class Averager:
    """Mean powers as a power meter reads them: ``|E|²`` of the light that arrives,
    averaged over the setup's ``averaging_time``. It knows nothing of where the light
    comes from.

    It takes one short look in every ``time_bin``, at a random moment. Bins need not
    resolve the light, however fast it changes: fewer looks make the error larger, and
    leave the mean right. What is slower than the averaging time shows as it is now. The
    error comes from how much one stretch of looks differs from the next, and is at
    least what one look at all the light sent there would add: as with counts, seeing
    nothing does not mean that there is nothing."""

    def __init__(self, changes: int):
        self.changes = changes
        """How often the setup had changed when it began."""

        self.clock = 0.0
        """The lab clock at the last reading [s]."""

        self.at = Fraction(0)
        """Up to when it has looked [s]."""

        self.rng = np.random.default_rng(0)
        """Its own: a reading repeats, and the instruments keep their random numbers."""

        self.seen: dict = defaultdict(deque)
        """(detector, input, wavelength) → for each stretch of light the sum of ``|E|²``
        over its looks [W], how many of them met light, and how many there were."""

        self.least: dict = {}
        """The same → the least error of the mean [W]."""

        self.over = 0.0
        """How much light the mean covers so far [s]."""

    def run(self, net: Network, setup: Setup) -> None:
        """Look at the light until the averaging time, from the lab clock on, is over,
        or for ``net.wait`` seconds. New stretches take the place of the oldest."""
        detectors = [d for d in net.paths if not net.known(d)]
        drives = driving_generators(net, detectors)
        as_found = [(gen, dict(vars(gen))) for gen in drives]
        paths = sum(len(net.paths[d]) for d in detectors)
        bins = round(setup.averaging_time / setup.time_bin)
        looks = min(max(256, WORK // paths), math.ceil(bins / 16))
        stretch = looks * math.ceil(bins / looks / 1000)  # 1000 of them are enough
        self.clock, end = setup.clock, setup.clock + setup.averaging_time
        self.at = max(self.at, Fraction(self.clock))
        stop = time.perf_counter() + net.wait
        while self.at < end - setup.time_bin / 2:
            t = np.arange(looks) + self.rng.random(looks)
            light = synthesize(
                net,
                detectors,
                LabTimes(self.at, t * setup.time_bin),
                np.full(looks, LOOK),
                self.rng,
                noise_bin=looks * setup.time_bin,
                carry={"start": (LabTimes(self.at, 0.0), float(self.at))},
            )
            for d, fields in light.items():
                for key, field_ in fields.items():
                    port, wl = key if isinstance(key, tuple) else (d.inputs[0], key)
                    seen = self.seen[d, port, wl]
                    if not seen or seen[-1][2] >= stretch:
                        seen.append(np.zeros(3))
                    power = np.vdot(field_, field_).real
                    seen[-1] += power, np.count_nonzero(field_), looks
                    if len(seen) > math.ceil(bins / stretch):
                        seen.popleft()
            self.at += Fraction(looks * setup.time_bin)
            if time.perf_counter() > stop:
                break
        for gen, state in as_found:  # looking at a meter does not touch a generator
            vars(gen).update(state)
        sent, lasers, met = {}, {}, defaultdict(float)
        for key, seen in self.seen.items():
            d, port, wl = key
            came = [
                p for p in net.paths[d] if (p.port, p.source.wavelength) == (port, wl)
            ]
            sent[key] = sum(abs(p.amp) ** 2 * p.source.power for p in came)
            lasers[key] = frozenset(p.source for p in came)
            _, lit, all_ = np.sum(seen, axis=0)
            # where two paths cancel it is dark, though light of these lasers is on
            met[lasers[key]] = max(met[lasers[key]], lit)
            self.over = setup.averaging_time * min(float(all_) / bins, 1.0)
        self.least = {k: sent[k] / max(met[lasers[k]], 1) for k in sent}

    def powers(self, detector, port: str | None = None) -> dict[float, float]:
        """The mean power per wavelength at a detector [W], each a
        :class:`~phoq.units.Measured`."""
        out: dict = defaultdict(float)
        for (d, entered, wl), seen in self.seen.items():
            if d is detector and port in (None, entered):
                power, _, looks = np.transpose(seen)
                out[wl] += Measured(power / looks, self.least[d, entered, wl])
        return dict(out)


def coherence(src: Laser, tau) -> np.ndarray:
    """Degree of mutual coherence between a laser's light delayed by τ and itself, a
    complex number: 1 for no delay, and its size is the fringe visibility that two equal
    paths keep.

    The Lorentzian line gives ``exp(−π·Δν·|τ|)``, and the light's envelope the overlap
    with itself (:meth:`~phoq.Laser.overlap`). An offset δf of the laser's frequency
    (``detuning``) turns the phase between the two by ``−2π·δf·τ``, which moves the
    fringe."""
    line = -math.pi * src.linewidth * np.abs(tau)
    turn = -2j * math.pi * src.detuning * np.asarray(tau)
    return src.overlap(tau) * np.exp(line + turn)


def trace(setup: Setup) -> Network:
    """Follow every laser's light through the setup.

    Each mated connector pair transmits and reflects according to its two connector
    types (:func:`~phoq.units.mating`), and an open connector, a cord's or a part's,
    reflects back into its fiber. Up to ``MAX_REFLECTIONS`` reflections are followed per
    path: one carries the light returning to the lasers and reflectometry-like paths to
    detectors; two carry light that travels on again after a double bounce
    (one Fabry–Pérot pass), such as LO light that leaves a homodyne's open input and
    comes back in. A doubly reflected path is kept above ``MIN_GAIN_TWICE_REFLECTED``:
    an open flat end or an APC↔UPC air gap against any pair, never two matching pairs.
    """
    net = Network()
    for src in setup.of_type(Laser):
        if src.power <= 0:
            continue
        wl, P = src.wavelength, src.power
        # (port the light leaves through, amplitude, delay, modulators, hops,
        # reflections, site)
        stack = [(src.ports["out"], 1.0 + 0j, 0.0, (), 0, 0, None)]
        while stack:
            port, amp, delay, mods, hops, refl, site = stack.pop()
            gain = abs(amp) ** 2
            if (
                hops > MAX_HOPS
                or gain < MIN_GAIN
                or (refl > 1 and gain < MIN_GAIN_TWICE_REFLECTED)
            ):
                continue
            peer, via = port.peer, ""
            if peer is not None and peer.component.is_adaptor:
                # A mating sleeve: the connector here mates with the one in the sleeve's
                # other side.
                sleeve = peer.component
                peer, via = sleeve.other(peer.name), f" in {sleeve.name}"
                if peer is not None and peer.component.is_adaptor:
                    continue  # sleeve plugged into a sleeve: nothing to mate with
            if peer is None:
                # an open cord or part: light leaves, a flat end reflects 3.6 %
                if port.connector is not None:
                    r = open_end_reflection(port.connector)
                    net.open_ends.append(
                        {
                            "port": port.path,
                            "power": P * abs(amp) ** 2 * (1 - r),
                            "wavelength": wl,
                        }
                    )
                    if refl < MAX_REFLECTIONS:
                        here = _sites(
                            site,
                            f"open {port.connector} end {port.path}{via}",
                            port.path,
                        )
                        _enter(
                            net,
                            stack,
                            src,
                            port,
                            amp * math.sqrt(r),
                            delay,
                            mods,
                            hops,
                            refl + 1,
                            here,
                        )
                continue
            t, r_back, _ = mating(port.connector, peer.connector)
            if refl < MAX_REFLECTIONS and r_back > 0:
                here = _sites(
                    site,
                    f"{port.path} ({port.connector}) ↔ {peer.path}"
                    f" ({peer.connector}){via}",
                )
                _enter(
                    net,
                    stack,
                    src,
                    port,
                    amp * math.sqrt(r_back),
                    delay,
                    mods,
                    hops,
                    refl + 1,
                    here,
                )
            _enter(
                net, stack, src, peer, amp * math.sqrt(t), delay, mods, hops, refl, site
            )
    if setup.room is not None:
        net.room = setup.room_temperature()
        _mark_room(setup, net)
    return net


def _mark_room(setup: Setup, net: Network) -> None:
    """Mark each path with what the room adds to its delay (``drift``) and how much more
    per kelvin (``delay_per_kelvin``), in all and at each modulator. They come from the
    same paths traced at the reference temperature and 1 K above it, kept until the
    setup changes; the temperature changes no loss, so every trace finds the same paths
    in the same order. A room held at the reference needs neither."""
    if setup._held is not None:
        return  # one of those traces
    if net.room == REFERENCE_TEMPERATURE and not setup.room.moving():
        return
    if setup._room_traces is None:
        with setup.held_at(REFERENCE_TEMPERATURE):
            ref = trace(setup)
        with setup.held_at(REFERENCE_TEMPERATURE + 1.0):
            warm = trace(setup)
        setup._room_traces = (ref, warm)
    ref, warm = setup._room_traces
    for d, paths in net.paths.items():
        refs, warms = ref.paths.get(d, []), warm.paths.get(d, [])
        for p, q, w in zip(paths, refs, warms, strict=True):
            p.drift = p.delay - q.delay
            p.delay_per_kelvin = w.delay - q.delay
            p.mod_drifts = tuple(at - a0 for (_, at), (_, a0) in zip(p.mods, q.mods))
            p.mod_delay_per_kelvin = tuple(
                a1 - a0 for (_, a1), (_, a0) in zip(w.mods, q.mods)
            )


def _room_motion(net: Network, detectors, t: np.ndarray, carry: dict):
    """How far the room is above the temperature the network was traced at [K], at
    each time of ``t``: the record's first sample sits at the lab clock. ``carry`` keeps
    the two together, for the clock may move on before the record's next call. None when
    the room holds still over the record."""
    if net.room is None:
        return None
    setup = next(iter(detectors)).setup if detectors else None
    if setup is None or setup.room is None or not setup.room.moving():
        return None
    first, clock = carry.setdefault("start", (t[:1], setup.clock))
    return setup.room.temperatures_at(clock + (t - first)) - net.room


def _sites(before: tuple | None, here: str, open_port: str | None = None) -> tuple:
    """The reflection sites of a path, in order: (label, the open port's path or
    None)."""
    return (before or ()) + ((here, open_port),)


def _enter(net, stack, src, port, amp, delay, mods, hops, refl, site) -> None:
    """Light of ``src`` enters ``port.component`` through ``port``."""
    comp, wl = port.component, src.wavelength
    w = src.power * abs(amp) ** 2
    net.port_power[port.path] += w
    net.port_wavelengths[port.path][wl] += w
    if comp.is_cord:
        flow = net.fibers.setdefault(
            comp.name, {"fwd": 0.0, "bwd": 0.0, "wavelength": wl}
        )
        flow["fwd" if port.name == "a" else "bwd"] += w
        if w >= max(flow["fwd"], flow["bwd"]):
            flow["wavelength"] = wl
    if isinstance(comp, _Detector):
        if port.name in comp.inputs:
            net.paths[comp].append(
                Path(src, amp, delay, mods, port.name, refl, site or ())
            )
        return
    if isinstance(comp, Laser):
        own = comp is src
        where = ", then ".join(label for label, _ in site) if site else "a fiber loop"
        net.returned[comp][(own, where if own else src.name)] += w
        return
    for tr in comp.scatter(port, wl):
        new_mods = mods + ((tr.mod, delay + tr.delay),) if tr.mod is not None else mods
        stack.append(
            (tr.port, amp * tr.amp, delay + tr.delay, new_mods, hops + 1, refl, site)
        )


def synthesize(
    net: Network,
    detectors,
    t: np.ndarray,
    dt: float,
    rng: np.random.Generator,
    offsets: dict | None = None,
    noise_bin: float | None = None,
    carry: dict | None = None,
) -> dict:
    """Complex fields [√W] per wavelength at each detector, bin-averaged over [t, t+dt);
    for a detector with several optical inputs (a balanced detector) keyed by
    (input port, wavelength). ``dt`` is the bins' width: one number, or one per bin.
    ``t`` is an ordinary ``float64`` array of times or, to avoid its rounding late on
    the lab clock, :class:`~phoq.labtime.LabTimes`.

    ``offsets`` shifts a detector's bins to [t + offset, t + offset + dt)
    (a time tagger's channel delay). All detectors still share one phase walk per laser,
    so their fields stay correlated.

    A call is a record of its own: the generators that drive a modulator start, a
    free-running one at a random point, each laser gets a new phase walk, and a moving
    room is at the lab clock at ``t[0]``. For a record that takes several calls, pass
    one ``carry``, a dict that starts empty, to all of them. It keeps what runs on from
    each to the next: the generators (:func:`run_on`), the phases and the room.

    ``noise_bin`` averages the lasers' intensity noise over bins of that length instead
    of ``dt``. White noise has no size without a bin, and clips in very short ones.

    A room that an AWG moves is followed sample by sample: each path's delay grows by
    its ``delay_per_kelvin`` times how far the room is above the temperature it was
    traced at, and its phase by 2πν times that.
    """
    t = LabTimes.of(t)
    out = {d: {} for d in detectors}
    by_source = defaultdict(list)
    for d in detectors:
        for p in net.paths.get(d, []):
            by_source[p.source].append((d, p))
    carry = {} if carry is None else carry
    # in one order: each draws from rng, and one seed gives one record
    for gen in sorted(driving_generators(net, detectors), key=lambda gen: gen.name):
        run_on(gen, rng, carry)
    offsets = offsets or {}
    warming = _room_motion(net, detectors, t, carry)
    for src, items in by_source.items():
        # what the room adds to each path's delay over the record: 0 if it holds still
        slide = (
            0.0
            if warming is None
            else np.array([p.delay_per_kelvin for _, p in items])[:, None] * warming
        )
        delays = np.array([p.delay - offsets.get(d, 0.0) for d, p in items])
        # emission time at the start of a bin
        emit = t[None, :] - delays[:, None] - slide
        mid = emit + dt / 2  # …and at its center (pulse k sits at k/f)
        field_ = src.envelope(emit, dt) * np.exp(1j * _phase(src, mid, rng, carry))
        # the laser's intensity noise above the shot noise limit, if any
        noise = src.intensity_factor(emit, noise_bin or dt, rng)
        if noise is not None:
            field_ = field_ * noise
        for k, (d, p) in enumerate(items):
            f = p.amp * field_[k]
            if warming is not None:
                # the carrier lags with the delay: 2πν per second of it
                f = f * np.exp(-2j * math.pi * (C0 / src.wavelength) * slide[k])
            # a drive aligned to the pulses was calibrated at the reference
            # temperature: it serves the light as if emitted later by the drift
            drifts = p.mod_drifts or (0.0,) * len(p.mods)
            slopes = p.mod_delay_per_kelvin or (0.0,) * len(p.mods)
            for (mod, at), drift, slope in zip(p.mods, drifts, slopes, strict=True):
                moved = 0.0 if warming is None else slope * warming
                f = f * mod.factor(mid[k] + at + moved, mid[k] + drift + moved)
            acc = out[d]
            key = src.wavelength if len(d.inputs) == 1 else (p.port, src.wavelength)
            acc[key] = acc[key] + f if key in acc else f
    return out


def _phase(src, t: LabTimes, rng, carry: dict) -> np.ndarray:
    """The phase of ``src`` at the times ``t``. In a record that takes several calls it
    goes on from where the last one left it."""
    phase = np.broadcast_to(src.phase(t, rng), t.shape)
    if src in carry:
        end, was = carry[src]
        left = end.since(t.start)
        near = np.argmin(np.abs(t.after - left))
        # The step from there to here has a random stream of its own, seeded by the old
        # phase, so that it changes nothing where no two lasers interfere.
        own = np.random.default_rng(int(np.float64(was).view(np.uint64)))
        both = LabTimes(t.start, [left, t.after.flat[near]])
        then, now = np.broadcast_to(src.phase(both, own), 2)
        phase = phase + (was + now - then - phase.flat[near])
    last = np.argmax(t.after)
    carry[src] = LabTimes(t.start, t.after.flat[last]), phase.flat[last]
    return phase


def run_on(gen, rng, carry: dict) -> None:
    """Start the generator ``gen`` for a record, or let it run on in one that ``carry``
    comes from. Another instrument may have started it since, for a record of its own,
    so what its ``start()`` set is kept in ``carry``."""
    if gen not in carry:
        before = dict(vars(gen))
        gen.start(rng)
        carry[gen] = {k: v for k, v in vars(gen).items() if before.get(k) is not v}
    vars(gen).update(carry[gen])


def driving_generators(net: Network, detectors) -> set:
    """AWGs feeding a modulator on some path to ``detectors``."""
    gens = set()
    for d in detectors:
        for p in net.paths.get(d, []):
            for mod, _ in p.mods:
                for src, _channel in mod.drivers():
                    gens.add(src)
    return gens


def report(setup: Setup, net: Network | None = None) -> dict:
    """Steady-state read-outs and warnings for every detector, fiber and open
    connector."""
    net = net or trace(setup)
    detectors, warnings = {}, []
    for d in setup.of_type(_Detector):
        powers = net.mean_powers(d)
        P = sum(powers.values())
        entry = {
            "power": P,
            "readouts": {
                "Incident power": fmt_power(P),
            },
        }
        if not net.known(d):
            whole, over = setup.averaging_time, net.light.over
            entry["readouts"]["Averaged over"] = (
                f"{fmt_si(over, 's')} of " if over < whole else ""
            ) + f"{fmt_si(whole, 's')}, a look every {fmt_si(setup.time_bin, 's')}"
        if isinstance(d, BalancedPhotodetector):
            entry.update(_balanced(d, net, warnings))
        elif isinstance(d, Photodiode):
            I = d.mean_current(powers)
            if P <= 0:
                status = ("No light", "")
            elif I - d.dark_current < 1e-12:
                status = ("Blind at this λ", "warn")
                warnings.append(
                    {
                        "level": "warn",
                        "text": (
                            f"{d.name} ({d.material}) does not respond at"
                            f" {_lams(powers)}."
                        ),
                    }
                )
            elif I > d.saturation:
                status = ("Saturated", "bad")
                warnings.append(
                    {
                        "level": "warn",
                        "text": (
                            f"{d.name} is saturated ({fmt_si(I, 'A')} >"
                            f" {fmt_si(d.saturation, 'A')}). Add attenuation."
                        ),
                    }
                )
            else:
                status = ("Linear", "ok")
            entry.update(current=I, status=status[0], status_level=status[1])
            entry["readouts"].update(
                {"Mean photocurrent": fmt_si(I, "A"), "Status": status[0]}
            )
        elif isinstance(d, SinglePhotonDetector):
            rate = _pulse_rate(net, d)
            per = 1 / rate if rate else 1e-9
            nbar = sum(p * per / photon_energy(wl) for wl, p in powers.items())
            # weighted by the spectral PDE: efficiency × seen is the detected mean
            seen = sum(
                p * per / photon_energy(wl) * d.spectral_factor(wl)
                for wl, p in powers.items()
            )
            entry["readouts"][
                "Photons / pulse" if rate else "Photons / ns"
            ] = f"{nbar:.3g}"
            if d.curve("efficiency") is not None:
                for wl in sorted(powers):
                    entry["readouts"][
                        f"PDE at {wl * 1e9:.0f} nm"
                    ] = f"{d.efficiency_at(wl):.3g}"
                if P > 0 and seen == 0:
                    warnings.append(
                        {
                            "level": "warn",
                            "text": (
                                f"{d.name} ({d.preset}) does not detect"
                                f" {_lams(powers)}: outside its spectral response."
                            ),
                        }
                    )
            if rate:
                pc = float(d.click_probability(np.array([seen]), 1 / rate)[0])
                entry["readouts"]["Click probability"] = f"{pc:.3g}"
                entry["readouts"]["Expected click rate"] = fmt_si(pc * rate, "Hz")
                cap = d.limits.get("photons_per_pulse")
                if cap is not None and nbar > float(cap):
                    warnings.append(
                        {
                            "level": "bad",
                            "text": (
                                f"{d.name} receives {nbar:.3g} photons per pulse, above"
                                f" the absolute maximum of {float(cap):g} for"
                                f" {d.preset}."
                            ),
                        }
                    )
            if P > 1e-6:
                warnings.append(
                    {
                        "level": "warn",
                        "text": (
                            f"{d.name} receives {fmt_si(P, 'W')} — far too much for a"
                            " single-photon detector."
                        ),
                    }
                )
        elif isinstance(d, PowerMeter):
            entry["reading"] = d.reading(powers)
            entry["readouts"]["Display"] = fmt_power(entry["reading"], "  ({:.2f} dBm)")
        detectors[d.name] = entry
    for c in setup:  # absolute maximum ratings of parts with a datasheet preset
        lim = c.limits
        if not lim:
            continue
        cap = lim.get("optical_input_w")
        if cap is None and "optical_input_dbm" in lim:
            cap = dbm_to_w(float(lim["optical_input_dbm"]))
        if cap is not None and (P := _incident_power(net, c)) > cap:
            warnings.append(
                {
                    "level": "bad",
                    "text": (
                        f"{c.name} receives {fmt_si(P, 'W')}, above the absolute"
                        f" maximum optical input of {fmt_si(cap, 'W')} for {c.preset}."
                    ),
                }
            )
        if not isinstance(c, _Modulator):
            continue
        rng = lim.get("bias_voltage_v")
        for port in c.bias_ports if rng is not None else ():
            lo, hi = (
                (float(rng[0]), float(rng[1]))
                if isinstance(rng, (list, tuple))
                else (-abs(float(rng)), abs(float(rng)))
            )
            mean, _ = _port_level(c, port)
            if not lo <= mean <= hi:
                warnings.append(
                    {
                        "level": "bad",
                        "text": (
                            f"{c.name} {port} is {mean:g} V, outside the absolute"
                            f" maximum {lo:g} … {hi:g} V for {c.preset}."
                        ),
                    }
                )
        rf_dbm = lim.get("rf_input_dbm")
        for port in c.rf_ports if rf_dbm is not None else ():
            _, peak = _port_level(c, port)
            # sine of that power into 50 Ω
            v_max = math.sqrt(2 * dbm_to_w(float(rf_dbm)) * 50.0)
            if peak > v_max:
                drive = "RF drive" if port == "rf" else f"RF drive on {port}"
                warnings.append(
                    {
                        "level": "bad",
                        "text": (
                            f"{c.name} {drive} peaks at {peak:.3g} V, above the"
                            f" absolute maximum RF input of {rf_dbm:g} dBm ({v_max:.3g}"
                            f" V peak into 50 Ω) for {c.preset}."
                        ),
                    }
                )
    for g in setup.of_type(ArbitraryWaveformGenerator):
        for ch, pat in g.patterns.items():
            if getattr(g, f"{ch}_shape") == "pattern" and pat is None:
                warnings.append(
                    {
                        "level": "warn",
                        "text": (
                            f"{g.name} {ch.upper()} is set to 'pattern' but none is"
                            " loaded (set_pattern)."
                        ),
                    }
                )
    for iso in setup.of_type(Isolator):
        curve = iso.curve("isolation_db")
        if curve is None:
            continue
        back = net.port_wavelengths.get(iso.ports["p2"].path, {})
        outside = {wl: P for wl, P in back.items() if not curve.covers(wl)}
        if outside:
            lo, hi = curve.span
            warnings.append(
                {
                    "level": "warn",
                    "text": (
                        f"{iso.name} ({iso.preset}) does not isolate"
                        f" {_lams(outside)}: outside its isolation curve"
                        f" ({lo * 1e9:.0f}–{hi * 1e9:.0f} nm). The"
                        f" {fmt_si(sum(outside.values()), 'W')} of it entering the"
                        " output passes backward at the insertion loss."
                    ),
                }
            )
    for odl in setup.of_type(OpticalDelayLine):
        if odl.delay > odl.max_delay:
            warnings.append(
                {
                    "level": "warn",
                    "text": (
                        f"{odl.name} is set to {fmt_si(odl.delay, 's')} but travels"
                        f" only {fmt_si(odl.max_delay, 's')}: the stage stops at the"
                        " end of its travel."
                    ),
                }
            )
    for c in setup:
        for text in c.report_warnings(net):
            warnings.append({"level": "warn", "text": text})
    open_ends = _merge_open_ends(net.open_ends)
    for e in open_ends:
        if e["power"] > 1e-6:
            vis = "" if e["wavelength"] < 700e-9 else " (invisible infrared!)"
            warnings.append(
                {
                    "level": "bad",
                    "text": (
                        f"Open connector {e['port']} emits {fmt_si(e['power'], 'W')} at"
                        f" {e['wavelength'] * 1e9:.0f} nm{vis}."
                    ),
                }
            )
    warnings += _open_port_strays(net, setup)
    # every mated pair of connectors: direct, or the two held in a mating sleeve
    pairs = [
        (a, b, "")
        for a, b in setup.connections()
        if a.kind == "optical"
        and not (a.component.is_adaptor or b.component.is_adaptor)
    ] + [
        (s.ports["p1"].peer, s.ports["p2"].peer, f" in {s.name}")
        for s in setup
        if s.is_adaptor
        and s.ports["p1"].peer is not None
        and s.ports["p2"].peer is not None
    ]
    for a, b, via in pairs:  # APC against PC/UPC: mechanically fits, optically does not
        if (
            a.component.is_adaptor
            or b.component.is_adaptor
            or angled(a.connector) == angled(b.connector)
        ):
            continue
        flat = a if not angled(a.connector) else b
        warnings.append(
            {
                "level": "bad",
                "text": (
                    f"{a.path} ({a.connector}) is mated to {b.path}"
                    f" ({b.connector}){via}: an angled end face against a flat one"
                    f" leaves an air gap — about {MISMATCH_LOSS_DB:g} dB lost,"
                    f" {FRESNEL:.1%} reflected back into {flat.path}, and both end"
                    " faces can be damaged. Use matching connectors or a hybrid cord."
                ),
            }
        )
    return {
        "detectors": detectors,
        "sources": _sources(setup, net),
        "fibers": net.fibers,
        "open_ends": open_ends,
        "warnings": warnings,
        "room": _room(setup, warnings),
    }


def _room(setup: Setup, warnings: list) -> dict | None:
    """The room temperature controller's reading for the lab, with the lab clock and
    where it comes from. It warns when MOD IN gets no voltage, when the room stops at
    an end of its range, when the clock follows one of several time taggers that
    disagree on a block's length, and when the drive changes faster than a room
    drifts."""
    room = setup.room
    if room is None:
        return None
    peer = room.ports["mod"].peer
    if peer is not None and room.drive() is None:
        warnings.append(
            {
                "level": "warn",
                "text": (
                    f"{room.name}'s MOD IN takes a voltage source, an AWG channel or a"
                    f" DC supply output: {peer.path} drives nothing there."
                ),
            }
        )
    asked = room.asked_at(setup.clock)
    if asked != room.temperature:
        warnings.append(
            {
                "level": "warn",
                "text": (
                    f"{room.name} stops at {room.temperature:g} °C: its setpoint and"
                    f" MOD IN ask for {asked:.1f} °C, outside the"
                    f" {ROOM_RANGE[0]:g} to {ROOM_RANGE[1]:g} °C a room can reach."
                ),
            }
        )
    if setup.clock_warning and room.moving():
        warnings.append({"level": "warn", "text": setup.clock_warning})
    rate = room.drive_rate()
    if rate > FAST_DRIVE:
        gen, ch = room.drive()
        warnings.append(
            {
                "level": "warn",
                "text": (
                    f"{gen.name} {ch.upper()} at {fmt_si(rate, 'Hz')} moves {room.name}'s"
                    " room faster than any room drifts (below"
                    f" {fmt_si(FAST_DRIVE, 'Hz')}): fine for a test, but no bench sees"
                    " it."
                ),
            }
        )
    return {
        "name": room.name,
        "temperature": room.temperature,
        "setpoint": room.setpoint,
        "clock": setup.clock,
        "clock_source": setup.clock_source,
        "time": room.time,
        "driven": rate > 0,
        "readouts": room.readouts(),
    }


STRAY_WARN = 1e-7
"""An open port's reflection reaching a detector at −70 dB of its direct light."""


def _open_port_strays(net: Network, setup: Setup) -> list:
    """Open connectors whose reflections, all paths together, go on to a detector
    strongly enough to beat with the light that reaches it directly: power ratio r beats
    at 2√r, so −70 dB is a 6·10⁻⁴ ripple, and a delayed copy turns the laser's phase
    noise into intensity noise. The remedy: a part's port takes a terminator; a cord's
    loose end goes back in, or into a mating sleeve with a terminator on its other side.
    """

    def remedy(port: str) -> str:
        if setup.port(port).component.is_cord:
            return (
                "Plug the cord back in, or end it with a mating sleeve and a terminator"
                " of its own connector type."
            )
        return "Cap the port with a terminator of its own connector type."

    stray: dict = {}
    for d, paths in net.paths.items():
        direct = sum(
            abs(p.amp) ** 2 * p.source.power for p in paths if not p.reflections
        )
        if direct <= 0:
            continue
        for p in paths:
            for port in {port for _, port in p.sites if port is not None}:
                stray[(port, d.name)] = (
                    stray.get((port, d.name), 0.0)
                    + abs(p.amp) ** 2 * p.source.power / direct
                )
    return [
        {
            "level": "warn",
            "text": (
                f"Open connector {port} reflects light on to {det},"
                f" {10 * math.log10(r):.0f} dB under the light that reaches it"
                " directly: enough to beat with it, and a delayed copy turns the"
                f" laser's phase noise into intensity noise. {remedy(port)}"
            ),
        }
        for (port, det), r in sorted(stray.items())
        if r > STRAY_WARN
    ]


def _merge_open_ends(ends: list) -> list:
    """One entry per open connector and wavelength: the paths leaving it add in
    power."""
    merged: dict = {}
    for e in ends:
        key = (e["port"], e["wavelength"])
        merged[key] = merged.get(key, 0.0) + e["power"]
    return [
        {"port": port, "power": w, "wavelength": wl} for (port, wl), w in merged.items()
    ]


def _sources(setup: Setup, net: Network) -> dict:
    """Per laser: its own light reflected back into its output (the setup's return loss
    as the laser sees it, with the strongest reflection named) and light injected by
    other lasers.
    """
    out = {}
    for src in setup.of_type(Laser):
        came = net.returned.get(src, {})
        own = {where: w for (is_own, where), w in came.items() if is_own}
        other = sum(w for (is_own, _), w in came.items() if not is_own)
        back = sum(own.values())
        readouts = {}
        if src.power > 0:
            readouts["Back-reflection"] = (
                f"{10 * math.log10(back / src.power):.1f} dB · {fmt_si(back, 'W')}"
                if back > 0
                else "—"
            )
            if back > 0:
                site = max(own, key=own.get)
                readouts["Strongest reflection"] = (
                    f"{site} ({10 * math.log10(own[site] / src.power):.1f} dB)"
                )
        if other > 0:
            readouts["Light from other lasers"] = fmt_si(other, "W")
        out[src.name] = {
            "back_reflection": back,
            "injected": other,
            "readouts": readouts,
        }
    return out


def _balanced(d: BalancedPhotodetector, net: Network, warnings: list) -> dict:
    """Steady-state read-outs of a balanced detector: each input, RF OUTPUT and the
    monitors."""
    plus, minus = net.mean_powers(d, "inp_plus"), net.mean_powers(d, "inp_minus")
    p_plus, p_minus = sum(plus.values()), sum(minus.values())
    i_plus, i_minus = d.mean_currents(plus, minus)
    readouts = {"INPUT+": fmt_power(p_plus), "INPUT−": fmt_power(p_minus)}
    out = {"power": p_plus + p_minus, "current": i_plus - i_minus, "readouts": readouts}
    try:
        _, _, swing = d.setting()
    except ValueError as e:
        warnings.append({"level": "bad", "text": str(e)})
        return out | {"status": "No such gain", "status_level": "bad"}
    rf = d.gain * (i_plus - i_minus)
    mon = (d.monitor_gain * i_plus, d.monitor_gain * i_minus)
    readouts["RF OUTPUT"] = f"{rf:+.4g} V (high-Z), {rf / 2:+.4g} V into 50 Ω"
    readouts["MONITOR+ / MONITOR−"] = f"{mon[0]:.4g} V / {mon[1]:.4g} V"
    if p_plus + p_minus > 0:
        readouts["Balance (P₊ − P₋)/(P₊ + P₋)"] = (
            f"{(p_plus - p_minus) / (p_plus + p_minus):+.2%}"
        )
    if abs(rf) > swing:
        status = ("Saturated", "bad")
        warnings.append(
            {
                "level": "warn",
                "text": (
                    f"{d.name} RF OUTPUT would reach {rf:+.3g} V, beyond its ±{swing:g}"
                    f" V swing at {fmt_si(d.gain, 'V/A')}: balance the inputs (their"
                    " difference must stay below"
                    f" {fmt_si(d.cw_saturation_power(), 'W')} at peak responsivity) or"
                    " lower the gain."
                ),
            }
        )
    elif p_plus + p_minus <= 0:
        status = ("No light", "")
    elif min(p_plus, p_minus) <= 0:
        status = ("Single input", "ok")
    else:
        status = ("Balanced", "ok")
    if d.monitor_swing > 0 and max(mon) > d.monitor_swing:
        limit = d.monitor_swing / d.monitor_gain / max(d.peak_responsivity(), 1e-12)
        warnings.append(
            {
                "level": "warn",
                "text": (
                    f"{d.name} MONITOR output would reach {max(mon):.3g} V, beyond its"
                    f" {d.monitor_swing:g} V swing: more than"
                    f" {fmt_si(limit, 'W')}"
                    " on one input."
                ),
            }
        )
    readouts["Status"] = status[0]
    return out | {
        "rf": rf,
        "monitors": mon,
        "status": status[0],
        "status_level": status[1],
    }


def _incident_power(net: Network, comp) -> float:
    """Mean optical power entering a component through all its optical ports; for a
    detector with several inputs (each its own photodiode) the most any one of them
    receives."""
    if isinstance(comp, _Detector):
        return max(sum(net.mean_powers(comp, port).values()) for port in comp.inputs)
    return sum(
        net.port_power.get(p.path, 0.0)
        for p in comp.ports.values()
        if p.kind == "optical"
    )


def _port_level(mod, port: str) -> tuple[float, float]:
    """(mean, peak |V|) of what drives a modulator's rf or bias input, as volts at that
    port."""
    src = mod._source(port)
    if src is None:
        return 0.0, 0.0
    gen, ch = src
    if gen.is_static(ch):
        v = float(gen.static_voltage(ch))
        return v, abs(v)
    w = np.asarray(waveform_of(gen, ch), dtype=float)
    return float(w.mean()), float(np.abs(w).max())


def _pulse_rate(net: Network, d) -> float | None:
    rates = {
        p.source.rep_rate for p in net.paths.get(d, []) if p.source.mode == "pulsed"
    }
    return max(rates) if rates else None


def _lams(powers: dict) -> str:
    return ", ".join(f"{wl * 1e9:.0f} nm" for wl in powers)
