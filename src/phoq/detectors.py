"""Optical detectors. Each absorbs the light reaching its ``inp`` port."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.linalg.blas import dtbsv
from scipy.signal import convolve, lfilter

from .core import Component, FiberConnectors, Param
from .labtime import LabTimes
from .units import (
    COMMON_WAVELENGTHS,
    DARK_CURRENT,
    GAUSS_FWHM,
    GAUSS_RISE,
    K_B,
    Q_E,
    fmt_power,
    fmt_si,
    peak_responsivity,
    photon_energy,
    responsivity,
    side_stream,
)


class _Detector(FiberConnectors, Component):
    category = "detector"
    inputs = ("inp",)
    signal_unit = ""

    def detail(self, port: str, age: float) -> float:
        """How finely the output ``port`` still shows the light that came in ``age``
        seconds ago: an oscilloscope may average it over bins as wide [s]. Infinite once
        nothing of it shows any more, and always if it follows the light at once."""
        raise NotImplementedError(
            f"{type(self).__name__} has to define detail(port, age): math.inf if its"
            " output follows the light without delay, else see _Detector.detail"
        )

    def early_light(self, dt: float) -> float:
        """How much earlier than a bin of ``dt`` the light comes [s] that makes this
        detector's output in the middle of that bin.

        ``detect()`` works bin by bin, and part of a detector's delay gets lost in that.
        Return what is lost, or its signals show early on the scope: the delay it should
        have, minus the one that ``detect()`` gives it. For each pole that is
        ``pole_early_light()``, half a bin at most. It is 0.0 for an output that follows
        the light without delay.

        A subclass inherits the answer. If its ``detect()`` adds a filter, it has to add
        that filter's share, and nothing tells you if it does not.

        To find the delay that ``detect()`` gives, put light into a single bin, not the
        first, since a detector starts settled. Then take the mean of n·``dt`` over the
        bins from there on, counted from 0, weighted by the output in each."""
        raise NotImplementedError(
            f"{type(self).__name__} has to define early_light(dt): 0.0 if its output"
            " follows the light without delay, else see _Detector.early_light"
        )


class _Responsive:
    """Mixin for detectors built on PIN photodiodes: the material's typical responsivity
    curve, or a preset's datasheet curve, scaled to a datasheet responsivity at a
    reference wavelength.
    """

    spectral_curves = {"responsivity": "A/W"}

    material = Param(
        "InGaAs", choices=("InGaAs", "Si", "Ge", "GaAs"), label="Detector material"
    )
    ref_responsivity = Param(
        0.0,
        unit="A/W",
        label="Responsivity at λ_ref",
        min=0.0,
        max=2.0,
        doc=(
            "Datasheet responsivity at the reference wavelength; scales the spectral"
            " curve (the preset's, else the material's typical one) to it. 0 = the"
            " curve as is"
        ),
    )
    ref_wavelength = Param(
        1550e-9,
        unit="m",
        label="Reference wavelength λ_ref",
        min=200e-9,
        max=2500e-9,
        presets=COMMON_WAVELENGTHS,
        display=("nm", 1e9),
        doc="Wavelength at which the responsivity is quoted",
    )

    def _shape(self, wavelength: float) -> float:
        """Responsivity curve before scaling: the preset's datasheet curve, else the
        material's."""
        c = self.curve("responsivity")
        return (
            c(wavelength) if c is not None else responsivity(self.material, wavelength)
        )

    def _scale(self) -> float:
        if self.ref_responsivity <= 0:
            return 1.0
        c = self.curve("responsivity")
        ref = self._shape(self.ref_wavelength) or (
            c.peak if c is not None else peak_responsivity(self.material)
        )  # λ_ref outside the curve: anchor at its peak
        return self.ref_responsivity / ref

    def responsivity(self, wavelength: float) -> float:
        return self._shape(wavelength) * self._scale()

    def peak_responsivity(self) -> float:
        """The scaled curve's maximum [A/W]: where datasheets quote conversion gain and
        NEP."""
        c = self.curve("responsivity")
        return (
            c.peak if c is not None else peak_responsivity(self.material)
        ) * self._scale()

    def bom_spec(self):
        out = super().bom_spec()
        if self.ref_responsivity > 0:
            # a datasheet responsivity, quoted at its wavelength, after the material
            at = type(self).ref_wavelength.format(self.ref_wavelength)
            out.insert(1, ("Responsivity", f"{self.ref_responsivity:g} A/W at {at}"))
        return out


def _pole_detail(bandwidth: float, age: float) -> float:
    """``detail`` of an output behind one pole: what it shows fades with e^(−age/τ), and
    is gone after four time constants."""
    tau = 1 / (2 * math.pi * bandwidth)
    return max(tau / 8, age / 3) if age < 4 * tau else math.inf


