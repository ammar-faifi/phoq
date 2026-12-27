"""Mean powers that have no formula (phoq.engine.Averager, read by the power meter and by
report()): short looks at the light that arrives. The truths here are arithmetic on the
paths' amplitudes and the parts' settings; no code that carries the light is in them.

Readings repeat, so a test that passes once passes always. They are judged by the error
they claim, which has to be small enough to say something."""

import itertools
import json
import math
import pickle

import numpy as np
import pytest
from scipy.special import j0

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    BalancedPhotodetector,
    Coupler,
    IntensityModulator,
    IQModulator,
    Laser,
    OpticalSwitch,
    PhaseModulator,
    PowerMeter,
    Setup,
    SinglePhotonDetector,
    report,
)
from phoq.core import Component, Param, Transfer
from phoq.engine import LOOK, synthesize, trace
from phoq.server import LabSession
from phoq.units import Measured, fmt_power, fmt_si

RATE = 1e9
SPEED = 1e9 / 4.897410028867704
"""Of light in the cords [m/s]."""

PULSES = dict(mode="pulsed", rep_rate=RATE, pulse_width=80e-12)
CW = dict(mode="cw")
SIGMA = 1 / (2 * math.sqrt(2 * math.log(2)))
"""Of a Gaussian, in units of its full width at half maximum."""


def laser(cls=Laser, **settings):
    return cls("LD", **(dict(linewidth=0.0, power_dbm=0.0) | settings))


def straight(source, *parts) -> Setup:
    """Laser → the parts → meter M1."""
    s = Setup("line", seed=1)
    s.add(source)
    out = source.out
    for part in parts:
        s.add(part)
        s.connect(out, part.p1)
        out = part.p2
    s.connect(out, s.add(PowerMeter("M1")).inp)
    return s


def arms(source, *before, apart=0.0, arm=None) -> Setup:
    """Laser → the parts → two couplers, one arm ``apart`` [s] longer and the other with
    the part ``arm`` in it → meters M1 and M2."""
    s = Setup("arms", seed=1)
    s.add(source, Coupler("IN"), Coupler("OUT"))
    out = source.out
    for part in before:
        s.add(part)
        s.connect(out, part.p1)
        out = part.p2
    s.connect(out, s["IN"].a1)
    if arm is None:
        s.connect(s["IN"].b1, s["OUT"].a1, length=1.0)
    else:
        s.add(arm)
        s.connect(s["IN"].b1, arm.p1, length=0.5)
        s.connect(arm.p2, s["OUT"].a1, length=0.5)
    s.connect(s["IN"].b2, s["OUT"].a2, length=1.0 + apart * SPEED)
    for name, port in (("M1", s["OUT"].b1), ("M2", s["OUT"].b2)):
        s.connect(port, s.add(PowerMeter(name)).inp)
    s.terminate_spares()
    return s


def drive(s, port, volts=None, **settings) -> ArbitraryWaveformGenerator:
    """A generator whose CH1 feeds ``port``; ``volts`` load a pattern of 1 GBd."""
    fg = s.add(ArbitraryWaveformGenerator("FG", **settings))
    if volts is not None:
        fg.set_pattern("ch1", volts, rate=RATE)
    s.connect(fg.ch1, port)
    return fg


def half(im) -> dict:
    """A drive that opens and shuts ``im``, and lets half of steady light through."""
    return dict(ch1_vpp=im.v_pi, ch1_offset=im.v_pi / 2)


def read(s, meter="M1") -> Measured:
    return s.run(meter)[meter].power


def sent(s, meter="M1") -> float:
    """What the paths carry to a meter with every modulator open, added in power [W]."""
    return sum(p.source.power * abs(p.amp) ** 2 for p in trace(s).paths[s[meter]])


def two_ways(s, meet, meter="M1") -> float:
    """Two paths whose light keeps the share ``meet(τ)`` of its interference [W]."""
    early, late = sorted(trace(s).paths[s[meter]], key=lambda p: p.delay)
    both = early.amp * late.amp.conjugate() * meet(late.delay - early.delay)
    return early.source.power * (
        abs(early.amp) ** 2 + abs(late.amp) ** 2 + 2 * both.real
    )


def check(power, want, at_most=0.02) -> None:
    """The truth lies within the claimed error, and that error is worth something."""
    assert abs(power - want) < 4 * power.error
    assert power.error < at_most * want


