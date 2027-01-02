"""Test every instrument at the ends of its settings against theory.

    uv run python tools/extremes.py                      # every grid, about 2 min
    uv run python tools/extremes.py scope tagger.rate    # an instrument, or one grid
    uv run python tools/extremes.py --list               # the grids and what they check
    uv run python tools/extremes.py --report report.md   # with the worst checks of each
    uv run python tools/extremes.py --save before.jsonl
    uv run python tools/extremes.py --against before.jsonl

A grid takes an instrument through combinations of extreme settings: pulses of 10 ps to
1 ms, bandwidths of 1 MHz to 50 GHz, time bases of 1 ps to 10 s per division. Each
reading is compared with what physics expects of it. The formulas for that are in this
file and share nothing with phoq's code; the ``theory`` grids check them against brute
force.

A check is off when the reading misses by more than its tolerance, about what a bench
would accept, and by more than its own noise explains (SIGMAS standard errors). A crash,
a numerical warning and a run over LIMIT seconds are off too. Some checks are off today,
from limits of the model and errors still open. After a change, compare with a run
before it: ``--against`` counts the checks that went off and those that came right,
shows the worst that went off, and exits with status 1 if there is one. To test another
copy of phoq, put its ``src`` directory in PYTHONPATH.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import signal
import sys
import threading
import time
import warnings
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from multiprocessing import Pipe, Process
from pathlib import Path
from textwrap import fill, indent
from typing import NamedTuple

import numpy as np
from scipy.constants import c as C
from scipy.constants import e as Q
from scipy.constants import h as H
from scipy.constants import k as K_B
from scipy.optimize import curve_fit
from scipy.signal import lfilter
from scipy.special import erfc, erfcx, jv, ndtr, ndtri, polygamma

import phoq
from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    BalancedPhotodetector,
    Coupler,
    DCPowerSupply,
    FiberSpool,
    IntensityModulator,
    IQModulator,
    Laser,
    OpticalDelayLine,
    OpticalSwitch,
    Oscilloscope,
    Photodiode,
    PhotonCounter,
    PowerMeter,
    RoomTemperatureController,
    Setup,
    SinglePhotonDetector,
    SpectrumAnalyzer,
    trace,
)
from phoq.labtime import LabTimes
from phoq.units import fmt_si

SIGMAS = 5
"""Standard errors a statistical reading may miss by, on top of its tolerance: with
thousands of checks a run, chance alone then turns next to none of them off."""

LIMIT = 30
"""Longest a combination of settings may take [s], far above the slowest that ends: the
result must not depend on how busy the computer is."""


# ---- theory: what physics expects, without phoq --------------------------------------
WAVELENGTH = 1550e-9
"""Of every laser here that does not say otherwise [m]."""

HV = H * C / WAVELENGTH
"""Energy of its photons [J]."""

CORD = 10 ** -((2 * 0.3 + 0.19e-3) / 10)
"""Share of the light that a 1 m patch cord passes: 0.3 dB in each of its two mated
connector pairs, 0.19 dB/km in the fiber."""

CORD_DELAY = 1.4682 / C
"""Of that cord, by the group index of SMF-28 [s]."""

HALF = 0.5 * 10**-0.015
"""Share of the light in each output of a 50:50 coupler with 0.15 dB of excess loss."""

INGAAS = 0.95
"""Responsivity of an InGaAs photodiode at 1550 nm [A/W]."""

DARK = 1e-9
"""Its dark current [A]."""

FWHM = 2 * math.sqrt(2 * math.log(2))
"""Full width at half maximum of a Gaussian, over its σ."""

RISE = 2 * float(ndtri(0.9))
"""10–90 % rise time of a step smeared by a Gaussian, over its σ."""


def dbm(watts):
    return 10 * np.log10(np.asarray(watts) / 1e-3)


def watts(level_dbm):
    return 1e-3 * 10 ** (np.asarray(level_dbm) / 10)


def poles(photodiode: float = 0.0, scope: float = 0.0) -> np.ndarray:
    """Angular frequencies of the poles a signal passes: the photodiode's, and the two
    equal ones of a front end that is 3 dB down at ``scope``. Equal poles are set 0.2 %
    apart: their partial fractions stay finite, and no reading here shows it."""
    f = [photodiode] if photodiode else []
    if scope:
        f += [scope / math.sqrt(math.sqrt(2) - 1)] * 2
    p = 2 * math.pi * np.sort(f)
    for i in range(1, p.size):
        p[i] = max(p[i], 1.002 * p[i - 1])
    return p


def gain(f, p: np.ndarray):
    """|H| of the poles ``p`` at frequency ``f``."""
    return np.prod([np.hypot(1, 2 * math.pi * np.asarray(f) / x) for x in p], 0) ** -1.0


def residues(p: np.ndarray) -> np.ndarray:
    """r of the partial fractions: the impulse response is Σ r·p·e^(−p·t)."""
    return np.array([np.prod([q / (q - x) for q in p if q != x]) for x in p])


def noise_bandwidth(p: np.ndarray) -> float:
    """∫|H|² df from 0 Hz: half the energy of the impulse response (Parseval)."""
    a = residues(p) * p
    return 0.5 * float(np.sum(np.outer(a, a) / np.add.outer(p, p)))


def pulse_train(t, period: float, sigma: float, p: np.ndarray) -> np.ndarray:
    """Gaussian pulses of area 1, centered on every multiple of ``period``, behind the
    poles ``p``. Each pole turns a pulse into an exponentially modified Gaussian; the
    tails of the pulses long past add up to a geometric series."""
    near = math.ceil(10 * sigma / period) + 1
    last = np.rint(t / period)
    out = np.zeros(np.shape(t))
    for x, r in zip(p, residues(p), strict=True):
        for j in range(-near, near + 1):
            u = t - (last + j) * period
            z = (x * sigma**2 - u) / (math.sqrt(2) * sigma)
            tail = np.exp(np.minimum((x * sigma) ** 2 / 2 - x * u, 700)) * erfc(z)
            head = np.exp(-((u / sigma) ** 2) / 2) * erfcx(np.maximum(z, 0))
            out += 0.5 * r * x * np.where(z > 0, head, tail)
        if x * sigma < 8:  # beyond, the Gaussian has killed them
            u = t - (last - near - 1) * period
            old = np.exp((x * sigma) ** 2 / 2 - x * u) / -math.expm1(-x * period)
            out += r * x * old
    return out


def click_height(width: float, rise: float, scope: float) -> float:
    """Top of a 1 V pulse ``width`` long, with a Gaussian's ``rise`` on both edges,
    behind a front end: by FFT, on steps that resolve all three."""
    sigma, tau = rise / RISE, 1 / poles(scope=scope).min()
    tau *= tau > 0.02 * max(sigma, width)  # what is far shorter leaves the top alone
    sigma *= sigma > 0.02 * max(tau, width)
    if tau == 0:
        return float(2 * ndtr(width / 2 / sigma) - 1) if sigma else 1.0
    dt = min(x for x in (width, sigma, tau) if x) / 60
    n = 2 ** math.ceil(math.log2((width + 12 * sigma + 14 * tau) / dt))
    f = np.fft.rfftfreq(n, dt)
    pulse = width / dt * np.sinc(f * width) * np.exp(-2 * (math.pi * f * sigma) ** 2)
    behind = np.prod([1 / (1 + 2j * math.pi * f / x) for x in poles(scope=scope)], 0)
    delayed = np.exp(-2j * math.pi * f * (width / 2 + 6 * sigma))
    return float(np.fft.irfft(pulse * behind * delayed, n).max())


def counted(rate, dead: float):
    """Clicks a second of a detector that is blind for ``dead`` after each one, for
    ``rate`` detections a second while it is not (non-paralyzable)."""
    return rate / (1 + rate * dead)


def click_spectrum(f, rate: float, dead: float):
    """One-sided density of those clicks as unit impulses, without the DC [1/s/Hz]: a
    renewal process, by the characteristic function of the time between two clicks."""
    w = 2 * math.pi * np.asarray(f)
    phi = np.exp(-1j * w * dead) * rate / (rate + 1j * w)
    return 2 * counted(rate, dead) * (1 + 2 * np.real(phi / (1 - phi)))


def overlap(mode: str, period: float, pulse: float, duty: float, delay: float) -> float:
    """⟨√(P(t)·P(t − delay))⟩/⟨P⟩: the visibility that light keeps when it meets itself
    ``delay`` later, by sampling its envelope. A sine has a modulation depth of 1."""
    x = (np.arange(200_000) + 0.5) / 200_000

    def envelope(x):
        if mode == "sine":
            return np.sqrt(1 + np.sin(2 * np.pi * x))
        if mode == "ook":
            return np.sqrt((x % 1 < duty) / duty)
        if mode == "cw":
            return np.ones(x.size)
        s = min(pulse / period, 0.45) / FWHM
        near = x - np.rint(x)
        power = sum(np.exp(-(((near - j) / s) ** 2) / 2) for j in (-1, 0, 1))
        return np.sqrt(power / (s * math.sqrt(2 * math.pi)))

    here, there = x, x - delay / period
    met = envelope(here) * envelope(there)
    if mode == "pulsed, random phase":  # a pulse interferes with itself only
        met = met * (np.rint(here) == np.rint(there))
    return float(met.mean())


# ---- checks and grids ----------------------------------------------------------------
class Check(NamedTuple):
    """One reading against its expected value."""

    quantity: str
    expected: float
    reading: float
    off_by: float
    """How far the reading is from the expected value, in ``unit``."""

    allowed: float
    """How far it may be: the tolerance and SIGMAS standard errors."""

    unit: str
    ok: bool
    note: str


def absolute(quantity, expected, reading, tolerance, unit="", sigma=0.0, note=""):
    """A check of the difference, in the reading's own unit; ``sigma`` is the reading's
    standard error."""
    off_by, allowed = float(reading - expected), float(tolerance + SIGMAS * sigma)
    ok = abs(off_by) <= allowed  # never true for nan
    expected, reading = float(expected), float(reading)
    return Check(quantity, expected, reading, off_by, allowed, unit, ok, note)


def relative(quantity, expected, reading, tolerance, sigma=0.0, note=""):
    """A check of the ratio: ``tolerance`` and ``sigma`` are shares of the expected
    value."""
    share = absolute("", 1, reading / expected, tolerance, "%", sigma, note)
    off_by, allowed = 100 * share.off_by, 100 * share.allowed
    expected, reading = float(expected), float(reading)
    return Check(quantity, expected, reading, off_by, allowed, "%", share.ok, note)


def at_most(quantity, limit, reading, unit="", note=""):
    """A check that is off only above ``limit``."""
    return absolute(quantity, min(limit, reading), reading, 0, unit, note=note)


def holds(quantity, ok, note=""):
    """A yes-or-no check."""
    yes = float(bool(ok))
    return Check(quantity, 1.0, yes, yes - 1, 0.0, "yes", bool(ok), note)


class Grid(NamedTuple):
    run: Callable[..., Iterator[Check]]
    cases: list[dict]
    """The combinations of settings that it runs, as keyword arguments of ``run``."""

    size: int
    """How many combinations there are: more than it runs when the grid is thinned."""


GRIDS: dict[str, Grid] = {}
"""By name, ``instrument.what``, in the order they run and print."""


def grid(name: str, thin: int = 1, **axes: Iterable):
    """Make a function the grid ``name``. It runs for each combination of the ``axes``'
    values, which it takes as keyword arguments, and yields its checks; for one that
    makes no sense it yields none. ``thin`` = n runs a random nth of the combinations,
    the same ones every time."""

    def register(run):
        cases = [dict(zip(axes, x, strict=True)) for x in product(*axes.values())]
        size = len(cases)
        if thin > 1:
            cases = random.Random(name).sample(cases, size // thin)
        GRIDS[name] = Grid(run, cases, size)
        return run

    return register


# ---- benches -------------------------------------------------------------------------
def read(instrument, seed: int = 1):
    """One acquisition of an instrument on its bench, all its noise drawn by ``seed``."""
    instrument.setup.history_seed = seed
    return instrument.acquire(trace(instrument.setup), np.random.default_rng(seed))


def cw(power_dbm: float = 0.0, **settings) -> Laser:
    """Steady light of one frequency."""
    return Laser(mode="cw", power_dbm=power_dbm, linewidth=0.0, **settings)


def steady(power: float | str) -> tuple[Laser, float]:
    """CW light of ``power`` [dBm], or a laser that is off when it is "dark", and its
    power [W]."""
    if power == "dark":
        return cw(enabled=False), 0.0
    return cw(power), watts(power)


def quiet(bandwidth: float = 100e9) -> Photodiode:
    """A photodiode that only filters: it does not saturate, and its thermal noise is
    far below the shot noise."""
    return Photodiode(bandwidth=bandwidth, saturation=1.0, load=1e7, temperature=1.0)


def clicker(efficiency: float = 1.0, **settings) -> SinglePhotonDetector:
    """A single-photon detector without dark counts or dead time, unless set."""
    settings = dict(dark_count_rate=0.0, dead_time=0.0) | settings
    return SinglePhotonDetector(efficiency=efficiency, **settings)


def lit(detections: float, **settings) -> SinglePhotonDetector:
    """One under CW light, which it would detect ``detections`` times a second if it
    were never dead."""
    spd = clicker(0.5, **settings)
    light = dbm(detections / 0.5 * HV / CORD**2) + 60.6  # 0.6 dB: the VOA's own
    Setup("clicks") << cw(light) >> Attenuator(attenuation_db=60.0) >> spd
    return spd


def interferometer(laser: Laser, *detectors) -> OpticalDelayLine:
    """Two arms of one length between two couplers, whose outputs go to ``detectors``.
    Returns the delay line in one arm; the other arm has the same one, left at zero."""
    first, second = Coupler("C1"), Coupler("C2")
    arm, other = (
        OpticalDelayLine(
            name,
            max_delay=10e-9,
            insertion_delay=0.0,
            insertion_loss_db=0.0,
            beam_waist=5e-3,  # so wide that the loss hardly depends on the dial
        )
        for name in ("ODL", "REF")
    )
    Setup("interferometer") << laser >> first.a1
    first.b1 >> arm >> second.a1
    first.b2 >> other >> second.a2
    for output, detector in zip((second.b1, second.b2), detectors):
        output >> detector
    arm.setup.terminate_spares()  # an open port reflects light back into both arms
    return arm


def fringe(arm: OpticalDelayLine, delay: float, reading) -> complex:
    """The interference in ``reading()`` as ``arm`` goes through one optical period from
    ``delay`` on, in four steps: its size is the visibility, its angle where the fringe
    sits."""
    seen = []
    for j in range(4):
        arm.delay = min(delay + j / 4 * WAVELENGTH / C, arm.max_delay)
        seen.append(reading())
    f = np.fft.fft(seen)
    return complex(2 * f[1] / f[0].real)


def uneven(rate: float) -> float:
    """A rate next to ``rate``: at a round one the samples of an instrument meet every
    period at the same places, and show nothing of the rest."""
    return rate * (1.0123 if rate < 9e9 else 0.98765)


# ---- theory grids --------------------------------------------------------------------
@grid(
    "theory.pulses",
    period=(10e-9, 100e-9, 1e-6),
    of_period=(0.01, 0.2),
    photodiode=(10e6, 1e9),
    scope=(20e6, 1e9),
)
def theory_pulses(period, of_period, photodiode, scope):
    """The filtered pulses' formula against the poles applied step by step."""
    n, p = 200_000, poles(photodiode, scope)
    dt, sigma = period / n, of_period * period / FWHM
    t = np.arange(n) * dt
    y = sum(np.exp(-(((t + dt / 2 - j * period) / sigma) ** 2) / 2) for j in (0, 1))
    y /= sigma * math.sqrt(2 * math.pi)
    for x in p:  # the periodic steady state of an exact one-pole step
        a = math.exp(-x * dt)
        y, carry = lfilter([1 - a], [1, -a], y, zi=[0.0])
        y += carry[0] / (1 - a**n) * a ** np.arange(n)
    want = pulse_train(t + dt, period, sigma, p)
    yield absolute("largest error / peak", 0, np.abs(y - want).max() / want.max(), 3e-3)