def pole_early_light(bandwidth: float, dt: float) -> float:
    """``early_light`` of an output behind one pole.

    A slow pole's output in the middle of a bin comes from the light up to there, so its
    light is half a bin early. A fast one's comes from the light of the whole bin, which
    is hardly early at all. In between, light in the middle of its bin is delayed by the
    pole's time constant on average, 1/w bins with w = ``dt`` in time constants, and
    ``one_pole()`` itself accounts for 1/(e^w − 1) bins of that."""
    w = 2 * math.pi * bandwidth * dt
    return dt * (1 / w - math.exp(-w) / -math.expm1(-w))


class Photodiode(_Responsive, _Detector):
    """Fiber-coupled PIN photodiode; its ``rf`` output carries the photocurrent [A].

    I(t) = Σ R(λ)·P_λ(t) + I_dark plus white shot noise (density 2qI) and thermal noise
    (4kT/R_load), all low-pass filtered by ``bandwidth`` (one pole): the noise then has
    the density ``2qI·|H(f)|²`` and the variance 2qI·B with B = (π/2)·f₃dB. A soft knee
    above ``saturation``.
    """

    prefix = "PD"
    label = "Photodiode"
    description = "InGaAs / Si / Ge / GaAs PIN, BNC output"
    outputs = ("rf",)
    signal_unit = "A"

    bom_params = ("material", "bandwidth", "load", "saturation", "connector")

    bandwidth = Param(
        1e9,
        unit="Hz",
        label="Bandwidth (−3 dB)",
        min=1e3,
        max=100e9,
        presets=(10e6, 150e6, 1e9, 5e9, 20e9),
        log=True,
    )
    load = Param(50.0, unit="Ω", label="Load resistance", min=1.0, max=1e7)
    saturation = Param(5e-3, unit="A", label="Saturation current", min=1e-6, max=1.0)
    temperature = Param(
        300.0,
        unit="K",
        min=1.0,
        max=400.0,
        doc=(
            "Of the load resistor, for its thermal noise, with the room at the"
            " reference temperature; a room temperature controller moves it with the"
            " room"
        ),
    )

    def _build(self):
        self.add_port("inp", "optical", "in", "in")
        self.add_port("rf", "electrical", "out", "BNC out")

    def ui_fields(self):
        return [
            "material",
            "ref_responsivity",
            "ref_wavelength",
            "bandwidth",
            "load",
            "saturation",
        ]

    def info(self):
        return self._curve_info("responsivity", "Spectral response")

    @property
    def dark_current(self) -> float:
        return DARK_CURRENT[self.material]

    @property
    def settle_time(self) -> float:
        return 6.0 / (2 * math.pi * self.bandwidth)

    def detail(self, port: str, age: float) -> float:
        return _pole_detail(self.bandwidth, age)

    def early_light(self, dt: float) -> float:
        return pole_early_light(self.bandwidth, dt)

    @property
    def load_temperature(self) -> float:
        """Temperature of the load resistor [K]: ``temperature`` with the room at the
        reference, moving with the room as a room temperature controller moves it."""
        return self.temperature + self.thermal_offset

    def mean_current(self, powers: dict[float, float]) -> float:
        return self.dark_current + sum(
            self.responsivity(wl) * p for wl, p in powers.items()
        )

    def detect(
        self,
        fields: dict[float, np.ndarray],
        dt: float,
        rng: np.random.Generator,
        n: int,
        filtered: bool = True,
    ) -> np.ndarray:
        current = np.full(n, self.dark_current)
        for wl, E in fields.items():
            current += self.responsivity(wl) * np.abs(E) ** 2
        # Shot noise of the instantaneous photocurrent and thermal noise of the load:
        # white, with one-sided densities 2qI and 4kT/R, sampled up to the Nyquist
        # frequency 1/(2Δt) …
        density = (
            2 * Q_E * np.clip(current, 0, None)
            + 4 * K_B * self.load_temperature / self.load
        )
        out = current + np.sqrt(density / (2 * dt)) * rng.standard_normal(n)
        if (
            filtered
            # … then through the detector's pole with the signal: densities times
            # |H(f)|²,
        ):
            # a variance of (2qI + 4kT/R)·(π/2)·f₃dB, the noise bandwidth of one pole
            out = one_pole(out, self.bandwidth, dt, current[0])
        pos = out > 0
        out[pos] = out[pos] / (1 + (out[pos] / self.saturation) ** 4) ** 0.25
        return out


