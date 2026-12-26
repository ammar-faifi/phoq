"""Optical detectors. Each absorbs the light reaching its ``inp`` port."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.linalg.blas import dtbsv
from scipy.signal import lfilter

from .core import Component, FiberConnectors, Param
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

RARE = 0.05
"""So few detections in a bin that a second one hardly matters."""

BRIGHT = 0.3
"""Detections in a bin from which on it matters where in the bin the light is."""

LOOKS = 1_000_000
"""In how many places at most a record looks at a single-photon detector's light again
(``SinglePhotonDetector.signal``). More follow a saturated detector better and take
longer: 4 million cure most of what docs/engine.md, section 10, says about it."""


def _repeat(parts: np.ndarray, bins: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Each of ``bins`` as often as it has ``parts``, and which of its parts it is."""
    n = parts[bins]
    return np.repeat(bins, n), np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)


class _Detector(FiberConnectors, Component):
    category = "detector"
    inputs = ("inp",)
    signal_unit = ""

    def detail(self, port: str, age: float) -> float:
        """How finely the output ``port`` still shows the light that came in ``age``
        seconds ago: an oscilloscope may average it over bins as wide [s]. Infinite once
        nothing of it shows any more."""
        return math.inf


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
            v = np.convolve(v, g / g.sum(), mode="same")
        return v

    def signal(
        self, fields, dt, rng, n: int, look=None, window: float = math.inf
    ) -> np.ndarray:
        """The click output's voltage on ``n`` bins of the width ``dt`` (one number, or
        one per bin), averaged over each.

        On equal bins far shorter than ``span`` that rarely see a detection, it is the
        clicks of :meth:`detect` as pulses. On others each click comes at a time of its
        own (:meth:`click_times`), but bins that hold many show their average
        (:meth:`many_clicks`). ``look(i, after, width)`` gives the fields in parts of
        the bins ``i``, ``after`` their starts and ``width`` long: with it the clicks
        come where in a bin the light is. Without it, it is even within each bin.
        ``window`` is what the instrument averages over before each of its samples: of
        longer bins only the last clicks may matter.

        A detector with click statistics or a pulse shape of its own needs its own
        :meth:`click_times`, :meth:`many_clicks` and :meth:`voltage`, too."""
        powers = {wl: np.vdot(E, E).real / n for wl, E in fields.items()}
        fine = not np.ndim(dt) and dt <= self.span / 20
        if fine and self.detections(powers) * dt <= RARE:
            clicks = self.detect(fields, dt, rng, n)
            if self.timing_jitter > 0:
                off = self.click_offsets(fields, clicks, dt, side_stream(rng))
                return self.waveform(clicks, dt, offsets=off)
            return self.waveform(clicks, dt)

        def mean_seen(fields, dt) -> np.ndarray:
            """Mean detections in each bin with the detector live."""
            seen = self.photons(fields, dt, np.size(dt), weighted=True)
            return self.efficiency * seen + self.dark_count_rate * dt

        dt = np.broadcast_to(np.asarray(dt, dtype=float), n)
        bins = np.cumsum(dt) - dt, dt, mean_seen(fields, dt), np.zeros(n, dtype=bool)
        if look is not None:
            closer = lambda *part: mean_seen(look(*part), part[2])  # noqa: E731
            bins = self._split(*bins[:3], closer, window, rng)
        begin, width, seen, patchy = bins
        # bins longer than ``span`` hold many clicks, whose average is all that counts,
        # unless their light is patchy or so dim that a second click is rare
        long = (width > self.span * (1 + 1e-6)) & (seen > RARE * (1 + 1e-6))
        many = long & ~patchy
        at = self.click_times(begin, width, seen, patchy, many, rng)
        if self.timing_jitter > 0:
            jitter = self.timing_jitter / GAUSS_FWHM * rng.standard_normal(at.size)
            # An average keeps its clicks, so it takes none either: a click that would
            # move there stays. In even light as many move one way as the other.
            to = np.maximum(np.searchsorted(begin, at + jitter, "right") - 1, 0)
            at = np.sort(np.where(many[to], at, at + jitter))
        held = np.zeros(width.size)
        held[many] = self.many_clicks(seen[many], width[many], rng) * width[many]
        return self.voltage(at, dt, begin, held)

    @property
    def span(self) -> float:
        """How long a click shows [s]: by its pulse, or by the dead time after it."""
        return max(self.dead_time, self.pulse_width)

    def detail(self, port: str, age: float) -> float:
        """A click shows for as long as its pulse lasts. :meth:`cuts` adds what else its
        time depends on."""
        return self.pulse_width / 4 if age < self.pulse_width else math.inf

    def cuts(self, window: float, most: int) -> np.ndarray:
        """Where bins have to end for the clicks at an oscilloscope's sample to come out
        right: times back from the sample [s], negative after it. ``window`` is what the
        front end averages over, ``most`` about how many bins this may take.

        Bins are no longer than ``span`` as far back as a click can matter: through the
        window, the pulse, and two dead times, in which the detector may still be blind.
        Jitter and rise time bring pulses in from further away, and from after the
        sample: they are followed over up to two ``span``."""
        spread = self.timing_jitter / GAUSS_FWHM + self.rise_time / GAUSS_RISE
        smear = min(4 * spread, 2 * self.span)
        back = window + self.pulse_width + smear + 2 * self.dead_time
        short = max(self.span, back / most)
        ahead = np.append(short * np.arange(1, smear / short), smear)
        return np.append(short * np.arange(1, back / short + 1), -ahead)

    def detections(self, powers: dict[float, float]) -> float:
        """Mean detections per second with the detector live, for optical ``powers`` [W]
        by wavelength: light and dark counts."""
        return self.dark_count_rate + sum(
            self.efficiency_at(wl) * P / photon_energy(wl) for wl, P in powers.items()
        )

    def _split(self, start, width, seen, look, window, rng) -> tuple:
        """The start and width of bins, the mean detections in them and whether their
        light is patchy, for a click comes where the light is. Where that differs within
        a bin, parts take its place: 4 for each detection, but 4 or more. It matters in
        bins that are not dim (BRIGHT, or RARE for more than one click), unless they are
        far shorter than a pulse. Bins that LOOKS leaves out are taken to be patchy if
        most of the others are."""
        bright = seen > np.where(width > self.span, RARE, BRIGHT)
        # longer ones hold what no sample depends on any more (``cuts``)
        apart = width.sum() / max(seen.sum(), 1e-300)  # mean time between detections
        longest = max(window, 16 * self.span, RARE * apart)
        fits = (width > self.pulse_width / 16) & (width <= longest)
        k = ask = np.flatnonzero(bright & fits)
        patchy, parts = np.zeros(width.size, dtype=bool), np.ones(width.size, dtype=int)
        if not ask.size:
            return start, width, seen, patchy
        if 4 * ask.size > LOOKS:
            k = np.sort(rng.choice(ask, LOOKS // 4, replace=False, shuffle=False))
        parts[k] = np.clip(4 * seen[k], 4, LOOKS // k.size)
        i, nth = _repeat(parts, k)
        w = width[i] / parts[i]
        light = look(i, nth * w, w)
        first = np.flatnonzero(nth == 0)
        whole = np.add.reduceat(light, first)
        uneven = np.maximum.reduceat(light, first) * parts[k] > 1.6 * whole
        share = light / np.repeat(np.where(whole > 0, whole, 1.0), parts[k])
        share = share[np.repeat(uneven, parts[k])]
        patchy[ask], patchy[k] = np.mean(uneven) > 0.5, uneven
        parts[k[~uneven]] = 1
        i, nth = _repeat(parts, np.arange(width.size))
        width, seen, patchy = width[i] / parts[i], seen[i], patchy[i]
        seen[parts[i] > 1] *= share
        return start[i] + nth * width, width, seen, patchy

    def click_times(self, start, width, seen, patchy, many, rng) -> np.ndarray:
        """The times [s] of the clicks in bins that ``start`` one after another, of any
        ``width``, with ``seen`` mean detections in each.

        A bin clicks at its first detection with the detector live, and one longer than
        the dead time at its last one too, unless its light is ``patchy`` and all comes
        at once. The clicks of a bin that holds ``many`` are left out: it only leaves
        the detector blind at its end, as often and as long as in a steady state."""
        dead = self.dead_time
        with np.errstate(divide="ignore"):
            mean = width / seen  # time to a detection
        wait = mean * rng.standard_exponential(width.size)
        far = np.flatnonzero(many)
        if far.size:
            blind = rng.random(far.size) * (mean[far] + dead) < dead
            age = dead + mean[far] * rng.standard_exponential(far.size)
            age = np.where(blind, dead * rng.random(far.size), age)
            start, width = start.copy(), width.copy()
            start[far] += width[far] - age
            width[far], wait[far] = age, np.where(age < dead, 0.0, np.inf)
        hit = np.flatnonzero(wait < width)
        last = np.full(hit.size, -np.inf)
        again = np.flatnonzero((width[hit] > dead) & ~many[hit] & ~patchy[hit])
        k = hit[again]
        last[again] = start[k] + width[k] - mean[k] * rng.standard_exponential(k.size)
        at, live = [], 0.0
        bins = (x[hit].tolist() for x in (start, start + width, wait, many))
        for z, a, b, w, no_pulse in zip(last.tolist(), *bins, strict=True):
            t = max(a, live) + w
            if t < b:
                live = t + dead
                if not no_pulse:
                    at.append(t)
                if z > live:
                    at.append(z)
                    live = z + dead
        return np.array(at)

    def many_clicks(self, seen: np.ndarray, dt: np.ndarray, rng) -> np.ndarray:
        """The click output's average over bins longer than ``span``, for light that is
        even within each, by renewal theory: its exact mean, and noise as strong as that
        of the clicks below a frequency of 1/``span``."""
        dead, width = self.dead_time, self.pulse_width
        rate = seen / dt
        cycle = 1 + rate * dead  # from one click to the next, times the rate
        x = rate * max(width - dead, 0.0)  # pulses that run into one another
        q = np.exp(-x)
        high = rate * width / cycle if width <= dead else 1 - q / cycle
        spread = 1 - 2 * x * q - q**2 + high**2 - 2 * high * (1 - (1 + x) * q)
        noise = spread / (rate * cycle)  # its power density at 0 Hz
        # a beta distribution stays between 0 and 1 V, whatever its mean and variance
        high = np.clip(high, 1e-9, 1 - 1e-9)
        least = np.maximum(noise / dt, 1e-12)
        narrow = np.maximum(high * (1 - high) / least - 1, 1e-3)
        return rng.beta(high * narrow, (1 - high) * narrow)

    def voltage(self, at, dt, start, held) -> np.ndarray:
        """The click output averaged over bins of the widths ``dt``, for clicks at the
        times ``at`` (:meth:`click_times`): 1 V for ``pulse_width`` from each, and
        ``held`` [V s] in each of the bins from ``start`` on (:meth:`many_clicks`), with
        the output's rise time on all of it."""
        t = np.append(0.0, np.cumsum(dt))
        # what the output has added up to at each edge of the pulses: its rise over a
        # bin is the bin's average
        curves = []
        if at.size:
            off = np.minimum(at + self.pulse_width, np.append(at[1:], np.inf))
            high = np.repeat(np.append(0.0, np.cumsum(off - at)), 2)[1:-1]
            curves.append((np.column_stack((at, off)).ravel(), high))
        if np.any(held):  # a pulse comes after its click, by half its width on average
            edges = np.append(start, t[-1]) + self.pulse_width / 2
            curves.append((edges, np.append(0.0, np.cumsum(held))))
        # the rise time spreads every edge by a Gaussian: averaged over 9 points of it
        x, w = np.polynomial.hermite.hermgauss(9 if self.rise_time > 0 else 1)
        shifts = x * math.sqrt(2) * self.rise_time / GAUSS_RISE
        v = np.zeros(t.size)
        for edges, total in curves:
            for a, b in zip(shifts, w / math.sqrt(math.pi), strict=True):
                v += b * np.interp(t - a, edges, total)
        return np.clip(np.diff(v) / dt, 0.0, 1.0)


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
