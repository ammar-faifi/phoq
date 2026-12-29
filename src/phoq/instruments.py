"""Measurement instruments. Each has ``acquire(network, rng)`` returning a result
object."""

from __future__ import annotations

import base64
import math
import time
from dataclasses import dataclass, field
from fractions import Fraction

import numpy as np
from scipy.signal import resample_poly

from .core import Component, Param, Recorder
from .detectors import (
    BalancedPhotodetector,
    ClickOutput,
    Photodiode,
    SinglePhotonDetector,
    _Detector,
    one_pole,
)
from .engine import Network, run_on, synthesize
from .generators import ArbitraryWaveformGenerator, DCPowerSupply
from .labtime import LabTimes
from .sources import Laser
from .units import fmt_si, seq125, side_stream

TIMEBASES = seq125(1e-9, 10e-3)
SCALES = seq125(1e-9, 10.0)
DIV_Y = 8
"""Vertical divisions on the scope's screen, which its ADC spans."""

PRE_DIV = 5
"""Divisions of the scope's screen before the trigger instant at H-pos 0: the trigger
point sits mid-screen, and H-pos moves the screen from there."""

EDGE_SEARCH = 2**18
"""Most simulated points that one sweep searches for its edge, some 25 ms of work behind
a photodiode. Each stretch also holds a record's worth of signal around its search, so
the signal searched depends on the settings: 15 to 26 µs at the default 1 GHz, 5 GS/s,
by time base, but as little as 2 µs at 8 GHz or 4 µs at 50 GS/s. With no edge in it,
Auto mode draws the sweep untriggered, and Normal mode searches on in the next one.

It also bounds how far from its edge H-pos may take the record within one stretch of
signal: as many simulated points again, 26 µs at the default settings up to 400 ns/div
but about 5 µs at 8 GHz and 50 GS/s. Every stretch searched then holds that signal too,
outside the search's count, so a sweep may take up to about twice as long as an
untriggered one at H-pos 0. Further out, the record is simulated on its own."""

FULL_GRID = 200_000
"""Most bins an oscilloscope record is simulated in when all are equally wide. Where that
is too coarse, only what its samples depend on is resolved (``Oscilloscope._bins``)."""

CLICK_BINS = 20_000_000
"""Most time bins of a record with a single-photon detector, which take about 2 s. A
longer record gets longer bins, and the report says so."""

PIECE = 100_000
"""How many of those bins are simulated at once, in some 10 ms. A long record then takes
no more memory than a short one, and the lab goes on between two pieces."""

WARM_UP = 4000
"""Most bins as fine as a record's own that are simulated ahead of it. A slower detector
settles over as many wider ones before them (``_warm_up``)."""

CH_COLORS = ("#facc15", "#22d3ee", "#f472b6", "#4ade80")


def _ceil125(x: float, table=SCALES) -> float:
    return next((v for v in table if v >= x), table[-1])


def _warm_up(settle: float, dts: float, fine: int = WARM_UP) -> np.ndarray:
    """Widths of the bins ahead of a record in which every filter settles, oldest first:
    ``fine`` of the record's own width ``dts`` at most, and up to WARM_UP wider ones
    before them for what a slower detector still remembers."""
    n = math.ceil(settle / dts)
    if n <= fine:
        return np.full(n, dts)
    m = min(WARM_UP, n - fine)
    return np.append(np.full(m, (settle - fine * dts) / m), np.full(fine, dts))


def _time_grid(t0, total: int, dt: float, bins: np.ndarray, warm: np.ndarray) -> tuple:
    """The time grid for ``total`` samples ``dt`` apart from ``t0`` on: the starts of
    its bins, their width (one number if they are all equal, else one each), and which
    bins the samples are taken in. ``warm`` holds the widths ahead of the first sample,
    ``bins`` those from each sample to the next, the sample's own first."""
    dts, at = bins[0], slice(warm.size, None, bins.size)
    if np.all(bins == dts) and np.all(warm == dts):
        return t0 + np.arange(-warm.size, total * bins.size) * dts, dts, at
    ahead = np.cumsum(warm[::-1])[::-1]
    starts = np.arange(total)[:, None] * dt + np.cumsum(bins) - bins
    width = np.append(warm, np.tile(bins, total))
    return t0 + np.append(-ahead, starts), width, at


def _finish(sweep):
    """What a sweep in pieces returns once it is through."""
    while True:
        try:
            next(sweep)
        except StopIteration as end:
            return end.value


