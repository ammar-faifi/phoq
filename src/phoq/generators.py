"""Electrical signal sources. The arbitrary waveform generator is the only thing that
drives modulators."""

from __future__ import annotations

import math
import warnings
from fractions import Fraction

import numpy as np
from scipy.special import ndtr

from .core import Component, Param
from .labtime import LabTimes
from .units import GAUSS_RISE, fmt_si, seq125

CHANNELS = ("ch1", "ch2")
SHAPES = ("dc", "sine", "square", "pulse", "triangle", "ramp", "pattern")
DUTY_DOC = (
    "Square and pulse: the fraction of each period at the high level. A square wave"
    " rises at the period's start; a pulse is centered on it"
)
"""The duty cycle's tooltip, the same on both outputs."""
TRIGGERS = ("aligned", "laser", "free")
DAY = 86_400.0
"""A free-running generator was switched on within the last day before lab time 0 [s]."""


class ArbitraryWaveformGenerator(Component):
    """Two-channel arbitrary waveform generator (AWG).

    Each output has a shape, a frequency (the symbol rate for a loaded pattern), a
    peak-to-peak amplitude, an offset, and a delay. Connect an output to a modulator's
    ``rf`` port::

        fg = setup.add(ArbitraryWaveformGenerator())
        setup.connect(fg.ch1, pm.rf)
        fg.set(ch1_shape="sine", ch1_freq=1e9, ch1_vpp=2.0)
        levels = im.voltage_for(np.where(bits, 1.0, 0.0))
        fg.set_pattern("ch2", levels, rate=laser.rep_rate)

    Time base (``trigger``): *aligned* locks the generator to the laser's pulse clock
    with its delay already calibrated, so pattern symbol k meets pulse k inside whatever
    modulator the channel drives. The calibration holds at the reference temperature:
    in a warmer room the pulses reach the modulator later by what the room adds to the
    fibers' delay, and meet the pattern that much off. *laser* is locked to the laser
    clock as it leaves the laser, and you set ``chN_delay`` yourself. Symbol k of a
    pattern is centered on t = k / rate. *free* runs on a clock of its own: it was
    switched on at a random moment of the day before lab time 0, and its rate is off by
    its ``freq_error``. At 0 ppm it stands still against a laser of the same rate, and
    the report says so: on a bench two clocks drift apart.

    Square waves and pulses spend a fraction ``chN_duty`` of each period, the duty
    cycle, at the high level and the rest at the low level. A square wave rises at the
    start of each period. Pulse k is centered on t = k / f, f being ``chN_freq``, like
    symbol k of a pattern: on the aligned time base at the laser's repetition rate,
    each pulse is centered on the laser pulse it meets, as a pulse carver needs, where
    a square wave would switch at that pulse's center. ``chN_phase`` and ``chN_delay``
    move a pulse off center.

    ``rise_time`` and ``jitter`` are the output's. Every edge of a pattern, a square
    wave or a pulse is an error-function step with that 10–90 % rise time, rising and
    falling alike, and is moved by its own Gaussian time error of that RMS. Both are
    zero by default: ideal steps on an ideal clock.

    It used to be called ``FunctionGenerator``: that name still works, with a
    deprecation warning, and saved setups and presets that use it load as an
    ArbitraryWaveformGenerator.
    """

    category = "instrument"
    prefix = "AWG"
    label = "Arbitrary waveform generator"
    description = (
        "2-channel AWG: dc / sine / square / pulse / triangle / ramp / pattern"
    )
    outputs = CHANNELS
    signal_unit = "V"

    bom_params = ("rise_time", "jitter")
    bom_if_set = ("rise_time", "jitter")

    trigger = Param(
        "aligned",
        choices=TRIGGERS,
        label="Time base",
        doc=(
            "aligned: symbol k meets pulse k at the driven modulator, as calibrated at"
            " the reference temperature; laser: locked to the laser clock, set delays"
            " by hand; free: on a clock of its own, from a random start"
        ),
    )
    freq_error = Param(
        0.0,
        unit="ppm",
        label="Frequency error",
        min=-1000.0,
        max=1000.0,
        presets=(0.0, 0.1, 1.0, 10.0),
        doc=(
            "How much faster than it should the generator's clock runs while it is"
            " free-running. At 1 ppm and 1 GBd it gains a symbol every millisecond on"
            " the laser's clock; at 0 the two stand still"
        ),
    )
    rise_time = Param(
        0.0,
        unit="s",
        label="Rise time (10–90 %)",
        min=0.0,
        max=1e-3,
        display=("ps", 1e12),
        doc=(
            "Of every edge of a pattern, a square wave or a pulse, rising and falling"
            " alike: an error-function step. 0 = ideal steps"
        ),
    )
    jitter = Param(
        0.0,
        unit="s",
        label="Jitter (RMS)",
        min=0.0,
        max=1e-6,
        display=("ps", 1e12),
        doc=(
            "Random timing jitter: every edge of a pattern, a square wave or a pulse"
            " moves by its own Gaussian time error. 0 = an ideal clock"
        ),
    )
    ch1_enabled = Param(True, label="CH1 output")
    ch1_shape = Param("sine", choices=SHAPES, label="CH1 shape")
    ch1_freq = Param(
        10e6,
        unit="Hz",
        label="CH1 frequency / symbol rate",
        min=1e-6,
        max=50e9,
        presets=seq125(1e-3, 10e9),
        log=True,
    )
    ch1_vpp = Param(2.0, unit="V", label="CH1 amplitude (pk-pk)", min=0.0, max=20.0)
    ch1_offset = Param(0.0, unit="V", label="CH1 offset", min=-10.0, max=10.0)
    ch1_duty = Param(0.5, label="CH1 duty cycle", min=0.01, max=0.99, doc=DUTY_DOC)
    ch1_phase = Param(0.0, unit="deg", label="CH1 phase", min=-360.0, max=360.0)
    ch1_delay = Param(
        0.0, unit="s", label="CH1 delay", min=-1e-3, max=1e-3, display=("ns", 1e9)
    )
    ch2_enabled = Param(True, label="CH2 output")
    ch2_shape = Param("sine", choices=SHAPES, label="CH2 shape")
    ch2_freq = Param(
        10e6,
        unit="Hz",
        label="CH2 frequency / symbol rate",
        min=1e-6,
        max=50e9,
        presets=seq125(1e-3, 10e9),
        log=True,
    )
    ch2_vpp = Param(2.0, unit="V", label="CH2 amplitude (pk-pk)", min=0.0, max=20.0)
    ch2_offset = Param(0.0, unit="V", label="CH2 offset", min=-10.0, max=10.0)
    ch2_duty = Param(0.5, label="CH2 duty cycle", min=0.01, max=0.99, doc=DUTY_DOC)
    ch2_phase = Param(0.0, unit="deg", label="CH2 phase", min=-360.0, max=360.0)
    ch2_delay = Param(
        0.0, unit="s", label="CH2 delay", min=-1e-3, max=1e-3, display=("ns", 1e9)
    )

    def __init__(self, name: str | None = None, **params):
        self.patterns: dict[str, np.ndarray | None] = {ch: None for ch in CHANNELS}
        super().__init__(name, **params)

    def _build(self):
        for ch in CHANNELS:
            self.add_port(ch, "electrical", "out", f"{ch.upper()} out")

    def ui_fields(self):
        fields = ["trigger", "rise_time", "jitter"]
        if self.trigger == "free":
            fields.insert(1, "freq_error")
        for ch in CHANNELS:
            shape = getattr(self, f"{ch}_shape")
            fields += [f"{ch}_enabled", f"{ch}_shape"]
            if shape != "dc":
                fields += [f"{ch}_freq", f"{ch}_vpp"]
            fields.append(f"{ch}_offset")
            if shape in ("square", "pulse"):
                fields.append(f"{ch}_duty")
            # a pulse's phase moves it off the center of its period
            if shape in ("sine", "pulse", "triangle", "ramp"):
                fields.append(f"{ch}_phase")
            # a pattern's or a pulse's delay trims it against the laser's pulses
            if self.trigger != "aligned" or shape in ("pattern", "pulse"):
                fields.append(f"{ch}_delay")
        return fields

    # ---- programming -----------------------------------------------------------------
    def _check(self, channel: str) -> str:
        if channel not in CHANNELS:
            raise ValueError(
                f"{self.name}: channel must be one of {CHANNELS}, not {channel!r}"
            )
        return channel

    def set_pattern(
        self, channel: str, volts, rate: float | None = None
    ) -> ArbitraryWaveformGenerator:
        """Load an arbitrary waveform, one voltage per symbol, and switch the channel to
        it.

        The amplitude and offset are set from the pattern's extremes; the stored samples
        are normalized, so changing ``chN_vpp`` later rescales the pattern like on a
        real AWG.
        """
        ch = self._check(channel)
        v = np.asarray(volts, dtype=float).ravel()
        if v.size == 0:
            raise ValueError(f"{self.name}: pattern must have at least one symbol")
        lo, hi = float(v.min()), float(v.max())
        vpp, offset = hi - lo, (hi + lo) / 2
        self.patterns[ch] = (v - offset) / (vpp / 2) if vpp > 0 else np.zeros(v.size)
        params = {f"{ch}_shape": "pattern", f"{ch}_vpp": vpp, f"{ch}_offset": offset}
        if rate is not None:
            params[f"{ch}_freq"] = rate
        self.set(**params)
        self._param_changed(f"{ch}_pattern")
        return self

    def pattern_volts(self, channel: str) -> np.ndarray | None:
        """The loaded pattern in volts (after the current amplitude and offset)."""
        ch = self._check(channel)
        pat = self.patterns[ch]
        if pat is None:
            return None
        return getattr(self, f"{ch}_offset") + 0.5 * getattr(self, f"{ch}_vpp") * pat

    # ---- signal ----------------------------------------------------------------------
    def is_static(self, channel: str) -> bool:
        ch = self._check(channel)
        shape = getattr(self, f"{ch}_shape")
        return (
            (not getattr(self, f"{ch}_enabled"))
            or shape == "dc"
            or (shape == "pattern" and self.patterns[ch] is None)
        )

    def static_voltage(self, channel: str) -> float:
        ch = self._check(channel)
        return getattr(self, f"{ch}_offset") if getattr(self, f"{ch}_enabled") else 0.0

    def voltage(self, channel: str, t_mod, t_emit=None) -> np.ndarray:
        """Output voltage [V] at the driven device.

        ``t_mod`` is the time at that device; ``t_emit`` the time the light passing it
        left the laser (used by the *aligned* time base). Pass only ``t_mod`` to look at
        the raw output.
        """
        ch = self._check(channel)
        base = t_emit if (self.trigger == "aligned" and t_emit is not None) else t_mod
        tau = LabTimes.of(base) - getattr(self, f"{ch}_delay")
        f = getattr(self, f"{ch}_freq")
        if self.trigger == "free":
            on_for = Fraction(DAY * self.history.uniform("start"))
            tau = LabTimes(tau.start + on_for, tau.after)
            f *= 1 + 1e-6 * self.freq_error
        return self._shape(ch, tau, f)

    def waveform(self, channel: str, n: int = 512) -> np.ndarray:
        """One period of the output (or every symbol of a pattern), for averaging and
        display."""
        ch = self._check(channel)
        f = getattr(self, f"{ch}_freq")
        if getattr(self, f"{ch}_shape") == "pattern" and self.patterns[ch] is not None:
            tau = np.arange(self.patterns[ch].size) / f
        else:
            tau = np.arange(n) / (n * f)
        return self._shape(ch, tau, f)

    def _shape(self, ch: str, tau, f: float) -> np.ndarray:
        """The channel's output ``tau`` [s] after the generator was switched on, with
        its clock at the frequency ``f``."""
        g = lambda key: getattr(self, f"{ch}_{key}")  # noqa: E731
        shape, offset, amp = g("shape"), g("offset"), 0.5 * g("vpp")
        n, tau = LabTimes.of(tau).periods(f)  # from symbol or cycle n on
        if not g("enabled"):
            return np.zeros(tau.shape)
        if shape == "dc":
            return np.full(tau.shape, offset)
        if shape == "pattern":
            pat = self.patterns[ch]
            if pat is None:
                return np.full(tau.shape, offset)
            if self.rise_time > 0 or self.jitter > 0:
                return offset + amp * self._pattern_edges(ch, pat, n, tau * f, f)
            k = n % pat.size + np.rint(tau * f).astype(np.int64)
            return offset + amp * pat[k % pat.size]
        cycles = tau * f + g("phase") / 360.0
        if shape == "pulse":  # pulse k centered on k / f, as symbol k of a pattern
            cycles = cycles + 0.5 * g("duty")
        frac = cycles - np.floor(cycles)
        if shape == "sine":
            return offset + amp * np.sin(2 * np.pi * cycles)
        if shape in ("square", "pulse"):
            if self.rise_time > 0 or self.jitter > 0:
                return offset + amp * self._square_edges(ch, n, cycles, g("duty"), f)
            return offset + amp * np.where(frac < g("duty"), 1.0, -1.0)
        if shape == "triangle":
            return offset + amp * (1.0 - 4.0 * np.abs(frac - 0.5))
        return offset + amp * (2.0 * frac - 1.0)  # ramp

    # ---- the output's edges: rise time and jitter ------------------------------------
    def _switched(self, u: np.ndarray, ch: str, n: int, edge, f: float) -> np.ndarray:
        """How far an edge has switched ``u`` symbols (or cycles) after its nominal
        time: 0 well before it, 1 well after. An error-function step with the rise time,
        around the edge's own jittered time. The channel's edges are numbered, this one
        ``n + edge``, and each has its own time error."""
        if self.jitter > 0:
            error = self.history.normal(f"{ch} edge", edge, start=n)
            u = u - self.jitter * f * error
        if self.rise_time > 0:
            return ndtr(u * (GAUSS_RISE / (self.rise_time * f)))
        return (u >= 0).astype(float)

    def _reach(self, f: float) -> int:
        """Edges on either side of a symbol that can still be felt in it."""
        sigma = (self.rise_time / GAUSS_RISE + self.jitter) * f  # [symbols]
        return min(16, max(1, math.ceil(0.5 + 4 * sigma)))

    def _pattern_edges(self, ch: str, pat: np.ndarray, n: int, x, f: float):
        """The normalized pattern ``x`` symbols after symbol ``n`` with the output's
        edges: the symbol's own level, less what the edges before it have still to
        switch, plus what the edges after it have switched already."""
        k, at = np.rint(x).astype(np.int64), n % pat.size
        v = pat[(at + k) % pat.size].astype(float)
        for i in range(-self._reach(f), self._reach(f)):
            j = k + i  # the edge between symbols j and j + 1, at j + ½
            step = pat[(at + j + 1) % pat.size] - pat[(at + j) % pat.size]
            s = self._switched(x - (j + 0.5), ch, n, j, f)
            v += step * (s if i >= 0 else s - 1.0)
        return v

    def _square_edges(self, ch: str, n: int, cycles, duty: float, f: float):
        """The square wave (±1) ``cycles`` after cycle ``n`` with the output's edges:
        cycle j rises at j and falls at j + duty. A pulse is the same wave, half a duty
        cycle earlier."""
        k = np.floor(cycles).astype(np.int64)
        v = np.full(np.shape(cycles), -1.0)
        for i in range(-self._reach(f), self._reach(f) + 1):
            j = k + i
            up = self._switched(cycles - j, ch, 2 * n, 2 * j, f)
            down = self._switched(cycles - j - duty, ch, 2 * n, 2 * j + 1, f)
            v += 2.0 * (up - down)
        return v

    # ---- read-outs -------------------------------------------------------------------
    def describe(self, channel: str) -> str:
        ch = self._check(channel)
        if not getattr(self, f"{ch}_enabled"):
            return "off"
        shape = getattr(self, f"{ch}_shape")
        if shape == "dc":
            return f"dc {getattr(self, f'{ch}_offset'):+.2f} V"
        freq = fmt_si(getattr(self, f"{ch}_freq"), "Hz")
        if shape in ("square", "pulse"):
            duty = 100 * getattr(self, f"{ch}_duty")
            vpp = getattr(self, f"{ch}_vpp")
            return f"{shape} {freq} · {vpp:.2f} Vpp · {duty:.3g} % duty"
        if shape != "pattern":
            return f"{shape} {freq} · {getattr(self, f'{ch}_vpp'):.2f} Vpp"
        if self.patterns[ch] is None:
            return (
                f"pattern {freq} · {getattr(self, f'{ch}_vpp'):.2f} Vpp · NO PATTERN"
                " LOADED"
            )
        # the levels the pattern really takes: a pattern with no swing sits at its
        # offset, which "0.00 Vpp" alone would hide (a switch held in one state, a
        # modulator held dark). The lab's front-panel screen reads them from this text
        # (web/js/parts.js, patternLevels).
        v = self.pattern_volts(ch)
        lo, hi = float(v.min()), float(v.max())
        levels = f"constant {lo:+.2f} V" if lo == hi else f"{lo:+.2f} … {hi:+.2f} V"
        return (
            f"pattern {freq} · {levels} · {v.size:,} symbol{'' if v.size == 1 else 's'}"
        )

    def info(self):
        out = {}
        for ch in CHANNELS:
            peer = self.ports[ch].peer
            out[ch.upper()] = self.describe(ch) + (f" → {peer.path}" if peer else "")
        return out

    def clock_error(self) -> float | None:
        wired = any(self.ports[ch].peer and not self.is_static(ch) for ch in CHANNELS)
        if not wired:
            return None
        return self.freq_error if self.trigger == "free" else 0.0

    def report_warnings(self, net) -> list[str]:
        """A warning if it runs free and yet never drifts against another clock."""
        mine = self.clock_error()
        if self.trigger != "free" or mine is None:
            return []
        still = [
            c.name for c in self.setup if c is not self and c.clock_error() == mine
        ]
        if not still:
            return []
        return [
            f"{self.name} runs free with a frequency error of {mine:g} ppm, so its clock"
            f" stands still against {' and '.join(f"{name}'s" for name in still)}. Two"
            " clocks on a bench drift apart: set its Frequency error."
        ]