def one_pole(x: np.ndarray, bandwidth: float, dt, start: float) -> np.ndarray:
    """First-order low-pass, exact for samples of width ``dt``, settled at ``start``.

    ``dt`` may give every sample a width of its own. The recursion's decay then changes
    from sample to sample, which ``lfilter`` cannot do: it is solved as the bidiagonal
    system it is, to the same numbers, about five times slower."""
    if np.ndim(dt) == 0:
        alpha = -math.expm1(-dt * 2 * math.pi * bandwidth)
        y, _ = lfilter([alpha], [1.0, alpha - 1.0], x, zi=[(1 - alpha) * start])
        return y
    decay = np.exp(-2 * math.pi * bandwidth * dt)
    y = (1 - decay) * x
    y[0] += decay[0] * start
    band = np.ones((2, y.size), order="F")
    band[1, :-1] = -decay[1:]
    return dtbsv(1, band, y, lower=1, diag=1, overwrite_x=1)


def two_poles(x: np.ndarray, bandwidth: float, dt, start: float) -> np.ndarray:
    """Two equal first-order low-passes in a row, settled at ``start``, for an input
    that holds one value through each sample of width ``dt`` (a zero-order hold).

    The first one feeds the second, but its output does not hold still: within a
    sample it moves from ``first`` towards ``x``. So the second one gets the constant
    input that brings it to the same output by the sample's end. That is their
    weighted mean, with ``weight`` (0 to 1) on ``first``."""
    width = 2 * math.pi * bandwidth * dt  # in time constants
    first = np.append(start, one_pole(x, bandwidth, dt, start)[:-1])
    weight = width * np.exp(-width) / -np.expm1(-width)
    return one_pole(weight * first + (1 - weight) * x, bandwidth, dt, start)


def _soft_clip(v: np.ndarray, swing: float) -> np.ndarray:
    """An amplifier output running into its rails at ±``swing``: linear to 0.03 % of its
    gain up to 60 % of the swing, 3 % compressed at 80 %, flat beyond (a 16th-power
    knee; the photodiode's own 4th-power one would already take 7 % off the gain at half
    the swing)."""
    return v / (1 + np.minimum(np.abs(v) / swing, 1e6) ** 16) ** (1 / 16)


GENERIC_GAINS = (
    "1e3:100e6:50e-12:4, 1e4:30e6:10e-12:4, 1e5:3e6:2e-12:4, 1e6:300e3:1e-12:4,"
    " 1e7:30e3:1e-12:4"
)
"""Generic switch positions (assumed): gain [V/A] : −3 dB bandwidth [Hz] :
NEP [W/√Hz] : RF swing [V]."""