@grid("theory.noise", photodiode=(0.0, 10e6, 1e9), scope=(0.0, 20e6, 1e9))
def theory_noise(photodiode, scope):
    """The noise bandwidth's formula against the integral of |H|²."""
    p = poles(photodiode, scope)
    if p.size:
        f = np.geomspace(p.min() * 1e-7, p.max() * 1e4, 200_001)
        want = np.trapezoid(gain(f, p) ** 2, f)
        yield relative("noise bandwidth", want, noise_bandwidth(p), 1e-3)


@grid("theory.clicks", clicks=(1e6, 2e7), dead=(0.0, 100e-9))
def theory_clicks(clicks, dead):
    """The spectrum of clicks with a dead time against clicks drawn one by one."""
    rng, length, f = np.random.default_rng(0), 1e-4, np.arange(1, 400) / 1e-4
    seen, records = 0, 40
    for _ in range(records):
        n = int(2 * counted(clicks, dead) * length + 100)
        t = np.cumsum(rng.exponential(1 / clicks, n) + dead)
        t = t[t < length]
        seen += np.abs(np.exp(-2j * np.pi * np.outer(f, t)).sum(1)) ** 2
    ratio = seen * 2 / length / records / click_spectrum(f, clicks, dead)
    sigma = 1 / math.sqrt(records * f.size)
    yield relative("density", 1.0, ratio.mean(), 0.03, sigma=sigma)


# ---- everything at once --------------------------------------------------------------
@grid(
    "corners.random",
    bench=(
        "photodiode, scope",
        "click detector, scope",
        "AWG, scope",
        "photodiode, analyzer",
        "click detector, analyzer",
        "AWG, analyzer",
        "click detector, tagger",
        "power meter",
    ),
    trial=range(12),
)
def corners_random(bench, trial):
    """A laser, a coupler and a bench behind it with every setting at its minimum, its
    maximum or its default by chance: the instrument gives a result without gaps."""
    rng = random.Random(f"{bench} {trial}")
    leave = {"running", "gain_settings", "connector", "trigger_source", "sync_source"}
    leave |= {"slots", "chunk", "oversample", "max_points", "enabled", "sweep_count"}

    def anywhere(part):
        for name, spec in part.param_specs().items():
            if name not in leave:
                ends = [x for x in (spec.min, spec.max, spec.default) if x is not None]
                part.set(**{name: rng.choice(spec.choices or ends)})
        return part

    coupler, setup = anywhere(Coupler()), Setup("corner")
    setup << anywhere(Laser()) >> coupler.a1
    if bench == "power meter":
        instrument = coupler.b1 >> anywhere(PowerMeter())
    else:
        source, _, reader = bench.partition(", ")
        if source == "AWG":
            port = (setup << anywhere(ArbitraryWaveformGenerator())).ch1
        elif source == "photodiode":
            port = (coupler.b1 >> anywhere(Photodiode())).rf
        else:
            port = (coupler.b1 >> anywhere(SinglePhotonDetector())).out
        if reader == "analyzer":
            instrument = port >> anywhere(SpectrumAnalyzer())
            # analyzer.largest has the sweeps that a random RBW would make too long
            resolution = rng.choice((1e-4, 1e-2)) * instrument.stop_freq
            instrument.rbw = min(max(resolution, 1.0), 10e6)
        else:
            instrument = Oscilloscope() if reader == "scope" else PhotonCounter()
            port >> anywhere(instrument).ch1
    result, gaps = read(instrument, trial), ""
    try:  # as the lab gets it, in JSON, which knows no nan
        json.dumps(result.to_json(), allow_nan=False)
    except ValueError as error:
        gaps = str(error)
    if "scope" in bench and not np.isfinite(result["ch1"].data).all():
        gaps = "a sample is not finite"
    yield holds("a result without gaps", not gaps, gaps)


# ---- oscilloscope --------------------------------------------------------------------
PHOTODIODES = (10e3, 10e6, 1e9, 100e9)
SCOPES = (1e6, 20e6, 1e9, 50e9)
SAMPLING = {
    "1 k points at 50 MS/s": (1_000, 50e6),
    "20 k points at 5 GS/s": (20_000, 5e9),
    "100 k points at 50 GS/s": (100_000, 50e9),
}
"""Record memory and highest sample rate: a slow scope, the default, a fast one."""


@grid(
    "scope.pulses",
    thin=5,
    pulse=(10e-12, 100e-12, 1e-9, 10e-9, 1e-6, 1e-3),
    rate=(1.0, 1e3, 1e6, 1e8, 1e9, 1e10),
    photodiode=PHOTODIODES,
    scope=SCOPES,
    screen=("one pulse", "2.5 periods", "10 000 periods"),
    sampling=SAMPLING,
)
def scope_pulses(pulse, rate, photodiode, scope, screen, sampling):
    """Laser pulses against the pulses behind the photodiode's and the front end's
    poles: the whole trace, its highest sample and its mean."""
    if pulse > 0.45 / rate:
        return
    f, sigma, p = uneven(rate), pulse / FWHM, poles(photodiode, scope)
    seen = max(pulse, 0.35 / photodiode, 0.35 / scope)
    timebase = {"one pulse": seen / 2, "2.5 periods": 0.25 / rate}
    timebase = timebase.get(screen, 1e3 / rate)
    # 10 mW at the pulses' top, or what the laser can do
    power = max(10e-3 * sigma * math.sqrt(2 * math.pi) * f, 1.01e-12)
    points, sample_rate = SAMPLING[sampling]
    osc = Oscilloscope(
        bandwidth=scope,
        timebase=min(max(timebase, 1e-12), 10.0),
        max_points=points,
        sample_rate=sample_rate,
    )
    laser = Laser(power_dbm=dbm(power), rep_rate=f, pulse_width=pulse, linewidth=0.0)
    Setup("pulses") << laser >> quiet(photodiode) >> osc.ch1
    r = read(osc)
    t, y = r.t - CORD_DELAY, r["ch1"].data

    def expected(t):
        charge = INGAAS * power * CORD / f
        return DARK + charge * pulse_train(t, 1 / f, sigma, p)

    # the top of a pulse behind the filters, and when it comes
    reach = 5 * sigma + 8 * (sigma + np.sum(1 / p))
    fine = np.append(
        np.linspace(-5 * sigma, reach, 8000), np.linspace(-0.5, 0.5, 4000) / f
    )
    top, at = expected(fine).max(), fine[expected(fine).argmax()]
    # a few thousand samples stand for the record, and those nearest to a top for its
    # highest
    some = np.random.default_rng(0).permutation(y.size)[:4000]
    near = np.argsort(np.abs((t - at + 0.5 / f) % (1 / f) - 0.5 / f))[:100]

    # where in a bin of the simulation light comes is not resolved: a sample may show
    # what it would if all came up to half a bin sooner or later, and nothing else
    half = min(r.dt, 1 / (6 * scope)) / 2
    may = np.array([expected(t + s * half) for s in (-1, -0.5, 0, 0.5, 1)])
    least, most = may.min(axis=0), may.max(axis=0)
    error = (y - np.clip(y, least, most))[some] / top
    yield absolute(
        "whole trace, rms error / peak", 0, math.sqrt(np.mean(error**2)), 0.03
    )
    highest = np.clip(y[near].max(), least[near].max(), most[near].max()) / top
    yield absolute("highest sample / peak", highest, y[near].max() / top, 0.03)
    if screen != "one pulse":
        mean, seen = expected(t[some]).mean() / top, y[some].mean() / top
        yield absolute("mean / peak", mean, seen, 0.02 * mean + 1e-4)


@grid(
    "scope.sine",
    source=("laser", "AWG"),
    signal=(1e-3, 0.01, 0.1, 0.3, 1, 2, 3, 4, 5, 6.1, 10, 31, 100),
    scope=SCOPES,
    periods=(20.247, 2024.7, 2.0247e6),
    sampling=SAMPLING,
)
def scope_sine(source, signal, scope, periods, sampling):
    """A sine from far below to far above the bandwidth: its amplitude against the
    front end's gain."""
    f = signal * scope
    timebase = periods / f / 10
    if f > {"laser": 10e9, "AWG": 50e9}[source] or not 1e-12 <= timebase <= 10:
        return
    points, sample_rate = SAMPLING[sampling]
    osc = Oscilloscope(
        bandwidth=scope,
        timebase=timebase,
        max_points=points,
        sample_rate=sample_rate,
        trigger="free",
    )
    if source == "AWG":
        fg = ArbitraryWaveformGenerator(ch1_freq=f, ch1_vpp=2.0)
        Setup("sine") << fg.ch1 >> osc.ch1
        full, p = 1.0, poles(scope=scope)
    else:
        laser = Laser(mode="sine", rep_rate=f, mod_depth=1.0, power_dbm=0, linewidth=0)
        Setup("sine") << laser >> quiet() >> osc.ch1
        full, p = INGAAS * 1e-3 * CORD, poles(100e9, scope)
    r = read(osc)
    turn = 2 * np.pi * f * (r.t - r.t[0])
    waves = np.column_stack((np.sin(turn), np.cos(turn), np.ones(turn.size)))
    a, b, _ = np.linalg.lstsq(waves, r["ch1"].data, rcond=None)[0]
    yield absolute("amplitude / input", gain(f, p), math.hypot(a, b) / full, 0.03)


@grid(
    "scope.fast",
    source=("beat", "modulator"),
    signal=(0.1, 0.5, 1, 2, 3.1, 6.05, 12.1, 37, 97),
    scope=(1e6, 20e6, 1e9),
    photodiode=(10e6, 1e9, 100e9),
    window=(30, 3e3, 1e6),
)
def scope_fast(source, signal, scope, photodiode, window):
    """A beat of two lasers and a driven modulator, up to far too fast for the scope:
    the swing against the gain of the photodiode and the front end."""
    f = signal * scope
    if f > 50e9:
        return
    pd = quiet(photodiode)
    timebase = 1.0123 * window / scope / 10
    osc = Oscilloscope(bandwidth=scope, timebase=timebase, trigger="free")
    setup, light = Setup("fast"), INGAAS * 1e-3 * CORD**2
    if source == "beat":
        coupler = Coupler()
        setup << cw() >> coupler.a1
        cw(detuning=f) >> coupler.a2
        coupler.b1 >> pd >> osc.ch1
        full = 2 * light * HALF
    else:  # at quadrature a drive a·sin(ωt) gives sin(π·a/Vπ·sin ωt): 2·J₁ at ω
        im = IntensityModulator(v_pi=4.0, extinction_db=80.0, insertion_loss_db=3.0)
        setup << cw() >> im >> pd >> osc.ch1
        setup << DCPowerSupply(ch1_voltage=2.0).ch1 >> im.bias
        setup << ArbitraryWaveformGenerator(ch1_freq=f, ch1_vpp=0.8).ch1 >> im.rf
        full = light * 10**-0.3 * jv(1, math.pi * 0.4 / 4.0)
    swing = read(osc)["ch1"].data.std() * math.sqrt(2) / full
    yield absolute("swing / full", gain(f, poles(photodiode, scope)), swing, 0.05)


@grid(
    "scope.noise",
    photodiode=(1e4, 1e6, 1e9, 1e11),
    scope=SCOPES,
    timebase=(1e-9, 1e-6, 1e-3, 1.0),
    power=("dark", -30.0, 0.0),
    load=(1.0, 50.0, 1e7),
)
def scope_noise(photodiode, scope, timebase, power, load):
    """Shot and thermal noise of steady light on every time base, against 2qI + 4kT/R in
    the noise bandwidth. The load is at 400 K, 300 K and 1 K."""
    kelvin = {1.0: 400.0, 50.0: 300.0, 1e7: 1.0}[load]
    pd = Photodiode(bandwidth=photodiode, load=load, temperature=kelvin, saturation=1.0)
    osc = Oscilloscope(bandwidth=scope, timebase=timebase, trigger="free")
    laser, light = steady(power)
    Setup("noise") << laser >> pd >> osc.ch1
    current = DARK + INGAAS * light * CORD
    band = noise_bandwidth(poles(photodiode, scope))
    rms = math.sqrt((2 * Q * current + 4 * K_B * kelvin / load) * band)
    y = np.array([read(osc, seed)["ch1"].data for seed in range(2)]) - current
    looks = 2 * min(max(10 * timebase * band, 1), y.shape[1])  # independent ones
    seen = math.sqrt(np.mean(y**2))
    yield relative("rms noise", rms, seen, 0.03, sigma=1 / math.sqrt(2 * looks))
    sigma = rms / current / math.sqrt(looks)
    yield relative("mean current", current, current + y.mean(), 0.01, sigma=sigma)


@grid(
    "scope.clicks",
    width=(100e-12, 5e-9, 1e-6),
    dead=(0.0, 22e-9, 10e-6, 10e-3),
    clicks=(1e3, 1e6, 1e8),
    scope=(1e6, 5e6, 20e6, 1e9, 50e9),
    timebase=(1e-9, 1e-6, 1e-3),
)
def scope_clicks(width, dead, clicks, scope, timebase):
    """Click pulses: the mean voltage against the share of the time the output is high,
    and the height of single pulses behind the front end. On slower time bases phoq's
    time bins reach their limit, and its report warns that clicks may be missing."""
    rate = counted(clicks, dead)
    high = rate * width
    if width > dead:  # pulses may run into one another
        high = 1 - math.exp(-clicks * (width - dead)) / (1 + clicks * dead)
    osc = Oscilloscope(bandwidth=scope, timebase=timebase, trigger="free")
    points, screen, pulse = osc.record()[1], 10 * timebase, max(width, 0.35 / scope)
    sweeps = 4 if timebase < 1e-4 else 1
    looks = sweeps * min(points, max(1.0, screen / pulse))
    hits = min(sweeps * rate * screen, looks * high)
    if hits < 30:
        return
    lit(clicks, pulse_width=width, dead_time=dead) >> osc.ch1
    y = np.array([read(osc, seed)["ch1"].data for seed in range(sweeps)])
    sigma = math.sqrt((1 - high) / hits)
    yield relative("mean voltage", high, y.mean(), 0.02, sigma=sigma)
    alone = width <= dead and clicks * (width + 1 / scope) < 0.02
    if alone and (hits > 2000 or screen / points < 0.05 * pulse):
        top = click_height(width, 0.0, scope)
        yield absolute("height", top, y.max(), 0.03, "V")


@grid(
    "scope.click_edges",
    edge=("rise time", "jitter"),
    of_width=(0.05, 0.2, 0.6, 2, 6, 20, 200),
    width=(1e-9, 5e-9, 20e-9),
    timebase=(1e-6, 1e-3),
)
def scope_click_edges(edge, of_width, width, timebase):
    """Click pulses with a rise time or a timing jitter from a fraction to many times
    their width: neither changes the mean voltage, and the rise time sets the height."""
    clicks, dead, slow = 5e6, 50e-9, min(of_width * width, 1e-6)
    spd = SinglePhotonDetector(efficiency=0.0, dark_count_rate=clicks, dead_time=dead)
    spd.pulse_width = width
    if edge == "jitter":
        spd.timing_jitter = slow
    else:
        spd.rise_time = slow
    osc = Oscilloscope(timebase=timebase, trigger="free")
    Setup("clicks") << spd >> osc.ch1
    sweeps = 12 if timebase < 1e-4 else 1
    y = np.array([read(osc, seed)["ch1"].data for seed in range(sweeps)])
    high = counted(clicks, dead) * width
    hits = min(counted(clicks, dead) * 10 * timebase * sweeps, y.size * high)
    yield relative("mean voltage", high, y.mean(), 0.02, sigma=1 / math.sqrt(hits))
    if edge == "rise time" and slow < dead:  # later ones pile up
        yield absolute("height", click_height(width, slow, 1e9), y.max(), 0.08, "V")