# ---- phoq's own drives ------------------------------------------------------------------
@pytest.mark.parametrize("freq", [1e9, 1.3e8, 1e6, 1e3, 20.0])
def test_a_sine_on_a_modulator(freq):
    """At any speed the averaging time covers, in step with the time bin or not."""
    im = IntensityModulator("IM")
    s = straight(laser(**CW), im)
    drive(s, im.rf, ch1_freq=freq, ch1_vpp=im.v_pi)  # around 0 V, where it is open
    share = im.t_max / (1 + im.contrast) * (1 + im.contrast * j0(math.pi / 2))
    check(read(s), sent(s) * share, 0.01 if freq > 100 else 0.1)


@pytest.mark.parametrize("light", [CW, PULSES])
@pytest.mark.parametrize("apart", [0.0, 1.0, 1.5])
def test_a_pattern_and_arms_that_differ_by_symbols(light, apart):
    bits = np.random.default_rng(2).random(1009) < 0.4
    im = IntensityModulator("IM")
    s = arms(laser(**light), im, apart=apart / RATE)
    drive(s, im.rf, np.where(bits, 0.0, im.v_pi))
    through = np.sqrt(np.where(bits, im.t_max, im.t_min))
    whole = math.floor(apart)
    late = [np.mean(through * np.roll(through, n)) for n in (whole, whole + 1)]
    part = apart - whole
    if light is PULSES and part:  # half a period apart, pulses never meet
        meet = 0.0
    else:
        meet = (1 - part) * late[0] + part * late[1]
    mean = np.mean(through**2)
    want = mean * two_ways(s, lambda tau: meet / mean)
    assert abs(read(s) - want) < 4 * read(s).error
    assert read(s).error < 0.02 * mean * sent(s)


def test_a_phase_modulator_in_one_arm():
    """A phase of ±1 rad leaves J₀(1) of the fringe."""
    pm = PhaseModulator("PM")
    s = arms(laser(**CW), arm=pm)
    drive(s, pm.rf, ch1_freq=3e5, ch1_vpp=2 * pm.v_pi / math.pi)
    for meter in ("M1", "M2"):
        check(read(s, meter), two_ways(s, lambda tau: j0(1.0), meter))


def test_pulses_each_at_the_open_moment_of_the_drive():
    """Averaging whole bins would read them at the drive's mean, or anywhere."""
    im = IntensityModulator("IM")
    s = straight(laser(mode="pulsed", rep_rate=RATE, pulse_width=20e-12), im)
    drive(s, im.rf, ch1_freq=RATE, ch1_vpp=2 * im.v_pi)
    sigma = 20e-12 * SIGMA
    x = np.linspace(-6 * sigma, 6 * sigma, 4001)
    pulse = np.exp(-(x**2) / 2 / sigma**2)
    seen = im.transmission(im.v_pi * np.sin(2 * np.pi * RATE * x))
    check(read(s), sent(s) * np.sum(pulse * seen) / pulse.sum(), 0.03)


def test_pulses_in_one_time_bin_do_not_meet():
    im = IntensityModulator("IM")
    s = arms(laser(mode="pulsed", rep_rate=1e8, pulse_width=100e-12), im, apart=2e-9)
    drive(s, im.rf, ch1_shape="dc", ch1_offset=0.0)
    s["FG"].ch1_shape = "square"  # a drive that never leaves 0 V is still a drive
    s["FG"].ch1_vpp = 0.0
    check(read(s), sent(s) * im.t_max, 0.03)


def test_two_modulators_open_together():
    ims = [IntensityModulator(n) for n in ("IM1", "IM2")]
    s = straight(laser(**CW), *ims)
    fg = drive(s, ims[0].rf, ch1_shape="square", ch1_freq=1e7, **half(ims[0]))
    fg.set(ch2_shape="square", ch2_freq=1e7, ch2_vpp=fg.ch1_vpp)
    fg.ch2_offset = fg.ch1_offset
    s.connect(fg.ch2, ims[1].rf)
    check(read(s), sent(s) * (ims[0].t_max ** 2 + ims[0].t_min ** 2) / 2)


def test_a_switch_sends_the_light_one_way_at_a_time():
    s = Setup("sw", seed=1)
    ld, sw, one, two = s.add(
        laser(**CW), OpticalSwitch("SW"), PowerMeter("M1"), PowerMeter("M2")
    )
    s.connect(ld.out, sw.a1)
    s.connect(sw.b1, one.inp)  # bar: below the threshold
    s.connect(sw.b2, two.inp)
    s.terminate_spares()
    fg = drive(s, sw.ctrl, ch1_shape="square", ch1_freq=1e6)
    fg.set(ch1_vpp=2 * sw.threshold, ch1_offset=sw.threshold, ch1_duty=0.3)
    bar, cross = read(s, "M1"), read(s, "M2")
    leak = 10 ** (-sw.crosstalk_db / 10)
    assert bar / (bar + cross) == pytest.approx(0.7, abs=0.02 + leak)
    assert bar + cross == pytest.approx(sent(s), rel=0.05)