class BalancedPhotodetector(_Responsive, _Detector):
    """Balanced amplified photodetector: two matched PIN photodiodes and a
    transimpedance amplifier.

    The diodes behind ``inp_plus`` (INPUT+) and ``inp_minus`` (INPUT−) are wired so that
    their photocurrents subtract, and the TIA turns the difference into the ``rf``
    voltage, U = G·(i₊ − i₋) = G·ℜ(λ)·(P₊ − P₋) into a high-impedance load (half that
    into 50 Ω, the output impedance): light common to both inputs, and with it the
    laser's intensity noise, cancels. The two diodes' responsivities differ by
    10^(−CMRR/20), which sets how much survives. ``mon_plus`` and ``mon_minus`` give
    each diode's current alone, slower (MONITOR±).

    ``gain`` picks a switch position from ``gain_settings``, each with its own
    bandwidth, noise (NEP at peak responsivity) and output swing; a fixed-gain detector
    has a single position. Noise: each diode's shot noise (density 2qi) and the
    amplifier's input noise (NEP·ℜ_peak)², white, then through the TIA's pole with the
    signal.
    """

    prefix = "BPD"
    label = "Balanced photodetector"
    description = (
        "Two matched photodiodes, TIA RF output = G·(i₊ − i₋), two monitor outputs"
    )
    inputs = ("inp_plus", "inp_minus")
    outputs = ("rf",)
    signal_unit = "V"

    bom_params = ("material", "gain", "cmrr_db", "connector")

    gain = Param(
        1e4,
        unit="V/A",
        label="Transimpedance gain",
        min=1.0,
        max=1e9,
        presets=(1e3, 1e4, 1e5, 1e6, 1e7),
        log=True,
        doc=(
            "RF OUTPUT volts per ampere of i₊ − i₋ into a high-impedance load (half"
            " into 50 Ω): one of the gain settings"
        ),
    )
    gain_settings = Param(
        GENERIC_GAINS,
        label="Gain settings",
        doc=(
            "The gain switch's positions, comma separated, each gain [V/A] : −3 dB"
            " bandwidth [Hz] : NEP [W/√Hz, at peak responsivity] : RF swing [V,"
            " high-impedance load]"
        ),
    )
    cmrr_db = Param(
        30.0,
        unit="dB",
        label="CMRR",
        min=0.0,
        max=120.0,
        doc=(
            "Common-mode rejection: the INPUT− diode's responsivity is 1 −"
            " 10^(−CMRR/20) of INPUT+'s"
        ),
    )
    rf_impedance = Param(50.0, unit="Ω", label="RF output impedance", min=0.0, max=1e4)
    monitor_gain = Param(
        10e3,
        unit="V/A",
        label="Monitor gain",
        min=0.0,
        max=1e9,
        doc=(
            "Each MONITOR output's volts per ampere of its own diode's current"
            " (high-impedance load)"
        ),
    )
    monitor_bandwidth = Param(
        1e6, unit="Hz", label="Monitor bandwidth (−3 dB)", min=1.0, max=10e9, log=True
    )
    monitor_swing = Param(10.0, unit="V", label="Monitor swing", min=0.0, max=100.0)
    monitor_impedance = Param(
        220.0, unit="Ω", label="Monitor output impedance", min=0.0, max=1e4
    )
    monitor_noise = Param(
        180e-6, unit="V", label="Monitor noise (RMS)", min=0.0, max=1.0
    )

    def _build(self):
        self.add_port("inp_plus", "optical", "in", "INPUT+")
        self.add_port("inp_minus", "optical", "in", "INPUT−")
        self.add_port("rf", "electrical", "out", "RF OUTPUT")
        self.add_port("mon_plus", "electrical", "out", "MONITOR+")
        self.add_port("mon_minus", "electrical", "out", "MONITOR−")

    def ui_fields(self):
        return ["material", "ref_responsivity", "ref_wavelength", "gain", "cmrr_db"]

    # ---- the gain switch -------------------------------------------------------------
    def settings(self) -> dict[float, tuple[float, float, float]]:
        """Every switch position: gain → (bandwidth, NEP, RF swing)."""
        out = {}
        for item in self.gain_settings.split(","):
            if item.strip():
                try:
                    g, bw, nep, swing = (float(x) for x in item.split(":"))
                except ValueError:
                    raise ValueError(
                        f"{self.name}: gain setting {item.strip()!r} is not"
                        " gain:bandwidth:NEP:swing"
                    ) from None
                out[g] = (bw, nep, swing)
        return out

    def setting(self) -> tuple[float, float, float]:
        """(bandwidth, NEP, RF swing) at the selected gain."""
        table = self.settings()
        for g, v in table.items():
            if math.isclose(g, self.gain, rel_tol=1e-6):
                return v
        offered = ", ".join(fmt_si(g, "V/A") for g in table)
        raise ValueError(
            f"{self.name} has no {fmt_si(self.gain, 'V/A')} gain setting (it offers"
            f" {offered})"
        )

    @property
    def bandwidth(self) -> float:
        return self.setting()[0]

    @property
    def settle_time(self) -> float:
        return 6.0 / (2 * math.pi * min(self.bandwidth, self.monitor_bandwidth))

    def detail(self, port: str, age: float) -> float:
        return _pole_detail(
            self.bandwidth if port == "rf" else self.monitor_bandwidth, age
        )

    def early_light(self, dt: float) -> float:
        """That of RF OUTPUT. The slow MONITOR outputs would need it up to half a bin
        earlier still, which is nothing against their own delay."""
        return pole_early_light(self.bandwidth, dt)

    def output_impedance(self, port: str) -> float:
        return self.rf_impedance if port == "rf" else self.monitor_impedance

    # ---- physics ---------------------------------------------------------------------
    def responsivities(self, wavelength: float) -> tuple[float, float]:
        """(INPUT+, INPUT−) diode responsivities: the − diode short by 10^(−CMRR/20)."""
        r = self.responsivity(wavelength)
        return r, r * (1 - 10 ** (-self.cmrr_db / 20))

    def mean_currents(
        self, plus: dict[float, float], minus: dict[float, float]
    ) -> tuple[float, float]:
        """Mean photocurrents from the optical powers per wavelength at each input."""
        return (
            sum(self.responsivities(wl)[0] * p for wl, p in plus.items()),
            sum(self.responsivities(wl)[1] * p for wl, p in minus.items()),
        )

    def cw_saturation_power(self, wavelength: float | None = None) -> float:
        """Optical power on one input (or difference of the two) that drives RF OUTPUT
        to its swing."""
        _, _, swing = self.setting()
        r = (
            self.peak_responsivity()
            if wavelength is None
            else self.responsivity(wavelength)
        )
        return swing / (self.gain * r) if r > 0 else math.inf

    def detect(
        self, fields: dict, dt: float, rng: np.random.Generator, n: int
    ) -> dict[str, np.ndarray]:
        """Open-circuit voltages of RF OUTPUT and the two MONITOR outputs; ``fields`` is
        keyed by (input port, wavelength). The three share one noise realization, as on
        the real unit.
        """
        i = {"inp_plus": np.zeros(n), "inp_minus": np.zeros(n)}
        for (port, wl), E in fields.items():
            rp, rm = self.responsivities(wl)
            i[port] = i[port] + (rp if port == "inp_plus" else rm) * np.abs(E) ** 2
        noisy = {
            port: cur
            + np.sqrt(2 * Q_E * np.clip(cur, 0, None) / (2 * dt))
            * rng.standard_normal(n)
            for port, cur in i.items()
        }  # each diode's shot noise, white (density 2qi) up to 1/(2Δt)
        bw, nep, swing = self.setting()
        amp = (
            nep * self.peak_responsivity() / np.sqrt(2 * dt) * rng.standard_normal(n)
        )  # TIA input noise
        diff = i["inp_plus"][0] - i["inp_minus"][0]
        rf = self.gain * one_pole(
            noisy["inp_plus"] - noisy["inp_minus"] + amp, bw, dt, diff
        )
        out = {"rf": _soft_clip(rf, swing)}
        # noise bandwidth of the monitor's pole
        b_mon = self.monitor_bandwidth * math.pi / 2
        for port, mon in (("inp_plus", "mon_plus"), ("inp_minus", "mon_minus")):
            extra = (
                self.monitor_noise / self.monitor_gain if self.monitor_gain else 0.0
            ) / math.sqrt(b_mon)
            x = noisy[port] + extra / np.sqrt(2 * dt) * rng.standard_normal(n)
            v = self.monitor_gain * one_pole(x, self.monitor_bandwidth, dt, i[port][0])
            out[mon] = (
                _soft_clip(v, self.monitor_swing) if self.monitor_swing > 0 else v
            )
        return out

    def info(self):
        out = self._curve_info("responsivity", "Spectral response")
        try:
            bw, nep, swing = self.setting()
        except ValueError as e:
            return out | {"Gain": str(e)}
        r = self.peak_responsivity()
        out |= {
            "RF bandwidth": fmt_si(bw, "Hz"),
            "Conversion gain": (
                f"{fmt_si(self.gain * r, 'V/W')} at peak ℜ (½ into 50 Ω)"
            ),
            "CW saturation": f"{fmt_si(self.cw_saturation_power(), 'W')} at peak ℜ",
            "NEP": fmt_si(nep, "W/√Hz"),
            "Common-mode residue": (
                f"{10 ** (-self.cmrr_db / 20):.2%} ({self.cmrr_db:g} dB)"
            ),
        }
        return out