@grid(
    "scope.sync",
    pulse=(10e-12, 1e-9, 1e-6),
    rate=(1.0, 1e3, 1e6, 1e8, 1e10),
    later=(0, 1, 1000, 1e6),
)
def scope_sync(pulse, rate, later):
    """The sync trigger: with H-pos some periods and the cord's delay after it, a pulse
    sits mid-screen."""
    middle = CORD_DELAY + later / rate
    if pulse > 0.45 / rate or middle > 10:
        return
    osc = Oscilloscope(
        bandwidth=50e9,
        timebase=max(pulse, 20e-12) / 2,
        h_position=middle,
        sample_rate=50e9,
    )
    laser = Laser(power_dbm=-10, rep_rate=rate, pulse_width=pulse, linewidth=0)
    Setup("sync") << laser >> quiet() >> osc.ch1
    r = read(osc)
    y, late = r["ch1"].data - DARK, r.t - middle
    here = np.abs(late) < min(0.5 / rate, 2.5 * pulse)
    center = np.sum(late[here] * y[here]) / np.sum(y[here])
    allowed = 0.25 * pulse + 2.5 * r.dt + 7e-12  # 7 ps: the filters' own delay
    yield absolute("pulse from mid-screen", 0, center, allowed, "s")


@grid(
    "scope.time",
    source=("light", "voltage"),
    photodiode=(1e8, 1e9, 1e10, 1e11),
    scope=(1e8, 1e9, 1e10),
    timebase=(1e-8, 1e-6, 1e-4),
)
def scope_time(source, photodiode, scope, timebase):
    """When a signal shows, by a sine against the lab clock: later by the time it takes
    through the fiber and the filters, and by nothing else."""
    if source == "voltage" and photodiode != 1e8:
        return
    f = uneven(0.05 * (min(photodiode, scope) if source == "light" else scope))
    if f * 10 * timebase < 3:
        return
    osc = Oscilloscope(bandwidth=scope, timebase=timebase, trigger="free")
    osc.sample_rate = min(5 * scope, 50e9)
    late = 2 * math.atan(f / (1.554 * scope)) / (2 * math.pi * f)
    if source == "light":
        laser = Laser(mode="sine", rep_rate=f, mod_depth=1.0, linewidth=0)
        laser.power_dbm = 0.0
        Setup("time") << laser >> quiet(photodiode) >> osc.ch1
        late += CORD_DELAY + math.atan(f / photodiode) / (2 * math.pi * f)
    else:
        awg = ArbitraryWaveformGenerator(ch1_shape="sine", ch1_freq=f, ch1_vpp=1.0)
        Setup("time") << awg
        awg.ch1 >> osc.ch1
    r = read(osc)
    x, y = 2 * math.pi * f * r.t, r["ch1"].data
    parts = np.column_stack([np.sin(x), np.cos(x), np.ones_like(x)])
    (a, b, _), *_ = np.linalg.lstsq(parts, y, rcond=None)
    off = (math.atan2(-b, a) / (2 * math.pi * f) - late + 0.5 / f) % (1 / f) - 0.5 / f
    noise = np.std(y - parts @ np.array([a, b, y.mean()]))
    sigma = noise / math.hypot(a, b) / (2 * math.pi * f) * math.sqrt(2 / y.size)
    # a bin is a sixth of 1/bandwidth, or longer far from a sample in a long record
    bins = (0.05 if 60 * scope * timebase < 2e5 else 0.3) / (6 * scope)
    yield absolute("time", 0.0, off * 1e12, bins * 1e12, "ps", sigma=sigma * 1e12)


@grid(
    "scope.edge",
    shape=("sine", "square", "pulse", "ramp"),
    rate=(1e-3, 1.0, 1e3, 1e6, 1e9, 1e10),
    periods=(0.02, 0.5, 5, 500),
    level=(-0.9, 0.0, 0.9),
    h_position=(0, 3, 1e5),
)
def scope_edge(shape, rate, periods, level, h_position):
    """The edge trigger on a wave of ±1 V: the source rises through the level at t = 0,
    the screen sits at H-pos [div], and with five periods on it an edge is there. A
    wave that passes the level for less than the ADC's sample interval may hide from
    it: 1 GHz and 5 GS/s always meet at the same five places of the period."""
    timebase = periods / rate / 10
    if not 1e-12 <= timebase <= 10 or h_position * timebase > 10:
        return
    if rate > 1e9 and level:  # the front end takes a 10 GHz ramp's corners
        return
    osc = Oscilloscope(
        bandwidth=50e9,
        timebase=timebase,
        h_position=h_position * timebase,
        trigger="edge",
        trigger_level=level,
    )
    fg = ArbitraryWaveformGenerator(
        trigger="free", ch1_shape=shape, ch1_freq=rate, ch1_vpp=2.0, ch1_duty=0.1
    )
    Setup("edge") << fg.ch1 >> osc.ch1
    r = read(osc, 3)
    beyond = {"sine": math.acos(abs(level)) / math.pi, "ramp": (1 - abs(level)) / 2}
    shorter = beyond.get(shape, 0.1) / rate  # its time above or below the level
    if periods >= 5 and shorter > 1 / osc.sample_rate:
        yield holds("finds the edge", r.triggered, f"{fmt_si(1 / r.dt, 'S/s')}")
    if not r.triggered:
        return
    if h_position == 0:
        i, y = int(np.argmin(np.abs(r.t))), r["ch1"].data
        crosses = abs(r.t[i]) < 1e-3 * r.dt and y[i - 1] < level <= y[i]
        yield holds("rises through the level at t = 0", crosses)
    begins = (h_position - 5) * timebase
    yield absolute("start of the screen", begins, r.t[0], 1.01 * r.dt, "s")


@grid(
    "scope.wait",
    thin=2,
    rate=(3.1e3, 41.3e3, 6.7345678e6),
    timebase=(1e-9, 20e-9, 1e-6, 1e-4),
    scope=(100e6, 1e9, 8e9),
    h_position=(0, -1000, 1000),
)
def scope_wait(rate, timebase, scope, h_position):
    """Normal mode on short pulses, most of them rarer than one sweep searches: the
    scope waits for each and takes the first one after it was ready again."""
    width = max(timebase, 2 / scope)
    if width > 0.4 / rate:
        return
    later = h_position * timebase
    osc = Oscilloscope(
        bandwidth=scope,
        timebase=timebase,
        h_position=later,
        trigger="edge",
        trigger_level=0.0,
        trigger_mode="normal",
    )
    fg = ArbitraryWaveformGenerator(ch1_shape="pulse", ch1_freq=rate, ch1_vpp=2.0)
    fg.ch1_duty = max(0.01, width * rate)
    Setup("wait") << fg.ch1 >> osc.ch1
    # ready once the last record is over and the screen up to the trigger is full
    ready = later + 5 * timebase + max(0.0, 5 * timebase - later)
    due = math.ceil(ready * rate) / rate
    runner = phoq.Runner(osc.setup, seed=1)
    runner.timeout = 0.8 * LIMIT
    first, *others = [runner.acquire(osc) for _ in range(3)]
    for k, r in enumerate(others, 1):
        yield absolute(
            "next trigger", k * due, r.lab_time - first.lab_time, 2.01 * r.dt, "s"
        )


@grid(
    "scope.short_pulses",
    pulse=(1e-9, 5e-9, 50e-9),
    timebase=(1e-7, 1e-6, 1e-5, 1e-4, 1e-3),
)
def scope_short_pulses(pulse, timebase):
    """The edge trigger on short laser pulses, one per division: a scope's trigger works
    on the signal itself, so every sweep finds one, however far apart the samples are.
    """
    peak = 1e-3
    laser = Laser(rep_rate=1 / timebase, pulse_width=pulse, linewidth=0.0)
    laser.power_dbm = dbm(peak * pulse / FWHM * math.sqrt(2 * math.pi) / timebase)
    level = 0.4 * INGAAS * peak * CORD
    osc = Oscilloscope(timebase=timebase, trigger="edge", trigger_level=level)
    Setup("trigger") << laser >> Photodiode(saturation=1.0) >> osc.ch1
    sweeps = [read(osc, seed) for seed in range(10)]
    share = np.mean([r.triggered for r in sweeps])
    note = f"samples {fmt_si(sweeps[0].dt, 's')} apart"
    yield absolute("sweeps that trigger", 1, share, 0, note=note)


@grid(
    "scope.adc",
    bits=(1, 2, 4, 8, 12, 16),
    scale=(1e-12, 1e-6, 1e-3, 1.0, 1e3),
    offset=(-8.0, -3.0, 0.0, 8.0),
    size=(0.002, 1.0, 6.0, 200.0),
)
def scope_adc(bits, scale, offset, size):
    """The ADC on a sine of any size: every sample goes to the nearest of its levels
    across the screen, and off the screen to the end code."""
    fg = ArbitraryWaveformGenerator(ch1_freq=1.2345e6, ch1_vpp=min(size * scale, 20.0))
    osc = Oscilloscope(
        timebase=1e-6, trigger="free", ch1_scale=scale, ch1_offset=offset
    )
    Setup("adc") << fg.ch1 >> osc.ch1
    ideal = read(osc)["ch1"].data
    osc.adc_bits = bits
    osc.setup.rewind()  # to the same stretch of the sine
    r = read(osc)
    bottom, top = (-4 - offset) * scale, (4 - offset) * scale
    step, codes = (top - bottom) / (2**bits - 1), r.codes("ch1")
    error = np.abs(r["ch1"].data - np.clip(ideal, bottom, top)).max() / step
    yield absolute("largest rounding [steps]", 0, error, 0.5 + 1e-6)
    same = np.allclose(bottom + codes * step, r["ch1"].data, rtol=0, atol=1e-6 * step)
    yield holds("codes are the levels' numbers", same and 0 <= codes.min())


@grid(
    "scope.record",
    timebase=(1e-12, 1e-10, 1e-9, 20e-9, 1e-6, 1e-3, 1.0, 10.0),
    sample_rate=(1e3, 1e6, 1e9, 5e9, 50e9),
    points=(100, 1_000, 20_000, 200_000),
)
def scope_record(timebase, sample_rate, points):
    """The record: ten divisions long, at the sample rate that the memory allows, with
    100 samples at least."""
    osc = Oscilloscope(
        timebase=timebase, sample_rate=sample_rate, max_points=points, trigger="free"
    )
    Setup("record") << DCPowerSupply().ch1 >> osc.ch1
    r, screen = read(osc), 10 * timebase
    want = max(min(sample_rate, points / screen), 100 / screen)
    yield relative("sample rate", want, r.fs, 0.01)
    yield relative("length", screen, r.t.size * r.dt, 1e-9)
    even = np.allclose(np.diff(r.t), r.dt, rtol=1e-3, atol=0)
    yield holds("even time axis", even)
    yield relative("rate it states", 1 / r.dt, r.fs, 1e-9)


@grid(
    "scope.autoset",
    mode=("cw", "pulsed", "sine", "ook"),
    rate=(1.0, 1e3, 1e6, 1e8, 1e9, 1e10),
    power=(-60.0, -30.0, 0.0, 10.0),
)
def scope_autoset(mode, rate, power):
    """Autoset: the signal fits the screen, with one to ten periods on it."""
    laser = Laser(mode=mode, rep_rate=rate, power_dbm=power)
    laser.pulse_width = min(10e-9, 0.1 / rate)
    osc = Oscilloscope()
    Setup("autoset") << laser >> Photodiode(bandwidth=10e9) >> osc.ch1
    osc.setup.seed = 1
    osc.autoset(trace(osc.setup), np.random.default_rng(1))
    y = read(osc)["ch1"].data / osc.ch1_scale + osc.ch1_offset
    note = f"{y.min():.1f} to {y.max():.1f} div"
    yield holds("fits the screen", -4 <= y.min() and y.max() <= 4, note)
    if mode != "cw":
        shown = 10 * osc.timebase * rate
        yield holds("1 to 10 periods", 1 <= shown <= 10, f"{shown:g} periods")


@grid(
    "scope.frequency",
    shape=("sine", "square", "triangle", "ramp"),
    duty=(0.01, 0.5, 0.99),
    periods=(0.31, 0.9, 1.5, 1.8, 2.6, 3.7, 10.3, 100.7, 1000.3, 7000.7, 14000.3),
)
def scope_frequency(shape, duty, periods):
    """The frequency reading: right with two periods on the screen and two samples in
    the shorter part of each, else right or none. A sine read with under two samples a
    period gives its alias."""
    if shape != "square" and duty != 0.5:
        return
    f = 1e6
    fg = ArbitraryWaveformGenerator(ch1_shape=shape, ch1_freq=f, ch1_duty=duty)
    osc = Oscilloscope(bandwidth=50e9, sample_rate=50e9, timebase=periods / f / 10)
    osc.trigger = "free"
    Setup("frequency") << fg.ch1 >> osc.ch1
    for seed in range(4):
        r = read(osc, seed)
        seen, per_period = r["ch1"].meas["freq"], r.fs / f
        right = seen is not None and any(
            abs(seen / x - 1) < 0.02
            for x in (f, abs(f - r.fs * round(f / r.fs)))[: 1 + (shape == "sine")]
            if x
        )
        note = f"reads {fmt_si(seen, 'Hz') if seen else 'none'}, sweep {seed}"
        if periods > 2.1 and min(duty, 1 - duty) * per_period > 2:
            yield holds("reads the frequency", right, note)
        else:
            yield holds("none or the frequency", seen is None or right, note)


@grid("scope.channels", timebase=(1e-7, 1e-6, 1e-5, 1e-3, 1.0), scope=(20e6, 1e9, 8e9))
def scope_channels(timebase, scope):
    """A fast and a slow photodiode and a generator side by side: each trace is the one
    it gives alone."""

    def bench(*wired):
        laser = Laser(mode="ook", rep_rate=1.37131e6, power_dbm=0.0, linewidth=0.0)
        coupler, fast, slow = Coupler(), quiet(1e9), quiet(10e3)
        fg = ArbitraryWaveformGenerator(ch1_shape="square", ch1_freq=2.7137e6)
        osc = Oscilloscope(timebase=timebase, bandwidth=scope, trigger="free")
        setup = Setup("channels")
        setup << laser >> coupler.a1
        coupler.b1 >> fast
        coupler.b2 >> slow
        setup << (fg, osc)
        for ch in wired:
            {"ch1": fast.rf, "ch2": slow.rf, "ch3": fg.ch1}[ch] >> osc.ports[ch]
        return read(osc)

    beside = bench("ch1", "ch2", "ch3")
    for ch, name in (
        ("ch1", "fast detector"),
        ("ch2", "slow detector"),
        ("ch3", "AWG"),
    ):
        alone = bench(ch)[ch].data
        error = np.std(beside[ch].data - alone) / np.ptp(alone)
        yield absolute(f"{name}, rms change / swing", 0, error, 0.03)


@grid(
    "scope.saturation",
    pulse=(30e-12, 100e-12, 1e-9),
    peak=(0.1, 1.0, 3.0, 30.0),
    scope=(20e6, 1e9, 50e9),
    timebase=(20e-9, 1e-6, 1e-3),
)
def scope_saturation(pulse, peak, scope, timebase):
    """Pulses that drive a photodiode as fast as they are through its saturation: the
    mean current, against its pole and its knee on steps of 0.25 ps."""
    f, dt = 101.23e6, 0.25e-12
    n, a = round(1 / f / dt), math.exp(-2 * math.pi / pulse * dt)
    light = np.exp(-(((np.arange(n) - n / 2) * dt * FWHM / pulse) ** 2) / 2)
    current = lfilter([1 - a], [1, -a], np.tile(light, 4))[-n:]
    full = peak * 5e-3 / current.max()
    current, power = full * current, full * light.mean() / INGAAS / CORD
    if power > watts(20):
        return
    want = np.mean(current / (1 + (current / 5e-3) ** 4) ** 0.25)
    laser = Laser(rep_rate=f, pulse_width=pulse, power_dbm=dbm(power), linewidth=0.0)
    osc = Oscilloscope(bandwidth=scope, timebase=timebase)
    Setup("saturation") << laser >> Photodiode(bandwidth=1 / pulse) >> osc.ch1
    seen = np.mean([read(osc, seed)["ch1"].meas["mean"] for seed in range(4)])
    hits = 4 * osc.record()[1] * min(1, max(pulse, 0.35 / scope) * f)
    yield relative("mean current", want, seen, 0.05, sigma=1 / math.sqrt(hits))