def test_a_free_running_generator_drifts_through_every_phase():
    """Locked to nothing, it shows the pulses its mean."""
    im = IntensityModulator("IM", extinction_db=60.0)
    s = straight(laser(mode="pulsed", rep_rate=RATE, pulse_width=20e-12), im)
    drive(s, im.rf, trigger="free", ch1_freq=RATE, **half(im))
    s.time_bin = 1e-7
    check(read(s), sent(s) * (im.t_max + im.t_min) / 2, 0.1)


def test_what_is_slower_than_the_averaging_time_shows_as_it_is_now():
    im = IntensityModulator("IM")
    s = straight(laser(**CW), im)
    drive(s, im.rf, ch1_shape="square", ch1_freq=0.5, **half(im))
    now = []
    for s.clock in (0.2, 1.2):
        now.append(float(read(s) / sent(s)))
    assert sorted(now) == pytest.approx([im.t_min, im.t_max], rel=1e-6)
    s.averaging_time, s.time_bin = 20.0, 5e-5
    check(read(s), sent(s) * (im.t_max + im.t_min) / 2, 0.2)


def test_the_two_inputs_of_a_balanced_detector():
    """What both inputs share drops out of their difference, and of its error."""
    im = IntensityModulator("IM")
    s = Setup("bpd", seed=1)
    ld, _, c, bpd = s.add(laser(**PULSES), im, Coupler("C"), BalancedPhotodetector("B"))
    s.connect(ld.out, im.p1)
    drive(s, im.rf, ch1_freq=1.3e8, **half(im))
    s.connect(im.p2, c.a1)
    s.connect(c.b1, bpd.inp_plus)
    s.connect(c.b2, bpd.inp_minus)
    s.terminate_spares()
    net = trace(s)
    plus, minus = (
        sum(net.mean_powers(bpd, p).values()) for p in ("inp_plus", "inp_minus")
    )
    assert plus.error > 0.003 * plus
    assert (plus - minus).error < 0.1 * plus.error
    readouts = report(s, net)["detectors"]["B"]["readouts"]
    assert "±" in readouts["INPUT+"] and "±" in readouts["INPUT−"]


# ---- parts and light that phoq does not have --------------------------------------------
class Volts(Component):
    """A voltage source of one's own, from its f(t). It does what a source must and
    knows nothing of the meters."""

    prefix = "VS"
    outputs = ("out",)

    def __init__(self, name, f):
        super().__init__(name)
        self.f = f

    def _build(self):
        self.add_port("out", "electrical", "out", "Out")

    def start(self, rng):
        pass

    def is_static(self, channel):
        return False

    def voltage(self, channel, t_mod, t_emit=None):
        return self.f(np.asarray(t_mod, float), t_emit)

    def describe(self, channel):
        return "one's own"


def slots(t, every, table):
    """A new value of ``table`` in every slot, in no order that comes round."""
    k = np.floor(t / every).astype(np.int64)
    return table[(k * 2654435761 >> 9) % table.size]


def jumps(im):
    """Cauchy noise of width Vπ/5: it leaves exp(−π/5) of ⟨cos(πV/Vπ)⟩."""
    table = np.tan(np.pi * (np.random.default_rng(3).random(1 << 18) - 0.5))
    return lambda t, _: slots(t, 0.3e-9, table) * im.v_pi / 5, math.exp(-math.pi / 5)


def noise(im):
    """Gaussian noise of Vπ/4: exp(−(π/4)²/2)."""
    table = np.random.default_rng(4).standard_normal(1 << 18)
    return (
        lambda t, _: slots(t, 1e-9, table) * im.v_pi / 4,
        math.exp(-((math.pi / 4) ** 2) / 2),
    )


def sweep(im):
    """0 to 40 GHz in every microsecond, half a wave high."""
    f = lambda t: np.pi / 2 * (1 + np.sin(np.pi * 4e16 * (t % 1e-6) ** 2))  # noqa: E731
    mean = np.mean(np.cos(f((np.arange(4_000_000) + 0.5) / 4e12)))
    return lambda t, _: f(t) * im.v_pi / np.pi, mean


