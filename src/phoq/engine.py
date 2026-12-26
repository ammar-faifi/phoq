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
from collections import defaultdict
from contextlib import ExitStack
from dataclasses import dataclass, field
from fractions import Fraction

import numpy as np

from .core import Setup, kept
from .detectors import (
    BalancedPhotodetector,
    Photodiode,
    PowerMeter,
    SinglePhotonDetector,
    _Detector,
)
from .environment import FAST_DRIVE, ROOM_RANGE
from .generators import ArbitraryWaveformGenerator
from .modulators import _Modulator
from .passive import Isolator, OpticalDelayLine
from .sources import Laser
from .units import (
    C0,
    FRESNEL,
    MISMATCH_LOSS_DB,
    REFERENCE_TEMPERATURE,
    angled,
    dbm_to_w,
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
        """Time-averaged optical power per wavelength at a detector.

        Paths from the same laser to the same input interfere with the mutual coherence
        γ(Δτ) (see :func:`coherence`), and through driven modulators with what their
        drives leave of it (:func:`driven_coherence`). Different lasers, and the inputs
        of a balanced detector, add in power.
        """
        # (laser, input) → its paths: amplitude, delay, driven modulators
        groups = defaultdict(list)
        for p in self.paths.get(detector, []):
            if port is not None and p.port != port:
                continue
            factor, driven = 1.0 + 0j, []
            drifts = p.mod_drifts or (0.0,) * len(p.mods)
            for (mod, at), drift in zip(p.mods, drifts, strict=True):
                if mod.is_static():
                    factor *= mod.static_factor()
                else:
                    driven.append((mod, at, drift))
            path = (p.amp * factor, p.delay, tuple(driven))
            groups[p.source, p.port].append(path)
        powers: dict[float, float] = defaultdict(float)
        for (src, _), paths in groups.items():
            moving = any(driven for _, _, driven in paths)
            if moving:  # strongest first, by 3 dB, so that two outputs list them alike
                paths.sort(key=lambda path: round(-2 * math.log2(abs(path[0]) + 1e-30)))
            amp = np.array([a for a, _, _ in paths])
            delay = np.array([d for _, d, _ in paths])
            i, j = np.triu_indices(amp.size, 1)  # every pair once
            if moving:
                ways = tuple((d - delay[0], driven) for _, d, driven in paths)
                both = driven_coherence(src, ways)
                own, meet = both.diagonal().real, both[i, j]
            else:
                own, meet = 1.0, coherence(src, delay[i] - delay[j])
            meet = amp[i] * amp[j].conj() * meet
            total = np.sum(np.abs(amp) ** 2 * own) + 2 * np.sum(meet.real)
            powers[src.wavelength] += max(float(total), 0.0) * src.power
        return dict(powers)


MOMENTS = 1 << 15
"""How many moments the steady state follows the light through driven modulators at, on
each path. More than four paths share the work of four, down to an eighth each, so that
stray light does not slow a reading down."""

MOST_PARTLY = 64
"""On how many pairs of paths, the strongest first, pulses that overlap in part are read
where they overlap. A bench with more has dozens of paths; on the rest of them each
pulse is read by itself, so that a reading does not hold the lab up."""

ROOTS = tuple(math.sqrt(p) for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37))
"""Multiples of these, less their whole parts, fill 0 … 1 evenly and each in an order
of its own."""


def _spread(n: int, i: int) -> np.ndarray:
    """``n`` numbers that fill 0 … 1 evenly, in an order of its own for each ``i``. They
    stand in for random ones and are the same every time, so a reading does not
    flicker."""
    x = 0.5 + np.arange(n) * ROOTS[i % len(ROOTS)]
    return x - np.floor(x)


def _common_period(periods) -> float:
    """The time after which all of ``periods`` [s] have come round together. If that
    never happens, or so late that rounding would blur the shortest of them, a time when
    they nearly do."""
    whole = shortest = min(periods)
    for period in sorted(periods):
        most = min(10**6, max(1, int(1e12 * shortest / period)))
        whole *= max(Fraction(period / whole).limit_denominator(most).numerator, 1)
    return whole