class SinglePhotonDetector(_Detector):
    """Threshold single-photon detector (SPAD / SNSPD). Its ``out`` port emits a 1 V
    pulse of ``pulse_width`` (5 ns by default) for every click.

    Click probability per time bin: 1 − (1 − p_dark)·exp(−Σ η(λ)·n̄_λ), where n̄_λ is
    the mean photon number in the bin at each wavelength; after a click the detector is
    blind for ``dead_time``. η(λ) = ``efficiency`` everywhere for a generic detector; a
    preset's datasheet PDE curve makes it η(λ) = efficiency · PDE(λ)/PDE(λ_ref), zero
    outside the curve.

    A click's time is the photon's arrival plus the ``timing_jitter``, a Gaussian given
    by its full width at half maximum. The arrival is the center of the click's bin, or,
    where the bins are split into sub-bins, the place in the bin where the light put it.
    ``rise_time`` is that of the output pulse's edges (10–90 %). Both are zero by
    default.
    """

    prefix = "SPD"
    label = "Single-photon detector"
    description = "Threshold click detector (SPAD / SNSPD)"
    outputs = ("out",)
    signal_unit = "V"
    spectral_curves = {"efficiency": ""}

    bom_params = (
        "efficiency",
        "dark_count_rate",
        "dead_time",
        "timing_jitter",
        "connector",
    )
    bom_if_set = ("timing_jitter",)

    efficiency = Param(0.25, label="Detection efficiency", min=0.0, max=1.0)
    ref_wavelength = Param(
        1550e-9,
        unit="m",
        label="Reference wavelength λ_ref",
        min=200e-9,
        max=2500e-9,
        presets=COMMON_WAVELENGTHS,
        display=("nm", 1e9),
        doc=(
            "Wavelength at which the efficiency is quoted; with a preset's spectral"
            " curve the efficiency at other wavelengths follows the curve"
        ),
    )
    dark_count_rate = Param(
        100.0,
        unit="Hz",
        label="Dark-count rate",
        min=0.0,
        max=1e7,
        presets=(1.0, 10.0, 100.0, 1e3, 1e4),
    )
    dead_time = Param(
        10e-6,
        unit="s",
        label="Dead time",
        min=0.0,
        max=1e-2,
        presets=(0.0, 20e-9, 100e-9, 1e-6, 10e-6),
    )
    timing_jitter = Param(
        0.0,
        unit="s",
        label="Timing jitter (FWHM)",
        min=0.0,
        max=1e-6,
        display=("ps", 1e12),
        doc=(
            "Gaussian spread of a click's time around the photon's arrival, as its full"
            " width at half maximum. 0 = none"
        ),
    )
    pulse_width = Param(
        5e-9,
        unit="s",
        label="Output pulse width",
        min=100e-12,
        max=1e-6,
        display=("ns", 1e9),
        doc=(
            "How long each click's 1 V pulse lasts, between the 50 % points of its"
            " edges"
        ),
    )
    rise_time = Param(
        0.0,
        unit="s",
        label="Output rise time (10–90 %)",
        min=0.0,
        max=1e-6,
        display=("ps", 1e12),
        doc="Of the click pulse's edges, rising and falling alike. 0 = ideal steps",
    )

    def _build(self):
        self.add_port("inp", "optical", "in", "in")
        self.add_port("out", "electrical", "out", "SMA click out")

    def ui_fields(self):
        fields = [
            "efficiency",
            "dark_count_rate",
            "dead_time",
            "timing_jitter",
            "pulse_width",
            "rise_time",
        ]
        if self.curve("efficiency") is not None:
            fields.insert(1, "ref_wavelength")
        return fields

    def bom_spec(self):
        label = type(self).efficiency.label
        at = type(self).ref_wavelength.format(self.ref_wavelength)
        # a percentage, and at λ_ref when a datasheet curve gives the rest
        value = f"{100 * self.efficiency:.3g} %"
        if self.curve("efficiency") is not None:
            value += f" at {at}"
        return [(k, value if k == label else v) for k, v in super().bom_spec()]

    def info(self):
        return self._curve_info("efficiency", "Spectral PDE")

    def spectral_factor(self, wavelength: float) -> float:
        """η(λ)/efficiency: 1 for a generic detector, PDE(λ)/PDE(λ_ref) with a datasheet
        curve."""
        c = self.curve("efficiency")
        if c is None:
            return 1.0
        # λ_ref outside the curve: anchor at its peak
        ref = c(self.ref_wavelength) or c.peak
        return c(wavelength) / ref

    def efficiency_at(self, wavelength: float) -> float:
        """Detection efficiency at a wavelength."""
        return min(1.0, self.efficiency * self.spectral_factor(wavelength))

    def photons(
        self, fields: dict[float, np.ndarray], dt: float, n: int, weighted: bool = False
    ) -> np.ndarray:
        """Mean photon number per bin; ``weighted`` scales each wavelength by its
        spectral factor, so that efficiency × the result is the detected mean."""
        nbar = np.zeros(n)
        for wl, E in fields.items():
            k = self.spectral_factor(wl) if weighted else 1.0
            if k:
                nbar += k * np.abs(E) ** 2 * dt / photon_energy(wl)
        return nbar

    def click_probability(self, nbar: np.ndarray, dt: float) -> np.ndarray:
        p_dark = -np.expm1(-self.dark_count_rate * dt)
        return 1 - (1 - p_dark) * np.exp(-self.efficiency * nbar)

    def detail(self, port: str, age: float) -> float:
        """Its clicks have time bins of their own (``Oscilloscope._click_bins``)."""
        return math.inf

    def detect(
        self, fields, dt, rng, n: int, sub: int = 1, blind: int = 0
    ) -> np.ndarray:
        """Boolean click record, one entry per time bin; ``fields`` may hold ``sub``
        sub-bins per bin, whose photons add up. ``blind`` bins at the start are still
        inside the dead time of a click before this record (:meth:`blind_after` gives it
        for the next one)."""
        nbar = self.photons(fields, dt / sub, n * sub, weighted=True)
        if sub > 1:
            nbar = nbar.reshape(n, sub).sum(axis=1)
        clicks = rng.random(n) < self.click_probability(nbar, dt)
        dead = self.dead_bins(dt)
        if dead > 1 and clicks.any():
            keep, last = [], blind - dead
            for i in np.flatnonzero(clicks):
                if i - last >= dead:
                    keep.append(i)
                    last = i
            clicks = np.zeros(n, dtype=bool)
            clicks[keep] = True
        return clicks

    def dead_bins(self, dt: float) -> int:
        """The dead time in bins of ``dt`` (a click blinds this bin and the next
        dead_bins − 1)."""
        # 40 µs / 10 ns is 4000
        return int(math.ceil(self.dead_time / dt - 1e-9)) if self.dead_time > 0 else 0

    def blind_after(self, clicks: np.ndarray, dt: float, blind: int = 0) -> int:
        """Bins of the next record still inside the dead time, after ``clicks`` (which
        started ``blind`` bins blind): what a record cut in pieces hands on, so that a
        dead time longer than one piece is still a dead time."""
        hits = np.flatnonzero(clicks)
        if hits.size:
            return max(0, int(hits[-1]) + self.dead_bins(dt) - clicks.size)
        return max(0, blind - clicks.size)

    def click_offsets(
        self, fields, clicks: np.ndarray, dt: float, rng, sub: int = 1
    ) -> np.ndarray:
        """Each click's time from the center of its bin [s]: where in the bin the photon
        was detected, plus the timing jitter.

        With ``sub`` sub-bins per bin the place is that of the first detection of a
        Poisson process with the sub-bins' rates (light and dark counts), given that the
        bin has one. With one, the light's place in the bin is not resolved, and the
        click stays at the center. Draw from a stream of its own
        (``units.side_stream``), so that the click record does not depend on it.
        """
        hits = np.flatnonzero(clicks)
        off = np.zeros(hits.size)
        if not hits.size:
            return off
        if sub > 1:
            n = clicks.size
            nbar = self.photons(fields, dt / sub, n * sub, weighted=True)
            rate = self.efficiency * nbar.reshape(n, sub)[hits]
            rate = rate + self.dark_count_rate * dt / sub
            cum = np.cumsum(rate, axis=1)
            # detections so far at the first one, given at least one in the bin
            u = rng.random(hits.size)
            target = -np.log1p(u * np.expm1(-cum[:, -1]))
            j = np.minimum((cum < target[:, None]).sum(axis=1), sub - 1)
            row = np.arange(hits.size)
            before = np.where(j > 0, cum[row, j - 1], 0.0)
            r = rate[row, j]
            # … and how far into its sub-bin that is
            into = np.where(r > 0, (target - before) / np.where(r > 0, r, 1.0), 0.5)
            off = ((j + np.clip(into, 0.0, 1.0)) / sub - 0.5) * dt
        if self.timing_jitter > 0:
            off = off + rng.normal(0.0, self.timing_jitter / GAUSS_FWHM, hits.size)
        return off

    def waveform(
        self, clicks: np.ndarray, dt: float, width: float | None = None, offsets=None
    ) -> np.ndarray:
        """Electrical output: 1 V pulses of ``width`` (the ``pulse_width`` unless given)
        for every click, each moved by its entry in ``offsets`` [s]
        (:meth:`click_offsets`) to the nearest sample, with the output's rise time on
        both edges. A pulse fills whole samples of ``dt``, and the sample after them
        holds what is left of the width as a fraction of 1 V: the pulse keeps its width
        and its area on any grid."""
        if width is None:
            width = self.pulse_width
        steps = width / dt
        if abs(steps - round(steps)) < 1e-9:  # a width on the grid stays exact
            steps = round(steps)
        k = int(steps)  # samples at 1 V
        part = steps - k  # … and the next one's fraction
        v = clicks.astype(float)
        if offsets is not None and np.any(offsets):
            at = np.flatnonzero(clicks) + np.rint(np.asarray(offsets) / dt).astype(int)
            v = np.zeros(clicks.size)
            v[at[(at >= 0) & (at < v.size)]] = 1.0
        # the clicks among each sample's last k: a running sum, as fast for a long pulse
        # as for a short one
        c = np.zeros(v.size)
        if k:
            c = np.cumsum(v)
            c[k:] = c[k:] - c[:-k]
        if part and k < v.size:
            c[k:] += part * v[: v.size - k]
        v = np.minimum(1.0, c)
        sigma = self.rise_time / GAUSS_RISE / dt  # of the edges' Gaussian [samples]
        if sigma > 0.25:  # edges finer than the samples stay steps
            m = int(math.ceil(4 * sigma))
            g = np.exp(-0.5 * (np.arange(-m, m + 1) / sigma) ** 2)
            v = convolve(v, g / g.sum(), mode="same")
        return v

    def signal(self, fields, dt: float, rng, n: int) -> np.ndarray:
        """The click output's voltage on ``n`` bins of ``dt``: the clicks of
        :meth:`detect` as pulses, each at its own jittered time."""
        return ClickOutput(self, dt, rng).piece(fields, n)

    @property
    def reach(self) -> float:
        """How long a click shows [s]: its pulse, and what jitter and rise time add."""
        spread = self.timing_jitter / GAUSS_FWHM + self.rise_time / GAUSS_RISE
        return self.pulse_width + 4 * spread