def gate(im):
    """Open for 30 ns of every microsecond, the time bin itself."""
    return lambda t, _: np.where(t % 1e-6 < 30e-9, 0.0, im.v_pi), 0.03 - 0.97


@pytest.mark.parametrize("kind", [jumps, noise, sweep, gate])
def test_a_drive_of_ones_own(kind):
    im = IntensityModulator("IM", extinction_db=60.0)
    s = straight(laser(**CW), im)
    volts, mean_cos = kind(im)
    s.connect(s.add(Volts("VS", volts)).out, im.rf)
    share = im.t_max / (1 + im.contrast) * (1 + im.contrast * mean_cos)
    check(read(s), sent(s) * share, 0.03)


class ShapedLaser(Laser):
    """A laser that gives its ``envelope()``, as a laser must, from the light that has
    left by a time, in mean powers times seconds."""

    mode = Param("shaped", choices=("shaped",))
    period = None

    def gone(self, t):
        raise NotImplementedError

    def envelope(self, t, dt):
        left = self.gone(t + dt) - self.gone(t)
        return np.sqrt(np.clip(self.power * left / dt, 0.0, None))


def boxes(t, every, width):
    """Light in boxes of ``width``, one at the start of ``every`` so many seconds."""
    k = np.floor(t / every)
    return (k + np.clip((t - k * every) / width, 0, 1)) * every


class Lopsided(ShapedLaser):
    """On at once, then a decay of 60 ps: arms τ apart keep exp(−τ/120 ps)."""

    def gone(self, t):
        k = np.floor(t * RATE)
        return (k - np.expm1(-(t * RATE - k) / 0.06) / -math.expm1(-1 / 0.06)) / RATE

    meet = staticmethod(lambda tau: math.exp(-tau / 120e-12))


class Chirped(Laser):
    """Pulses of 100 ps whose frequency sweeps κ = 3·10²⁰ Hz/s, with σ of their power:
    arms τ apart keep exp(−τ²/8σ² − 2(πκτσ)²)."""

    def phase(self, t, rng):
        x = np.asarray(t) - np.rint(np.asarray(t) * RATE) / RATE
        return super().phase(t, rng) + np.pi * 3e20 * x**2

    @staticmethod
    def meet(tau):
        sigma = 100e-12 * SIGMA
        chirp = math.pi * 3e20 * tau * sigma
        return math.exp(-(tau**2) / 8 / sigma**2 - 2 * chirp**2)


class ModeHops(Laser):
    """Jumps between two modes 7 GHz apart, every 2 µs on average."""

    at = np.cumsum(np.random.default_rng(2).exponential(2e-6, 60_000)) - 1e-3

    def phase(self, t, rng):
        i = np.searchsorted(self.at, t)
        since = np.asarray(t) - self.at[np.minimum(i, self.at.size - 1)]
        return 2 * np.pi * 7e9 * since * (i % 2)

    meet = staticmethod(lambda tau: (1 + np.exp(2j * np.pi * 7e9 * tau)) / 2)


class Comb(Laser):
    """40 lines, 1 GHz apart, with random phases."""

    n = np.arange(40)
    of = np.random.default_rng(1).uniform(0, 2 * np.pi, 40)

    def field(self, t):
        turns = np.multiply.outer(np.asarray(t) % 1e-9, 2 * np.pi * 1e9 * self.n)
        return np.exp(1j * (turns + self.of)).sum(-1) / math.sqrt(40)

    def envelope(self, t, dt):
        return math.sqrt(self.power) * np.abs(self.field(t + dt / 2))

    def phase(self, t, rng):
        return np.angle(self.field(t))

    @staticmethod
    def meet(tau):
        return np.mean(np.exp(2j * np.pi * 1e9 * Comb.n * tau))


@pytest.mark.parametrize(
    "cls, light, apart",
    [
        (Lopsided, {}, 30e-12),
        (Chirped, PULSES | dict(pulse_width=100e-12), 20e-12),
        (ModeHops, CW, 1.05e-9),
        (Comb, {}, 10e-12),
    ],
)
def test_a_laser_of_ones_own(cls, light, apart):
    """Nothing is driven, but the formula knows phoq's laser only."""
    s = arms(laser(cls, **light), apart=apart)
    s.time_bin = 3e-7
    for meter in ("M1", "M2"):
        power = read(s, meter)
        assert abs(power - two_ways(s, cls.meet, meter)) < 4 * power.error
        assert power.error < 0.01 * sent(s, meter)