Component.aliases["FunctionGenerator"] = "ArbitraryWaveformGenerator"
RENAMED = "FunctionGenerator is now ArbitraryWaveformGenerator; the old name will go"


def __getattr__(name: str):
    if name == "FunctionGenerator":  # the old name of ArbitraryWaveformGenerator
        warnings.warn(RENAMED, DeprecationWarning, stacklevel=2)
        return ArbitraryWaveformGenerator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class DCPowerSupply(Component):
    """Two-output bench DC supply.

    For example, on a modulator's ``bias`` input::

        psu = setup.add(DCPowerSupply(ch1_voltage=im.v_pi / 2))   # quadrature bias
        setup.connect(psu.ch1, im.bias)
    """

    category = "instrument"
    prefix = "PSU"
    label = "DC power supply"
    description = "2 outputs, ±30 V"
    outputs = CHANNELS
    signal_unit = "V"

    bom_params = ()

    ch1_enabled = Param(True, label="CH1 output")
    ch1_voltage = Param(0.0, unit="V", label="CH1 voltage", min=-30.0, max=30.0)
    ch2_enabled = Param(True, label="CH2 output")
    ch2_voltage = Param(0.0, unit="V", label="CH2 voltage", min=-30.0, max=30.0)

    def _build(self):
        for ch in CHANNELS:
            self.add_port(ch, "electrical", "out", f"{ch.upper()} out")

    def _check(self, channel: str) -> str:
        if channel not in CHANNELS:
            raise ValueError(
                f"{self.name}: channel must be one of {CHANNELS}, not {channel!r}"
            )
        return channel

    def is_static(self, channel: str) -> bool:
        self._check(channel)
        return True

    def static_voltage(self, channel: str) -> float:
        ch = self._check(channel)
        return getattr(self, f"{ch}_voltage") if getattr(self, f"{ch}_enabled") else 0.0

    def voltage(self, channel: str, t_mod, t_emit=None) -> np.ndarray:
        return np.full(np.shape(t_mod), self.static_voltage(channel))

    def waveform(self, channel: str, n: int = 1) -> np.ndarray:
        return np.array([self.static_voltage(channel)])

    def describe(self, channel: str) -> str:
        ch = self._check(channel)
        return (
            f"dc {getattr(self, f'{ch}_voltage'):+.3f} V"
            if getattr(self, f"{ch}_enabled")
            else "off"
        )

    def info(self):
        out = {}
        for ch in CHANNELS:
            peer = self.ports[ch].peer
            out[ch.upper()] = self.describe(ch) + (f" → {peer.path}" if peer else "")
        return out