# ---- balanced detector ---------------------------------------------------------------
GAINS = {
    1e3: (100e6, 50e-12),
    1e4: (30e6, 10e-12),
    1e5: (3e6, 2e-12),
    1e6: (300e3, 1e-12),
    1e7: (30e3, 1e-12),
}
"""The generic balanced detector's gains [V/A]: bandwidth [Hz], NEP [W/√Hz]."""


@grid(
    "balanced.output",
    gain_setting=GAINS,
    cmrr=(0.0, 30.0, 120.0),
    swing=(0.0, 0.1, 0.5, 30.0),
    timebase=(1e-7, 1e-4, 1.0),
    scope=(1e6, 1e9),
)
def balanced_output(gain_setting, cmrr, swing, timebase, scope):
    """RF OUTPUT behind a 70:30 split that drives it to ``swing`` times its 4 V: the
    level, up to the rail, and the noise of both diodes and the amplifier."""
    bandwidth, nep = GAINS[gain_setting]
    minus = 1 - 10 ** (-cmrr / 20)
    light = swing * 4 / (gain_setting * INGAAS * (0.7 - 0.3 * minus))
    laser = cw(enabled=swing > 0)
    if swing:
        power = dbm(light / (CORD**3 * 10**-0.015)) + 40.6
        if power > 20:
            return
        laser.power_dbm = power
    coupler, bpd = Coupler(ratio=0.7), BalancedPhotodetector(gain=gain_setting)
    bpd.cmrr_db = cmrr
    osc = Oscilloscope(bandwidth=scope, timebase=timebase, trigger="free")
    Setup("balanced") << laser >> Attenuator(attenuation_db=40.0) >> coupler.a1
    coupler.b1 >> bpd.inp_plus
    coupler.b2 >> bpd.inp_minus
    bpd.rf >> osc.ch1
    y = np.array([read(osc, seed)["ch1"].data for seed in range(2)])
    want = 4 * swing / (1 + swing**16) ** (1 / 16)
    band = noise_bandwidth(poles(bandwidth, scope))
    current = INGAAS * light * (0.7 + 0.3 * minus)
    density = 2 * Q * current + (nep * INGAAS) ** 2
    rms = gain_setting * math.sqrt(density * band)
    looks = 2 * min(max(10 * timebase * band, 1), y.shape[1])
    sigma = rms / math.sqrt(looks)
    yield absolute("level", want, y.mean(), 0.01 * want + 0.01, "V", sigma=sigma)
    if swing < 1:
        seen = math.sqrt(np.mean((y - want) ** 2))
        yield relative("rms noise", rms, seen, 0.03, sigma=1 / math.sqrt(2 * looks))


# ---- spectrum analyzer ---------------------------------------------------------------
def analyzer(stop: float, rbw: float, **settings) -> SpectrumAnalyzer:
    """An analyzer whose own noise is out of the way."""
    quiet_one = dict(noise_floor=-200.0, auto_attenuation=False, attenuation=0.0)
    rbw = min(max(rbw, 1.0), 10e6)
    return SpectrumAnalyzer(stop_freq=stop, rbw=rbw, **(quiet_one | settings))


@grid(
    "analyzer.tone",
    stop=(1e3, 1e5, 1e7, 1e9, 5e10),
    resolution=(0.2, 1e-2, 1e-3, 1e-4),
    tone=(0.013, 0.1, 0.3333, 0.5, 0.9, 0.99, 0.999),
    vpp=(1e-6, 2.0, 20.0),
)
def analyzer_tone(stop, resolution, tone, vpp):
    """A generator's sine anywhere in the span: its level A²/2R and its frequency."""
    if not 1 <= resolution * stop <= 10e6:
        return
    esa, f = analyzer(stop, resolution * stop), tone * stop
    fg = ArbitraryWaveformGenerator(ch1_freq=f, ch1_vpp=vpp)
    Setup("tone") << fg.ch1 >> esa.inp
    r = read(esa)
    if f < 3 * r.rbw:
        return
    want = dbm(vpp**2 / 8 / 50)
    here = np.abs(r.freq - f) <= max(1.5 * r.rbw, r.freq[1])
    sigma = 8.69 / math.sqrt(2 * watts(want) / (watts(-200) * r.rbw))
    yield absolute("level", want, r.level[here].max(), 0.3, "dB", sigma=sigma)
    allowed = 0.6 * r.rbw + r.freq[1]
    yield absolute("frequency", f, r.peak[0], allowed, "Hz")


@grid(
    "analyzer.beyond",
    source=("AWG", "beat", "laser"),
    stop=(1e6, 1e8, 1e9),
    tone=(1.02, 1.2, 1.4, 1.6, 2, 3.1, 4, 5, 7.3, 9.9, 10.1, 10.5, 17.3, 33.3, 95.7),
)
def analyzer_beyond(source, stop, tone):
    """A sine above the stop frequency, from a generator, as a beat of two lasers and as
    a laser's modulation: nothing of it may show in the span, down to 50 dB below it."""
    f = tone * stop
    if f > {"AWG": 50e9, "beat": 100e9, "laser": 10e9}[source]:
        return
    esa, setup = analyzer(stop, stop / 1000), Setup("beyond")
    if source == "AWG":
        setup << ArbitraryWaveformGenerator(ch1_freq=f, ch1_vpp=2.0).ch1 >> esa.inp
        level, noise = dbm(1 / 2 / 50), -200.0
    else:
        coupler, light = Coupler(), INGAAS * 1e-3 * CORD**2 * HALF
        if source == "beat":
            setup << cw() >> coupler.a1
            cw(detuning=f) >> coupler.a2
            amplitude = 2 * light
        else:
            laser = Laser(mode="sine", rep_rate=f, mod_depth=1.0, power_dbm=0.0)
            setup << laser >> coupler.a1
            amplitude = light
        coupler.b1 >> quiet() >> esa.inp
        level = dbm((amplitude * gain(f, poles(100e9))) ** 2 / 2 * 50)
        noise = dbm(2 * Q * 2 * light * 50)
    r = read(esa)
    shown = np.where(r.freq < 0.98 * stop, r.level, -math.inf)
    # the highest of a thousand points of noise is some 10 dB above its mean
    limit = max(-50.0, noise + 10 * math.log10(r.rbw) + 12 - level)
    note = f"at {fmt_si(r.freq[shown.argmax()], 'Hz')}"
    yield at_most("strongest in the span", limit, shown.max() - level, "dB", note)


@grid(
    "analyzer.noise",
    stop=(1e3, 1e6, 1e8, 1e10, 5e10),
    resolution=(1e-1, 1e-2, 1e-3),
    power=("dark", -30.0, 0.0, 10.0),
    photodiode=(1e4, 1e8, 1e11),
    load=(1.0, 50.0, 1e7),
)
def analyzer_noise(stop, resolution, power, photodiode, load):
    """Shot and thermal noise into 50 Ω: the density against (2qI + 4kT/R)·50 Ω·|H|²."""
    rbw = resolution * stop
    if not 1 <= rbw <= 10e6:
        return
    esa = analyzer(stop, rbw, detector="rms", auto_vbw=False, vbw=max(1.0, rbw / 100))
    pd = Photodiode(bandwidth=photodiode, load=load, saturation=1.0)
    laser, light = steady(power)
    Setup("noise") << laser >> pd >> esa.inp
    r = read(esa)
    f, density = r.psd()
    band = (f > max(0.1 * stop, 4 * r.rbw)) & (f < 0.95 * stop)
    if not band.any():
        return
    current = DARK + INGAAS * light * CORD
    white = (2 * Q * current + 4 * K_B * 300 / load) * 50
    want = np.mean(white * gain(f[band], poles(photodiode)) ** 2 + watts(-200))
    looks = 1 + r.records * np.ptp(f[band]) / r.rbw / 1.5
    seen, sigma = density[band].mean(), 4.34 / math.sqrt(looks)
    yield absolute("density", dbm(want), dbm(seen), 0.2, "dB", sigma=sigma)