class ShakenFiber(Component):
    """A part that moves by itself, with nothing plugged into it."""

    category = "modulator"
    prefix = "SH"
    inputs, outputs = ("p1",), ("p2",)

    def _build(self):
        self.add_port("p1")
        self.add_port("p2")

    def scatter(self, port, wavelength):
        other = self.ports["p2" if port.name == "p1" else "p1"]
        return [Transfer(other, 1.0, 0.0, self)]

    def drivers(self):
        return []

    def is_static(self):
        return False

    def factor(self, t_mod, t_emit):
        return np.exp(1j * np.sin(2 * np.pi * 3e5 * np.asarray(t_mod)))


def test_a_part_that_moves_by_itself():
    s = arms(laser(**PULSES), arm=ShakenFiber("SH"))
    check(read(s, "M2"), two_ways(s, lambda tau: j0(1.0), "M2"))


def test_a_drive_that_knows_the_lasers_phase():
    """The drive and the phase are read at the same moments, so a drive against the
    phase gives the fringe back that the laser's noise took."""

    class Wandering(Laser):
        walk = np.cumsum(np.random.default_rng(3).standard_normal(120_000)) * 0.25

        def phase(self, t, rng):  # a line of 10 MHz, played again every 100 µs
            x = np.asarray(t) * RATE % 100_000
            return np.interp(x, np.arange(self.walk.size), self.walk)

    pm = PhaseModulator("PM")
    s = arms(laser(Wandering, **CW), pm, apart=200e-9)
    ld, on = s["LD"], [0.0]
    against = (
        lambda t, emit: -on[0] * ld.phase(emit, None) * pm.v_pi / np.pi
    )  # noqa: E731
    s.connect(s.add(Volts("VS", against)).out, pm.rf)
    lost = read(s)
    on[0] = 1.0
    s.changes += 1
    kept = read(s)
    check(kept, two_ways(s, lambda tau: 1.0))
    assert abs(lost - two_ways(s, lambda tau: 0.0)) < 0.1 * sent(s)


def test_hum_in_the_lasers_power():
    """A slow change of the power comes through, white noise averages out."""

    class Humming(Laser):
        def intensity_factor(self, t, dt, rng):
            return np.sqrt(1 + 0.3 * np.sin(2 * np.pi * 2.0 * np.asarray(t)))

    s = straight(laser(Humming, **CW))
    s.clock = 0.075
    assert read(s) / sent(s) == pytest.approx(1.3, abs=0.02)


# ---- the error it claims ----------------------------------------------------------------
@pytest.mark.parametrize("rate, width", [(RATE, 80e-12), (1e7, 1e-9)])
def test_readings_scatter_as_they_claim(rate, width):
    im = IntensityModulator("IM")
    s = straight(laser(mode="pulsed", rep_rate=rate, pulse_width=width), im)
    drive(s, im.rf, ch1_freq=math.pi * 1e7, **half(im))
    s.averaging_time = 0.01
    want, readings = sent(s) * (im.t_max + im.t_min) / 2, []
    for s.clock in 0.0137 * np.arange(60):
        readings.append(read(s))
    error = np.mean([p.error for p in readings])
    assert np.std(readings) == pytest.approx(error, rel=0.35)
    assert abs(np.mean(readings) - want) < 3 * error / math.sqrt(60)


def test_more_looks_make_the_error_smaller():
    im = IntensityModulator("IM")
    s = straight(laser(**CW), im)
    drive(s, im.rf, ch1_freq=1.3e8, **half(im))
    coarse = read(s).error
    s.time_bin = 1e-8
    assert read(s).error == pytest.approx(coarse / 10, rel=0.35)


def test_unseen_light_is_not_no_light():
    """As with counts, seeing nothing leaves an error: one look at all that was sent."""

    class Flashes(ShapedLaser):
        def gone(self, t):
            return boxes(t, 5e-3, 1e-9)

    s = straight(laser(Flashes))
    power = read(s)
    assert power == 0 and power.error == pytest.approx(sent(s))
    shown = report(s)["detectors"]["M1"]["readouts"]["Incident power"]
    assert shown == "0 ± 871 µW"
    assert s.run("M1").summary() == "M1: 0 ± 871 µW"