def _moments(src: Laser, paths: int, drives) -> np.ndarray:
    """Many moments [s], spread evenly over the time after which the ``drives``, as
    (generator, channel), and the laser's pulses repeat together, once or several times:
    one for each pulse, or, for light that is not in separate pulses, four in the
    shortest symbol, cycle or pulse. If that is too many, they are thinned out."""
    most = max(MOMENTS * 4 // max(paths, 4), MOMENTS // 8)
    cells = [1 / getattr(gen, f"{ch}_freq") for gen, ch in drives]  # symbols and cycles
    if src.period is not None:
        cells.append(src.period)
    unit = src.period if src.pulses_apart else min(cells) / 4
    whole = _common_period([*cells, *(gen.period(ch) for gen, ch in drives)])
    once = round(whole / unit)
    n = once * math.ceil(most / once) if once <= most else most
    return (np.arange(n) + _spread(n, 0)) * max(once / n, 1.0) * unit


def _let_through(src: Laser, driven: tuple, emit: np.ndarray, power=1.0) -> np.ndarray:
    """What the driven modulators on a path make of the field of light that left the
    laser at the times ``emit``, with the ``power`` it then had, 1 on average. Their
    drives are read as :func:`synthesize` reads them. A pattern keeps the mean power of
    all its symbols, however few of them these times meet."""
    out = np.ones(emit.shape, complex)
    for mod, at, drift in driven:
        x = mod.factor(emit + at, emit + drift)
        exact = getattr(mod, "mean_is_exact", None)  # a part of one's own may lack it
        if exact is not None and exact(src.period):
            seen = np.mean(power * np.abs(x) ** 2)
            x = x * math.sqrt(mod.mean_factor() / seen) if seen else x
        out *= x
    return out


@kept
def driven_coherence(src: Laser, ways: tuple) -> np.ndarray:
    """:func:`coherence` between every two of ``ways``, paths through driven modulators,
    with what the drives do: the mean of E_j·E_k* over the power each would carry
    without them. The diagonal is what each path's modulators let through.

    The drives are read when the light passes each modulator, at many moments of the
    time after which they and the laser's pulses repeat together (``MOMENTS``). A
    pattern that fits is averaged over all its symbols. A longer one keeps its exact
    mean power, and its interference is right to about 1/√MOMENTS, 0.6 %.

    ``ways`` holds, for each path, the strongest first, its delay and the driven
    modulators on it, each with the delay to it and what the room adds to that."""
    lag = np.array([delay for delay, _ in ways])
    drives = dict.fromkeys(
        (gen, ch)
        for _, driven in ways
        for mod, _, _ in driven
        for gen, ch in mod.drivers()
        if not gen.is_static(ch)
    )
    moments = _moments(src, lag.size, drives)
    with ExitStack() as starts:
        for i, gen in enumerate(dict.fromkeys(gen for gen, _ in drives)):
            starts.enter_context(gen.every_start(_spread(moments.size, 3 + i)))
        if src.pulses_apart:
            return _pulse_by_pulse(src, ways, lag, moments)
        return _at_one_time(src, ways, lag, moments)


def _pulse_by_pulse(src: Laser, ways, lag, moments) -> np.ndarray:
    """:func:`driven_coherence` for light in pulses clear of their neighbors. Each path
    is read in its own pulses, so that no moment falls between them; ``coherence()``
    knows how much of two pulses overlaps."""
    n, share, turns = moments.size, _spread(moments.size, 1), lag * src.rep_rate
    # A slot of one period holds one pulse of each path. It starts in the widest gap
    # between their arrivals, so that pulses that arrive together share a slot.
    arrive = np.sort(turns % 1.0)
    gap = np.diff(arrive, append=arrive[0] + 1.0)
    slot = np.floor(turns - arrive[gap.argmax()] - gap.max() / 2)
    pulse = np.floor(moments * src.rep_rate) - slot[:, None]

    def passed(way: int, pulses, offset) -> np.ndarray:
        return _let_through(src, ways[way][1], pulses * src.period + offset)

    centered = src.within_pulse(share)
    field = np.array([passed(j, p, centered) for j, p in enumerate(pulse)])
    both = field @ field.conj().T / n
    tau = lag[:, None] - lag
    # Pulses that overlap in part, for most of the paths none: read them there.
    nearest = np.rint(turns[:, None] - turns)
    late = tau - nearest * src.period
    width = np.ptp(src.within_pulse(np.array([0.1, 0.9])))
    partly = (np.abs(late) > 0.005 * width) & (src.overlap(tau) > 1e-4)
    for j, k in np.argwhere(np.triu(partly))[:MOST_PARTLY]:
        half, there = late[j, k] / 2, src.within_pulse(share, late[j, k])
        one = passed(j, pulse[j], there - half)
        other = passed(k, pulse[j] + nearest[j, k], there + half)
        both[j, k] = np.vdot(other, one) / n
        both[k, j] = both[j, k].conjugate()
    return both * coherence(src, tau)


def _at_one_time(src: Laser, ways, lag, moments) -> np.ndarray:
    """:func:`driven_coherence` for all other light: what arrives on every path at the
    same moments, with the power it left the laser with."""
    n, T = moments.size, src.period
    emit = moments - lag[:, None]
    light = np.ones((lag.size, 1))
    if T is not None:
        light = src.envelope(((emit / T + 0.5) % 1.0 - 0.5) * T, 1e-6 * T)
        light = light / np.sqrt(np.mean(light**2, axis=1, keepdims=True))
    field = light * np.array(
        [
            _let_through(src, driven, left, power)
            for (_, driven), left, power in zip(ways, emit, light**2, strict=True)
        ]
    )
    if src.mode == "pulsed" and src.phase_randomized:
        field *= np.exp(2j * np.pi * np.rint(emit / T) * _spread(n, 2))
    return field @ field.conj().T / n * _line(src, lag[:, None] - lag)


def _line(src: Laser, tau) -> np.ndarray:
    """What the laser's line alone does to :func:`coherence`."""
    fade = -math.pi * src.linewidth * np.abs(tau)
    return np.exp(fade - 2j * math.pi * src.detuning * np.asarray(tau))


def coherence(src: Laser, tau) -> np.ndarray:
    """Degree of mutual coherence between a laser's light delayed by τ and itself, a
    complex number: 1 for no delay, and its size is the fringe visibility that two equal
    paths keep.

    The Lorentzian line gives ``exp(−π·Δν·|τ|)``, and the light's envelope the overlap
    with itself (:meth:`~phoq.Laser.overlap`). An offset δf of the laser's frequency
    (``detuning``) turns the phase between the two by ``−2π·δf·τ``, which moves the
    fringe."""
    return src.overlap(tau) * _line(src, tau)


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


def _room_motion(net: Network, detectors, t: np.ndarray):
    """How far the room is above the temperature the network was traced at [K], at
    each time of ``t``: the record's first sample sits at the lab clock. None when the
    room holds still over the record."""
    if net.room is None:
        return None
    setup = next(iter(detectors)).setup if detectors else None
    if setup is None or setup.room is None or not setup.room.moving():
        return None
    return setup.room.temperatures_at(setup.clock + (t - t[0])) - net.room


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
    restart: bool = True,
) -> dict:
    """Complex fields [√W] per wavelength at each detector, bin-averaged over [t, t+dt);
    for a detector with several optical inputs (a balanced detector) keyed by
    (input port, wavelength). ``dt`` is the bins' width: one number, or one per bin.

    ``offsets`` shifts a detector's bins to [t + offset, t + offset + dt)
    (a time tagger's channel delay). All detectors still share one phase walk per laser,
    so their fields stay correlated.

    The generators that drive a modulator start, as at the beginning of an acquisition:
    a free-running one at a random point. ``restart`` False keeps their clocks from the
    last start instead, for signal that belongs to the same acquisition.

    A room that an AWG moves is followed sample by sample: each path's delay grows by
    its ``delay_per_kelvin`` times how far the room is above the temperature it was
    traced at, and its phase by 2πν times that.
    """
    out = {d: {} for d in detectors}
    by_source = defaultdict(list)
    for d in detectors:
        for p in net.paths.get(d, []):
            by_source[p.source].append((d, p))
    if restart:
        for gen in driving_generators(net, detectors):
            gen.start(rng)
    offsets = offsets or {}
    warming = _room_motion(net, detectors, t)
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
        field_ = src.envelope(emit, dt) * np.exp(1j * src.phase(mid, rng))
        # the laser's intensity noise above the shot noise limit, if any
        noise = src.intensity_factor(emit, dt, rng)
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
                "Incident power": (
                    f"{fmt_si(P, 'W')} · {w_to_dbm(P):.1f} dBm" if P > 0 else "—"
                )
            },
        }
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
            entry["readouts"]["Display"] = (
                f"{fmt_si(entry['reading'], 'W')}  ({w_to_dbm(entry['reading']):.2f}"
                " dBm)"
                if entry["reading"] > 0
                else "—"
            )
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
    show = lambda p: (
        f"{fmt_si(p, 'W')} · {w_to_dbm(p):.1f} dBm" if p > 0 else "—"
    )  # noqa: E731
    readouts = {"INPUT+": show(p_plus), "INPUT−": show(p_minus)}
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
    w = np.asarray(gen.waveform(ch), dtype=float)
    return float(w.mean()), float(np.abs(w).max())


def _pulse_rate(net: Network, d) -> float | None:
    rates = {
        p.source.rep_rate for p in net.paths.get(d, []) if p.source.mode == "pulsed"
    }
    return max(rates) if rates else None


def _lams(powers: dict) -> str:
    return ", ".join(f"{wl * 1e9:.0f} nm" for wl in powers)