class ClickOutput:
    """The click output of the detector ``d`` in equal bins of ``dt`` from the lab time
    ``t0`` on, piece by piece: its dead time, pulses and jitter run on from each piece
    to the next."""

    def __init__(self, d: SinglePhotonDetector, dt: float, rng, t0=0.0):
        self.d, self.dt, self.rng, self.t0 = d, dt, rng, LabTimes.of(t0)
        self.blind = 0
        """Bins of the next piece that the last click's dead time covers."""

        self.known, self.known_offsets = np.zeros(0, dtype=bool), np.zeros(0)
        """Whether it clicks in each of the next bins, where that is known already, and
        the jitter of these clicks."""

        self.done, self.hits = 0, []
        """How many bins it has been through. By piece, which of them clicked and the
        jitter of these clicks."""

        self.clicks, self.offsets = np.zeros(0, dtype=bool), np.zeros(0)
        """The last bins, as far back as a click shows, and their clicks' jitter."""

    def go_on(self, last: ClickOutput) -> None:
        """Go on from ``last``, the output over a stretch of time that began earlier.
        The dead time of its last click runs on, and the bins they share keep their
        clicks: drawn again, they could click where it is known to have been silent."""
        ago = float(self.t0.since(last.t0.start) - last.t0.after)  # since it began [s]
        if ago < 0 or not last.hits:
            return
        hits, offsets = (np.concatenate(x) for x in zip(*last.hits, strict=True))
        hits = np.rint((hits * last.dt - ago) / self.dt).astype(int)
        end = max(0, round((last.done * last.dt - ago) / self.dt))
        old, shared = hits < 0, (hits >= 0) & (hits < end)
        if old.any():
            self.hits = [(hits[old][-1:], offsets[old][-1:])]
            self.blind = max(0, int(hits[old][-1]) + self.d.dead_bins(self.dt))
        self.known, self.known_offsets = np.zeros(end, dtype=bool), offsets[shared]
        self.known[hits[shared]] = True

    def piece(self, fields, n: int) -> np.ndarray:
        """The voltage in the next ``n`` bins, for the light ``fields`` in them."""
        d, dt = self.d, self.dt
        new, self.known = self.known[:n], self.known[n:]
        offsets, self.known_offsets = np.split(
            self.known_offsets, [np.count_nonzero(new)]
        )
        self.blind = d.blind_after(new, dt, self.blind)
        if new.size < n:
            rest = {key: E[new.size :] for key, E in fields.items()}
            drawn = d.detect(rest, dt, self.rng, n - new.size, blind=self.blind)
            self.blind = d.blind_after(drawn, dt, self.blind)
            jitter = np.zeros(np.count_nonzero(drawn))
            if d.timing_jitter > 0:
                jitter = d.click_offsets(rest, drawn, dt, side_stream(self.rng))
            new, offsets = np.append(new, drawn), np.append(offsets, jitter)
        self.hits.append((self.done + np.flatnonzero(new), offsets))
        self.done += n
        before = self.clicks.size
        clicks = np.append(self.clicks, new)
        offsets = np.append(self.offsets, offsets)
        v = d.waveform(clicks, dt, offsets=offsets if d.timing_jitter > 0 else None)
        self.clicks = clicks[-math.ceil(d.reach / dt) - 1 :].copy()
        self.offsets = offsets[offsets.size - np.count_nonzero(self.clicks) :]
        return v[before:]