@pytest.mark.parametrize("extinction", [30.0, 80.0])
@pytest.mark.parametrize("light", [CW, PULSES])
def test_a_few_bright_symbols_in_a_long_pattern(light, extinction):
    """20 among 1.5 million: the looks may miss them all, and must not claim otherwise."""
    im = IntensityModulator("IM", extinction_db=extinction)
    s = straight(laser(**light), im)
    on = np.zeros(1_500_000, bool)
    on[np.random.default_rng(1).choice(on.size, 20, replace=False)] = True
    drive(s, im.rf, np.where(on, 0.0, im.v_pi))
    want = sent(s) * np.where(on, im.t_max, im.t_min).mean()
    assert abs(read(s) - want) < 2 * read(s).error


def test_a_dark_port_is_dark():
    """Light that cancels is not light that no look has met: the other port sees it."""
    im = IntensityModulator("IM")
    s = arms(laser(**CW), im)
    drive(s, im.rf, ch1_freq=1.3e8, **half(im))
    dark, bright = read(s, "M1"), read(s, "M2")
    assert dark < 1e-9 * bright and dark.error < 1e-4 * bright


@pytest.mark.parametrize("rin", [-120.0, -80.0])
def test_intensity_noise_does_not_move_the_mean(rin):
    """Averaged over a look of 1 ps, white noise used to clip at zero power."""
    im = IntensityModulator("IM")
    s = straight(laser(rin_db_hz=rin, **CW), im)
    drive(s, im.rf, ch1_freq=1e7, **half(im))
    check(read(s), sent(s) * (im.t_max + im.t_min) / 2, 0.01)


def test_a_lab_that_has_run_for_a_week():
    """``float64`` rounds a time that late to the nearest 0.1 ns."""
    im = IntensityModulator("IM")
    s = straight(laser(mode="pulsed", rep_rate=RATE, pulse_width=20e-12), im)
    drive(s, im.rf, ch1_freq=RATE, ch1_vpp=2 * im.v_pi)
    first = read(s)
    s.clock = 604_800.123
    assert read(s).error < 0.03 * first
    assert abs(read(s) - first) < 4 * math.hypot(first.error, read(s).error)


# ---- a running average ------------------------------------------------------------------
def modulated() -> Setup:
    im = IntensityModulator("IM")
    s = straight(laser(**CW), im)
    drive(s, im.rf, ch1_freq=1.3e8, trigger="free", jitter=1e-12, **half(im))
    return s


def test_the_formula_serves_undriven_light_of_phoqs_own_laser_only():
    s = modulated()
    known = lambda s: trace(s).known(s["M1"])  # noqa: E731
    assert not known(s)
    s["FG"].ch1_shape = "dc"
    assert known(s) and not hasattr(
        sum(trace(s).mean_powers(s["M1"]).values()), "error"
    )
    assert not known(straight(laser(type("Mine", (Laser,), {}), **CW)))


def test_a_reading_is_kept_until_something_changes(monkeypatch):
    s = modulated()
    first = read(s)
    calls = []
    monkeypatch.setattr(
        "phoq.engine.synthesize", lambda *a, **k: calls.append(a) or synthesize(*a, **k)
    )
    assert read(s) == first and not calls
    s["LD"].power_dbm = -3.0
    assert read(s) == pytest.approx(first * 10**-0.3, rel=1e-9)  # the same looks
    assert calls
    s.clock = 0.05  # half of the averaging time has gone by
    before = len(calls)
    read(s)
    assert 0 < len(calls) - before < before
    s.clock = 0.0  # set back: what it saw since has not happened yet
    assert read(s) == pytest.approx(first * 10**-0.3, rel=1e-9)


def test_the_lab_averages_from_frame_to_frame():
    s, over, errors = modulated(), [], []
    for _ in range(30):
        net = trace(s)
        net.wait = 0.0
        power = sum(net.mean_powers(s["M1"]).values())
        over.append(net.light.over)
        errors.append(power.error)
    assert over == sorted(over) and 0 < over[0] < over[-1] == s.averaging_time
    assert errors[-1] < errors[1] < errors[0]  # of one stretch, nothing is known
    shown = report(s, net)["detectors"]["M1"]["readouts"]["Averaged over"]
    assert shown == "100 ms, a look every 1 µs"
    s["LD"].power_dbm = -3.0
    net = trace(s)
    net.wait = 0.0
    assert " of 100 ms, a look every" in (
        report(s, net)["detectors"]["M1"]["readouts"]["Averaged over"]
    )


def test_a_frame_of_the_lab_goes_on_with_the_average():
    session = LabSession(modulated())
    session.setup.averaging_time = 100.0
    over = []
    for _ in range(3):
        session.tick(with_counters=False)
        over.append(session.setup._light.over)
    assert 0 < over[0] < over[1] < over[2] < 1.0