def _clicks(net, spds, t0, n, k, dt, rng, seen, carry, beside=(), outputs=None):
    """``n`` samples of the click outputs of the single-photon detectors ``spds``, each
    of ``k`` time bins ``dt`` long, from ``t0`` on: what ``seen(d, v)`` makes of the
    voltages ``v`` of a detector ``d``. A generator that yields between pieces of PIECE
    bins and returns a dict of the samples. Dead times, pulses and all that moves on the
    bench (``carry``, :func:`~phoq.engine.synthesize`) run on from piece to piece, and
    from call to call where one dict of ``outputs`` goes to all of them: it keeps each
    detector's last one.

    ``beside`` holds what other detectors of the same sweep need, as they have to see
    the same light: the starts and widths of their bins, and a dict that takes the
    fields of each."""
    t0 = LabTimes.of(t0)
    outputs = {} if outputs is None else outputs
    for d in spds:
        out = ClickOutput(d, dt, rng, t0)
        if d in outputs:
            out.go_on(outputs[d])
        outputs[d] = out
    samples = {}
    starts, widths, light = beside or (np.zeros(0), np.zeros(0), {})
    starts = LabTimes.of(starts).since(t0.start)
    done, size = 0, max(1, PIECE // k)
    for a in range(0, n, size):
        if a:
            yield
        b = min(a + size, n)
        t = t0 + np.arange(a * k, b * k) * dt
        bins, width = t.size, dt
        if light:
            # the others' bins up to the end of this piece, or all that are left
            upto = t0.after + b * k * dt
            end = np.searchsorted(starts, upto) if b < n else starts.size
            others = slice(done, max(done, int(end)))
            t = LabTimes(t0.start, np.append(t.after, starts[others]))
            width, done = np.append(np.full(bins, dt), widths[others]), others.stop
        fields = synthesize(net, {*spds, *light}, t, width, rng, carry=carry)
        for d, whole in light.items():
            for key, E in fields[d].items():
                if key not in whole:
                    whole[key] = np.zeros(starts.size, dtype=complex)
                whole[key][others] = E[bins:]
        for d in spds:
            light_in = {key: E[:bins] for key, E in fields[d].items()}
            part = seen(d, outputs[d].piece(light_in, bins))
            per = part.size // (b - a)
            if not a:
                samples[d] = np.empty(n * per, dtype=part.dtype)
            samples[d][a * per : b * per] = part
    return samples


def _long_bins(inst, spds, width: float, remedy: str) -> list[str]:
    """The warning of ``inst`` if the time bins in which it simulates the single-photon
    detectors ``spds``, ``width`` long, are longer than it was asked for or longer than
    a click pulse or a quarter of a dead time."""
    long = [d for d in spds if width > min(d.pulse_width, d.dead_time / 4 or math.inf)]
    if spds and width > 1.001 * inst.time_bin:
        why = f" instead of {fmt_si(inst.time_bin, 's')}, because its record is long"
    elif long:
        why = f", which is long for {' and '.join(d.name for d in long)}"
        remedy = "Shorten its time bin"
    else:
        return []
    return [
        f"{inst.name} simulates clicks in time bins of {fmt_si(width, 's')}{why}: some"
        f" clicks may be missing and pulses too low. {remedy}."
    ]


def _sync_laser(net: Network, dets, name: str) -> Laser | None:
    lasers = [p.source for d in dets for p in net.paths.get(d, [])]
    if name:
        lasers = [
            p.source
            for paths in net.paths.values()
            for p in paths
            if p.source.name == name
        ] or lasers
    modulated = [L for L in lasers if L.period]
    if modulated:
        return modulated[0]
    if name and any(L.name == name for L in lasers):
        return next(L for L in lasers if L.name == name)
    return None


def measure(data: np.ndarray, dt: float) -> dict:
    """Mean, extremes, RMS and the frequency of a trace.

    A clean, well-sampled signal is timed by hysteretic mid-level crossings; a coarsely
    sampled one (where sample-to-sample steps look like noise) by its spectral peak,
    which is also what an aliased signal shows. That peak must make two or more cycles
    in the record: a lone pulse or edge gives one rise and puts its power in the lowest
    bin, so it reads no frequency, as on a real scope without a full cycle on screen.
    Noise passes as clean when the front end smooths it or the record is long; like a
    data pattern, it then reads a value that jumps from sweep to sweep. Otherwise it
    reads none.
    """
    mn, mx = float(data.min()), float(data.max())
    n = data.size
    out = {
        "mean": float(data.mean()),
        "min": mn,
        "max": mx,
        "pk_pk": mx - mn,
        "rms": float(data.std()),
        "freq": None,
    }
    if n < 16 or mx <= mn:
        return out
    noise = float(np.median(np.abs(np.diff(data)))) / (0.6745 * math.sqrt(2))
    if mx - mn > 8 * noise:
        mid, h = (mx + mn) / 2, (mx - mn) * 0.2
        lo, hi = data < mid - h, data > mid + h
        rises, armed = [], False
        for i in np.flatnonzero(lo | hi):
            if lo[i]:
                armed = True
            elif armed:
                rises.append(i)
                armed = False
        if len(rises) >= 2:
            out["freq"] = (len(rises) - 1) / ((rises[-1] - rises[0]) * dt)
            return out
    spec = np.abs(np.fft.rfft(data - data.mean()))
    spec[0] = 0.0
    k = int(np.argmax(spec))
    # one line dominates: periodic. Bin 1, one cycle per record, is where a lone pulse,
    # edge or drift puts its power, so the line must make two cycles or more.
    if 1 < k < spec.size - 1 and spec[k] ** 2 > 0.2 * np.sum(spec**2):
        a, b, c = spec[k - 1], spec[k], spec[k + 1]
        denom = a - 2 * b + c
        out["freq"] = (k + (0.5 * (a - c) / denom if denom else 0.0)) / (n * dt)
    return out


# --------------------------------------------------------------------------------------
@dataclass
class Trace:
    """One channel of an oscilloscope sweep: its samples, how the screen shows them and
    what they measure."""

    channel: str
    source: str | None
    """The part on the input, with its output for a balanced detector (``BPD-1.rf``);
    None when nothing the scope can show is connected."""

    unit: str
    """The samples' unit: A for a photodiode's photocurrent, V for any other source."""

    data: np.ndarray | None
    """The samples, at the sweep's times ``t``; None without a source."""

    scale: float
    """Vertical scale [unit/div]."""

    offset: float
    """Where 0 sits on the screen [div], up from the middle."""

    enabled: bool
    """Whether the channel is drawn; one switched off is still measured."""

    meas: dict = field(default_factory=dict)
    """What :func:`measure` reads from the samples: ``mean``, ``min``, ``max``,
    ``pk_pk``, ``rms`` (about the mean) and ``freq`` [Hz], which is None when there is
    none to read."""


@dataclass
class ScopeResult:
    """One oscilloscope sweep: a :class:`Trace` per channel on one time axis, and the
    settings it was taken with. ``result["ch1"]`` is channel 1's trace."""

    instrument: str
    t: np.ndarray
    """Sample times from the trigger [s]; from the first sample when the scope runs free
    or an edge trigger found no edge."""

    dt: float
    """Sample interval [s]."""

    timebase: float
    """Horizontal scale [s/div]."""

    trigger: str
    """Trigger: sync, edge or free."""

    triggered: bool
    """False when the scope runs free, an edge trigger found no edge or a sync trigger
    found no modulated laser."""

    channels: dict[str, Trace]
    """``ch1`` … ``ch4`` → its trace, whether or not it is connected."""

    trigger_source: str = ""
    """The edge trigger's channel, or the laser named for the sync trigger (empty: the
    scope picks one)."""

    trigger_level: float = 0.0
    """The edge trigger's level, in its channel's unit."""

    fs: float = 0.0
    """Effective sample rate [S/s]."""

    bandwidth: float = 0.0
    """Analog front-end bandwidth [Hz]."""

    adc_bits: int = 0
    """Vertical resolution; 0 = ideal."""

    lab_time: float = 0.0
    """The lab time that ``t`` counts from [s]: the trigger's, if there was one."""

    def __getitem__(self, ch: str) -> Trace:
        return self.channels[ch]

    def codes(self, ch: str) -> np.ndarray:
        """A channel's ADC codes, 0 … 2^adc_bits − 1 from the bottom of the screen to
        the top."""
        if not self.adc_bits:
            raise ValueError(f"{self.instrument}: no ADC resolution set (adc_bits = 0)")
        tr = self.channels[ch]
        return np.rint(
            (tr.data / tr.scale + tr.offset + DIV_Y / 2)
            / DIV_Y
            * (2**self.adc_bits - 1)
        ).astype(np.int64)

    def summary(self) -> str:
        lines = [
            f"{self.instrument}: {fmt_si(self.timebase, 's')}/div,"
            f" {fmt_si(self.fs, 'S/s')}, BW {fmt_si(self.bandwidth, 'Hz')}, trigger"
            f" {self.trigger}{'' if self.triggered else ' (untriggered)'}"
        ]
        for tr in self.channels.values():
            if tr.data is None:
                continue
            m = tr.meas
            f = f", f {fmt_si(m['freq'], 'Hz')}" if m.get("freq") else ""
            lines.append(
                f"  {tr.channel} ← {tr.source}: mean {fmt_si(m['mean'], tr.unit)},"
                f" pk-pk {fmt_si(m['pk_pk'], tr.unit)}{f}"
            )
        return "\n".join(lines)

    def plot(self, ax=None):
        """Matplotlib plot of the enabled traces (one y-axis per unit), in the
        dark_background style."""
        import matplotlib.pyplot as plt

        with plt.style.context("dark_background"):
            ax = ax or plt.subplots(figsize=(8, 3.6))[1]
            scale, unit = next(
                (
                    (s, u)
                    for s, u in ((1e-3, "ms"), (1e-6, "µs"), (1e-9, "ns"))
                    if self.timebase >= s
                ),
                (1e-12, "ps"),
            )
            for i, tr in enumerate(self.channels.values()):
                if tr.data is not None and tr.enabled:
                    ax.plot(
                        self.t / scale,
                        tr.data,
                        color=CH_COLORS[i],
                        lw=1.2,
                        label=f"{tr.channel}: {tr.source} [{tr.unit}]",
                    )
            ax.set(
                xlabel=f"time from trigger [{unit}]",
                ylabel="signal",
                title=self.instrument,
            )
            ax.legend(loc="upper right", fontsize=8)
        return ax

    def to_json(self) -> dict:
        def b64(a):
            return base64.b64encode(np.asarray(a, dtype="<f4").tobytes()).decode()

        return {
            "instrument": self.instrument,
            "lab_time": self.lab_time,
            "t0": float(self.t[0]),
            "dt": self.dt,
            "n": int(self.t.size),
            "timebase": self.timebase,
            "trigger": self.trigger,
            "triggered": self.triggered,
            "trigger_source": self.trigger_source,
            "trigger_level": self.trigger_level,
            "fs": self.fs,
            "bandwidth": self.bandwidth,
            "points": int(self.t.size),
            "channels": [
                {
                    "channel": tr.channel,
                    "source": tr.source,
                    "unit": tr.unit,
                    "scale": tr.scale,
                    "offset": tr.offset,
                    "enabled": tr.enabled,
                    "meas": tr.meas,
                    "data": b64(_for_display(tr.data)) if tr.data is not None else None,
                }
                for tr in self.channels.values()
            ],
        }


def _for_display(data: np.ndarray, max_pts: int = 2000) -> np.ndarray:
    """Long records go to the screen as a min/max envelope, like a scope's display
    decimation: ``max_pts`` / 2 columns, each the min and the max of its share of the
    record, so that the envelope spans the whole record whatever its length."""
    n = data.size
    if n <= max_pts:
        return data
    cols = max_pts // 2
    starts = np.arange(cols) * n // cols
    out = np.empty(2 * cols)
    out[0::2] = np.minimum.reduceat(data, starts)
    out[1::2] = np.maximum.reduceat(data, starts)
    return out


class Oscilloscope(Recorder, Component):
    """Four-channel digital oscilloscope. Connect detector outputs
    (``pd.rf``, ``spd.out``) to ch1…ch4."""

    category = "instrument"
    prefix = "OSC"
    label = "Oscilloscope"
    description = "4 channels, sync / edge / free-run trigger"
    inputs = ("ch1", "ch2", "ch3", "ch4")

    bom_params = ("bandwidth", "sample_rate", "max_points", "adc_bits")
    bom_if_set = ("adc_bits",)

    late_params = ("adc_bits",) + tuple(
        f"ch{i}_{name}" for i in range(1, 5) for name in ("enabled", "scale", "offset")
    )
    """Settings that a sweep reads only once its record is there: changing one does not
    start a long sweep in the lab again."""

    running = Param(True, label="Run")
    timebase = Param(
        20e-9,
        unit="s",
        label="Time / div",
        min=1e-12,
        max=10.0,
        presets=TIMEBASES,
        log=True,
    )
    h_position = Param(0.0, unit="s", label="Horizontal position", min=-10.0, max=10.0)
    trigger = Param("sync", choices=("sync", "edge", "free"))
    trigger_source = Param(
        "",
        label="Trigger source",
        doc="sync: laser name (empty = auto); edge: ch1…ch4 (empty = ch1)",
    )
    trigger_level = Param(0.5e-3, label="Edge trigger level", min=-1e3, max=1e3)
    trigger_mode = Param(
        "auto",
        choices=("auto", "normal"),
        label="Trigger mode",
        doc=(
            "What the scope does when no trigger comes soon. Auto draws a sweep without"
            " it. Normal keeps the last triggered sweep and waits, missing no signal"
        ),
    )
    bandwidth = Param(
        1e9,
        unit="Hz",
        label="Analog bandwidth",
        min=1e6,
        max=50e9,
        log=True,
        presets=(20e6, 100e6, 200e6, 500e6, 1e9, 2e9, 4e9, 8e9),
        doc="Front-end low-pass (−3 dB)",
    )
    sample_rate = Param(
        5e9,
        unit="S/s",
        label="Sample rate (max)",
        min=1e3,
        max=50e9,
        log=True,
        presets=seq125(1e6, 20e9),
        doc=(
            "The record memory caps it at slow timebases: effective rate = min(this,"
            " max_points / window)"
        ),
    )
    max_points = Param(
        20_000,
        label="Record memory (points)",
        min=100,
        max=200_000,
        presets=(1_000, 2_000, 5_000, 10_000, 20_000, 50_000, 100_000, 200_000),
    )
    time_bin = Param(
        1e-9,
        unit="s",
        label="Time bin for clicks",
        min=1e-12,
        max=1e-3,
        presets=(1e-11, 1e-10, 1e-9, 1e-8),
        log=True,
        display=("ns", 1e9),
        doc=(
            "How finely a single-photon detector is simulated: shorter bins are more"
            " accurate and slower. Fast time bases use shorter ones by themselves."
        ),
    )
    ch1_scale = Param(
        1e-3, label="CH1 scale / div", min=1e-12, max=1e3, presets=SCALES, log=True
    )
    ch2_scale = Param(
        1e-3, label="CH2 scale / div", min=1e-12, max=1e3, presets=SCALES, log=True
    )
    ch3_scale = Param(
        1e-3, label="CH3 scale / div", min=1e-12, max=1e3, presets=SCALES, log=True
    )
    ch4_scale = Param(
        1e-3, label="CH4 scale / div", min=1e-12, max=1e3, presets=SCALES, log=True
    )
    ch1_offset = Param(-3.0, unit="div", label="CH1 offset", min=-8.0, max=8.0)
    ch2_offset = Param(-3.0, unit="div", label="CH2 offset", min=-8.0, max=8.0)
    ch3_offset = Param(-3.0, unit="div", label="CH3 offset", min=-8.0, max=8.0)
    ch4_offset = Param(-3.0, unit="div", label="CH4 offset", min=-8.0, max=8.0)
    ch1_enabled = Param(True, label="CH1 on")
    ch2_enabled = Param(True, label="CH2 on")
    ch3_enabled = Param(True, label="CH3 on")
    ch4_enabled = Param(True, label="CH4 on")
    adc_bits = Param(
        0,
        label="ADC resolution (bits)",
        min=0,
        max=16,
        presets=(0, 8, 10, 12, 14, 16),
        doc=(
            "Vertical resolution across the 8-division screen: a sample off the screen"
            " reads the end code. 0 = ideal, no quantization"
        ),
    )

    def __init__(self, name: str | None = None, **params):
        self.armed = False
        """Single shot: waiting for the first trigger."""

        self.held: ScopeResult | None = None
        """The sweep captured by the last single shot."""

        self.screen: ScopeResult | None = None
        """The sweep on its screen. Normal mode and a single shot leave it there while
        they wait."""

        self._unseen = 0.0
        """How far apart the points are at which the edge trigger looked, if its last
        search was in vain and did not see every sample of the ADC [s]."""

        self._outputs: dict[SinglePhotonDetector, ClickOutput] = {}
        """Its detectors' click outputs in the last stretch of signal, which go on in
        the next one."""

        self._carried: dict[int, dict] = {}
        """What moves on the bench, for the next sweep of a wait: ``carry`` of
        :func:`~phoq.engine.synthesize`, by the bench's ``changes`` it belongs to."""

        super().__init__(name, **params)

    def _build(self):
        for i in range(1, 5):
            self.add_port(f"ch{i}", "electrical", "in", f"CH{i} input")

    def _param_changed(self, name: str) -> None:
        if name == "running":  # RUN or STOP from the panel cancels a single shot
            self.armed = False
            if self.running:
                self.held = None
        if name not in self.late_params:
            self.waiting_since = None  # it waits for something else from now on
            self._unseen = 0.0
        super()._param_changed(name)

    def ui_fields(self):
        f = [
            "running",
            "timebase",
            "h_position",
            "bandwidth",
            "sample_rate",
            "max_points",
            "adc_bits",
            "trigger",
            "trigger_source",
        ]
        if self.trigger != "free":
            f.append("trigger_mode")
        if self._spds():
            f.insert(f.index("adc_bits"), "time_bin")
        if self.trigger == "edge":
            f.append("trigger_level")
        for i in range(1, 5):
            if self.ports[f"ch{i}"].peer is not None:
                f += [f"ch{i}_scale", f"ch{i}_offset", f"ch{i}_enabled"]
        return f

    def _inputs(self):
        """Channel → (source component, its output port name) for every usable input."""
        out = {}
        for i in range(1, 5):
            peer = self.ports[f"ch{i}"].peer
            if peer is None:
                continue
            src = peer.component
            out[f"ch{i}"] = (
                (src, peer.name)
                if isinstance(
                    src,
                    (
                        Photodiode,
                        BalancedPhotodetector,
                        SinglePhotonDetector,
                        ArbitraryWaveformGenerator,
                        DCPowerSupply,
                    ),
                )
                else None
            )
        return out

    def _detectors(self, inputs):
        return [
            src
            for src, _ in inputs.values()
            if isinstance(
                src, (Photodiode, BalancedPhotodetector, SinglePhotonDetector)
            )
        ]

    def record(self) -> tuple[float, int, float]:
        """(effective sample rate, record length, sample interval) for the current
        settings."""
        window = 10 * self.timebase
        fs = min(self.sample_rate, self.max_points / window)
        n = max(100, int(round(fs * window)))
        return n / window, n, window / n

    def _digitize(self, v: np.ndarray, scale: float, offset: float) -> np.ndarray:
        """The ADC: 2^bits levels across the screen (±4 div about the offset); off the
        screen, the end codes. Returns the voltage each code stands for."""
        top = 2**self.adc_bits - 1
        code = np.clip(np.rint((v / scale + offset + DIV_Y / 2) / DIV_Y * top), 0, top)
        return (code / top * DIV_Y - DIV_Y / 2 - offset) * scale

    def _front_end(self, sig: np.ndarray, dt: float) -> np.ndarray:
        """Analog input bandwidth: two cascaded poles, −3 dB at ``bandwidth``."""
        for _ in range(2):
            sig = one_pole(sig, 1.554 * self.bandwidth, dt, sig[0])
        return sig

    def _bins(self, inputs: dict, n: int, dt: float) -> np.ndarray:
        """Widths of the simulation's bins from one sample to the next, the sample's own
        first.

        At full resolution they are equal, six or more per 1/``bandwidth``. Where a
        record of ``n`` samples would take more than FULL_GRID of them, as on slow time
        bases, the signal is resolved only where a sample depends on it: at full
        resolution just before the sample, for as long as the front end averages over,
        then more and more coarsely as the detectors forget what they received
        (``detail``), but no more so than in FULL_GRID equal bins. One bin holds all that
        no detector remembers."""
        k, most = max(1, math.ceil(6 * self.bandwidth * dt)), max(1, FULL_GRID // n)
        if k <= most:
            return np.full(k, dt / k)
        finest, widest = 1 / (6 * self.bandwidth), dt / most
        back = [i * finest for i in range(7)]  # edges, back in time from the sample
        while dt - back[-1] > 1e-6 * finest:
            # what the front end shows of this age reached it some four bins later
            age = back[-1] - 4 * finest
            details = [
                src.detail(port, age)
                for src, port in inputs.values()
                if isinstance(src, _Detector)
            ]
            width = min(details, default=math.inf)
            if width < math.inf:
                width = max(finest, min(width, widest))
            back.append(back[-1] + width)
        if k < len(back):
            return np.full(k, dt / k)
        widths = np.diff(np.minimum(back, dt))
        return np.append(widths[:1], widths[:0:-1])

    def _spds(self) -> list:
        """The single-photon detectors on its inputs."""
        srcs = (src[0] for src in self._inputs().values() if src is not None)
        return [d for d in srcs if isinstance(d, SinglePhotonDetector)]

    def _click_bins(self) -> tuple[int, float]:
        """How many equal bins a single-photon detector is simulated in from each sample
        to the next, and their width [s]: ``time_bin``, or less where a record at the
        front end's resolution stays under FULL_GRID bins."""
        _, n, dt = self.record()
        fine = max(1, math.ceil(6 * self.bandwidth * dt))
        k = min(math.ceil(dt / self.time_bin - 1e-9), CLICK_BINS // n)
        k = max(1, k, fine if fine <= FULL_GRID // n else 1)
        return k, dt / k

    def report_warnings(self, net: Network) -> list[str]:
        """Warnings if it waits for a trigger that can't come or may have missed one,
        and if the clicks on its inputs are simulated in long time bins."""
        width = self._click_bins()[1]
        told = _long_bins(self, self._spds(), width, "Use a faster time base")
        if self.waits and (why := self.never_triggers(net)):
            told.append(f"{self.name} waits for a trigger that won't come. {why}.")
        elif self._unseen:
            told.append(
                f"{self.name} found no trigger, but it looked at its input only every"
                f" {fmt_si(self._unseen, 's')}: shorter pulses may have gone by. Use a"
                " faster time base or more record memory."
            )
        return told

    def _simulate(
        self, net, inputs, dets, t0, total, dt, bins, warm, rng, carry, every=False
    ):
        """Each wired channel's ``total`` samples from ``t0`` on, and how many points it
        has per sample, one. That is the analog signal, simulated in ``bins`` from
        sample to sample and in those of ``warm`` ahead of the first so that every
        filter has settled, through the front end, then point-sampled. Each call is a
        fresh stretch of signal, with new noise. All that moves on the bench runs on in
        ``carry`` (:func:`~phoq.engine.synthesize`). Single-photon detectors have bins
        of their own, for which this is a generator (:meth:`_click_samples`).

        With ``every`` a channel also keeps what is simulated between its samples, if
        its bins are equal: ``bins.size`` points per sample, or as many as the clicks
        have bins."""
        t_sim, dts, at = _time_grid(t0, total, dt, bins, warm)
        spds = self._spds()
        if spds:
            fields = {d: {} for d in dets if d not in spds}
            beside = (
                (t_sim, np.broadcast_to(dts, t_sim.shape), fields) if fields else ()
            )
            clicks = yield from self._click_samples(
                net, spds, t0, total, rng, carry, beside, every
            )
        else:
            fields = synthesize(net, set(dets), t_sim, dts, rng, carry=carry)
        per = bins.size if every and np.all(bins == bins[0]) else 1
        if per > 1:
            at = slice(warm.size, None)
        signals, balanced = {}, {}
        for ch, (d, port) in inputs.items():
            # its outputs share one noise realization
            if isinstance(d, BalancedPhotodetector):
                if d not in balanced:
                    balanced[d] = d.detect(fields[d], dts, rng, t_sim.size)
                raw = balanced[d][port]  # the scope's input is high-impedance
            elif isinstance(d, Photodiode):
                raw = d.detect(fields[d], dts, rng, t_sim.size)
            elif isinstance(d, SinglePhotonDetector):
                signals[ch] = clicks[d]
                continue
            else:  # a generator or supply output viewed directly
                run_on(d, rng, carry)
                raw = d.voltage(port, t_sim)
            signals[ch] = self._front_end(raw, dts)[at], per
        return signals

    def _click_samples(self, net, spds, t0, total, rng, carry, beside, every):
        """The ``total`` samples from ``t0`` on of the single-photon detectors ``spds``,
        through the front end (:func:`_clicks`), or with ``every`` all their bins, and
        how many points that is per sample."""
        k, width = self._click_bins()
        settle = 6 / (2 * math.pi * self.bandwidth)
        run_up = settle + max(d.reach for d in spds)
        # At some ps per division samples share bins: the run-up is far longer than the
        # record, and would take millions of bins as short as a sample.
        share = math.ceil(run_up / width / FULL_GRID) if k == 1 else 1
        width *= share
        ahead, memory = math.ceil(run_up / width / k), math.ceil(settle / width)
        per = k if every else 1
        before = {d: np.zeros(0) for d in spds}

        def seen(d, v):
            # with the last voltages, which the front end still remembers
            raw, old = np.append(before[d], v), before[d].size
            before[d] = raw[-memory:].copy()
            v = self._front_end(raw, width)[old :: k // per]
            return v.astype(np.float32) if every else v.copy()  # millions of points

        # a click just behind the last sample may show on it: its jitter and its rise
        # can bring it forward
        early = max(d.reach - d.pulse_width for d in spds)
        t0, n = t0 - ahead * k * width, ahead + math.ceil(total / share)
        n += math.ceil(early / width / k)
        shown = yield from _clicks(
            net, spds, t0, n, k, width, rng, seen, carry, beside, self._outputs
        )
        shown = {d: v[ahead * per :] for d, v in shown.items()}
        if share > 1:
            shown = {d: np.repeat(v, share) for d, v in shown.items()}
        return {d: (v[: total * per], per) for d, v in shown.items()}

    # ---- when it looks ---------------------------------------------------------------
    def restart(self) -> None:
        super().restart()
        self._outputs = {}

    @property
    def waits(self) -> bool:
        """Whether it waits for its trigger however long that takes: in Normal mode, and
        when armed for a single shot."""
        return self.trigger != "free" and (self.armed or self.trigger_mode == "normal")

    def acquire(self, net: Network, rng: np.random.Generator) -> ScopeResult:
        """One sweep (:meth:`sweep`). A scope that waits for its trigger goes from
        search to search until it comes, for ``net.timeout`` seconds at most
        (:attr:`phoq.Runner.timeout`). Then it raises a ``TimeoutError``, and another
        call waits on from there."""
        began = time.perf_counter()
        why = self.never_triggers(net) if self.waits else None
        while not why:
            res = _finish(self.sweep(net, rng))
            if self.waiting_since is None:
                if self.armed:
                    self.hold(res)
                return res
            took = time.perf_counter() - began
            if took > net.timeout:
                channel = self.trigger_source or "ch1"
                unit = self._inputs()[channel][0].signal_unit
                searched = self.recorded_until - self.waiting_since
                gap = self._unseen
                looked = f" It was looked at only every {fmt_si(gap, 's')}." * bool(gap)
                why = (
                    f"{channel.upper()} did not rise through"
                    f" {fmt_si(self.trigger_level, unit)} in {fmt_si(searched, 's')} of"
                    f" signal, which took {fmt_si(took, 's')} to search.{looked} Check"
                    f" the level{' and the time base' * bool(gap)}, or wait longer"
                    " (runner.timeout)"
                )
        self.waiting_since = None
        raise TimeoutError(f"{self.name}: no trigger. {why}")

    def never_triggers(self, net: Network) -> str | None:
        """Why no trigger can come, however long it waits; None if one can."""
        inputs, source = self._inputs(), self.trigger_source
        if self.trigger == "edge" and inputs.get(source or "ch1") is None:
            return f"{(source or 'ch1').upper()} has no input to trigger on"
        if self.trigger == "sync":
            laser = _sync_laser(net, self._detectors(inputs), source)
            if not (laser and laser.period):
                return "No pulsed laser lights its inputs, so no sync pulse comes"
        return None

    def sweep(self, net: Network, rng: np.random.Generator):
        """One sweep, as a generator that returns its result. It yields between the
        stretches of a search and, with a single-photon detector on an input, between
        the pieces of a long record, so that others can work. If it finds no trigger the
        result says so, and the next sweep of a scope that waits searches on from there.

        The analog signal is simulated finer than the sample interval (enough to
        resolve the front-end bandwidth, ``_bins``), low-passed by the bandwidth, then
        point-sampled at the effective sample rate — so a rate below twice the signal
        bandwidth aliases, as on a real scope.

        The scope looks at the bench from ``next_start()`` on. As on a real one, the
        part of the screen before the trigger fills first, and only then does it take a
        trigger.
        """
        inputs = {ch: src for ch, src in self._inputs().items() if src is not None}
        dets = self._detectors(inputs)
        fs, n, dt = self.record()
        tb = self.timebase
        bins = self._bins(inputs, n, dt)
        k = bins.size  # simulated points per sample
        if self._spds():
            k = max(k, self._click_bins()[0])
        edge = self.trigger == "edge"
        # an edge-triggered record starts lead samples from its trigger sample: half the
        # screen before it, moved by H-pos
        pre = n * PRE_DIV // 10
        lead = round(self.h_position / dt) - pre
        # Each stretch searched for the edge holds the record too, as [before | span
        # searched | after], so the record and the edge that triggered are one stretch
        # of signal. That holds while the extra signal H-pos adds fits in EDGE_SEARCH;
        # further out, the record gets a stretch of its own.
        extra = max(lead, -lead - n, 0)
        near = extra * k <= EDGE_SEARCH
        before = max(0, -lead) if near or lead > 0 else pre
        after = max(0, lead + n) if near else n - pre
        span = max(n, extra) if near else n
        total = before + span + after if edge else n  # 2n at H-pos 0
        # a record further before its edge than a stretch reaches fills first
        fill = max(0, -lead - before) * dt if edge else 0.0
        began, triggered = self.next_start(), False
        if self.trigger == "sync":
            to_trigger = PRE_DIV * tb - self.h_position  # from the first sample
            t_trig = began + Fraction(max(0.0, to_trigger))
            laser = _sync_laser(net, dets, self.trigger_source)
            if laser and laser.period:  # the first pulse from there on
                rate, triggered = Fraction(laser.rep_rate), True
                t_trig = math.ceil(t_trig * rate) / rate
            t_trig = LabTimes(t_trig, 0.0)
            t0 = t_trig - to_trigger
        else:
            t_trig = t0 = LabTimes(began, fill)
        settle = [
            d.settle_time
            for d in dets
            if isinstance(d, (Photodiode, BalancedPhotodetector))
        ] + [6 / (2 * math.pi * self.bandwidth)]
        warm = _warm_up(max(settle), bins[0])
        # What moves on the bench runs on from stretch to stretch and, while the scope
        # waits, from sweep to sweep: a free-running generator that started again at
        # random could pass over its edge. A changed bench starts anew.
        changes, carry = self.setup.changes, {}
        if self.waiting_since is not None:
            carry = self._carried.get(changes, carry)
        # The trigger sees every sample of the ADC. On slow time bases the memory keeps
        # fewer, and what lies between them counts as well.
        every = edge and fs < 0.999 * self.sample_rate
        signals = yield from self._simulate(
            net, inputs, dets, t0, total, dt, bins, warm, rng, carry, every
        )
        start, end = 0, n
        if edge:
            src, lv = self.trigger_source or "ch1", self.trigger_level
            # points simulated, H-pos's extra aside
            spent = warm.size + (span + n) * k
            while src in signals:
                sig, per = signals[src]
                sig = sig[before * per : (before + span - 1) * per + 1]
                hits = np.flatnonzero((sig[1:] >= lv) & (sig[:-1] < lv))
                if hits.size:
                    trig, triggered = before + (int(hits[0]) + 1) / per, True
                    start, t_trig = trig + lead, t0 + trig * dt
                    end = start + n
                    break
                end = span - 1  # where this search stopped
                # no edge yet: on through fresh signal from there, twice as long each
                # time, up to EDGE_SEARCH
                room = (EDGE_SEARCH - spent - warm.size) // k - n
                if room < n:
                    break
                t_trig = t0 = t0 + end * dt
                span = min(2 * span, room)
                total = before + span + after
                yield
                signals = yield from self._simulate(
                    net, inputs, dets, t0, total, dt, bins, warm, rng, carry, every
                )
                spent += warm.size + (span + n) * k
            self._unseen = 0.0
            if every and not triggered and src in signals and signals[src][1] == 1:
                self._unseen = dt
            # The samples kept sit where one falls on the trigger. That can be between
            # two of them, where some input may have no point.
            lacks = any(per == 1 for _, per in signals.values())
            if triggered and (not near or (trig % 1 and lacks)):
                # a stretch of its own, from H-pos after the trigger: noise is new
                t0, start, end = t_trig + lead * dt, 0, n
                signals = yield from self._simulate(
                    net, inputs, dets, t0, n, dt, bins, warm, rng, carry
                )
        # after a search in vain, the screen up to the trigger stays full
        until = t0.after + end * dt - (0.0 if triggered else fill)
        self.recorded_until = t0.start + Fraction(until)
        # time relative to the trigger
        tt = t0 + (start + np.arange(n)) * dt - t_trig
        channels = {}
        for i in range(1, 5):
            ch = f"ch{i}"
            d = inputs[ch][0] if ch in inputs else None
            data = None
            if ch in signals:
                v, per = signals[ch]
                data = v[round(start * per) :: per][:n].astype(float)
            if data is not None and self.adc_bits:
                data = self._digitize(
                    data, getattr(self, f"ch{i}_scale"), getattr(self, f"ch{i}_offset")
                )
            channels[ch] = Trace(
                ch,
                (
                    (
                        f"{d.name}.{inputs[ch][1]}"
                        if isinstance(d, BalancedPhotodetector)
                        else d.name
                    )
                    if d
                    else None
                ),
                d.signal_unit if d else "",
                data,
                getattr(self, f"ch{i}_scale"),
                getattr(self, f"ch{i}_offset"),
                getattr(self, f"ch{i}_enabled"),
                measure(data, dt) if data is not None else {},
            )
        res = ScopeResult(
            self.name,
            tt,
            dt,
            tb,
            self.trigger,
            triggered,
            channels,
            (self.trigger_source or "ch1") if edge else self.trigger_source,
            self.trigger_level,
            fs,
            self.bandwidth,
            self.adc_bits,
            float(t_trig),
        )
        if triggered or not self.waits:
            self.screen, self.waiting_since = res, None
        else:
            self._carried = {changes: carry}
            if self.waiting_since is None:
                self.waiting_since = began
        return res

    # ---- single shot -----------------------------------------------------------------
    def arm(self) -> None:
        """Stop free running and wait for the next trigger; the first triggered sweep is
        then held."""
        self.running = False
        self.held = None
        self.armed = True
        self._param_changed("armed")

    def disarm(self) -> None:
        """Cancel a single shot that is still waiting (the scope stays stopped)."""
        self.armed = False
        self._param_changed("armed")

    def single(self, net: Network, rng: np.random.Generator) -> ScopeResult:
        """Arm, wait for the first trigger and hold that sweep (``running`` stays
        False). If none comes within ``net.timeout`` seconds it raises a
        ``TimeoutError`` and stays armed: another call waits on."""
        if not self.armed:
            self.arm()
        return self.acquire(net, rng)

    def hold(self, res: ScopeResult) -> None:
        """Hold ``res``, the sweep that an armed scope waited for."""
        self.held, self.armed = res, False
        self._param_changed("armed")

    @property
    def mode(self) -> str:
        if self.armed:
            return "wait (single shot)"
        if self.held is not None and not self.running:
            return "hold (single shot)"
        return "run" if self.running else "stop"

    def info(self):
        return {"Mode": self.mode}

    def autoset(self, net: Network, rng: np.random.Generator) -> None:
        """Pick timebase, trigger and channel scales from the incoming signals."""
        laser = _sync_laser(net, self._detectors(self._inputs()), "")
        self.set(
            trigger="sync",
            trigger_mode="auto",
            trigger_source="",
            h_position=0.0,
            timebase=(
                _ceil125(2 * laser.period / 10 * 0.999, TIMEBASES) if laser else 1e-6
            ),
        )
        res = self.acquire(net, rng)
        for i, tr in enumerate(res.channels.values(), start=1):
            if tr.data is not None:
                peak = max(float(np.max(np.abs(tr.data))), 1e-12)
                self.set(
                    **{
                        f"ch{i}_scale": _ceil125(peak / 6),
                        f"ch{i}_offset": -3.0,
                        f"ch{i}_enabled": True,
                    }
                )
        first = next((tr for tr in res.channels.values() if tr.data is not None), None)
        if first is not None:
            self.trigger_level = float(np.max(first.data)) * 0.5


# --------------------------------------------------------------------------------------
@dataclass
class CounterResult:
    """One batch of time-tagger data: a click record per channel, ``slots`` bins at
    ``rate``.

    Bin k is centered on the lab time k / ``rate``, and ``start`` is the first bin's
    number. So :meth:`timestamps` and :meth:`events` give lab times, less the delay that
    the tagger compensates. In ``float64`` (IEEE 754 double precision) they keep about
    16 digits, so after a day they are rounded to the nearest 15 ps. Counted ``since``
    the batch's ``t0``, or any other time near it, they are small numbers, whose
    rounding is negligible. ``fine`` holds, for a channel whose detector jitters or whose
    bins are split into sub-bins, each click's time from the center of its bin.
    """

    instrument: str
    rate: float
    slots: int
    clicks: dict[str, np.ndarray]
    """Channel → boolean record, one entry per time bin."""

    sources: dict[str, str | None]
    start: int = 0
    """The first bin's number, counted from the lab clock's zero."""

    seq: int = 0
    """Batch number, set by the session streaming it."""

    fine: dict[str, np.ndarray] = field(default_factory=dict)
    """Channel → each click's time from the center of its
    bin [s], in the clicks' order."""

    @property
    def duration(self) -> float:
        return self.slots / self.rate

    @property
    def t0(self) -> float:
        """Lab time of the first bin [s]."""
        return self.start / self.rate

    def timestamps(self, channel: str, since: float = 0.0) -> np.ndarray:
        """Click times [s] on a channel: lab times, or counted from the lab time
        ``since`` (bin k is centered on t = k / rate)."""
        first, part = divmod(self.start - Fraction(since) * Fraction(self.rate), 1)
        t = (first + np.flatnonzero(self.clicks[channel]) + float(part)) / self.rate
        return t + self.fine[channel] if channel in self.fine else t

    def events(self, since: float = 0.0) -> np.ndarray:
        """Every click as a time-ordered structured array with fields ``t`` [s], as
        :meth:`timestamps` counts it, and ``ch`` (1-based)."""
        parts = []
        for ch, rec in self.clicks.items():
            idx = np.flatnonzero(rec)
            ev = np.empty(idx.size, dtype=[("t", "f8"), ("ch", "i2")])
            ev["t"], ev["ch"] = self.timestamps(ch, since), int(ch[2:])
            parts.append(ev)
        out = (
            np.concatenate(parts)
            if parts
            else np.empty(0, dtype=[("t", "f8"), ("ch", "i2")])
        )
        return out[np.argsort(out["t"], kind="stable")]

    @property
    def counts(self) -> dict[str, int]:
        return {ch: int(c.sum()) for ch, c in self.clicks.items()}

    @property
    def rates(self) -> dict[str, float]:
        return {ch: n / self.duration for ch, n in self.counts.items()}

    def coincidences(self, a: str, b: str) -> int:
        return int(np.count_nonzero(self.clicks[a] & self.clicks[b]))

    def summary(self) -> str:
        lines = [
            f"{self.instrument}: {self.slots:,} bins at {fmt_si(self.rate, 'Hz')}"
            f" ({fmt_si(self.duration, 's')})"
        ]
        for ch, n in self.counts.items():
            lines.append(
                f"  {ch} ← {self.sources[ch]}: {n:,} clicks,"
                f" {fmt_si(n / self.duration, 'Hz')}, p = {n / self.slots:.3e}"
            )
        chs = list(self.clicks)
        for i in range(len(chs)):
            for j in range(i + 1, len(chs)):
                lines.append(
                    f"  coincidences {chs[i]}·{chs[j]}:"
                    f" {self.coincidences(chs[i], chs[j]):,}"
                )
        return "\n".join(lines)

    def to_json(self) -> dict:
        return {
            "instrument": self.instrument,
            "rate": self.rate,
            "slots": self.slots,
            "duration": self.duration,
            "counts": self.counts,
            "rates": self.rates,
            "sources": self.sources,
            "start": self.start,
            "t0": self.t0,
            "seq": self.seq,
        }


class PhotonCounter(Recorder, Component):
    """Time tagger / counting module: one time bin per laser pulse, records every click.

    ``chN_delay`` is the input delay of channel N, added to its time stamps as in a
    tagger's software: a detector whose light arrives Δ before the others' lines up with
    them at +Δ.
    """

    category = "instrument"
    prefix = "CNT"
    label = "Photon counter"
    description = "Time tagger, records clicks per pulse"
    inputs = ("ch1", "ch2", "ch3", "ch4")

    bom_params = ("bin_rate",)
    bom_if_set = ("bin_rate",)

    running = Param(True, label="Run")
    slots = Param(100_000, label="Time bins per run", min=1, max=100_000_000)
    bin_rate = Param(
        0.0,
        unit="Hz",
        label="Bin rate",
        min=0.0,
        max=50e9,
        doc="0 = repetition rate of the laser feeding the detectors",
    )
    sync_source = Param("", label="Sync laser")
    compensate_delay = Param(
        True,
        label="Delay compensation",
        doc=(
            "Shift the bins by the time of flight so bin k holds pulse k of the sync"
            " laser. It is calibrated at the reference temperature: what a warmer room"
            " adds to the fibers' delay moves the clicks, as on a bench"
        ),
    )
    oversample = Param(
        1,
        label="Sub-bins per bin",
        min=1,
        max=256,
        doc=(
            "Synthesize the light on this many sub-bins per time bin and sum their"
            " photons. With 1, two pulses inside one bin interfere as if they"
            " overlapped; make a sub-bin a quarter of the pulse width or less to"
            " resolve pulses that miss each other (an unbalanced DLI). With sub-bins a"
            " click's time stamp is where in the bin the photon arrived, not the bin's"
            " center."
        ),
    )
    chunk = Param(1_000_000, label="Bins per chunk", min=1000, max=100_000_000)
    ch1_delay = Param(
        0.0, unit="s", label="CH1 delay", min=-1e-3, max=1e-3, display=("ns", 1e9)
    )
    ch2_delay = Param(
        0.0, unit="s", label="CH2 delay", min=-1e-3, max=1e-3, display=("ns", 1e9)
    )
    ch3_delay = Param(
        0.0, unit="s", label="CH3 delay", min=-1e-3, max=1e-3, display=("ns", 1e9)
    )
    ch4_delay = Param(
        0.0, unit="s", label="CH4 delay", min=-1e-3, max=1e-3, display=("ns", 1e9)
    )

    def _build(self):
        for i in range(1, 5):
            self.add_port(f"ch{i}", "electrical", "in", f"CH{i} input")

    def ui_fields(self):
        wired = [
            f"{ch}_delay"
            for ch in ("ch1", "ch2", "ch3", "ch4")
            if self.ports[ch].peer is not None
        ]
        return [
            "running",
            "slots",
            "bin_rate",
            "sync_source",
            "compensate_delay",
            "oversample",
            *wired,
        ]

    def __init__(self, name: str | None = None, **params):
        self._blind = {}
        """How many bins each channel's detector stayed dead after the last record."""

        super().__init__(name, **params)

    def record_time(self, net: Network) -> Fraction:
        """How long a record of ``slots`` bins lasts [s]. A bin is 1/``bin_rate`` long,
        or a period of the sync laser."""
        dets = [
            p.peer.component
            for p in self.ports.values()
            if p.peer is not None and isinstance(p.peer.component, SinglePhotonDetector)
        ]
        laser = _sync_laser(net, dets, self.sync_source)
        return self.slots / Fraction(
            self.bin_rate or (laser.rep_rate if laser else 1e6)
        )

    def resume(self, other: PhotonCounter) -> None:
        """Go on from where ``other``, this time tagger on a copy of the bench, stopped,
        with the dead time its detectors carry over."""
        self.recorded_until, self._blind = other.recorded_until, other._blind

    def rewind(self) -> None:
        super().rewind()
        self._blind = {}

    def acquire(
        self, net: Network, rng: np.random.Generator, at: Fraction | float | None = None
    ) -> CounterResult:
        """Record ``slots`` bins, the first being the one that the lab time ``at`` [s]
        falls in, by default ``next_start()``: each call goes on where the last one
        ended, unless the lab clock is past that."""
        inputs = {}
        for i in range(1, 5):
            peer = self.ports[f"ch{i}"].peer
            if peer is not None and isinstance(peer.component, SinglePhotonDetector):
                inputs[f"ch{i}"] = peer.component
        laser = _sync_laser(net, list(inputs.values()), self.sync_source)
        rate = self.bin_rate or (laser.rep_rate if laser else 1e6)
        at = self.next_start() if at is None else Fraction(at)
        first = round(at * Fraction(rate))
        began = first / Fraction(rate)
        dt = 1.0 / rate
        delay = {d: getattr(self, f"{ch}_delay") for ch, d in inputs.items()}
        shift = 0.0
        # the earliest time stamp of pulse 0, as calibrated at the reference temperature:
        # a drift of the room's is the user's to see and to correct
        if self.compensate_delay and laser is not None:
            stamps = [
                t + delay[d]
                for d in inputs.values()
                for t in net.delays(d, laser, nominal=True)
            ]
            shift = min(stamps) if stamps else 0.0
        # bin k of a channel: stamps, less its delay
        offsets = {d: -tau for d, tau in delay.items()}
        clicks = {ch: np.zeros(self.slots, dtype=bool) for ch in inputs}
        # each click's time from its bin's center, where the detector or sub-bins set it
        fine, timing = {ch: [] for ch in inputs}, None
        # a click near the end of a chunk (or of the previous record, when this one
        # continues it) keeps its detector dead into the next: the dead time does not
        # restart at the cut
        carried = self._blind if began == self.recorded_until else {}
        blind = {ch: carried.get(ch, 0) for ch in inputs}
        m = self.oversample
        step = max(1, self.chunk // m)
        carry = {}  # what moves on the bench runs on from chunk to chunk
        for a in range(0, self.slots, step):
            b = min(self.slots, a + step)
            # bins centered on the pulses
            t = shift + np.arange(a, b) * dt - dt / 2
            if m > 1:
                t = (t[:, None] + np.arange(m) * (dt / m)).ravel()
            t = LabTimes(began, t)
            fields = synthesize(
                net, set(inputs.values()), t, dt / m, rng, offsets, carry=carry
            )
            for ch, d in inputs.items():
                c = clicks[ch][a:b] = d.detect(
                    fields[d], dt, rng, b - a, sub=m, blind=blind[ch]
                )
                if m > 1 or d.timing_jitter > 0:
                    timing = timing or side_stream(rng)
                    fine[ch].append(d.click_offsets(fields[d], c, dt, timing, sub=m))
                blind[ch] = d.blind_after(c, dt, blind[ch])
        self.recorded_until, self._blind = (first + self.slots) / Fraction(rate), blind
        return CounterResult(
            self.name,
            rate,
            self.slots,
            clicks,
            {ch: d.name for ch, d in inputs.items()},
            start=first,
            fine={ch: np.concatenate(v) for ch, v in fine.items() if v},
        )


# --------------------------------------------------------------------------------------
FREQS = seq125(1e3, 20e9)
RBWS = seq125(1.0, 10e6)
DECIMATE = 4
"""The signal is computed at 4 f_s, anti-alias filtered and decimated to f_s."""

ZERO_PAD = 4
"""FFT zero padding: a tone's level is right wherever it falls between bins."""

MAX_SAMPLES = 4_000_000
"""Per sweep, after decimation."""

ATTENUATIONS = tuple(10.0 * k for k in range(8))
"""Input attenuator steps [dB], generic."""

VBW_SLOPE, VBW_OFFSET = 0.475, 0.62
"""Records per sweep for a video bandwidth: K = VBW_SLOPE · RBW/VBW + VBW_OFFSET."""

AVERAGES_GONE = (
    "SpectrumAnalyzer.averages is gone: the video bandwidth (vbw, auto_vbw) sets the"
    " records per sweep, as on an analyzer"
)
COUNT_RENAMED = "average_count is now sweep_count, as R&S names it (Sweep Count)"


def vbw_records(rbw: float, vbw: float) -> int:
    """Records per sweep for a video bandwidth: the Hann records, overlapped by half,
    whose power average scatters as a swept analyzer's trace does through a one-pole
    video filter ``vbw`` after a Gaussian RBW filter of noise bandwidth ``rbw``.

    That filter averages about (√2/π) RBW/VBW + 2/π independent readings of the noise,
    and K records count as (18/19) K + 0.05 of them (Welch, Hann, 50 % overlap), so
    K = 0.475 RBW/VBW + 0.62."""
    return max(1, round(VBW_SLOPE * rbw / vbw + VBW_OFFSET))


def unit_offset(units: str, rbw: float, dc_power: float) -> float | None:
    """dB that turn a level in dBm (in the RBW) into ``units``: dBm/Hz divides by the
    RBW, dBc/Hz also by the DC power [W]. None for dBc/Hz with no DC."""
    if units == "dBm":
        return 0.0
    density = -10 * math.log10(rbw)
    if units == "dBm/Hz":
        return density
    return density - 10 * math.log10(dc_power / 1e-3) if dc_power > 1e-30 else None


@dataclass
class SpectrumResult:
    """One sweep of an RF spectrum analyzer: the displayed trace and the full-resolution
    bins."""

    instrument: str
    source: str | None
    freq: np.ndarray
    """Display frequencies [Hz]."""

    level: np.ndarray
    """Displayed level [dBm in the RBW]."""

    rbw: float
    """Resolution (noise) bandwidth actually used [Hz]."""

    vbw: float
    """Video bandwidth actually used [Hz]."""

    start: float
    stop: float
    ref_level: float
    """Top of the screen [units]."""

    db_per_div: float
    detector: str
    records: int
    """Hann records power-averaged in this sweep: the VBW sets how many."""

    sweeps: int
    """Sweeps in the displayed trace (trace average / max hold)."""

    bin_freq: np.ndarray
    """FFT bins inside the span [Hz]."""

    bin_power: np.ndarray
    """Power in the RBW at each bin [W], this sweep."""

    bin_spacing: float
    dc_power: float = 0.0
    """V_DC²/R ahead of the DC block [W], the dBc/Hz reference; 0 when the DC is smaller
    than the input's AC (the light off, a generator's sine): there is none."""

    units: str = "dBm"
    """The screen's: dBm (in the RBW), dBm/Hz or dBc/Hz."""

    attenuation: float = 0.0
    """Input attenuation [dB]: the DANL rose by as much."""

    trace: str = "write"
    """Trace mode: write, average or max hold."""

    sweep_count: int = 1
    """Trace average: where the sweep counter stops."""

    lab_time: float = 0.0
    """The lab time at which the sweep began [s]; of several, the last one."""

    @property
    def averages(self) -> int:
        """The records of this sweep, under their former name (deprecated)."""
        import warnings

        warnings.warn(
            "SpectrumResult.averages is now SpectrumResult.records",
            DeprecationWarning,
            stacklevel=2,
        )
        return self.records

    @property
    def average_count(self) -> int:
        """The sweep count, under its former name (deprecated)."""
        import warnings

        warnings.warn(COUNT_RENAMED, DeprecationWarning, stacklevel=2)
        return self.sweep_count

    def psd(self) -> tuple[np.ndarray, np.ndarray]:
        """(frequency [Hz], one-sided power spectral density at the input [W/Hz])."""
        return self.bin_freq, self.bin_power / self.rbw

    @property
    def offset(self) -> float | None:
        """dB from ``level`` (dBm in the RBW) to ``units``; None for dBc/Hz with no DC
        at the input."""
        return unit_offset(self.units, self.rbw, self.dc_power)

    def _shown(self) -> tuple[float, str]:
        """(offset, unit) of the screen; dBm when dBc/Hz has no DC to refer to."""
        off = self.offset
        return (0.0, "dBm") if off is None else (off, self.units)

    @property
    def peak(self) -> tuple[float, float]:
        """(frequency [Hz], level [dBm]) of the highest display point."""
        k = int(np.argmax(self.level))
        return float(self.freq[k]), float(self.level[k])

    @property
    def median_level(self) -> float:
        """Median of the displayed trace [dBm in the RBW]: the noise floor when signals
        cover little of the span."""
        return float(np.median(self.level))

    def width(self, drop_db: float = 3.0) -> tuple[float, float]:
        """(lower, upper) frequencies where the trace has fallen ``drop_db`` below its
        peak, walking out from the peak. A peak at the start of the span
        (a self-homodyne beat at 0 Hz) gives the start frequency as the lower edge, so
        the upper edge alone is the one-sided width.
        """
        lv, f = self.level, self.freq
        k = int(np.argmax(lv))
        thr = lv[k] - drop_db

        def cross(i, j):  # interpolate between display points i (above) and j (below)
            a, b = lv[i], lv[j]
            return (
                float(f[i] + (f[j] - f[i]) * (a - thr) / (a - b))
                if a != b
                else float(f[j])
            )

        hi = k
        while hi < lv.size - 1 and lv[hi + 1] >= thr:
            hi += 1
        lo = k
        while lo > 0 and lv[lo - 1] >= thr:
            lo -= 1
        f_hi = cross(hi, hi + 1) if hi < lv.size - 1 else float(f[-1])
        f_lo = cross(lo, lo - 1) if lo > 0 else float(f[0])
        return f_lo, f_hi

    def power(self) -> float:
        """Power integrated over the span [W]."""
        return float(np.sum(self.bin_power) * self.bin_spacing / self.rbw)

    def fit_lorentzian(self, center: float | None = 0.0) -> dict:
        """Least-squares fit of S₀ / (1 + ((f − f₀)/γ)²) + S_floor to the PSD, in dB.

        ``center=0`` fits a self-homodyne beat (Lorentzian folded at DC: γ is the laser
        linewidth); ``center=None`` also fits f₀, for a heterodyne beat (γ is then half
        the full −3 dB width, i.e. again the laser linewidth). Bins within 3 RBW of DC
        are skipped: the input is AC-coupled. Returns {"hwhm", "center", "peak_psd",
        "floor_psd"} [Hz, W/Hz].
        """
        import warnings

        from scipy.optimize import OptimizeWarning, curve_fit

        f, psd = self.psd()
        keep = (f > 3 * self.rbw) & (psd > 0)
        f, lin = f[keep], psd[keep]
        y = 10 * np.log10(lin)
        k = int(np.argmax(lin))
        floor0 = float(np.median(lin[-max(1, lin.size // 10) :]))
        # first fall to half height
        below = np.flatnonzero(lin[k:] < (lin[k] + floor0) / 2)
        f0_guess = f[k] if center is None else center
        gamma0 = max(
            float(f[k + below[0]] - f0_guess) if below.size else f[-1] / 2, self.rbw
        )

        # Fitted in log10 of S₀, γ and S_floor: well conditioned (they span ~17 decades)
        # and positive. Bounded to the trace (levels within 3 decades of it, γ from a
        # tenth of a bin to ten spans), so a trace that is no Lorentzian cannot drive
        # them past 10³⁰⁸.
        def model(fq, a, b, c, f0):
            return 10 * np.log10(10**a / (1 + ((fq - f0) / 10**b) ** 2) + 10**c)

        low, high = math.log10(lin.min()) - 3, math.log10(lin.max()) + 3
        lower = [low, math.log10(np.diff(f).min() / 10), low]
        upper = [high, math.log10(10 * f[-1]), high]
        p0 = [
            math.log10(lin[k]),
            math.log10(gamma0),
            math.log10(max(floor0, lin[k] * 1e-12)),
        ]
        p0 = list(np.clip(p0, lower, upper))
        # a non-Lorentzian trace still gets its best fit
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", OptimizeWarning)
            if center is None:
                span = f[-1] - f[0]
                p, _ = curve_fit(
                    model,
                    f,
                    y,
                    p0=p0 + [f0_guess],
                    max_nfev=20000,
                    bounds=(lower + [f[0] - span], upper + [f[-1] + span]),
                )
            else:
                p, _ = curve_fit(
                    lambda fq, a, b, c: model(fq, a, b, c, center),
                    f,
                    y,
                    p0=p0,
                    max_nfev=20000,
                    bounds=(lower, upper),
                )
                p = (*p, center)
        return {
            "hwhm": 10 ** float(p[1]),
            "center": float(p[3]),
            "peak_psd": 10 ** float(p[0]),
            "floor_psd": 10 ** float(p[2]),
        }

    def fit_self_homodyne(self, tau_d: float, center: float = 0.0) -> dict:
        """Laser linewidth from a delayed self-homodyne (or, with ``center=f_AOM``,
        self-heterodyne) beat for any delay ``tau_d`` [s], including delays shorter than
        the coherence time.

        Fits, in dB, A·Δν/(Δν² + u²)·S₂(u) + S_floor with u = f − f₀ and S₂ = 1 −
        e^{−2πΔντd}[cos 2πuτd + (Δν/u) sin 2πuτd] (Chen et al., Sensors 24, 3656 (2024),
        Eqs. (28)–(31)). The model is the average over the interferometer's bias phase
        θ: a homodyne trace taken at one fixed θ is biased, so average spectra taken at
        θ and θ + π/2 first (:meth:`average`, :meth:`phoq.Runner.average_spectrum`).
        When τd ≪ 1/πΔν the linewidth only sets the fringe depth e^{−2πΔντd}, so the
        span should cover several fringes (period 1/τd). The fringes make the cost
        multimodal: the fit starts from a ladder of linewidths and keeps the best. Bins
        within 3 RBW of f₀ are skipped. Returns {"linewidth", "fringe_depth",
        "amplitude", "floor_psd", "rms_db", "tau_d", "center"}.
        """
        import warnings

        from scipy.optimize import OptimizeWarning, curve_fit

        if tau_d <= 0:
            raise ValueError(
                "tau_d must be the (positive) delay difference between the arms"
            )
        f, psd = self.psd()
        keep = (np.abs(f - center) > 3 * self.rbw) & (psd > 0)
        f, lin = f[keep], psd[keep]
        y = 10 * np.log10(lin)
        u = f - center

        def shape(dnu):  # A = 1
            s2 = 1 - np.exp(-2 * np.pi * dnu * tau_d) * (
                np.cos(2 * np.pi * u * tau_d)
                + 2 * np.pi * dnu * tau_d * np.sinc(2 * u * tau_d)
            )
            return dnu / (dnu**2 + u**2) * np.clip(s2, 0.0, None)

        # log10 of A, Δν and the floor: positive and well conditioned
        def model(_, a, b, c):
            return 10 * np.log10(10**a * shape(10**b) + 10**c)

        # the far end
        floor0 = float(np.median(lin[np.argsort(np.abs(u))[-max(1, lin.size // 10) :]]))
        span = float(np.max(np.abs(u)))
        best = None
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", OptimizeWarning)
            warnings.simplefilter("ignore", RuntimeWarning)
            for dnu0 in np.logspace(
                math.log10(self.rbw / 10), math.log10(3 * span), 13
            ):
                g = shape(dnu0)
                p0 = [
                    math.log10(
                        max(lin.max() - floor0, lin.max() * 1e-3) / max(g.max(), 1e-300)
                    ),
                    math.log10(dnu0),
                    math.log10(max(floor0, 1e-300)),
                ]
                try:
                    p, _ = curve_fit(model, f, y, p0=p0, maxfev=4000)
                except RuntimeError, ValueError:
                    continue
                cost = float(np.mean((model(f, *p) - y) ** 2))
                if np.isfinite(cost) and (best is None or cost < best[0]):
                    best = (cost, p)
        if best is None:
            raise RuntimeError("the self-homodyne fit did not converge")
        cost, (a, b, c) = best
        dnu = 10 ** float(b)
        return {
            "linewidth": dnu,
            "fringe_depth": math.exp(-2 * math.pi * dnu * tau_d),
            "amplitude": 10 ** float(a),
            "floor_psd": 10 ** float(c),
            "rms_db": math.sqrt(cost),
            "tau_d": tau_d,
            "center": center,
        }

    @classmethod
    def average(cls, results) -> SpectrumResult:
        """Power-average sweeps taken with the same analyzer settings into one result
        (e.g. at several bias phases of an interferometer, for
        :meth:`fit_self_homodyne`). Each result weighs the same, and a running trace
        average or max hold holds the sweeps before it too: clear the trace between
        them, as :meth:`phoq.Runner.average_spectrum` does."""
        results = list(results)
        if not results:
            raise ValueError("nothing to average")
        first = results[0]
        for r in results[1:]:
            if (
                r.bin_freq.shape != first.bin_freq.shape
                or r.freq.shape != first.freq.shape
                or r.rbw != first.rbw
            ):
                raise ValueError(
                    "spectra taken with different analyzer settings cannot be averaged"
                )
        k = len(results)
        level = 10 * np.log10(sum(10 ** (r.level / 10) for r in results) / k)
        return cls(
            first.instrument,
            first.source,
            first.freq,
            level,
            first.rbw,
            first.vbw,
            first.start,
            first.stop,
            first.ref_level,
            first.db_per_div,
            first.detector,
            sum(r.records for r in results),
            k,
            first.bin_freq,
            sum(r.bin_power for r in results) / k,
            first.bin_spacing,
            sum(r.dc_power for r in results) / k,
            first.units,
            first.attenuation,
            lab_time=results[-1].lab_time,
        )

    def summary(self) -> str:
        f0, l0 = self.peak
        lo, hi = self.width(3.0)
        p = self.power()
        off, unit = self._shown()
        return (
            f"{self.instrument}: {fmt_si(self.start, 'Hz')} …"
            f" {fmt_si(self.stop, 'Hz')}, RBW {fmt_si(self.rbw, 'Hz')}, VBW"
            f" {fmt_si(self.vbw, 'Hz')},"
            f" {self.detector.replace('rms', 'RMS')} detector, atten"
            f" {self.attenuation:g} dB\n"
            f"  {self.source or 'no input'}: peak"
            f" {l0 + off:.1f} {unit} at {fmt_si(f0, 'Hz')}, −3 dB {fmt_si(lo, 'Hz')} …"
            f" {fmt_si(hi, 'Hz')}, median {self.median_level + off:.1f} {unit},"
            f" {10 * math.log10(max(p, 1e-30) / 1e-3):.1f} dBm in the span"
        )

    def plot(self, ax=None):
        """Matplotlib plot of the trace against frequency in the analyzer's units, on
        its own scale, in the dark_background style."""
        import matplotlib.pyplot as plt

        off, shown = self._shown()
        with plt.style.context("dark_background"):
            ax = ax or plt.subplots(figsize=(8, 3.6))[1]
            scale, unit = next(
                (
                    (s, u)
                    for s, u in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz"))
                    if self.stop >= s
                ),
                (1.0, "Hz"),
            )
            ax.plot(self.freq / scale, self.level + off, color=CH_COLORS[0], lw=1.2)
            ax.set(
                xlabel=f"frequency [{unit}]",
                ylabel=(
                    f"level [dBm in {fmt_si(self.rbw, 'Hz')}]"
                    if shown == "dBm"
                    else f"level [{shown}]"
                ),
                title=self.instrument,
                xlim=(self.start / scale, self.stop / scale),
                ylim=(self.ref_level - 10 * self.db_per_div, self.ref_level),
            )
            ax.grid(alpha=0.3)
        return ax

    def to_json(self) -> dict:
        f0, l0 = self.peak
        lo, hi = self.width(3.0)
        off, p, dc = self.offset, self.power(), self.dc_power
        relative = self.units == "dBc/Hz"
        meas = {
            "peak_freq": f0,
            "peak_level": None if off is None else l0 + off,
            "median_level": None if off is None else self.median_level + off,
            "w3_lo": lo,
            "w3_hi": hi,
            # dBc/Hz: the noise integrated over the span relative to the DC, dBc
            "span_level": (
                None
                if off is None
                else 10 * math.log10(max(p, 1e-30) / (dc if relative else 1e-3))
            ),
        }
        if off is None:  # dBc/Hz with no DC to refer to: no trace, nothing to read
            meas = dict.fromkeys(meas)
        elif lo <= self.start + 1e-3 * (self.stop - self.start) and hi < self.stop:
            # a line folded at DC (self-homodyne): its Lorentzian half width is the
            # linewidth
            try:
                hwhm = self.fit_lorentzian(0.0)["hwhm"]
                # narrower is unresolved, wider is no line in this span
                if self.rbw <= hwhm <= self.stop:
                    meas["fit_hwhm"] = hwhm
            except RuntimeError, ValueError:
                pass
        return {
            "kind": "spectrum",
            "instrument": self.instrument,
            "source": self.source,
            "lab_time": self.lab_time,
            "start": self.start,
            "stop": self.stop,
            "rbw": self.rbw,
            "vbw": self.vbw,
            "ref_level": self.ref_level,
            "attenuation": self.attenuation,
            "db_per_div": self.db_per_div,
            "detector": self.detector,
            "records": self.records,
            "sweeps": self.sweeps,
            "trace": self.trace,
            "sweep_count": self.sweep_count,
            "units": self.units,
            "span_unit": "dBc" if relative else "dBm",
            "dc_dbm": 10 * math.log10(dc / 1e-3) if dc > 1e-30 else None,
            # dBc/Hz with no DC at the input: nothing to draw
            "n": 0 if off is None else int(self.level.size),
            "data": (
                ""
                if off is None
                else base64.b64encode(
                    np.asarray(self.level + off, dtype="<f4").tobytes()
                ).decode()
            ),
            "meas": meas,
        }


class SpectrumAnalyzer(Recorder, Component):
    """RF (electrical) spectrum analyzer: the power in the resolution bandwidth against
    frequency, in dBm into an AC-coupled input of ``input_impedance``.

    FFT method (docs/README.md, "RF spectrum analyzer"): anti-alias filter and decimate
    to f_s = 2.56 f_stop, Hann records of N = 1.5 f_s / RBW samples, as many as the
    video bandwidth asks (:func:`vbw_records`) power-averaged with 50 % overlap, then
    ``points`` display points through the ``detector``. The input attenuator follows
    the reference level unless set by hand; every dB of it raises the displayed noise
    floor by a dB.
    """

    category = "instrument"
    prefix = "ESA"
    label = "RF spectrum analyzer"
    description = "Electrical spectrum: RBW, VBW, averaging, dBm into 50 Ω"
    inputs = ("inp",)

    bom_params = ("noise_floor", "input_impedance")

    running = Param(True, label="Run")
    start_freq = Param(
        0.0,
        unit="Hz",
        label="Start frequency",
        min=0.0,
        max=50e9,
        display=("MHz", 1e-6),
    )
    stop_freq = Param(
        50e6,
        unit="Hz",
        label="Stop frequency",
        min=1e3,
        max=50e9,
        presets=FREQS,
        log=True,
    )
    rbw = Param(
        100e3,
        unit="Hz",
        label="Resolution bandwidth",
        min=1.0,
        max=10e6,
        presets=RBWS,
        log=True,
        doc="Noise bandwidth of the resolution filter: one record lasts 1.5 / RBW",
    )
    auto_vbw = Param(
        True,
        label="Auto VBW",
        doc=(
            "The video bandwidth follows the RBW, VBW = RBW: one record per sweep. Off:"
            " the VBW set by hand"
        ),
    )
    vbw = Param(
        10e3,
        unit="Hz",
        label="Video bandwidth",
        min=1.0,
        max=10e6,
        presets=RBWS,
        log=True,
        doc=(
            "Used with auto VBW off. Smooths the noise within each sweep, as an"
            " analyzer's video filter does: the trace scatters less as RBW/VBW grows,"
            " and its level stays. phoq power-averages about 0.475 RBW/VBW + 0.62"
            " records per sweep, the count that scatters as a one-pole video filter"
        ),
    )
    detector = Param(
        "peak",
        choices=("peak", "rms", "sample"),
        renamed={"average": "rms"},
        doc=(
            "How the bins in each display point's bucket become one value: peak for"
            " tones, RMS (the mean power, as R&S names it) for noise"
        ),
    )
    trace = Param(
        "write",
        choices=("write", "average", "max hold"),
        doc=(
            "write: each sweep replaces the trace; average: running mean over the sweep"
            " count; max hold: the largest seen"
        ),
    )
    sweep_count = Param(
        100,
        label="Sweep count",
        min=1,
        max=10000,
        presets=(1, 2, 5, 10, 20, 50, 100, 200, 500, 1000),
        doc=(
            "Sweeps in the trace average. Once that many are in, it runs on as an"
            " analyzer's does in continuous sweep: each new sweep weighs 1/count and"
            " the sweep counter stays at the count, so the trace still follows a change"
        ),
    )
    units = Param(
        "dBm",
        choices=("dBm", "dBm/Hz", "dBc/Hz"),
        label="Units",
        doc=(
            "dBm: the power in the RBW. dBm/Hz: that power over the RBW, a noise density"
            " (a tone then moves with the RBW). dBc/Hz: the density over the DC power at"
            " the input, read ahead of the DC block (none when the DC is smaller than the"
            " AC); on a photodetector, the RIN of the detected light with the detector's"
            " and the analyzer's noise, not corrected for the detector's response. The"
            " reference level follows"
        ),
    )
    ref_level = Param(
        0.0,
        unit="dBm",
        label="Reference level",
        min=-200.0,
        max=40.0,
        doc="Top of the screen, in the display units",
    )
    auto_attenuation = Param(
        True,
        label="Auto attenuation",
        doc=(
            "The input attenuator follows the reference level, as on an analyzer: the"
            " least attenuation, in 10 dB steps, that keeps a tone at the top of the"
            " screen at or below the max mixer level. Off: the attenuation set by hand"
        ),
    )
    attenuation = Param(
        10.0,
        unit="dB",
        label="Input attenuation",
        min=0.0,
        max=ATTENUATIONS[-1],
        presets=ATTENUATIONS,
        doc=(
            "Used with auto attenuation off. Each dB raises the displayed noise floor by"
            " a dB; a signal keeps its level, as the IF gain makes up for the loss"
        ),
    )
    max_mixer_level = Param(
        -10.0,
        unit="dBm",
        label="Max mixer level",
        min=-50.0,
        max=10.0,
        doc=(
            "Auto attenuation: the most a tone at the reference level may bring to the"
            " first mixer; a generic default"
        ),
    )
    db_per_div = Param(
        10.0,
        unit="dB",
        label="Scale / div",
        min=0.1,
        max=20.0,
        presets=(1.0, 2.0, 5.0, 10.0),
    )
    points = Param(
        1001,
        label="Display points",
        min=101,
        max=10001,
        presets=(101, 201, 501, 1001, 2001, 5001),
    )
    time_bin = Param(
        1e-9,
        unit="s",
        label="Time bin for clicks",
        min=1e-12,
        max=1e-3,
        presets=(1e-11, 1e-10, 1e-9, 1e-8),
        log=True,
        display=("ns", 1e9),
        doc=(
            "How finely a single-photon detector is simulated: shorter bins are more"
            " accurate and slower. High stop frequencies use shorter ones by"
            " themselves."
        ),
    )
    input_impedance = Param(50.0, unit="Ω", label="Input impedance", min=1.0, max=1e6)
    noise_floor = Param(
        -150.0,
        unit="dBm/Hz",
        label="Noise floor (DANL)",
        min=-200.0,
        max=-60.0,
        doc=(
            "Displayed average noise level at 0 dB input attenuation, added at the"
            " input as white noise; the attenuation adds to it. A generic default"
            " (analyzers span about −140 … −165 dBm/Hz)"
        ),
    )

    def __init__(self, name: str | None = None, **params):
        self._trace: np.ndarray | None = None
        """Displayed trace in W, for trace average / max hold."""

        self._sweeps = 0
        self._dc_power = 0.0
        """The last sweep's, for converting the reference level."""

        self._units = None
        """The units the reference level is in; None while building."""

        super().__init__(name, **params)
        self._units = self.units

    def _build(self):
        self.add_port("inp", "electrical", "in", "RF input")

    def set(self, **params) -> SpectrumAnalyzer:
        """As Component.set, units first: they move the reference level, which a
        ``ref_level`` given with them then overrides. ``averages`` (deprecated), the
        records per sweep before the video bandwidth set them, becomes the VBW that
        gives as many; ``average_count`` (deprecated) is ``sweep_count``."""
        if "units" in params:
            params = {"units": params.pop("units"), **params}
        averages = params.pop("averages", None)
        count = params.pop("average_count", None)
        super().set(**params)
        if averages is not None:
            self.averages = averages
        if count is not None:
            self.average_count = count
        return self

    @property
    def average_count(self) -> int:
        """The sweep count, under its former name (deprecated)."""
        import warnings

        warnings.warn(COUNT_RENAMED, DeprecationWarning, stacklevel=2)
        return self.sweep_count

    @average_count.setter
    def average_count(self, count: int) -> None:
        import warnings

        warnings.warn(COUNT_RENAMED, DeprecationWarning, stacklevel=2)
        self.sweep_count = count

    @property
    def averages(self) -> int:
        """Records per sweep, now set by the video bandwidth (deprecated)."""
        import warnings

        warnings.warn(
            f"{AVERAGES_GONE}; record()[2] reads them", DeprecationWarning, stacklevel=2
        )
        return self.record()[2]

    @averages.setter
    def averages(self, k: int) -> None:
        import warnings

        spec = self.param_specs()["vbw"]
        vbw = VBW_SLOPE * self.record()[3] / (max(1, int(k)) - VBW_OFFSET)
        self.set(auto_vbw=False, vbw=min(max(vbw, spec.min), spec.max))
        warnings.warn(
            f"{AVERAGES_GONE}: averages={k} became vbw={fmt_si(self.vbw, 'Hz')},"
            f" {self.record()[2]} records per sweep",
            DeprecationWarning,
            stacklevel=2,
        )

    def param_units(self) -> dict[str, str]:
        return {"ref_level": self.units}

    def _param_changed(self, name: str) -> None:
        if name == "units" and self._units is not None:
            # the reference level follows, as on an analyzer: the trace stays in place
            old, new = (self._offset(u) for u in (self._units, self.units))
            self._units = self.units
            spec = self.param_specs()["ref_level"]
            ref = round(self.ref_level + new - old, 2)
            self.ref_level = min(max(ref, spec.min), spec.max)
        if name != "running":
            self.clear_trace()
        super()._param_changed(name)

    def clear_trace(self) -> None:
        """Restart trace averaging and max hold."""
        self._trace, self._sweeps = None, 0

    def rewind(self) -> None:
        super().rewind()
        self.clear_trace()
        self._dc_power = 0.0

    def _offset(self, units: str) -> float:
        """dB from dBm in the RBW to ``units``, against the last sweep's DC (1 mW before
        there is one)."""
        dc = self._dc_power if self._dc_power > 1e-30 else 1e-3  # none seen yet
        return unit_offset(units, self.record()[3], dc)

    def input_attenuation(self) -> float:
        """The input attenuation in use [dB]: set by hand, or auto the least step that
        keeps a tone at the reference level (in dBm, whatever the units) at or below
        ``max_mixer_level`` at the first mixer."""
        if not self.auto_attenuation:
            return self.attenuation
        need = self.ref_level - self._offset(self.units) - self.max_mixer_level
        return next((a for a in ATTENUATIONS if a >= need - 1e-9), ATTENUATIONS[-1])

    def ui_fields(self):
        atten = "max_mixer_level" if self.auto_attenuation else "attenuation"
        vbw = [] if self.auto_vbw else ["vbw"]
        count = ["sweep_count"] if self.trace == "average" else []
        return [
            "running", "start_freq", "stop_freq", "rbw", "auto_vbw", *vbw, "detector",
            *(["time_bin"] if self._spds() else []),
            "trace", *count, "units", "ref_level", "auto_attenuation", atten,
            "db_per_div", "points", "input_impedance", "noise_floor",
        ]  # fmt: skip

    def _input(self):
        peer = self.ports["inp"].peer
        src = peer.component if peer is not None else None
        ok = (
            Photodiode,
            BalancedPhotodetector,
            SinglePhotonDetector,
            ArbitraryWaveformGenerator,
            DCPowerSupply,
        )
        return (src, peer.name) if isinstance(src, ok) else None

    def record(self) -> tuple[float, int, int, float]:
        """(sample rate, samples per record, records per sweep, effective RBW) for the
        settings.

        The video bandwidth sets the records per sweep (:func:`vbw_records`). The sweep
        is capped at MAX_SAMPLES: fewer records (a wider VBW) first, then a coarser
        RBW."""
        fs = 2.56 * self.stop_freq
        n = max(16, int(round(1.5 * fs / self.rbw)))
        n = min(n, MAX_SAMPLES)
        hop = n // 2
        rbw = 1.5 * fs / n
        k = vbw_records(rbw, rbw if self.auto_vbw else self.vbw)
        return fs, n, max(1, min(k, (MAX_SAMPLES - n) // hop + 1)), rbw

    def video_bandwidth(self) -> float:
        """The VBW in use [Hz]: set by hand, or with auto VBW the RBW in use; wider when
        a capped sweep has fewer records than the VBW asks for (:meth:`record`)."""
        k, rbw = self.record()[2:]
        vbw = rbw if self.auto_vbw else self.vbw
        return vbw if k >= vbw_records(rbw, vbw) else VBW_SLOPE * rbw / (k - VBW_OFFSET)

    def info(self):
        fs, n, k, rbw = self.record()
        att = self.input_attenuation()
        out = {
            "Sweep": f"{fmt_si(fs, 'S/s')}, {k} × {fmt_si(n / fs, 's')} records",
            "RBW used": fmt_si(rbw, "Hz"),
            "VBW used": (
                f"{fmt_si(self.video_bandwidth(), 'Hz')}"
                f" ({'auto' if self.auto_vbw else 'by hand'})"
            ),
            "Input attenuation": (
                f"{att:g} dB ({'auto' if self.auto_attenuation else 'by hand'})"
            ),
            "DANL": f"{self.noise_floor + att:g} dBm/Hz, the attenuation included",
        }
        if self.trace == "average":
            out["Trace"] = f"average of {self._sweeps}/{self.sweep_count} sweeps"
        elif self.trace != "write":
            out["Trace"] = f"{self.trace} of {self._sweeps} sweeps"
        return out

    def _spds(self) -> list:
        """The single-photon detector on its input, if there is one."""
        d, _ = self._input() or (None, "")
        return [d] if isinstance(d, SinglePhotonDetector) else []

    def _click_bins(self) -> tuple[int, float]:
        """How many equal bins a single-photon detector is simulated in for each sample
        of the signal, and their width [s]: ``time_bin`` at most."""
        fs, n, k, _ = self.record()
        n = (n + (k - 1) * (n // 2)) * DECIMATE
        dts = 1.0 / (fs * DECIMATE)
        k = max(1, min(math.ceil(dts / self.time_bin - 1e-9), CLICK_BINS // n))
        return k, dts / k

    def report_warnings(self, net: Network) -> list[str]:
        """A warning if the clicks on its input are simulated in long time bins."""
        width = self._click_bins()[1]
        return _long_bins(self, self._spds(), width, "Use a wider RBW")

    def _signal(self, net: Network, rng: np.random.Generator, fs, total: int, began):
        """``total`` samples at ``fs`` of the input voltage across the analyzer's input,
        from the lab time ``began`` on. A generator: with a single-photon detector it
        yields between pieces."""
        src = self._input()
        if src is None:
            return np.zeros(total)
        d, port = src
        pad = 64  # FIR transient at both ends of the decimated record
        dts = 1.0 / (fs * DECIMATE)
        settle = (
            d.settle_time if isinstance(d, (Photodiode, BalancedPhotodetector)) else 0.0
        )
        warm = _warm_up(settle, dts, fine=50_000)
        n = (total + 2 * pad) * DECIMATE
        t0 = LabTimes(began, -pad / fs)
        t, dts, at = _time_grid(t0, n, dts, np.array([dts]), warm)
        if isinstance(d, SinglePhotonDetector):
            k, width = self._click_bins()
            mean = lambda d, v: v.reshape(-1, k).mean(axis=1)  # noqa: E731
            x = (yield from _clicks(net, [d], t0, n, k, width, rng, mean, {}))[d]
        elif isinstance(d, (Photodiode, BalancedPhotodetector)):
            fields = synthesize(net, {d}, t, dts, rng)
            # a voltage source behind its output impedance
            if isinstance(d, BalancedPhotodetector):
                r = self.input_impedance
                x = (
                    d.detect(fields[d], dts, rng, t.size)[port]
                    * r
                    / (r + d.output_impedance(port))
                )
            else:
                # current → volts
                x = d.detect(fields[d], dts, rng, t.size) * self.input_impedance
        else:  # a generator or supply output straight into the analyzer
            d.start(rng)
            x = np.asarray(d.voltage(port, t), dtype=float)
        x = resample_poly(x[at], 1, DECIMATE)  # anti-alias low-pass + decimation
        return x[pad : pad + total]

    def acquire(self, net: Network, rng: np.random.Generator) -> SpectrumResult:
        """One sweep (docs/README.md, "RF spectrum analyzer")."""
        return _finish(self.sweep(net, rng))

    def sweep(self, net: Network, rng: np.random.Generator):
        """One sweep, as a generator like the oscilloscope's."""
        fs, n, k, rbw = self.record()
        hop, R = n // 2, self.input_impedance
        total = n + (k - 1) * hop
        began = self.next_start()
        v = yield from self._signal(net, rng, fs, total, began)
        self.recorded_until = began + Fraction(total / fs)
        dc = float(v.mean())
        v = v - dc  # AC-coupled input: the DC photocurrent is blocked
        self._dc_power = dc**2 / R if dc**2 > v.var() else 0.0  # the dBc/Hz reference
        # one-sided voltage PSD of the instrument [V²/Hz], raised by the attenuator
        danl = 10 ** ((self.noise_floor + self.input_attenuation() - 30) / 10) * R
        v = v + math.sqrt(danl * fs / 2) * rng.standard_normal(total)

        # periodic Hann, equivalent noise bandwidth 1.5 f_s / N
        w = np.hanning(n + 1)[:-1]
        segs = v[np.arange(k)[:, None] * hop + np.arange(n)[None, :]] * w
        nfft = n * ZERO_PAD
        power = (
            (np.abs(np.fft.rfft(segs, nfft, axis=1)) ** 2).mean(axis=0)
            * 2
            / (w.sum() ** 2 * R)
        )
        power[0] /= 2
        f = np.arange(power.size) * fs / nfft

        stop = self.stop_freq
        start = min(self.start_freq, stop * (1 - 1e-6))
        fd = np.linspace(start, stop, self.points)
        shown = self._detect(f, power, fd)
        if (
            self.trace == "average"
            and self._trace is not None
            and self._trace.size == shown.size
        ):
            # from sweep_count sweeps on, each new one weighs 1/sweep_count
            n = min(self._sweeps, self.sweep_count - 1)
            self._trace = (self._trace * n + shown) / (n + 1)
            self._sweeps = n + 1
        elif (
            self.trace == "max hold"
            and self._trace is not None
            and self._trace.size == shown.size
        ):
            self._trace = np.maximum(self._trace, shown)
            self._sweeps += 1
        else:
            self._trace, self._sweeps = shown, 1
        inside = (f >= start) & (f <= stop)
        peer = self.ports["inp"].peer
        return SpectrumResult(
            self.name,
            peer.component.name if peer is not None else None,
            fd,
            10 * np.log10(np.maximum(self._trace, 1e-30) / 1e-3),
            rbw,
            self.video_bandwidth(),
            start,
            stop,
            self.ref_level,
            self.db_per_div,
            self.detector,
            k,
            self._sweeps,
            f[inside],
            power[inside],
            fs / nfft,
            self._dc_power,
            self.units,
            self.input_attenuation(),
            self.trace,
            self.sweep_count,
            float(began),
        )

    def _detect(self, f: np.ndarray, power: np.ndarray, fd: np.ndarray) -> np.ndarray:
        """Power at each display frequency from the FFT bins in its bucket
        (detector mode)."""
        # sample detector, and buckets narrower than a bin
        out = np.interp(fd, f, power)
        if self.detector == "sample" or fd.size < 2:
            return out
        half = (fd[1] - fd[0]) / 2
        edges = np.concatenate(
            ([fd[0] - half], (fd[:-1] + fd[1:]) / 2, [fd[-1] + half])
        )
        idx = np.searchsorted(f, edges)
        counts = np.diff(idx)
        full = counts > 0
        if full.any():
            starts = idx[:-1][full]
            part = power[: idx[-1]]
            if self.detector == "peak":
                out[full] = np.maximum.reduceat(part, starts)
            else:
                out[full] = np.add.reduceat(part, starts) / counts[full]
        return out