class PowerMeter(_Detector):
    """Optical power meter with an InGaAs head, calibrated at ``cal_wavelength``."""

    prefix = "OPM"
    label = "Power meter"
    description = "InGaAs head, reads average power"
    signal_unit = "W"

    bom_params = ("cal_wavelength", "connector")

    cal_wavelength = Param(
        1550e-9,
        unit="m",
        label="Calibration wavelength",
        min=800e-9,
        max=1700e-9,
        presets=COMMON_WAVELENGTHS,
        display=("nm", 1e9),
    )

    def _build(self):
        self.add_port("inp", "optical", "in", "in")

    def reading(self, powers: dict[float, float]) -> float:
        """What the display shows: power weighted by the head's responsivity at each
        λ."""
        r_cal = responsivity("InGaAs", self.cal_wavelength) or 1.0
        return sum(p * responsivity("InGaAs", wl) / r_cal for wl, p in powers.items())

    def acquire(self, net, rng) -> PowerReading:
        return PowerReading(self.name, self.reading(net.mean_powers(self)))


@dataclass
class PowerReading:
    """What an optical power meter (:class:`PowerMeter`) shows."""

    instrument: str
    power: float
    """Average power [W], right at the meter's calibration wavelength (see
    :meth:`PowerMeter.reading`). Where it was measured it is a
    :class:`~phoq.units.Measured`, and ``power.error`` its standard deviation."""

    def summary(self) -> str:
        shown = fmt_power(self.power, " ({:.2f} dBm)")
        return f"{self.instrument}: {'no light' if shown == '—' else shown}"

    def to_json(self) -> dict:
        error = getattr(self.power, "error", 0.0)
        return {"instrument": self.instrument, "power": self.power, "error": error}
