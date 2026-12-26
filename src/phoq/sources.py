"""Light sources."""

from __future__ import annotations

import math

import numpy as np
from scipy.special import erf, ndtri

from .core import Component, FiberConnectors, Param
from .units import COMMON_WAVELENGTHS, dbm_to_w, fmt_si, photon_energy, seq125

MODES = ("cw", "pulsed", "sine", "ook")
RIN_OFF = -200.0
"""dBc/Hz: no intensity noise above the shot noise limit (no random draws at all)."""

_FWHM = 2.0 * np.sqrt(2.0 * np.log(2.0))
"""Gaussian FWHM / sigma."""


ERF_ONE = 6.0
"""From here on erf is 1 to the last bit, in double precision from 5.93."""


def _erf(u: np.ndarray) -> np.ndarray:
    """``erf(u)``, skipping the elements where it is ±1 to the last bit unless they are
    few.

    Not necessary: plain ``erf(u)`` gives the same numbers. It only makes pulsed lasers
    faster to compute; the other modes never call it.
    """
    live = np.abs(u) < ERF_ONE
    if 2 * np.count_nonzero(live) > u.size:
        return erf(u)
    out = np.sign(u)
    out[live] = erf(u[live])
    return out


def _walk(t: np.ndarray, rate: float, rng: np.random.Generator) -> np.ndarray:
    """One random walk whose variance grows by ``rate`` per second, read at any times
    ``t``, in any order and possibly repeated."""
    flat = np.ravel(t)
    order = np.argsort(flat, kind="stable")
    ts = flat[order]
    steps = np.sqrt(rate * np.diff(ts, prepend=ts[0])) * rng.standard_normal(ts.size)
    walk = np.empty_like(ts)
    walk[order] = np.cumsum(steps)
    return walk.reshape(np.shape(t))