def test_a_long_average_keeps_a_thousand_stretches(monkeypatch):
    monkeypatch.setattr("phoq.engine.WORK", 256)
    s = modulated()
    s.averaging_time, s.time_bin = 1e-3, 1e-9  # a million looks, 256 at a time
    power = read(s)
    seen = next(iter(s._light.seen.values()))
    assert 500 < len(seen) <= 1000
    assert s._light.over == s.averaging_time
    check(power, sent(s) * (s["IM"].t_max + s["IM"].t_min) / 2)


def test_a_reading_does_not_touch_the_generator():
    s = modulated()
    fg, t = s["FG"], np.arange(100) * 1e-9
    synthesize(trace(s), [s["M1"]], t, 1e-9, np.random.default_rng(3))
    held = fg._epoch, fg._jitter_key
    read(s)
    assert (fg._epoch, fg._jitter_key) == held


def test_one_seed_one_record():
    """Several free-running generators start in the order of their names, not in one
    that depends on where they lie in memory."""

    def record():
        ims = [IntensityModulator(f"IM{k}") for k in range(6)]
        s = straight(laser(**CW), *ims)
        for k, im in enumerate(ims):
            fg = s.add(ArbitraryWaveformGenerator(f"FG{k}", trigger="free"))
            fg.set(ch1_freq=1e5 * (k + 1), ch1_vpp=im.v_pi)
            s.connect(fg.ch1, im.rf)
        t = np.arange(50) * 1e-6
        meter = s["M1"]
        fields = synthesize(trace(s), [meter], t, 1e-9, np.random.default_rng(1))
        return np.abs(fields[meter][1550e-9])

    first, *others = [record() for _ in range(5)]
    for other in others:
        assert np.array_equal(first, other)


# ---- the bench's settings ---------------------------------------------------------------
def test_the_settings_belong_to_the_bench(tmp_path):
    s = modulated()
    assert not {"averaging_time", "time_bin"} & s.to_dict().keys()
    s.averaging_time, s.time_bin = 1.0, 1e-5
    for other in (s.copy(), Setup.load(s.save(tmp_path / "bench.json"))):
        assert (other.averaging_time, other.time_bin) == (1.0, 1e-5)
    assert "setup.averaging_time = 1.0\nsetup.time_bin = 1e-05\n" in s.to_python()
    assert s.copy().run("M1")["M1"].power == read(s)


@pytest.mark.parametrize(
    "name, value", [("averaging_time", 1e-5), ("time_bin", 1e-4), ("time_bin", 0.0)]
)
def test_settings_out_of_range_are_refused(name, value):
    """Within their ranges the averaging time always holds two time bins or more."""
    s = Setup("s")
    with pytest.raises(ValueError, match=name):
        setattr(s, name, value)
    specs = s.param_specs()
    assert specs["averaging_time"].min >= 2 * specs["time_bin"].max
    assert specs["time_bin"].min >= LOOK


# ---- what a part has to do --------------------------------------------------------------
TIMES = np.arange(20_000) * 7.3e-12 + 3e-9
SOME = np.random.default_rng(1).permutation(TIMES.size)[:3000]


def alike(answer) -> None:
    """``answer(t)`` is the same for some moments alone, out of order, as for all."""
    ones = np.ones(TIMES.size)
    whole, alone = answer(TIMES) * ones, answer(TIMES[SOME]) * ones[SOME]
    np.testing.assert_allclose(alone, whole[SOME], rtol=0, atol=1e-9)


SHAPES = ArbitraryWaveformGenerator.param_specs()["ch1_shape"].choices
TRIGGERS = ArbitraryWaveformGenerator.param_specs()["trigger"].choices


@pytest.mark.parametrize("trigger", TRIGGERS)
@pytest.mark.parametrize("shape", SHAPES)
def test_a_generator_answers_for_any_moment(shape, trigger):
    """The power meter asks for single moments. A part that worked its answer out from
    the sample before would read wrong on it, and nothing would show it."""
    for rise, jitter in itertools.product((0.0, 40e-12), (0.0, 5e-12)):
        fg = ArbitraryWaveformGenerator("FG", trigger=trigger, rise_time=rise)
        fg.set(jitter=jitter, ch1_freq=1.7e9, ch1_vpp=2.0)
        fg.set_pattern("ch1", np.random.default_rng(5).normal(size=997), rate=5e9)
        fg.ch1_shape = shape
        fg.start(np.random.default_rng(2))
        alike(lambda t: fg.voltage("ch1", t, t))