@grid(
    "analyzer.comb",
    pulse=(10e-12, 100e-12, 1e-9, 100e-9, 10e-6),
    rate=(1e3, 1e6, 1e8, 1e9, 1e10),
    photodiode=PHOTODIODES,
    lines=(0.11, 3.3, 25.3),
)
def analyzer_comb(pulse, rate, photodiode, lines):
    """The comb of a pulsed laser, ``lines`` of it in the span: each line against the
    pulses' Fourier series, and nothing between the lines down to 60 dB below the DC."""
    stop, sigma = rate * lines, pulse / FWHM
    if pulse > 0.45 / rate or not 1e3 <= stop <= 50e9:
        return
    esa = analyzer(stop, min(rate / 8, stop / 200))
    laser = Laser(pulse_width=pulse, rep_rate=rate, power_dbm=-3.0, linewidth=0.0)
    Setup("comb") << laser >> quiet(photodiode) >> esa.inp
    r = read(esa)
    f, power = r.bin_freq, r.bin_power
    dc, p = INGAAS * watts(-3.0) * CORD, poles(photodiode)
    white = 2 * Q * dc * 50 * gain(min(rate, stop), p) ** 2 + watts(-200)
    for n in sorted({1, 2, 3, int(lines) // 2, int(lines)}):
        shape = math.exp(-2 * (math.pi * n * rate * sigma) ** 2)
        want = (2 * dc * shape * gain(n * rate, p)) ** 2 / 2 * 50
        if not 1 <= n < lines or want < max(300 * white * r.rbw, 1e-19):
            continue
        seen = power[np.abs(f - n * rate) < r.rbw].max()
        yield absolute(f"line {n}", dbm(want), dbm(seen), 0.4, "dB")
    between = np.abs(f / rate - np.rint(f / rate)) * rate > 3 * r.rbw
    between &= f > 4 * r.rbw
    if between.any():
        seen = dbm(power[between].max() / (dc**2 * 50) * 1e-3)
        limit = max(-60.0, dbm(25 * white * r.rbw / (dc**2 * 50) * 1e-3))
        note = f"at {f[between][power[between].argmax()] / rate:.3g} × the rate"
        yield at_most("strongest between the lines", limit, seen, "dB", note)


@grid(
    "analyzer.slow_detector",
    photodiode=(1e3, 1e4, 1e5, 1e6),
    stop=(1e7, 1e8, 1e9),
)
def analyzer_slow_detector(photodiode, stop):
    """10 MHz pulses on a photodiode far slower than the record: below the first line
    only noise, so the detector had settled."""
    laser = Laser(rep_rate=10e6, pulse_width=1e-9, power_dbm=0.0, linewidth=0.0)
    esa = analyzer(stop, min(1e5, stop / 1000), detector="rms", auto_vbw=False)
    esa.vbw = esa.rbw / 10
    Setup("slow") << laser >> Photodiode(bandwidth=photodiode, saturation=1) >> esa.inp
    r = read(esa)
    f, density = r.psd()
    band = (f > 4 * r.rbw) & (f < 4e6)
    white = (2 * Q * INGAAS * 1e-3 * CORD + 4 * K_B * 300 / 50) * 50
    want = np.mean(white * gain(f[band], poles(photodiode)) ** 2 + watts(-200))
    sigma = 4.34 / math.sqrt(r.records * np.ptp(f[band]) / r.rbw / 1.5)
    seen = dbm(density[band].mean())
    yield absolute("density", dbm(want), seen, 1.0, "dB", sigma=sigma)


@grid(
    "analyzer.clicks",
    width=(100e-12, 5e-9, 1e-6),
    dead=(0.0, 22e-9, 10e-6),
    clicks=(1e5, 1e6, 3e7),
    stop=(1e6, 1e8, 1e9),
)
def analyzer_clicks(width, dead, clicks, stop):
    """Click pulses: the density against the pulse's spectrum times that of clicks with
    a dead time."""
    if width > dead and clicks * width > 0.02:  # they run into one another
        return
    esa = analyzer(stop, stop / 100, detector="rms", auto_vbw=False)
    esa.vbw = max(1.0, stop / 1e5)
    lit(clicks, pulse_width=width, dead_time=dead) >> esa.inp
    sweeps = [read(esa, seed) for seed in range(3)]
    r, density = sweeps[0], np.mean([x.psd()[1] for x in sweeps], 0)
    f, records = r.bin_freq, len(sweeps) * r.records
    seen_clicks = counted(clicks, dead) * records * 0.75 / r.rbw
    for low, high in ((0.05, 0.2), (0.2, 0.5), (0.5, 0.95)):
        band = (f > low * stop) & (f < high * stop)
        shape = (width * np.sinc(f[band] * width)) ** 2 / 50
        want = np.mean(click_spectrum(f[band], clicks, dead) * shape) + watts(-200)
        looks = records * (high - low) * 100 / 1.5
        sigma = 4.34 * math.sqrt(1 / seen_clicks + 1 / looks)
        if sigma < 0.3:
            seen = dbm(density[band].mean())
            where = f"density, {low:g} to {high:g} of the span"
            yield absolute(where, dbm(want), seen, 0.3, "dB", sigma=sigma)


@grid("analyzer.linewidth", line=(5e-4, 5e-3, 0.05, 0.5), stop=(1e6, 1e8, 1e10))
def analyzer_linewidth(line, stop):
    """The beat of two lasers at 0.4 of the stop frequency: a Lorentzian whose width is
    the sum of theirs, and its power."""
    wide, center, coupler = line * stop, 0.4 * stop, Coupler()
    esa = analyzer(stop, min(wide / 20, stop / 200), detector="rms", auto_vbw=False)
    esa.vbw = min(max(1.0, max(wide, stop / 100) / 400), 10e6)
    first, second = (Laser(mode="cw", power_dbm=0, linewidth=wide / 2) for _ in "12")
    second.detuning = center
    Setup("beat") << first >> coupler.a1
    second >> coupler.a2
    coupler.b1 >> quiet() >> esa.inp
    sweeps = [read(esa, seed) for seed in range(3)]
    r, density = sweeps[0], np.mean([x.psd()[1] for x in sweeps], 0)
    f, light = r.bin_freq, INGAAS * 1e-3 * CORD**2 * HALF
    band = np.abs(f - center) < min(6 * wide, 0.38 * stop)
    power, shot = (2 * light) ** 2 / 2 * 50, 2 * Q * 2 * light * 50

    def lorentzian(f, height, half):
        folded = sum(1 / (half**2 + (f + s * center) ** 2) for s in (-1, 1))
        return height * power * half / math.pi * folded + shot

    # few averages pull a logarithm's mean down: the fit's height takes that up
    (_, half), _ = curve_fit(
        lambda f, height, half: np.log(lorentzian(f, height, half)),
        f[band],
        np.log(density[band]),
        p0=(1.0, wide / 2),
    )
    looks = 3 * r.records * wide / r.rbw
    yield relative("width", wide, 2 * half, 0.05, sigma=2 / math.sqrt(looks))
    want = lorentzian(f[band], 1.0, wide / 2).sum()
    yield relative("power", want, density[band].sum(), 0.05, sigma=1 / math.sqrt(looks))


@grid("analyzer.video", rbw_over_vbw=(0.3, 1.0, 3.0, 10.0, 100.0, 1000.0, 1e4))
def analyzer_video(rbw_over_vbw):
    """The video bandwidth on thermal noise: the trace scatters as one behind a one-pole
    video filter does, and its mean stays."""
    esa = analyzer(1e8, 1e6, points=101, detector="sample", auto_vbw=False)
    esa.vbw = max(1.0, 1e6 / rbw_over_vbw)
    Setup("video") << Photodiode(bandwidth=100e9) >> esa.inp
    sweeps = [read(esa, seed) for seed in range(6 if rbw_over_vbw >= 1000 else 60)]
    level = np.array([r.level[r.freq > 5e6] for r in sweeps])
    # independent readings that such a filter averages, after a Gaussian RBW filter
    n = max(1.0, (math.sqrt(2) * rbw_over_vbw + 2) / math.pi)
    want = 10 / math.log(10) * math.sqrt(polygamma(1, n))
    sigma = 1 / math.sqrt(level.size)
    yield relative("scatter", want, level.std(), 0.1, sigma=sigma)
    noise = dbm((4 * K_B * 300 / 50 + 2 * Q * DARK) * 50 * 1e6)
    seen, sigma = dbm(watts(level).mean()), 4.34 / math.sqrt(level.size * n / 2)
    yield absolute("mean", noise, seen, 0.2, "dB", sigma=sigma)


@grid("analyzer.traces", sweep_count=(1, 2, 10, 100, 1000))
def analyzer_traces(sweep_count):
    """The trace modes on noise: the average of n sweeps scatters √n less, its counter
    stops at the sweep count, and max hold never falls."""
    esa = analyzer(1e7, 1e4, points=501, detector="sample", trace="average")
    esa.sweep_count = sweep_count
    Setup("traces") << Photodiode(bandwidth=100e9) >> esa.inp
    sweeps = 3 * min(sweep_count, 100)
    for seed in range(sweeps):
        r = read(esa, seed)
    averaged = min(sweeps, 2 * sweep_count - 1)  # each new one weighs 1/count
    want = 10 / math.log(10) * math.sqrt(polygamma(1, averaged))
    level = r.level[r.freq > 1e5]
    yield relative("scatter", want, level.std(), 0.1, sigma=1 / math.sqrt(400))
    yield absolute("sweep counter", min(sweeps, sweep_count), r.sweeps, 0)
    esa.trace = "max hold"
    held = np.array([read(esa, seed).level for seed in range(10)])
    yield holds("max hold never falls", np.all(np.diff(held, axis=0) >= 0))


@grid(
    "analyzer.units",
    units=("dBm", "dBm/Hz", "dBc/Hz"),
    reference=(-200.0, -40.0, 0.0, 40.0),
    floor=(-200.0, -150.0, -60.0),
    attenuation=("auto", 0.0, 70.0),
)
def analyzer_units(units, reference, floor, attenuation):
    """Units, reference level and input attenuation: the noise floor that the attenuator
    raises, auto attenuation's choice for the mixer's −10 dBm, and the units' offsets.
    """
    laser = Laser(mode="sine", rep_rate=3e6, mod_depth=0.5, power_dbm=0.0, linewidth=0)
    esa = SpectrumAnalyzer(stop_freq=1e7, rbw=1e4, auto_vbw=False, vbw=1e3)
    Setup("units") << laser >> quiet(1e9) >> esa.inp
    read(esa)  # its DC is what dBc/Hz refers to
    esa.set(units=units, ref_level=reference, noise_floor=floor, detector="rms")
    esa.auto_attenuation = attenuation == "auto"
    if attenuation != "auto":
        esa.attenuation = attenuation
    current = INGAAS * 1e-3 * CORD
    dc = dbm(current**2 * 50)
    offset = {"dBm": 0.0, "dBm/Hz": -40.0, "dBc/Hz": -40.0 - dc}[units]
    steps = math.ceil(round((reference - offset + 10) / 10, 9))
    used = 10.0 * min(max(steps, 0), 7) if attenuation == "auto" else attenuation
    r = read(esa, 2)
    yield absolute("attenuation", used, r.attenuation, 0, "dB")
    yield absolute("units' offset", offset, r.offset, 0.05, "dB")
    f, density = r.psd()
    band = (f > 4e6) & (f < 9.9e6)
    want = dbm(watts(floor + used) + 2 * Q * current * 50)
    sigma = 4.34 / math.sqrt(r.records * 590 / 1.5)
    yield absolute("floor", want, dbm(density[band].mean()), 0.2, "dB", sigma=sigma)


@grid(
    "analyzer.impedance",
    source=("photodiode", "balanced detector", "AWG"),
    impedance=(1.0, 50.0, 75.0, 1e3, 1e6),
)
def analyzer_impedance(source, impedance):
    """The input impedance: a photodiode drives it with a current, an AWG with a
    voltage, a balanced detector through its 50 Ω."""
    esa, setup = analyzer(1e7, 1e4, input_impedance=impedance), Setup("impedance")
    if source == "AWG":
        setup << ArbitraryWaveformGenerator(ch1_freq=3e6, ch1_vpp=2.0).ch1 >> esa.inp
        want = 0.5 / impedance
    else:
        laser = Laser(mode="sine", rep_rate=3e6, mod_depth=0.5, linewidth=0.0)
        laser.power_dbm = -20.0
        current = INGAAS * 1e-5 * CORD * 0.5
        if source == "photodiode":
            setup << laser >> quiet(1e9) >> esa.inp
            want = (current * gain(3e6, poles(1e9))) ** 2 / 2 * impedance
        else:
            bpd = BalancedPhotodetector(gain=1e4)
            setup << laser >> bpd.inp_plus
            bpd.rf >> esa.inp
            volts = 1e4 * current * gain(3e6, poles(30e6))
            want = (volts * impedance / (impedance + 50)) ** 2 / 2 / impedance
    yield absolute("tone", dbm(want), read(esa).peak[1], 0.3, "dB")


@grid(
    "analyzer.display",
    span=((0.0, 1e8), (9e7, 1e8), (0.999e8, 1e8), (1e8 - 0.1, 1e8), (5e7, 1e6)),
    rbw=(1e3, 1e5, 1e7),
    points=(101, 1001, 10001),
    detector=("peak", "rms", "sample"),
)
def analyzer_display(span, rbw, points, detector):
    """The display from wide to next to no span, also with the start above the stop: an
    even axis, finite levels, and the peak detector never loses a tone."""
    start, stop = span
    f = start + 0.43 * (stop - start) if start < stop else stop / 2
    esa = analyzer(stop, rbw, start_freq=start, points=points, detector=detector)
    Setup("display") << ArbitraryWaveformGenerator(ch1_freq=f).ch1 >> esa.inp
    r = read(esa)
    fine = r.freq.size == points and np.isfinite(r.level).all()
    yield holds("even axis, finite", fine and np.all(np.diff(r.freq) > 0))
    if detector == "peak" and start < stop and f > 3 * r.rbw:
        here = np.abs(r.freq - f) <= max(1.5 * r.rbw, r.freq[1] - r.freq[0])
        yield absolute("tone", dbm(0.01), r.level[here].max(), 0.3, "dB")


@grid(
    "analyzer.rbw",
    stop=(1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 5e10),
    rbw=(1.0, 10.0, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7),
)
def analyzer_rbw(stop, rbw):
    """The RBW it says it uses: the one set, within what 16 to 4 million samples at
    2.56 times the stop frequency resolve with a Hann window."""
    esa = SpectrumAnalyzer(stop_freq=stop, rbw=rbw)
    used = min(max(rbw, 1.5 * 2.56 * stop / 4e6), 1.5 * 2.56 * stop / 16)
    yield relative("RBW used", used, esa.record()[3], 0.05)


@grid("analyzer.largest", sweep=("widest", "finest", "most points"))
def analyzer_largest(sweep):
    """The sweeps with the most samples come to an end, with a level at every point."""
    stop, rbw, vbw = {
        "widest": (5e10, 1e7, 1.0),
        "finest": (5e10, 1.0, 1.0),
        "most points": (1e6, 1.0, 1.0),
    }[sweep]
    esa = SpectrumAnalyzer(stop_freq=stop, rbw=rbw, auto_vbw=False, vbw=vbw)
    Setup("largest") << ArbitraryWaveformGenerator(ch1_freq=300.0).ch1 >> esa.inp
    yield holds("finite levels", np.isfinite(read(esa).level).all())


# ---- time tagger ---------------------------------------------------------------------
@grid(
    "tagger.rate",
    source=("light", "dark counts"),
    clicks=(1.0, 1e3, 1e5, 1e6, 1e7, 1e9),
    dead=(0.0, 22e-9, 10e-6, 10e-3),
    bins=(20e-12, 1e-9, 1e-7, 1e-6, 1e-4, 1e-3),
)
def tagger_rate(source, clicks, dead, bins):
    """Steady light and dark counts in bins of any width: the count rate against that of
    a detector with a dead time."""
    if clicks < 1e3 if source == "light" else clicks > 1e7:
        return  # the laser and the dark-count rate do not go there
    cnt = PhotonCounter(slots=1_000_000, bin_rate=1 / bins)
    if source == "light":
        lit(clicks, dead_time=dead) >> cnt.ch1
    else:
        spd = SinglePhotonDetector(efficiency=0, dark_count_rate=clicks, dead_time=dead)
        Setup("dark") << spd >> cnt.ch1
    r = read(cnt)
    want = counted(clicks, dead) * r.duration
    if want < 30:
        fair = abs(r.counts["ch1"] - want) < SIGMAS * math.sqrt(want) + 5
        yield holds("few clicks, about as many", fair)
    else:
        sigma = 1 / (1 + clicks * dead) / math.sqrt(want)
        yield relative("counts", want, r.counts["ch1"], 0.01, sigma=sigma)


@grid(
    "tagger.pulses",
    photons=(1e-6, 1e-3, 0.1, 1.0, 100.0, 1e4),
    efficiency=(0.01, 0.25, 1.0),
    rate=(1e3, 1e7, 1e10),
    dead=(0.0, 22e-9, 10e-6),
)
def tagger_pulses(photons, efficiency, rate, dead):
    """Weak pulses, one bin each: clicks per pulse against 1 − e^(−ημ), with the dead
    time in whole pulses."""
    power = dbm(photons * HV * rate / CORD**2) + 60.6
    if not -90 <= power <= 20:
        return
    laser = Laser(rep_rate=rate, pulse_width=min(1e-9, 0.2 / rate), power_dbm=power)
    spd = clicker(efficiency, dead_time=dead)
    cnt = PhotonCounter(slots=300_000)
    Setup("pulses") << laser >> Attenuator(attenuation_db=60.0) >> spd >> cnt.ch1
    p = -math.expm1(-efficiency * photons)
    blind = max(1, math.ceil(dead * rate - 1e-9))
    want = cnt.slots / (blind - 1 + 1 / p)
    seen = read(cnt).counts["ch1"]
    if want < 30:
        fair = abs(seen - want) < SIGMAS * math.sqrt(want) + 5
        yield holds("few clicks, about as many", fair)
    else:
        sigma = math.sqrt((1 - p) / want) * want / cnt.slots / p
        yield relative("clicks", want, seen, 0.005 + 1.5 / want, sigma=sigma)


@grid("tagger.off_rate", of_laser=(0.1, 0.5, 0.999, 1.001, 3.3, 100.0))
def tagger_off_rate(of_laser):
    """Bins at another rate than the laser's lose none of its light."""
    laser = Laser(rep_rate=1e7, pulse_width=1e-9)
    laser.power_dbm = dbm(0.1 * HV * 1e7 / CORD**2) + 60.6
    spd = clicker(0.25)
    cnt = PhotonCounter(slots=1_000_000, bin_rate=of_laser * 1e7)
    Setup("off rate") << laser >> Attenuator(attenuation_db=60.0) >> spd >> cnt.ch1
    r = read(cnt)
    want = 0.1 * 0.25 * 1e7 * r.duration
    seen = r.counts["ch1"]
    yield relative("counts", want, seen, 0.02, sigma=1 / math.sqrt(want))


@grid(
    "tagger.stamps",
    jitter=(0.0, 1e-12, 50e-12, 1e-9, 1e-6),
    bins=(1e-9, 1e-7),
    sub_bins=(1, 4, 256),
)
def tagger_stamps(jitter, bins, sub_bins):
    """Time stamps of steady light: they spread over the bin when it has sub-bins, and
    by the detector's jitter, and events come in order."""
    cnt = PhotonCounter(slots=20_000, bin_rate=1 / bins, oversample=sub_bins)
    lit(0.1 / bins, timing_jitter=jitter) >> cnt.ch1
    r = read(cnt)
    late = r.timestamps("ch1") - np.flatnonzero(r.clicks["ch1"]) / r.rate
    want = math.hypot(jitter / FWHM, bins / math.sqrt(12) if sub_bins > 1 else 0)
    sigma = want / math.sqrt(2 * late.size)
    yield absolute("spread", want, late.std(), 0.03 * want + 1e-15, "s", sigma=sigma)
    yield holds("events in order", np.all(np.diff(r.events()["t"]) >= 0))


@grid(
    "tagger.histogram",
    pulse=(10e-12, 100e-12, 1e-9, 10e-9),
    rate=(1e6, 1e8, 1e10),
    sub_bins=(1, 16, 256),
)
def tagger_histogram(pulse, rate, sub_bins):
    """Time stamps of weak pulses: with sub-bins they show the pulse, its width and its
    center; without, all sit at the bin's center."""
    if pulse > 0.45 / rate:
        return
    laser = Laser(rep_rate=rate, pulse_width=pulse)
    laser.power_dbm = max(dbm(0.05 * HV * rate / CORD**2) + 60.6, -90.0)
    spd = clicker()
    cnt = PhotonCounter(slots=20_000 if sub_bins == 256 else 100_000)
    cnt.oversample = sub_bins
    Setup("histogram") << laser >> Attenuator(attenuation_db=60.0) >> spd >> cnt.ch1
    r = read(cnt)
    late = r.timestamps("ch1") - np.flatnonzero(r.clicks["ch1"]) / rate
    step, sigma = 1 / rate / sub_bins, pulse / FWHM
    if sub_bins == 1:
        yield absolute("farthest from the center", 0, np.abs(late).max(), 1e-15, "s")
    elif step < 2 * sigma:
        # sorting the light into sub-bins and drawing a place in one: step²/12 each
        want, n = math.hypot(sigma, step / math.sqrt(6)), late.size
        yield relative("width", want, late.std(), 0.04, sigma=1 / math.sqrt(2 * n))
        yield absolute("center", 0, late.mean(), 0.03 * pulse, "s", want / math.sqrt(n))


@grid(
    "tagger.alignment",
    fiber=(1.0, 1e3, 1e5, 5e5),
    rate=(1e3, 1e6, 1e9, 1e10),
    channel_delay=(0.0, 0.25, -7.0, 1e3),
)
def tagger_alignment(fiber, rate, channel_delay):
    """An AWG's pattern on the pulses, then a fiber: every click falls in the bin of a
    bright symbol, at its center, and moves with the channel's delay."""
    if abs(channel_delay / rate) > 1e-3:
        return
    bright = np.random.default_rng(9).random(1000) < 0.5
    laser = Laser(rep_rate=rate, pulse_width=30e-12, linewidth=0.0)
    im, fg = IntensityModulator(extinction_db=80.0), ArbitraryWaveformGenerator()
    spd = clicker()
    voa = Attenuator(attenuation_db=max(0.0, 60 - 0.19e-3 * fiber))
    cnt = PhotonCounter(slots=20_000, ch1_delay=channel_delay / rate)
    link = 0.19e-3 * fiber + voa.attenuation_db + 7
    laser.power_dbm = np.clip(dbm(HV * rate) + link, -90, 20)
    Setup("alignment") << laser >> im >> FiberSpool(length=fiber) >> voa >> spd
    spd >> cnt.ch1
    fg.ch1 >> im.rf
    fg.set_pattern("ch1", im.voltage_for(np.where(bright, 1.0, 0.0)), rate=rate)
    r = read(cnt)
    k = np.flatnonzero(r.clicks["ch1"])
    note = f"{k.size} clicks"
    yield holds("clicks come from bright symbols", bright[k % 1000].all(), note)
    late = np.abs(r.timestamps("ch1") - k / rate).max() if k.size else math.nan
    yield absolute("farthest from the center", 0, late, 1e-12, "s", note=note)


@grid("tagger.chunks", chunk=(1_000, 10_000, 1_000_000), dead=(22e-9, 10e-6, 10e-3))
def tagger_chunks(chunk, dead):
    """However the record is cut, into chunks and into two runs, the rate is the same
    and no two clicks come within the dead time."""
    cnt = PhotonCounter(slots=1_000_000, bin_rate=1e8, chunk=chunk)
    lit(1e6, dead_time=dead) >> cnt.ch1
    runs = [read(cnt, seed) for seed in range(2)]
    k = np.concatenate([np.flatnonzero(r.clicks["ch1"]) + r.start for r in runs])
    p, blind = -math.expm1(-0.01), math.ceil(dead * 1e8 - 1e-9)
    want = 2e6 / (blind - 1 + 1 / p)
    sigma = 1 / p / (blind - 1 + 1 / p) / math.sqrt(want)
    yield relative("clicks", want, k.size, 0.005 + 2 / want, sigma=sigma)
    yield holds("none within the dead time", np.all(np.diff(k) >= blind))


@grid("tagger.long_run", first_bin=(0, 10**9, 10**12, 10**14))
def tagger_long_run(first_bin):
    """Up to a day into a run of 1 ns bins, time stamps keep their picoseconds."""
    cnt = PhotonCounter(slots=100_000, bin_rate=1e9)
    lit(1e8, timing_jitter=50e-12) >> cnt.ch1
    cnt.setup.seed = 1
    r = cnt.acquire(trace(cnt.setup), np.random.default_rng(1), at=first_bin / 1e9)
    stamps = r.timestamps("ch1")
    true = np.flatnonzero(r.clicks["ch1"]) / 1e9 + r.fine["ch1"]
    error = np.abs(stamps - stamps[0] - (true - true[0])).max()
    yield absolute("rounding", 0, error, 1e-12, "s")


@grid(
    "tagger.overlap",
    apart=(0.0, 15e-12, 30e-12, 60e-12, 300e-12),
    sub_bins=(1, 8, 128),
)
def tagger_overlap(apart, sub_bins):
    """30 ps pulses that meet ``apart`` in one bin of 1 ns: they interfere only as far
    as they overlap."""
    laser = Laser(rep_rate=1e9, pulse_width=30e-12, linewidth=0.0, power_dbm=-65.0)
    spd = clicker()
    cnt = PhotonCounter(slots=5_000, oversample=sub_bins)
    arm = interferometer(laser, spd)
    spd >> cnt.ch1

    def photons():  # what the share of bins that click says
        return -math.log1p(-min(read(cnt).counts["ch1"] / cnt.slots, 1 - 1e-6))

    want = math.exp(-((apart * FWHM / 30e-12) ** 2) / 8)
    seen = abs(fringe(arm, apart, photons))
    yield absolute("visibility", want, seen, 0.03, sigma=0.015)


@grid("tagger.coincidences", first=(1e3, 1e7), second=(1e3, 1e5, 1e7))
def tagger_coincidences(first, second):
    """Two detectors in the dark, on channels 1 and 4, click in one bin by chance."""
    cnt = PhotonCounter(slots=5_000_000, bin_rate=1e8)
    setup = Setup("coincidences") << cnt
    for name, rate, ch in (("A", first, cnt.ch1), ("B", second, cnt.ch4)):
        spd = SinglePhotonDetector(name, efficiency=0.0, dead_time=0.0)
        spd.dark_count_rate = rate
        spd >> ch
    want = cnt.slots * math.expm1(-first / 1e8) * math.expm1(-second / 1e8)
    seen, sigma = read(cnt).coincidences("ch1", "ch4"), math.sqrt(want)
    yield absolute("coincidences", want, seen, 0.01 * want + 1, sigma=sigma)


# ---- generators ----------------------------------------------------------------------
def wave(shape: str, cycles, duty: float):
    """One of an AWG's shapes, between −1 and 1, at ``cycles``."""
    x = cycles + (duty / 2 if shape == "pulse" else 0)
    x = x - np.floor(x)
    return {
        "dc": 0 * x,
        "sine": np.sin(2 * np.pi * x),
        "square": np.where(x < duty, 1.0, -1.0),
        "pulse": np.where(x < duty, 1.0, -1.0),
        "triangle": 1 - 4 * np.abs(x - 0.5),
        "ramp": 2 * x - 1,
    }[shape]


@grid(
    "awg.shapes",
    shape=("dc", "sine", "square", "pulse", "triangle", "ramp"),
    rate=(1e-6, 1.0, 1e6, 1e9, 5e10),
    duty=(0.01, 0.5, 0.99),
    phase=(0.0, 90.0, -360.0),
    vpp=(0.0, 2.0, 20.0),
)
def awg_shapes(shape, rate, duty, phase, vpp):
    """Every shape, up to ten million periods after the start: the voltage against the
    shape's formula."""
    fg = ArbitraryWaveformGenerator(
        ch1_shape=shape,
        ch1_freq=rate,
        ch1_duty=duty,
        ch1_phase=phase,
        ch1_vpp=vpp,
        ch1_offset=-10.0,
    )
    cycles = np.random.default_rng(3).uniform(0, 1e7, 4000)
    want = -10 + vpp / 2 * wave(shape, cycles + phase / 360, duty)
    wrong = np.abs(fg.voltage("ch1", cycles / rate) - want) > 1e-3 * max(vpp, 1e-3)
    # a sample next to a step may land on either side of it
    yield absolute("share of samples off", 0, wrong.mean(), 2e-3)


@grid(
    "awg.patterns",
    symbols=(1, 2, 1_000, 1_000_000),
    rate=(1.0, 1e6, 5e10),
    delay=(0.0, 1e-3, -1e-3),
)
def awg_patterns(symbols, rate, delay):
    """Loaded patterns: symbol k is on around k / rate, moved by the channel's delay."""
    rng = np.random.default_rng(symbols)
    volts, fg = rng.uniform(-3, 5, symbols), ArbitraryWaveformGenerator()
    fg.set_pattern("ch1", volts, rate=rate).set(ch1_delay=delay)
    k = rng.integers(0, 10**7, 3000)
    seen = fg.voltage("ch1", (k + 0.3) / rate + delay)
    error = np.abs(seen - volts[k % symbols]).max()
    yield absolute("largest error", 0, error, 1e-6, "V")


@grid(
    "awg.rise_time",
    shape=("square", "pulse", "pattern"),
    rate=(1e3, 1e9),
    of_period=(0.0, 0.01, 0.1, 0.5, 1, 3, 5, 10, 20, 50),
)
def awg_rise_time(shape, rate, of_period):
    """A square wave of ±1 V with a rise time up to 50 periods: its top, by its Fourier
    series behind a Gaussian filter, and the 10–90 % time of an edge."""
    rise, fg = of_period / rate, ArbitraryWaveformGenerator()
    if rise > 1e-3:
        return
    if shape == "pattern":
        fg.set_pattern("ch1", [-1.0, 1.0], rate=2 * rate)
    else:
        fg.set(ch1_shape=shape, ch1_freq=rate, ch1_vpp=2.0)
    fg.rise_time = rise
    t = np.linspace(0, 2, 20_001) / rate
    v, n = fg.voltage("ch1", t), np.arange(1, 400, 2)
    smear = np.exp(-2 * (math.pi * n * of_period / RISE) ** 2)
    top = 4 / math.pi * np.sum(np.sin(n * np.pi / 2) / n * smear) if rise else 1.0
    yield absolute("top", top, v.max(), 0.01, "V")
    if 0 < of_period <= 0.1:
        rises = np.flatnonzero((v[1:] >= 0) & (v[:-1] < 0))
        k = rises[np.argmin(np.abs(rises - 10_000))]
        around = slice(max(k - 2_000, 0), k + 2_000)
        seen = np.ptp(np.interp((-0.8, 0.8), v[around], t[around]))
        yield relative("rise time", rise, seen, 0.02)


@grid(
    "awg.jitter",
    shape=("square", "pulse", "pattern"),
    of_width=(0.001, 0.01, 0.05, 0.1, 0.2, 0.3, 0.5, 3.0),
)
def awg_jitter(shape, of_width):
    """Edges of a ±1 V output that jitter by a share of the pulse width: how far they
    spread, and that the output never leaves its two levels."""
    rate, duty = 1e9, {"square": 0.5, "pulse": 0.1, "pattern": 1.0}[shape]
    fg = ArbitraryWaveformGenerator("FG", jitter=of_width * duty / rate, ch1_vpp=2.0)
    Setup("jitter", seed=1).add(fg)
    if shape == "pattern":
        bits = np.random.default_rng(1).random(64) < 0.5
        fg.set_pattern("ch1", np.where(bits, 1.0, -1.0), rate=rate)
    else:
        fg.set(ch1_shape=shape, ch1_freq=rate, ch1_duty=duty)
    v = fg.voltage("ch1", np.random.default_rng(2).uniform(0, 20_000 / rate, 200_000))
    yield absolute("highest |V|", 1, np.abs(v).max(), 1e-9, "V")
    if shape == "square" and of_width <= 0.1:
        near = np.linspace(-0.24, 0.24, 2_001)
        v = fg.voltage("ch1", (np.arange(1, 1_001)[:, None] + near) / rate)
        edges = near[np.argmax(v > 0, axis=1)] / duty
        sigma = 1 / math.sqrt(2 * edges.size)
        yield relative("spread", of_width, edges.std(), 0.04, sigma=sigma)


@grid("supply.voltage", volts=(-30.0, -1e-3, 0.0, 1e-3, 30.0), bits=(0, 8, 16))
def supply_voltage(volts, bits):
    """A DC supply: a flat line at its voltage on the scope, from 1 ps to 10 s per
    division, and only the instrument's floor on the analyzer."""
    psu, esa = DCPowerSupply(ch1_voltage=volts, ch2_voltage=volts), SpectrumAnalyzer()
    osc = Oscilloscope(trigger="free", adc_bits=bits, ch1_scale=10.0, ch1_offset=0.0)
    setup = Setup("supply")
    setup << psu.ch1 >> osc.ch1
    psu.ch2 >> esa.inp
    step = 80 / (2**bits - 1) if bits else 0.0
    for timebase in (1e-12, 1e-6, 10.0):
        osc.timebase = timebase
        y = read(osc)["ch1"].data
        yield holds("flat", np.ptp(y) < 1e-9)
        yield absolute("level", volts, y.mean(), 0.51 * step + 1e-9, "V")
    density = read(esa).psd()[1][20:].mean()  # 10 dB attenuation above its −150
    yield absolute("floor", -140, dbm(density), 0.2, "dB", sigma=4.34 / math.sqrt(300))


# ---- power meter ---------------------------------------------------------------------
HEAD = (
    (800, 900, 1000, 1100, 1200, 1300, 1400, 1550, 1600, 1650, 1700),
    (0.00, 0.25, 0.55, 0.70, 0.80, 0.90, 0.93, 0.95, 0.90, 0.60, 0.15),
)
"""The InGaAs head's responsivity [A/W] against the wavelength [nm]."""


def head(wavelength: float) -> float:
    return float(np.interp(wavelength * 1e9, *HEAD, left=0.0, right=0.0))


FIBER = (
    (600, 635, 700, 850, 1000, 1310, 1383, 1450, 1550, 1625, 1700),
    (9.0, 8.0, 5.0, 2.2, 0.8, 0.33, 0.35, 0.25, 0.19, 0.21, 0.30),
)
"""SMF-28's attenuation [dB/km] against the wavelength [nm]."""


@grid(
    "meter.wavelength",
    wavelength=(400e-9, 800e-9, 850e-9, 1310e-9, 1550e-9, 1700e-9),
    calibration=(800e-9, 850e-9, 1550e-9, 1700e-9),
    power=(-90.0, -30.0, 20.0),
)
def meter_wavelength(wavelength, calibration, power):
    """The reading at every wavelength and calibration: the light in the cord, times the
    head's responsivity over that at the calibration wavelength."""
    meter = PowerMeter(cal_wavelength=calibration)
    Setup("meter") << cw(power, wavelength=wavelength) >> meter
    cord = 10 ** -((0.6 + np.interp(wavelength * 1e9, *FIBER) * 1e-3) / 10)
    light, seen = watts(power) * cord, read(meter).power
    if wavelength == calibration:  # what a calibration is for
        yield relative("reading", light, seen, 1e-3)
    elif head(calibration):
        want = light * head(wavelength) / head(calibration)
        yield absolute("reading", want, seen, 1e-3 * want, "W")


@grid(
    "meter.interference",
    mode=("cw", "pulsed", "pulsed, random phase", "sine", "ook"),
    pulse=(10e-12, 120e-12, 440e-12),
    arms=(0.0, 0.05, 0.25, 0.5, 0.75, 1.0, 1.5),
    linewidth=(0.0, 1e8),
    detuning=(0.0, 1.3e9),
)
def meter_interference(mode, pulse, arms, linewidth, detuning):
    """An interferometer whose arms are up to 1.5 periods of 1 ns apart: the visibility
    against the overlap of the light with itself, and where a detuning puts the fringe.
    """
    if mode in ("cw", "sine", "ook") and pulse != 10e-12:
        return
    laser = Laser(mode=mode.partition(",")[0], rep_rate=1e9, pulse_width=pulse)
    laser.set(power_dbm=0.0, linewidth=linewidth, mod_depth=1.0, duty=0.3)
    laser.phase_randomized = "random" in mode
    meter, delay = PowerMeter(), arms * 1e-9
    arm = interferometer(laser, meter)
    still = fringe(arm, delay, lambda: read(meter).power)
    laser.detuning = detuning
    seen = fringe(arm, delay, lambda: read(meter).power)
    want = overlap(mode, 1e-9, pulse, 0.3, delay)
    want *= math.exp(-math.pi * linewidth * delay)
    yield absolute("visibility", want, abs(seen), 0.02)
    if detuning and want > 0.05:
        turned = np.angle(seen / still * np.exp(-2j * math.pi * detuning * delay))
        yield absolute("fringe's turn by the detuning", 0, turned, 0.05, "rad")


@grid(
    "meter.light",
    mode=("cw", "pulsed", "pulsed, random phase", "sine", "ook"),
    pulse=(10e-12, 440e-12),
    arms=(0.07, 0.5, 2.4),
    detuning=(0.0, -23.7e9),
)
def meter_light(mode, pulse, arms, detuning):
    """The meter on one output of an interferometer, a photodiode on the other: the
    simulated light, averaged, shows the opposite fringe."""
    if mode in ("cw", "sine", "ook") and pulse != 10e-12:
        return
    f = uneven(1e9)
    laser = Laser(mode=mode.partition(",")[0], rep_rate=f, pulse_width=pulse)
    laser.set(power_dbm=0, linewidth=0, mod_depth=1.0, duty=0.3, detuning=detuning)
    laser.phase_randomized = "random" in mode
    meter, pd = PowerMeter(), quiet()
    osc = Oscilloscope(bandwidth=50e9, sample_rate=50e9, timebase=5e-9, trigger="free")
    arm = interferometer(laser, meter, pd)
    pd >> osc.ch1
    steady = fringe(arm, arms / f, lambda: read(meter).power)
    moving = fringe(arm, arms / f, lambda: read(osc)["ch1"].meas["mean"])
    # 50 periods average the random phases of overlapping neighbors only so far
    sigma = 0.02 if "random" in mode and pulse > 1e-10 else 0.0
    yield absolute("sum of the two fringes", 0, abs(steady + moving), 0.06, "", sigma)


@grid(
    "meter.driven",
    mode=("cw", "pulsed", "pulsed, random phase", "sine", "ook"),
    pulse=(10e-12, 440e-12),
    drive=(150.0, 1e6, 1e9, 33.3e9),
    average=((1e-4, 1e-10), (1e-4, 5e-5), (0.1, 1e-6), (100.0, 5e-5)),
    extinction=(10.0, 80.0),
)
def meter_driven(mode, pulse, drive, average, extinction):
    """Light behind a modulator that a sine opens and shuts, with the bench's averaging
    time and time bin at the ends of their ranges: half of the light, by the error that
    the reading claims. What is slower than the averaging time shows as it is now."""
    time, bin_ = average
    if mode in ("cw", "sine", "ook") and pulse != 10e-12 or drive * time < 10:
        return
    laser = Laser(mode=mode.partition(",")[0], rep_rate=1e9, pulse_width=pulse)
    laser.set(power_dbm=0.0, linewidth=0.0, mod_depth=1.0, duty=0.3)
    laser.phase_randomized = "random" in mode
    im = IntensityModulator(v_pi=4.0, extinction_db=extinction, insertion_loss_db=0.0)
    fg, meter = ArbitraryWaveformGenerator(), PowerMeter()
    bench = Setup("driven", seed=1)
    bench << laser >> im >> meter
    fg.set(ch1_shape="sine", ch1_freq=drive, ch1_vpp=4.0, ch1_offset=2.0)
    fg.ch1 >> im.rf
    bench.averaging_time, bench.time_bin = time, bin_
    half = 0.5  # at quadrature, for any extinction
    if mode in ("sine", "ook") and drive == laser.rep_rate:  # it keeps step with these
        cycle = 2 * math.pi * (np.arange(3000) + 0.5) / 3000
        own = 1 + np.sin(cycle) if mode == "sine" else (cycle < 0.6 * math.pi) / 0.3
        contrast = math.tanh(extinction / 20 * math.log(10))
        half -= contrast / 2 * np.mean(own * np.sin(math.pi / 2 * np.sin(cycle)))
    light = 1e-3 * 10 ** -(2 * 0.6002 / 10)  # behind two cords
    reading = read(meter).power
    yield absolute("reading", light * half, reading, 1e-4 * light, "W", reading.error)
    if time / bin_ > 2:
        yield at_most("claimed error", 0.1 * light, reading.error, "W")


# ---- room ----------------------------------------------------------------------------
@grid(
    "room.fiber",
    fiber=(1.0, 100.0, 1e4, 5e5),
    warming=(1e-6, 1e-3, 1.0, 37.0, -43.0),
)
def room_fiber(fiber, warming):
    """A spool that warms: delay and phase against 37.4 fs/(m·K)."""
    spool, meter = FiberSpool(length=fiber), PowerMeter()
    room = RoomTemperatureController()
    setup = Setup("room")
    setup << cw() >> spool >> meter
    setup << room

    def direct():
        return next(p for p in trace(setup).paths[meter] if not p.reflections)

    before = direct()
    room.setpoint += warming
    after, want = direct(), 37.4e-15 * (fiber + 2) * warming  # 2 m of cords
    rounding = 4 * np.spacing(after.delay)
    allowed = 1e-3 * abs(want) + rounding
    yield absolute("delay", want, after.delay - before.delay, allowed, "s")
    turned = after.amp / before.amp * np.exp(2j * math.pi * C / WAVELENGTH * want)
    yield absolute("phase", 0, np.angle(turned), 0.02, "rad")


@grid(
    "room.mod_in",
    setpoint=(-20.0, 23.0, 60.0),
    room_gain=(-100.0, -1.0, 0.0, 0.01, 100.0),
    volts=(-30.0, -0.1, 0.0, 0.1, 30.0),
)
def room_mod_in(setpoint, room_gain, volts):
    """The setpoint and MOD IN together, within the −20 to 60 °C a room can reach."""
    room = RoomTemperatureController(setpoint=setpoint, gain=room_gain)
    Setup("room") << DCPowerSupply(ch1_voltage=volts).ch1 >> room.mod
    want = min(max(setpoint + room_gain * volts, -20.0), 60.0)
    yield absolute("temperature", want, room.temperature, 1e-9, "°C")


@grid("room.time_lapse", time_lapse=(1.0, 1e3, 1e9), clock=(0.0, 123.456, 1e5))
def room_time_lapse(time_lapse, clock):
    """A 1 mHz ramp on MOD IN, run faster than the lab's clock."""
    fg = ArbitraryWaveformGenerator(ch1_shape="ramp", ch1_freq=1e-3, ch1_vpp=2.0)
    room = RoomTemperatureController(gain=5.0, time_lapse=time_lapse)
    setup = Setup("room")
    setup << fg.ch1 >> room.mod
    setup.clock = clock
    want = 23 + 5 * wave("ramp", np.array(time_lapse * clock * 1e-3), 0.5)
    yield absolute("temperature", want, room.temperature, 1e-3, "°C")


@grid("room.moving", rate=(0.01, 1.0, 1e3, 1e5), amplitude=(1e-3, 0.05, 1.0))
def room_moving(rate, amplitude):
    """A room that an AWG swings, and 2 m more fiber in one arm of an interferometer:
    the trace is the cosine of the phase that the temperature gives."""
    room = RoomTemperatureController(gain=amplitude)
    first, second, pd = Coupler("C1"), Coupler("C2"), quiet()
    osc = Oscilloscope(timebase=min(0.2 / rate, 10.0), max_points=5_000)
    osc.trigger, setup = "free", Setup("room")
    setup << cw() >> first.a1
    first.b1 >> FiberSpool(length=1.0, splice_loss_db=0.0) >> second.a1
    first.b2 >> second.a2
    second.b1 >> pd >> osc.ch1
    setup << ArbitraryWaveformGenerator(ch1_freq=rate, ch1_vpp=2.0).ch1 >> room.mod
    setup.clock = 12.345
    r = read(osc)
    y, t = r["ch1"].data, r.t - r.t[0] + setup.clock
    warming = amplitude * np.sin(2 * np.pi * rate * t)
    phase = 2 * np.pi * C / WAVELENGTH * 37.4e-15 * 2 * warming
    waves = np.column_stack((np.ones(t.size), np.cos(phase), np.sin(phase)))
    fit = waves @ np.linalg.lstsq(waves, y, rcond=None)[0]
    error = np.std(y - fit) / y.mean()
    yield absolute("trace off the cosine, rms / mean", 0, error, 0.03)


# ---- laser ---------------------------------------------------------------------------
@grid(
    "laser.energy",
    mode=("cw", "pulsed", "sine", "ook"),
    rate=(1.0, 1e3, 1e7, 1e10),
    pulse=(10e-12, 1e-9, 1e-3),
    bins=(1e-12, 1e-10, 1e-7, 1e-3),
)
def laser_energy(mode, rate, pulse, bins):
    """The light on bins from far shorter to far longer than its pulses: 20 000 of them
    hold what one bin of their length does, the average power's worth to a period's."""
    if mode != "pulsed" and pulse != 1e-9:
        return
    laser = Laser(mode=mode, rep_rate=rate, pulse_width=pulse, power_dbm=0.0)
    laser.set(duty=0.01, mod_depth=1.0)
    start, whole = 1e-3 + np.arange(20_000) * bins, 20_000 * bins
    energy = np.sum(laser.envelope(start, bins) ** 2) * bins
    one = laser.envelope(start[:1], whole)[0] ** 2 * whole
    period = 1e-3 / rate
    yield absolute("fine bins", one, energy, 1e-3 * one + 0.01 * period, "J")
    yield absolute("one bin", 1e-3 * whole, one, 1.01 * period, "J")


@grid(
    "laser.width",
    pulse=(10e-12, 100e-12, 1e-9, 5e-9, 1e-6),
    rate=(1e3, 1e7, 1e9, 1e10),
)
def laser_width(pulse, rate):
    """The pulse width set is the width that comes out."""
    laser = Laser(pulse_width=pulse, rep_rate=rate, power_dbm=0.0)
    t = np.linspace(-1, 1, 200_001) * min(0.5 / rate, 5 * pulse)
    y = laser.envelope(t, t[1] - t[0]) ** 2
    above = np.flatnonzero(y >= y.max() / 2)
    yield relative("width at half maximum", pulse, np.ptp(t[above]), 0.05)


@grid(
    "laser.rin",
    rin=(-199.0, -160.0, -140.0, -120.0, -110.0, -100.0, -90.0, -80.0),
    bandwidth=(1e6, 1e8, 1e9, 1e10),
)
def laser_rin(rin, bandwidth):
    """Intensity noise: its density on the analyzer, with the shot noise, and the mean
    current on the scope, which noise does not move."""
    density, current = 10 ** (rin / 10), INGAAS * 1e-3 * CORD
    esa = analyzer(bandwidth, bandwidth / 200, detector="rms")
    osc = Oscilloscope(bandwidth=bandwidth, timebase=1000 / bandwidth, trigger="free")
    for instrument, port in ((esa, "inp"), (osc, "ch1")):
        laser = cw(rin_db_hz=rin)
        Setup("rin") << laser >> quiet() >> instrument.ports[port]
    sweeps = [read(esa, seed).psd() for seed in range(6)]
    f, seen = sweeps[0][0], np.mean([s for _, s in sweeps], 0)
    band = (f > 0.1 * bandwidth) & (f < 0.95 * bandwidth)
    want = 10 * math.log10(density + 2 * Q / current)
    level = 10 * math.log10(seen[band].mean() / (current**2 * 50))
    sigma = 4.34 / math.sqrt(6 * 0.85 * 200 / 1.5)
    yield absolute("density", want, level, 0.3, "dB", sigma=sigma)
    y = np.array([read(osc, seed)["ch1"].data for seed in range(4)])
    noise = math.sqrt(density * noise_bandwidth(poles(100e9, bandwidth)))
    yield relative("mean", current, y.mean(), 0.01, sigma=noise / math.sqrt(y.size / 2))


def weights(look) -> np.ndarray:
    """What the values of ``look()`` are made of: a row for each normal number that a
    part's history draws for them, a column for each value. They add these numbers up,
    so each row is a look with one of them at 1 and all others at 0."""
    from phoq import history  # copies of phoq from before 2027 have none

    draw, used = history._normal, {}

    def only(number):
        def numbers(key, k):
            which = k.astype(np.uint64) + np.uint64(key % 2**64)
            if number is None:
                used.update(dict.fromkeys(which.ravel().tolist()))
                return np.zeros(k.shape)
            return 1.0 * (which == np.uint64(number))

        history._normal = numbers
        return look()

    try:
        if np.any(only(None)):
            raise ValueError("there is more in it than these numbers")
        return np.array([only(number) for number in list(used)])
    finally:
        history._normal = draw


@grid(
    "laser.walk",
    bins=(1e-13, 1e-10, 1e-6, 1e-3),
    of_bin=(1e-3, 0.3, 1.1, 30.4),
    looks=("equal bins", "unequal bins", "in pieces", "two instruments"),
    clock=(0.37, 1e6),
)
def laser_walk(bins, of_bin, looks, clock):
    """The random walk behind a laser's phase and its intensity noise, on two paths that
    are ``of_bin`` bins apart. Between any two moments its variance is the time between
    them, unless they are so close together that they count as one. It adds up normal
    numbers, so that holds exactly or not at all."""
    from phoq.history import FINEST

    walk, least = Laser("LD").history.walk, 2.0**-FINEST
    steps = [0.0, 0.2, 1.0, 1.9, 4.3] if looks == "unequal bins" else range(5)
    rows = np.subtract.outer(np.array([0.0, -of_bin]), -np.array(steps)) * bins
    parts = [rows]
    if looks == "in pieces":
        parts = [rows[:, :2], rows[:, 2:3], rows[:, 3:]]
    elif looks == "two instruments":
        parts = [rows, 2.7 * rows[:, :3] + 0.1 * bins]
    w = weights(
        lambda: np.concatenate(
            [walk("phase", LabTimes(clock, x)).ravel() for x in parts]
        )
    )
    t = np.concatenate([x.ravel() for x in parts])
    apart = np.abs(np.subtract.outer(t, t))
    if apart.max() <= least:
        return
    seen = np.sum((w[:, :, None] - w[:, None, :]) ** 2, axis=0)
    off = np.where(apart > least, np.abs(seen / np.maximum(apart, least) - 1), 0.0)
    worst = np.unravel_index(off.argmax(), off.shape)
    yield relative("variance between two moments", apart[worst], seen[worst], 1e-6)


@grid(
    "laser.phase_noise",
    linewidth=(1e4, 1e6, 1e8),
    apart=(0.2e-9, 1.3e-9, 9.9e-9),
    stop=(1e8, 1e9),
)
def laser_phase_noise(linewidth, apart, stop):
    """An interferometer turns a laser's phase noise into noise of its power. Its
    densities at four phases a quarter of a period apart add up to the same wherever on
    the fringe they are, and so does the shot noise."""
    rbw = min(stop, 1 / apart) / 100
    esa = analyzer(stop, rbw, detector="rms", auto_vbw=False, vbw=max(1.0, rbw / 300))
    pd = quiet()
    arm = interferometer(Laser(mode="cw", power_dbm=0.0, linewidth=linewidth), pd)
    pd >> esa.inp
    density, looks = 0.0, 0
    for quarter in range(4):
        arm.delay = apart + quarter / 4 * WAVELENGTH / C
        r = read(esa, 1 + quarter)
        f, seen = r.psd()
        density = density + seen
        looks += r.records
    band = (f > 4 * r.rbw) & (f < min(0.9 * stop, 0.5 / apart))
    u = np.linspace(0, apart, 2001)
    decay = 2 * math.pi * linewidth
    alike = math.exp(-decay * apart) * np.expm1(decay * (apart - u))
    both = [4 * np.trapezoid(alike * np.cos(2 * math.pi * x * u), u) for x in f[band]]
    current = INGAAS * 2e-3 * CORD**4 * HALF**2
    want = 2 * np.mean(both) * current**2 * 50 + 4 * 2 * Q * current * 50
    sigma = 4.34 / math.sqrt(looks * np.ptp(f[band]) / r.rbw / 1.5)
    seen = density[band].mean()
    yield absolute("density", dbm(want), dbm(seen), 0.2, "dB", sigma=sigma)


# ---- optics --------------------------------------------------------------------------
@grid(
    "optics.modulator",
    v_pi=(0.1, 4.0, 20.0),
    v_pi_bias=(0.0, 0.5, 20.0),
    extinction=(0.1, 3.0, 30.0, 80.0),
    phi0=(-math.pi, 0.0, 1.0),
    volts=(0.0, 2.0, -30.0),
)
def optics_modulator(v_pi, v_pi_bias, extinction, phi0, volts):
    """An intensity modulator between DC supplies: the light through it against
    ½·(1 + k·cos φ), and the drive that it says gives a wanted transmission."""
    im = IntensityModulator(v_pi=v_pi, v_pi_bias=v_pi_bias, extinction_db=extinction)
    im.phi0 = phi0
    psu, meter, setup = DCPowerSupply(ch1_voltage=volts), PowerMeter(), Setup("im")
    psu.ch2_voltage = 0.3
    setup << cw() >> im >> meter
    setup << psu.ch1 >> im.rf
    psu.ch2 >> im.bias
    ratio = 10 ** (extinction / 10)
    k = (ratio - 1) / (ratio + 1)
    phi = math.pi * (volts / v_pi + 0.3 / (v_pi_bias or v_pi)) + phi0
    want = 1e-3 * CORD**2 * 10**-0.3 * 0.5 * (1 + k * math.cos(phi))
    yield absolute("light", want, read(meter).power, 1e-9, "W")
    wanted = np.linspace(0, 1, 101)
    given = im.transmission(im.voltage_for(wanted) + im.bias_voltage())
    error = np.abs(given - np.clip(wanted, (1 - k) / 2, (1 + k) / 2)).max()
    yield absolute("voltage_for()", 0, error, 1e-9)


@grid("optics.iq_modulator", v_pi=(0.1, 4.0, 20.0), extinction=(0.1, 30.0, 80.0))
def optics_iq_modulator(v_pi, extinction):
    """An IQ modulator at its operating point: the field of two Mach–Zehnders in
    quadrature (Seimetz 2009, Eq. 2.11)."""
    iq = IQModulator(v_pi=v_pi, extinction_db=extinction)
    ratio = 10 ** (extinction / 10)
    k = (ratio - 1) / (ratio + 1)
    i, q = np.random.default_rng(1).uniform(-10, 10, (2, 500))

    def arm(volts):
        half = np.pi * (volts - v_pi) / v_pi / 2
        big, small = math.sqrt((1 + k) / 2), math.sqrt((1 - k) / 2)
        return big * np.cos(half) + 1j * small * np.sin(half)

    want = 0.5 * (arm(i) + 1j * arm(q))
    error = np.abs(iq.field(i, q, *iq.operating_bias().values()) - want).max()
    yield absolute("largest error of the field", 0, error, 1e-9)


@grid(
    "optics.switch",
    threshold=(0.1, 1.0, 30.0),
    crosstalk=(0.0, 3.0, 40.0, 100.0),
    of_threshold=(0.0, 0.999, 1.0),
)
def optics_switch(threshold, crosstalk, of_threshold):
    """A 2×2 switch just below and at its threshold: the light in both outputs."""
    switch = OpticalSwitch(threshold=threshold, crosstalk_db=crosstalk)
    bar, cross, setup = PowerMeter("BAR"), PowerMeter("CROSS"), Setup("switch")
    setup << cw() >> switch.a1
    switch.b1 >> bar
    switch.b2 >> cross
    setup << DCPowerSupply(ch1_voltage=of_threshold * threshold).ch1 >> switch.ctrl
    through, leak = 1e-3 * CORD**2 * 10**-0.1, 10 ** (-crosstalk / 10)
    want = (leak, 1 - leak) if of_threshold >= 1 else (1 - leak, leak)
    for meter, share in zip((bar, cross), want, strict=True):
        name = f"light in {meter.name}"
        yield absolute(name, through * share, read(meter).power, 2e-7, "W")


@grid(
    "optics.spool",
    fiber=(1.0, 1e3, 1e5, 5e5),
    wavelength=(635e-9, 1310e-9, 1550e-9),
    splice=(0.0, 10.0),
)
def optics_spool(fiber, wavelength, splice):
    """A spool of up to 500 km: loss and delay. phoq follows light down to −180 dB."""
    meter, spool = PowerMeter(), FiberSpool(length=fiber, splice_loss_db=splice)
    Setup("spool") << cw(wavelength=wavelength) >> spool >> meter
    loss = 1.2 + np.interp(wavelength * 1e9, *FIBER) * (fiber + 2) / 1e3 + splice
    paths = [p for p in trace(meter.setup).paths[meter] if not p.reflections]
    yield holds("light arrives, down to -180 dB", bool(paths) == (loss < 180))
    if paths:
        seen = 20 * math.log10(abs(paths[0].amp))
        yield absolute("gain", -loss, seen, 1e-6, "dB")
        yield relative("delay", (fiber + 2) * CORD_DELAY, paths[0].delay, 1e-12)


@grid("optics.chain", parts=(1, 5, 10, 15, 19, 20, 25))
def optics_chain(parts):
    """Attenuators in a row: the light behind them."""
    meter, setup = PowerMeter(), Setup("chain")
    part = setup << cw()
    for _ in range(parts):
        part = part >> Attenuator(attenuation_db=0.0)
    part >> meter
    want = 1e-3 * CORD ** (parts + 1) * 10 ** (-0.06 * parts)
    yield relative("light", want, read(meter).power, 1e-6)


@grid(
    "optics.delay_line",
    waist=(10e-6, 0.25e-3, 5e-3),
    travel=(1e-12, 330e-12, 10e-9),
    of_travel=(0.0, 0.5, 1.0, 1.5),
)
def optics_delay_line(waist, travel, of_travel):
    """A delay line across its travel and past its end: the loss of a Gaussian beam over
    the gap, and the delay."""
    line = OpticalDelayLine(beam_waist=waist, max_delay=travel)
    line.delay = min(of_travel * travel, 10e-9)
    delay, rayleigh = min(line.delay, travel), math.pi * waist**2 / WAVELENGTH
    gap = C * (delay - travel / 2) / 1.00027
    want = 1.0 + 10 * math.log10(1 + (gap / 2 / rayleigh) ** 2)
    yield absolute("loss", want, line.loss_db(WAVELENGTH), 1e-9, "dB")
    yield relative("delay", 100e-12 + delay, line.total_delay, 1e-12)


# ---- running -------------------------------------------------------------------------
PREFIXED = {
    "Hz": "rate photodiode scope stop bandwidth linewidth detuning rbw",
    "s": "pulse width dead bins jitter apart clock period travel delay",
    "V": "volts level vpp v_pi v_pi_bias threshold",
    "m": "fiber waist wavelength calibration",
    "Ω": "load impedance",
    "s/div": "timebase",
    "S/s": "sample_rate",
    "V/div": "scale",
    "V/A": "gain_setting",
}
"""Units of the grids' settings that take an SI prefix, and the settings."""

PLAIN = {
    "dB": "attenuation extinction crosstalk cmrr splice",
    "dBm": "power",
    "dBm/Hz": "floor",
    "dBc/Hz": "rin",
    "div": "h_position offset size",
    "/s": "clicks first second",
    "K": "warming amplitude",
    "K/V": "room_gain",
    "°C": "setpoint",
    "°": "phase",
    "periods": "of_period later channel_delay",
    "periods apart": "arms",
    "on screen": "periods",
    "a pulse": "photons",
    "× the bandwidth": "signal",
    "/ bandwidth": "window",
    "× the stop frequency": "tone line resolution",
    "× the width": "of_width",
    "× the bin": "of_bin",
    "× the laser's": "of_laser",
    "× the threshold": "of_threshold",
    "× the travel": "of_travel",
    "× the rail": "swing",
    "× the saturation": "peak",
}
"""Those whose number stays as it is."""

UNIT = {
    name: (unit, prefixed)
    for units, prefixed in ((PREFIXED, True), (PLAIN, False))
    for unit, names in units.items()
    for name in names.split()
}


def amount(name: str, value) -> str:
    """The value of a setting with its unit: ``10 ps``."""
    unit, prefixed = UNIT.get(name, ("", False))
    if isinstance(value, (tuple, list)):
        return " to ".join(f"{x:.10g}" for x in value)
    if isinstance(value, str):
        return value
    text = fmt_si(value, unit) if prefixed else f"{value:g} {unit}".strip()
    return text.replace(" /s", "/s")


def settings(case: dict) -> str:
    """A combination as a person reads it: ``pulse 10 ps, 0.2 × the width``."""
    return ", ".join(
        (
            amount(name, value)
            if name.startswith("of_")
            else f"{name.replace('_', ' ')} {amount(name, value)}"
        )
        for name, value in case.items()
    )


def record(name: str, i: int, check: Check) -> dict:
    """A check with where it comes from, as ``--save`` writes it."""
    return {"grid": name, "case": GRIDS[name].cases[i]} | check._asdict()


def run_case(name: str, i: int) -> list[dict]:
    """The checks of one combination of a grid."""
    checks = []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        try:
            for check in GRIDS[name].run(**GRIDS[name].cases[i]):
                checks.append(check)
        except Exception as error:  # noqa: BLE001: whatever goes wrong is the finding
            checks.append(holds("runs", False, f"{type(error).__name__}: {error}"))
    for text in {str(w.message) for w in caught if w.category is RuntimeWarning}:
        checks.append(holds("no numerical warning", False, text))
    return [record(name, i, check) for check in checks]


def serve(pipe) -> None:
    """A worker's side: run the cases it is asked for, one after the other."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # Ctrl-C is the parent's to handle
    try:
        while True:
            pipe.send(run_case(*pipe.recv()))
    except EOFError:  # the parent is done
        pass


class Worker:
    """A process that runs cases one by one. It is replaced when a case takes longer
    than LIMIT or kills it: a call into numpy cannot be stopped from inside."""

    def __init__(self):
        self.start()

    def start(self) -> None:
        self.pipe, there = Pipe()
        self.process = Process(target=serve, args=(there,), daemon=True)
        self.process.start()
        there.close()

    def run(self, case: tuple[str, int]) -> list[dict]:
        self.pipe.send(case)
        try:
            if self.pipe.poll(LIMIT):
                return self.pipe.recv()
            why = f"stopped after {LIMIT} s"
        except EOFError:
            why = "the process died"
        self.process.kill()
        self.start()
        return [record(*case, holds("finishes", False, why))]


def run(names: list[str], jobs: int) -> dict[str, list[dict]]:
    """Every combination of the grids ``names``, in ``jobs`` processes. Prints a line
    for each grid."""
    results, own = {}, threading.local()

    def work(case):  # each thread has a worker of its own
        if not hasattr(own, "worker"):
            own.worker = Worker()
        return own.worker.run(case)

    with ThreadPoolExecutor(jobs) as pool:
        cases = [(name, i) for name in names for i in range(len(GRIDS[name].cases))]
        done = pool.map(work, cases)
        try:
            for name in names:
                results[name] = [r for _ in GRIDS[name].cases for r in next(done)]
                print(line(name, results[name]), flush=True)
        except KeyboardInterrupt:
            pool.shutdown(cancel_futures=True)  # drop what has not begun
            raise
    return results


# ---- reporting -----------------------------------------------------------------------
def off(records: list[dict]) -> list[dict]:
    """The checks that are off, the worst first."""
    beyond = lambda r: abs(r["off_by"]) / (r["allowed"] or 1e-30)  # noqa: E731
    return sorted((r for r in records if not r["ok"]), key=beyond, reverse=True)


def describe(r: dict) -> str:
    """What one check read, what it should have, and at which settings."""
    if r["unit"] == "yes":
        text = "yes" if r["ok"] else "no"
    else:
        by = f"{r['off_by']:+.3g} {r['unit']}".strip()
        text = f"{r['reading']:.4g}, expected {r['expected']:.4g} ({by})"
    note = f" [{r['note']}]" if r["note"] else ""
    return f"{r['quantity']}: {text}{note} at {settings(r['case'])}"


def line(name: str, records: list[dict]) -> str:
    """A grid's checks in short, with the worst one."""
    wrong = off(records)
    text = f"{name:24s}{len(records):7,d} checks{len(wrong):7,d} off"
    return text + (f"\n    {describe(wrong[0])}" if wrong else "")


def markdown(results: dict[str, list[dict]], title: str) -> str:
    """The report: a table per instrument, then for each grid at which settings its
    checks are off, and its worst ones."""
    out, instrument = [f"# {title}\n"], None
    for name, records in results.items():
        if name.partition(".")[0] != instrument:
            instrument = name.partition(".")[0]
            out.append(f"\n## {instrument}\n\n| Grid | Checks | Off | What it checks |")
            out.append("| --- | ---: | ---: | --- |")
        about = " ".join((GRIDS[name].run.__doc__ or "").split()).replace("|", "\\|")
        out.append(f"| `{name}` | {len(records):,} | {len(off(records)):,} | {about} |")
    out.append("\n## Where checks are off\n")
    for name, records in results.items():
        wrong = off(records)
        if not wrong:
            continue
        out.append(f"\n### `{name}`: {len(wrong):,} of {len(records):,}\n")
        for axis in records[0]["case"]:
            of = lambda some: Counter(amount(axis, r["case"][axis]) for r in some)
            every, bad = of(records), of(wrong)
            values = dict.fromkeys(amount(axis, x[axis]) for x in GRIDS[name].cases)
            share = {v: bad[v] / every[v] for v in values if every[v]}
            if len(share) <= 16 and max(share.values()) - min(share.values()) > 0.02:
                spread = ", ".join(f"{v}: {bad[v]} of {every[v]}" for v in share)
                out.append(f"- {axis.replace('_', ' ')}: {spread}")
        out += ["", *(f"- {describe(r)}" for r in wrong[:8])]
    return "\n".join(out) + "\n"


def keyed(records: list[dict]) -> dict[tuple, dict]:
    """Checks by grid, settings, quantity and how often that came before."""
    seen, out = Counter(), {}
    for r in records:
        key = r["grid"], settings(r["case"]), r["quantity"]
        out[*key, seen[key]] = r
        seen[key] += 1
    return out


def compare(before: list[dict], now: list[dict]) -> int:
    """Print what changed between two runs; returns how many checks went off. A crash
    leaves a check that the other run does not have, so among the combinations that both
    ran, one that is missing counts as passed."""
    was, new = keyed(before), keyed(now)
    both = {k[:2] for k in was} & {k[:2] for k in new}
    bad, worse = (
        {k for k, r in some.items() if k[:2] in both and not r["ok"]}
        for some in (was, new)
    )
    went, came = [new[k] for k in new if k in worse - bad], bad - worse
    print(f"\nOf {len(both):,} combinations in both runs, ", end="")
    print(f"{len(came):,} checks came right and {len(went):,} went off.")
    for text, some in (
        ("went off", Counter(r["grid"] for r in went)),
        ("came right", Counter(k[0] for k in was if k in came)),
    ):
        for name, n in some.items():
            print(f"  {name}: {n:,} {text}")
    for r in off(went)[:20]:
        print(f"  {describe(r)}")
    return len(went)


def main() -> int:
    about, _, rest = __doc__.partition("\n")
    parser = argparse.ArgumentParser(
        description=about, epilog=rest, formatter_class=argparse.RawTextHelpFormatter
    )
    add = parser.add_argument
    add("grids", nargs="*", help="instruments or grids: scope, tagger.rate (all)")
    add("--list", action="store_true", help="list the grids and what they check")
    add("--jobs", "-j", type=int, help="processes side by side (two fewer than cores)")
    add("--report", type=Path, metavar="FILE", help="write a Markdown report")
    add("--save", type=Path, metavar="FILE", help="write every check, as JSON lines")
    add("--against", type=Path, metavar="FILE", help="compare with a run saved before")
    args = parser.parse_args()
    names = {name: {name, name.partition(".")[0]} for name in GRIDS}
    if unknown := set(args.grids).difference(*names.values()):
        parser.error(f"no grid {', '.join(sorted(unknown))}; --list shows them")
    names = [n for n, called in names.items() if called & set(args.grids or called)]
    if args.against and not args.against.is_file():
        parser.error(f"no file {args.against}")
    if args.list:
        for name in names:
            about = " ".join(GRIDS[name].run.__doc__.split())
            n, size = len(GRIDS[name].cases), GRIDS[name].size
            share = f"{n:,}" if n == size else f"a random {n:,} of {size:,}"
            print(f"{name}: {share} combinations")
            print(indent(fill(about, 84), "    "))
        return 0
    before = args.against and args.against.read_text("utf-8").splitlines()
    title = f"phoq {phoq.__version__} at the ends of its settings"
    print(f"{title}, from {Path(phoq.__file__).parent}")
    began = time.monotonic()
    results = run(names, args.jobs or max(1, (os.cpu_count() or 3) - 2))
    records = [r for some in results.values() for r in some]
    took = time.monotonic() - began
    print(f"\n{len(records):,} checks, {len(off(records)):,} off, {took:.0f} s")
    if args.save:
        lines = (json.dumps(r, ensure_ascii=False) for r in records)
        args.save.write_text("\n".join(lines) + "\n", "utf-8")
        print(f"wrote {args.save}")
    if args.report:
        args.report.write_text(markdown(results, title), "utf-8")
        print(f"wrote {args.report}")
    if before and compare([json.loads(x) for x in before], records):
        return 1
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit("stopped")