class Laser(FiberConnectors, Component):
    """Fiber-coupled DFB laser module with an internal isolator.

    The emitted field is ``sqrt(P(t)·(1 + δ(t))) · exp(i φ(t))`` where the envelope
    follows ``mode``, the phase performs a random walk set by ``linewidth`` (plus
    ``detuning`` and, for weak coherent pulse sources, an optional uniformly random
    phase per pulse), and δ is the laser's relative intensity noise above the shot noise
    limit, white at ``rin_db_hz``: the excess RIN, in Obarski and Hale's terms (Laser
    Focus World, 1999). Shot noise is not part of δ: phoq draws it at detection, so a
    detector measures RIN = rin + 2hν/(ηP), the excess RIN plus the shot-noise RIN.
    """

    category = "source"
    prefix = "LD"
    label = "Laser module"
    description = "DFB laser, fiber output, CW or modulated"
    outputs = ("out",)

    bom_params = (
        "wavelength",
        "power_dbm",
        "mode",
        "rep_rate",
        "pulse_width",
        "linewidth",
        "rin_db_hz",
        "connector",
    )
    bom_if_set = ("rin_db_hz",)

    enabled = Param(True, label="Emission")
    wavelength = Param(
        1550e-9,
        unit="m",
        min=400e-9,
        max=1700e-9,
        presets=COMMON_WAVELENGTHS,
        display=("nm", 1e9),
    )
    power_dbm = Param(-7.0, unit="dBm", label="Average power", min=-90.0, max=20.0)
    mode = Param(
        "pulsed",
        choices=MODES,
        label="Modulation",
        doc="cw, pulsed (gain-switched Gaussian), sine or ook (on-off keying)",
    )
    rep_rate = Param(
        10e6,
        unit="Hz",
        label="Repetition / modulation rate",
        min=1.0,
        max=10e9,
        presets=seq125(1e3, 5e9),
        log=True,
    )
    pulse_width = Param(
        5e-9,
        unit="s",
        label="Pulse width (FWHM)",
        min=10e-12,
        max=1e-3,
        presets=seq125(50e-12, 100e-9),
        log=True,
    )
    mod_depth = Param(0.8, label="Modulation depth", min=0.0, max=1.0)
    duty = Param(0.5, label="Duty cycle", min=0.01, max=0.99)
    linewidth = Param(
        100e3,
        unit="Hz",
        label="Linewidth",
        min=0.0,
        max=10e9,
        presets=(0.0, 1e3, 10e3, 100e3, 1e6, 10e6),
        doc="Lorentzian linewidth (phase diffusion)",
    )
    detuning = Param(0.0, unit="Hz", label="Frequency offset", min=-100e9, max=100e9)
    rin_db_hz = Param(
        RIN_OFF,
        unit="dBc/Hz",
        label="Excess RIN",
        min=RIN_OFF,
        max=-80.0,
        presets=(RIN_OFF, -160.0, -150.0, -140.0, -130.0, -120.0),
        doc=(
            "The laser's intensity noise above the shot noise limit: one-sided PSD of"
            " δP/P̄, white. The shot-noise RIN, 2hν/P, adds to it. −200 dBc/Hz = none"
        ),
    )
    phase_randomized = Param(
        False,
        label="Random phase per pulse",
        doc="Weak-coherent-pulse sources: a fresh uniform phase each pulse",
    )

    def _build(self):
        self.add_port("out", "optical", "out", "out")

    def ui_fields(self) -> list[str]:
        f = ["enabled", "wavelength", "power_dbm", "mode"]
        if self.mode != "cw":
            f.append("rep_rate")
        f += {
            "pulsed": ["pulse_width", "phase_randomized"],
            "sine": ["mod_depth"],
            "ook": ["duty"],
        }.get(self.mode, [])
        return f + ["linewidth", "detuning", "rin_db_hz"]

    # ---- derived quantities ----------------------------------------------------------
    @property
    def power(self) -> float:
        """Average output power [W]."""
        return dbm_to_w(self.power_dbm) if self.enabled else 0.0

    @property
    def period(self) -> float | None:
        return None if self.mode == "cw" else 1.0 / self.rep_rate

    @property
    def sigma(self) -> float:
        return min(self.pulse_width, 0.45 / self.rep_rate) / _FWHM

    @property
    def pulses_apart(self) -> bool:
        """Whether the light comes in pulses clear of their neighbors, so that where two
        paths meet, each pulse overlaps with one of the other path's at most. The
        on-windows of ``ook`` are such pulses up to a duty cycle of ½."""
        if self.mode == "ook":
            return self.duty <= 0.5
        return self.mode == "pulsed" and self.sigma < 1 / self.rep_rate / 20

    @property
    def peak_power(self) -> float:
        P = self.power
        return {
            "sine": P * (1 + self.mod_depth),
            "ook": P / self.duty,
            "pulsed": P / self.rep_rate / (self.sigma * np.sqrt(2 * np.pi)),
        }.get(self.mode, P)

    @property
    def pulse_energy(self) -> float | None:
        return self.power / self.rep_rate if self.mode == "pulsed" else None

    @property
    def mean_photon_number(self) -> float | None:
        """Mean photons per pulse at the laser output (pulsed mode)."""
        e = self.pulse_energy
        return None if e is None else e / photon_energy(self.wavelength)

    def info(self) -> dict[str, str]:
        out = {"Peak power": fmt_si(self.peak_power, "W")}
        if self.mode == "pulsed" and self.power > 0:
            out["Pulse energy"] = fmt_si(self.pulse_energy, "J")
            out["Photons / pulse"] = f"{self.mean_photon_number:.3g}"
        if self.linewidth > 0:
            out["Coherence time"] = fmt_si(1 / (np.pi * self.linewidth), "s")
        if self.rin_db_hz > RIN_OFF and self.power > 0:
            shot = 10 * math.log10(2 * photon_energy(self.wavelength) / self.power)
            out["Excess RIN"] = (
                f"{self.rin_db_hz:g} dBc/Hz; shot-noise RIN at this power:"
                f" {shot:.1f} dBc/Hz"
            )
        return out

    # ---- field synthesis -------------------------------------------------------------
    def envelope(self, t: np.ndarray, dt: float) -> np.ndarray:
        """sqrt of the power averaged over [t, t+dt) — exact for any sampling
        interval."""
        P = self.power
        if P <= 0:
            return np.zeros_like(t, dtype=float)
        f, mode = self.rep_rate, self.mode
        if mode == "cw":
            avg = np.full_like(t, P, dtype=float)
        elif mode == "sine":
            mid = 2 * np.pi * f * (t + dt / 2)
            avg = P * (1 + self.mod_depth * np.sin(mid) * np.sinc(f * dt))
        elif mode == "ook":
            d = self.duty

            def on(x):
                c = x * f
                k = np.floor(c)
                return (k * d + np.minimum(c - k, d)) / f

            avg = (P / d) * (on(t + dt) - on(t)) / dt
        else:
            avg = (P / f) * (self._pulse_cum(t + dt) - self._pulse_cum(t)) / dt
        return np.sqrt(np.clip(avg, 0.0, None))

    def overlap(self, tau) -> np.ndarray:
        """How much of its interference the light keeps when it meets itself ``tau``
        later, by its envelope alone: the mean of √(P(t)·P(t − τ)) over the mean power, 1
        without a delay. Pulses with random phases interfere with themselves only, so
        nothing is left once the delay moves one off itself.

        Short pulses have a formula of their own, which is necessary: the 512 points per
        period of the general method would miss them."""
        tau, T = np.abs(np.asarray(tau, dtype=float)), self.period
        if T is None:
            return np.ones_like(tau)
        random = self.mode == "pulsed" and self.phase_randomized
        if not random:
            tau = tau % T
        if self.mode == "ook":
            d, x = self.duty, tau / T
            return (np.maximum(d - x, 0.0) + np.maximum(d - 1 + x, 0.0)) / d
        if self.pulses_apart:
            r = tau if random else np.minimum(tau, T - tau)
            return np.exp(-(r**2) / (8 * self.sigma**2))
        # a sine, or pulses that run into one another: the autocorrelation of one period,
        # by FFT; padded for random phases, so that it does not wrap into the next pulse
        n = 512
        a = self.envelope(((np.arange(n) + 0.5) / n - 0.5) * T, 1e-6 * T)
        size = 2 * n if random else n
        r = np.fft.irfft(np.abs(np.fft.rfft(a, size)) ** 2, size)
        r = np.append(r[:n], 0.0 if random else r[0]) / (r[0] or 1.0)
        return np.interp(tau, np.arange(n + 1) * T / n, r)

    def within_pulse(self, share: np.ndarray, apart: float = 0.0) -> np.ndarray:
        """When ``share`` (0 … 1) of a pulse's light has left, from the pulse's time k/f
        on [s]. For two pulses ``apart`` in time, the same for the light with which they
        overlap, from halfway between them on. For ``pulses_apart`` only."""
        if self.mode == "ook":
            apart = abs(apart)
            return apart / 2 + share * (self.duty / self.rep_rate - apart)
        return self.sigma * ndtri(share)  # two Gaussians multiply to one as wide

    def _pulse_cum(self, x: np.ndarray) -> np.ndarray:
        """Number of Gaussian pulses (centered on k/f) emitted before time x, up to a
        constant.

        Skipping the times far from every pulse is not necessary: ``_pulse_sum`` alone
        gives the same numbers. It only makes pulsed lasers faster to compute; the other
        modes never call it.
        """
        if np.ndim(x) == 0:
            return self._pulse_cum(np.reshape(x, 1))[0]
        cycles = x * self.rep_rate
        k0 = np.floor(cycles)
        reach = ERF_ONE * math.sqrt(2) * self.sigma * self.rep_rate
        if reach >= 0.5:
            return self._pulse_sum(x, k0)
        # Further than this from a pulse, in periods, the sum is k0 to the last bit. With
        # short pulses that is nearly everywhere.
        near = np.abs(cycles - np.rint(cycles)) < reach
        k0[near] = self._pulse_sum(x[near], k0[near])
        return k0

    def _pulse_sum(self, x: np.ndarray, k0: np.ndarray) -> np.ndarray:
        """``_pulse_cum`` at times in the periods ``k0``, from the pulses around each."""
        f, s = self.rep_rate, self.sigma
        m = int(np.ceil(6 * s * f)) + 1
        acc = k0 - m
        for j in range(-m + 1, m + 1):
            acc = acc + 0.5 * (1 + _erf((x - (k0 + j) / f) / (s * math.sqrt(2))))
        return acc

    def intensity_factor(
        self, t: np.ndarray, dt: float | np.ndarray, rng: np.random.Generator
    ) -> np.ndarray | None:
        """√(1 + δ) at emission times ``t`` (bin starts, any shape), or None without
        intensity noise.

        δ is white with one-sided PSD S = 10^(rin_db_hz/10): its average over a bin of
        ``dt`` has variance S/(2·dt). The bins sit on one absolute grid of ``dt``, so
        every path of this laser that leaves in the same bin carries the same δ, as the
        phase walk is shared. Bins of different widths (an array ``dt``) share no such
        grid: each reads the running integral of one noise at both its ends."""
        if self.rin_db_hz <= RIN_OFF:
            return None
        if np.ndim(dt):
            ends = _walk(np.stack((t, t + dt)), 10 ** (self.rin_db_hz / 10) / 2, rng)
            return np.sqrt(np.clip(1.0 + (ends[1] - ends[0]) / dt, 0.0, None))
        k = np.floor(np.asarray(t, dtype=float) / dt).astype(np.int64)
        if k.size == 0:
            return np.ones(k.shape)
        k0 = int(k.min())
        delta = rng.standard_normal(int(k.max()) - k0 + 1) * math.sqrt(
            10 ** (self.rin_db_hz / 10) / (2 * dt)
        )
        return np.sqrt(np.clip(1.0 + delta[k - k0], 0.0, None))

    def phase(self, t: np.ndarray, rng: np.random.Generator) -> np.ndarray:
        """One joint phase realization evaluated at arbitrary (possibly repeated)
        times."""
        flat = np.asarray(t, dtype=float).ravel()
        phi = np.full(flat.shape, rng.uniform(0, 2 * np.pi))
        if self.linewidth > 0 and flat.size:
            phi += _walk(flat, 2 * np.pi * self.linewidth, rng)
        if self.detuning:
            phi += 2 * np.pi * self.detuning * flat
        if self.phase_randomized and self.mode == "pulsed":
            slot = np.rint(flat * self.rep_rate).astype(np.int64)
            uniq, inv = np.unique(slot, return_inverse=True)
            phi += rng.uniform(0, 2 * np.pi, uniq.size)[inv]
        return phi.reshape(np.shape(t))