@pytest.mark.parametrize(
    "cls", [IntensityModulator, PhaseModulator, IQModulator, OpticalSwitch]
)
def test_a_modulator_answers_for_any_moment(cls):
    s = Setup("s")
    ld, part, meter = s.add(laser(**CW), cls("X"), PowerMeter("M1"))
    light = [p for p in part.ports.values() if p.kind == "optical"]
    s.connect(ld.out, light[0])
    s.connect(light[-1], meter.inp)
    port = next(p for p in part.ports.values() if p.kind == "electrical")
    drive(s, port, rise_time=40e-12, jitter=5e-12, ch1_freq=1.7e9, ch1_vpp=2.0)
    s["FG"].start(np.random.default_rng(2))
    s.terminate_spares()
    mods = {id(mod): mod for p in trace(s).paths[meter] for mod, _ in p.mods}
    assert mods
    for mod in mods.values():
        alike(lambda t, mod=mod: mod.factor(t, t))


@pytest.mark.parametrize("mode", Laser.param_specs()["mode"].choices)
def test_a_laser_answers_for_any_moment(mode):
    ld = laser(mode=mode, rep_rate=RATE, pulse_width=60e-12, detuning=3e9)
    alike(lambda t: ld.envelope(t, np.full(t.size, LOOK)))
    alike(lambda t: np.exp(1j * ld.phase(t, np.random.default_rng(3))))


# ---- numbers that know their error ------------------------------------------------------
def test_a_measured_value_keeps_its_error():
    a = Measured(np.array([1.0, 2.0, 3.0]))
    b = Measured(np.array([2.0, 4.0, 6.0]), least=0.5)
    assert a == 2.0 and a.error == pytest.approx(1 / math.sqrt(3))
    assert (2 * a).error == pytest.approx(2 * a.error) == (a + a).error
    assert (a - a).error == 0 and (a / 2).error == pytest.approx(a.error / 2)
    assert sum([a, a]).error == pytest.approx(2 * a.error)
    assert b.error == pytest.approx(math.hypot(2 / math.sqrt(3), 0.5))
    assert (b - 2 * a).error == pytest.approx(0.5)
    assert Measured(np.array([3.0])).error == 3.0  # one reading says nothing about it
    apart = a + Measured(np.array([1.0, 2.0]))  # not read together
    assert apart == 3.5 and not hasattr(apart, "error")
    assert pickle.loads(pickle.dumps(b)).error == b.error
    assert json.dumps({"power": a}) == '{"power": 2.0}'


@pytest.mark.parametrize(
    "parts, least, shown",
    [
        ([515e-15, 512e-15, 519e-15], 0.0, "515 ± 2 fW · -92.9 dBm"),
        ([9.996e-7, 1.0004e-6, 1e-6], 0.0, "1.0000 ± 0.0002 µW · -30.0 dBm"),
        ([4.2e-5, 4.2e-5 * (1 + 1e-14)], 0.0, "42 µW · -13.8 dBm"),  # rounding
        ([1e-38, 1.1e-38], 1e-9, "0 ± 1 nW"),
        ([0.0, 0.0], 871e-6, "0 ± 871 µW"),
        ([0.0, 0.0], 0.0, "—"),
    ],
)
def test_how_a_measured_power_is_shown(parts, least, shown):
    assert fmt_power(Measured(np.array(parts), least)) == shown


def test_a_plain_number_is_shown_as_before():
    assert fmt_si(2.3e-4, "A") == "230 µA" and fmt_si(0, "W") == "0 W"
    assert fmt_power(1e-6) == "1 µW · -30.0 dBm" and fmt_power(0.0) == "—"


def test_other_detectors_read_the_same_light():
    """A photon counter behind an attenuator: its report carries the error too."""
    im, voa = IntensityModulator("IM"), Attenuator("VOA", attenuation_db=70.0)
    s = Setup("spd", seed=1)
    ld, _, _, spd = s.add(laser(**PULSES), im, voa, SinglePhotonDetector("D"))
    s.connect(ld.out, im.p1)
    drive(s, im.rf, ch1_freq=1.3e8, **half(im))
    s.connect(im.p2, voa.p1)
    s.connect(voa.p2, spd.inp)
    entry = report(s)["detectors"]["D"]
    arrives = sum(p.source.power * abs(p.amp) ** 2 for p in trace(s).paths[spd])
    check(entry["power"], arrives * (im.t_max + im.t_min) / 2)
    assert "±" in entry["readouts"]["Incident power"]
