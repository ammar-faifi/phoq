"""The steady state (Network.mean_powers, read by the power meter and by report())
against the time average of the simulated light, for every laser mode, any delay between
the paths, any offset of the laser's frequency and any drive of the modulators on the
way."""

import math

import numpy as np
import pytest
from scipy.special import j0

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    BalancedPhotodetector,
    Coupler,
    FiberSpool,
    IntensityModulator,
    IQModulator,
    Laser,
    OpticalSwitch,
    PhaseModulator,
    PhaseShifter,
    PowerMeter,
    RoomTemperatureController,
    Setup,
)
from phoq import engine
from phoq.engine import MOMENTS, MOST_PARTLY, _moments, coherence, synthesize, trace

RATE = 1e9
SPEED = 2.04e8
"""Of light in the cords [m/s], near enough to set a delay."""

LIGHT = {
    "cw": dict(mode="cw"),
    "sine": dict(mode="sine", mod_depth=1.0),
    "ook 40 %": dict(mode="ook", duty=0.4),
    "ook 80 %": dict(mode="ook", duty=0.8),
    "short pulses": dict(mode="pulsed", pulse_width=80e-12),
    "wide pulses": dict(mode="pulsed", pulse_width=400e-12),
}


def interferometer(periods: float, before=(), arm=None, **laser):
    """Laser → the parts ``before`` → two couplers whose arms differ by ``periods`` of
    the laser's 1 GHz, the shorter with the part ``arm`` in its middle → a power meter
    on each output."""
    s = Setup("mzi", seed=1)
    laser = dict(rep_rate=RATE, linewidth=0.0, power_dbm=0.0) | laser
    s.add(Laser("LD", **laser), Coupler("IN"), Coupler("OUT"))
    s.add(PowerMeter("M1"), PowerMeter("M2"))
    out = s["LD"].out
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
    s.connect(s["IN"].b2, s["OUT"].a2, length=1.0 + periods / RATE * SPEED)
    s.connect(s["OUT"].b1, s["M1"].inp)
    s.connect(s["OUT"].b2, s["M2"].inp)
    s.terminate_spares()
    return s


def readings(s) -> np.ndarray:
    net = trace(s)
    return np.array([sum(net.mean_powers(s[m]).values()) for m in ("M1", "M2")])


def drive(s, port, name: str = "FG", **settings) -> ArbitraryWaveformGenerator:
    """A generator whose CH1 feeds ``port``: ``volts`` load a pattern."""
    volts, rate = settings.pop("volts", None), settings.pop("rate", RATE)
    fg = s.add(ArbitraryWaveformGenerator(name, **settings))
    if volts is not None:
        fg.set_pattern("ch1", volts, rate=rate)
    s.connect(fg.ch1, port)
    return fg


def light(s, n: int = 20_000, periods: float = 1, seed: int = 1) -> np.ndarray:
    """The simulated light's mean power at both meters, over ``periods`` of the laser in
    ``n`` steps."""
    meters, dt = [s["M1"], s["M2"]], periods / RATE / n
    fields = synthesize(
        trace(s), meters, np.arange(n) * dt, dt, np.random.default_rng(seed)
    )
    return np.array([np.mean(np.abs(fields[m][1550e-9]) ** 2) for m in meters])


def arms_apart(s) -> float:
    short, long = sorted(trace(s).delays(s["M1"]))
    return long - short


@pytest.mark.parametrize("offset", [0.0, 340e6], ids=["", "340 MHz off"])
@pytest.mark.parametrize("kind", LIGHT)
def test_the_power_meter_reads_the_mean_of_the_light(kind, offset):
    """The meter used to treat a sine as CW light, to count only the nearest of two
    pulses or on-windows, and to ignore the laser's frequency offset: with 80 % OOK half
    a period apart it kept half of the fringe, with an offset it put it elsewhere."""
    for periods in (0.3, 0.5, 1.0, 1.4):
        s = interferometer(periods, detuning=offset, **LIGHT[kind])
        assert readings(s) == pytest.approx(light(s), abs=1e-7)  # 0.01 % of 1 mW


def test_every_pair_of_paths_interferes():
    """Two unbalanced interferometers in a row: four paths, six pairs, each with a delay
    of its own."""
    s = interferometer(0.7, detuning=210e6, **LIGHT["wide pulses"])
    last = s["OUT"]
    cords = last.b1.peer, last.b2.peer
    s.disconnect(last.b1)
    s.disconnect(last.b2)
    end = s.add(Coupler("END"))
    s.connect(last.b1, end.a1, length=1.0)
    s.connect(last.b2, end.a2, length=1.0 + 0.45 / RATE * 2.04e8)
    s.connect(end.b1, cords[0])
    s.connect(end.b2, cords[1])
    assert len(trace(s).delays(s["M1"])) == 4
    assert readings(s) == pytest.approx(light(s), abs=1e-7)


def test_sweeping_the_laser_moves_the_fringe():
    """How the free spectral range is measured: one fringe passes per 1/Δτ of the
    laser's frequency. The meters used to stand still."""
    s = interferometer(5.0, mode="cw")
    spacing = 1 / arms_apart(s)
    swept = []
    for df in np.linspace(0, 2 * spacing, 41):
        s["LD"].detuning = float(df)
        swept.append(readings(s))
    p = np.array(swept)
    assert np.ptp(p.sum(axis=1)) < 1e-9 * p.sum()  # what one output loses, one gains
    assert np.ptp(p[:, 0]) > 0.98 * p[:, 0].max()  # through dark and bright
    assert p[20] == pytest.approx(p[0], abs=1e-9)  # one fringe later …
    assert p[40] == pytest.approx(p[0], abs=1e-9)  # … and another
    assert abs(p[10, 0] - p[0, 0]) > 0.1 * p[:, 0].max()


@pytest.mark.parametrize("width", [80e-12, 400e-12])
def test_random_phases_leave_a_pulse_only_itself_to_interfere_with(width):
    """The mean of √(P(t)·P(t − τ)) over the times when both belong to one pulse's slot,
    integrated directly: nothing is left a whole period away. Wide pulses used to lose
    all of it beyond half a period, where 400 ps ones still keep a sixth."""
    laser = Laser("LD", rep_rate=RATE, pulse_width=width, phase_randomized=True)
    n = 40_000
    t = (np.arange(n) + 0.5) / n - 0.5  # periods from the pulse's center
    root = lambda x: laser.envelope(x / RATE, 1e-16)  # noqa: E731
    for tau in (0.0, 0.1, 0.45, 0.55, 0.8, 1.0, 1.1, 3.0):
        both = np.rint(t - tau) == 0
        mean = np.mean(root(t) * root(t - tau) * both) / laser.power
        assert float(laser.overlap(tau / RATE)) == pytest.approx(mean, abs=2e-4)
    if width == 400e-12:
        assert float(laser.overlap(0.55 / RATE)) > 0.15
    assert float(laser.overlap(1 / RATE)) < 1e-12


def test_the_overlap_has_no_step_where_pulses_start_to_touch():
    """Pulses clear of their neighbors have a formula of their own; it meets the general
    one where they stop being clear."""
    fwhm = 2 * math.sqrt(2 * math.log(2)) / 20 / RATE
    tau = np.linspace(-1.2, 1.2, 201) / RATE
    for random in (False, True):
        a, b = (
            Laser("LD", rep_rate=RATE, pulse_width=w * fwhm, phase_randomized=random)
            for w in (0.9999, 1.0001)
        )
        assert np.allclose(a.overlap(tau), b.overlap(tau), rtol=0, atol=2e-4)


def test_the_line_fades_the_fringe_and_the_offset_turns_it():
    laser = Laser("LD", mode="cw", linewidth=2e6, detuning=30e6)
    tau = 40e-9
    g = complex(coherence(laser, tau))
    assert abs(g) == pytest.approx(math.exp(-math.pi * 2e6 * tau))
    turn = -2 * math.pi * 30e6 * tau  # E(t − τ) lags E(t) by it
    assert g == pytest.approx(abs(g) * np.exp(1j * turn))
    assert complex(coherence(laser, -tau)) == pytest.approx(g.conjugate())
    assert complex(coherence(laser, 0.0)) == 1


def test_a_laser_switched_off_overlaps_with_nothing():
    off = Laser("LD", mode="sine", enabled=False)
    assert float(off.overlap(1e-9)) == 0


# ---- driven modulators ---------------------------------------------------------------
BITS = np.array([1, 0, 0, 1, 1, 0, 1, 1, 0, 1])
RANDOM = np.random.default_rng(3).random(50_000) < np.linspace(0.1, 0.9, 50_000)
"""A long pattern whose beginning is no sample of the whole."""


def on_off(bits, im) -> np.ndarray:
    """Volts that let light through ``im`` where ``bits`` are set."""
    return np.where(bits, 0.0, im.v_pi)


def carver(im) -> dict:
    """Settings of a generator that opens ``im`` for a fifth of each laser period."""
    return dict(
        ch1_shape="pulse",
        ch1_freq=RATE,
        ch1_duty=0.2,
        ch1_vpp=im.v_pi,
        ch1_offset=-im.v_pi / 2,
    )


def driven(kind: str, periods: float, **laser):
    """``interferometer`` with a modulator before it, or in an arm, and its drive."""
    im, pm, iq = IntensityModulator("IM"), PhaseModulator("PM"), IQModulator("IQ")
    if kind == "phase":
        s = interferometer(periods, arm=pm, **laser)
        drive(s, pm.rf, ch1_shape="sine", ch1_freq=RATE / 2, ch1_vpp=5.0)
    elif kind == "QPSK":
        s = interferometer(periods, before=[iq], **laser)
        fg = drive(s, iq.rf_i)
        points = np.exp(0.5j * np.pi * (0.5 + BITS + 2 * np.roll(BITS, 3)))
        for ch, volts in zip(("ch1", "ch2"), iq.voltage_for(points), strict=True):
            fg.set_pattern(ch, volts, rate=RATE)
        s.connect(fg.ch2, iq.rf_q)
    else:
        s = interferometer(periods, before=[im], **laser)
        drive(
            s,
            im.rf,
            **{
                "carver": carver(im),
                "bits": dict(volts=on_off(BITS, im)),
                # edges that take their time, and not where the pulses are
                "slow bits": dict(
                    volts=on_off(BITS, im),
                    rate=RATE / 2,
                    rise_time=300e-12,
                    ch1_delay=0.4e-9,
                ),
            }[kind],
        )
    return s


@pytest.mark.parametrize("kind", LIGHT)
@pytest.mark.parametrize("by", ["carver", "bits", "slow bits", "phase", "QPSK"])
def test_the_power_meter_reads_the_mean_of_driven_light(by, kind):
    """The meter used to replace each drive by its mean power and to drop the
    interference behind it unless the arms were equal: a carved train showed no fringe a
    period later, and pulses under a carver kept a fifth of their power."""
    for periods, offset in ((0.3, 340e6), (2.0, 0.0)):
        s = driven(by, periods, detuning=offset, **LIGHT[kind])
        want = light(s, n=100_000, periods=20)
        assert readings(s) == pytest.approx(want, abs=3e-7)  # 0.03 % of 1 mW


@pytest.mark.parametrize("light", [*LIGHT.values(), dict(mode="ook", duty=0.03)])
def test_a_phase_takes_no_power(light):
    """What a phase drive takes from one output it gives to the other, to the last
    digit."""
    for random in (False, True):
        s = driven("phase", 0.3, phase_randomized=random, **light)
        both = readings(s)
        s["FG"].ch1_enabled = False
        assert both.sum() == pytest.approx(readings(s).sum(), rel=1e-9)


def test_the_line_fades_a_driven_fringe_too():
    for kind in ("cw", "short pulses", "wide pulses"):
        s = driven("bits", 5.0, **LIGHT[kind])
        sharp = np.diff(readings(s))[0]
        s["LD"].linewidth = 20e6
        fade = math.exp(-math.pi * 20e6 * arms_apart(s))
        assert np.diff(readings(s))[0] == pytest.approx(fade * sharp, rel=1e-6)
        assert fade < 0.8 and abs(sharp) > 1e-6


def test_a_weak_phase_dither_leaves_the_fringe():
    """2 % of Vπ in one arm, such as a bias controller adds: the fringe fades by a
    thousandth. The meter used to show none at all."""
    pm = PhaseModulator("PM")
    s = interferometer(0.0, arm=pm, mode="cw")
    fg = drive(s, pm.rf, ch1_shape="sine", ch1_freq=1e6, ch1_vpp=0.02 * pm.v_pi)
    bias = np.linspace(0, 2 * pm.v_pi, 41)  # through one fringe
    dithered = np.array([readings(s) for fg.ch1_offset in bias])
    fg.ch1_vpp = 0.0
    still = np.array([readings(s) for fg.ch1_offset in bias])
    assert np.all(np.ptp(still, axis=0) > 0.9 * still.max(axis=0))
    assert np.ptp(dithered, axis=0) == pytest.approx(np.ptp(still, axis=0), rel=1e-3)
    assert dithered.sum(axis=1) == pytest.approx(still.sum(axis=1), rel=1e-9)


@pytest.mark.parametrize("volts", ["on-off", "phase"])
def test_a_pattern_longer_than_the_sample(volts):
    """A party's pattern has 100,000 symbols and more. The meters read some of them,
    keep the exact mean power and get the interference right to a percent."""
    mod = {"on-off": IntensityModulator, "phase": PhaseModulator}[volts]("MOD")
    s = interferometer(2.0, before=[mod], **LIGHT["short pulses"])
    v = on_off(RANDOM, mod) if volts == "on-off" else mod.v_pi * 0.6 * RANDOM
    drive(s, mod.rf, volts=v)
    assert len(RANDOM) > MOMENTS
    m, want, power = mod.response(v), [], 0.0
    for meter in ("M1", "M2"):
        early, late = sorted(trace(s).paths[s[meter]], key=lambda p: p.delay)
        field = early.amp * m + late.amp * np.roll(m, 2)
        want.append(1e-3 * np.mean(np.abs(field) ** 2))
        power += 1e-3 * (abs(early.amp) ** 2 + abs(late.amp) ** 2)
    got = readings(s)
    assert got == pytest.approx(want, rel=0.01) and got[0] > 2 * got[1]  # a fringe
    assert got.sum() == pytest.approx(power * mod.mean_factor(), rel=1e-9)


def test_pulses_meet_only_some_symbols():
    """Two symbols per pulse, and the modulator is shut only between the pulses: they
    pass as if it stayed open. A mean over all symbols is half of that."""
    im = IntensityModulator("IM")
    s = interferometer(0.0, before=[im], **LIGHT["short pulses"])
    fg = drive(s, im.rf, volts=[0.0, im.v_pi] * 40_000, rate=2 * RATE)
    got = readings(s)
    fg.ch1_enabled = False  # 0 V: open
    assert got == pytest.approx(readings(s), rel=1e-6)


def test_light_between_the_symbols_counts():
    """±Vπ is dark at both levels, but on its way between them the drive passes 0 V: with
    a rise time, all the light comes from the edges."""
    im = IntensityModulator("IM", extinction_db=40.0)
    s = interferometer(0.0, before=[im], mode="cw")
    fg = drive(s, im.rf, volts=np.where(RANDOM, 1, -1) * im.v_pi)
    dark = readings(s).sum()
    fg.rise_time = 300e-12
    t = np.linspace(0, len(RANDOM) / RATE, 2_000_000, endpoint=False)
    share = np.mean(im.transmission(im.drive_voltage(t))) / im.t_min
    assert share > 100
    assert readings(s).sum() == pytest.approx(share * dark, rel=0.02)


@pytest.mark.parametrize("apart", [25e-12, 50e-12])
def test_pulses_that_overlap_in_part_meet_off_their_centers(apart):
    """As in a scan of a delay line. The two pulses add up halfway between their
    centers, where a fast drive has another voltage than at either of them."""
    pm = PhaseModulator("PM")
    s = interferometer(apart * RATE, arm=pm, mode="pulsed", pulse_width=50e-12)
    drive(s, pm.rf, ch1_shape="sine", ch1_freq=5e9, ch1_vpp=pm.v_pi)
    want = light(s, n=100_000)
    assert readings(s) == pytest.approx(want, abs=1e-7)
    pm.rf.peer.component.ch1_phase = 180.0
    assert abs(readings(s)[0] - want[0]) > 5e-5  # the drive's phase matters


def test_two_modulators_with_one_pattern_are_open_together():
    im, twin = IntensityModulator("IM"), IntensityModulator("IM-2")
    s = interferometer(0.0, before=[im, twin], **LIGHT["short pulses"])
    fg = drive(s, im.rf, volts=on_off(BITS, im))
    fg.set_pattern("ch2", on_off(BITS, twin), rate=RATE)
    s.connect(fg.ch2, twin.rf)
    together = readings(s).sum()
    fg.set_pattern("ch2", np.zeros(BITS.size), rate=RATE)
    assert together == pytest.approx(readings(s).sum(), rel=0.01)
    fg.set_pattern("ch2", on_off(1 - BITS, twin), rate=RATE)
    assert readings(s).sum() < 0.01 * together


def test_a_switch_sends_light_one_way_at_a_time():
    """Its two ways never meet, so where they rejoin nothing interferes, whatever the
    phase between them."""
    s = Setup("switch", seed=1)
    sw, ps = OpticalSwitch("SW", crosstalk_db=80.0), PhaseShifter("PS")
    out = Coupler("OUT")
    s.add(Laser("LD", mode="cw", linewidth=0.0), sw, ps, out)
    s.add(PowerMeter("M1"), PowerMeter("M2"))
    s.connect(s["LD"].out, sw.a1)
    s.connect(sw.b1, ps.p1, length=0.5)
    s.connect(ps.p2, out.a1, length=0.5)
    s.connect(sw.b2, out.a2, length=1.0)
    s.connect(out.b1, s["M1"].inp)
    s.connect(out.b2, s["M2"].inp)
    s.terminate_spares()
    drive(s, sw.ctrl, ch1_shape="square", ch1_freq=1e8, ch1_vpp=2.0, ch1_offset=1.0)
    seen = np.array([readings(s) for ps.phase in np.linspace(0, 2 * np.pi, 9)])
    assert np.ptp(seen, axis=0) == pytest.approx(0.0, abs=1e-3 * seen.max())
    assert seen[-1] == pytest.approx(light(s, periods=10), rel=1e-3)


def test_a_free_running_generator_drifts_through_every_phase():
    """Locked, the pulses always meet the sine at one phase. Free-running, they meet all
    of them, which leaves J₀ of its amplitude of the fringe."""
    pm = PhaseModulator("PM")
    s = interferometer(0.0, arm=pm, **LIGHT["short pulses"])
    fg = drive(s, pm.rf, ch1_shape="sine", ch1_freq=RATE, ch1_vpp=0.0)
    whole = np.diff(readings(s))[0]
    assert abs(whole) > 1e-4  # W: a fringe
    fg.set(ch1_vpp=pm.v_pi, trigger="free")
    drifting = np.diff(readings(s))[0]
    assert drifting == pytest.approx(j0(np.pi / 2) * whole, rel=2e-3)
    fg.set(trigger="aligned", ch1_freq=1.0001 * RATE)  # locked, but it slips past them
    assert np.diff(readings(s))[0] == pytest.approx(drifting, rel=2e-3)
    fg.ch1_freq = RATE
    sigma = s["LD"].sigma * 2 * np.pi * RATE
    x = np.linspace(-5, 5, 10_001)
    swing = np.pi / 2 * np.sin(sigma * x)
    locked = np.average(np.cos(swing), weights=np.exp(-(x**2) / 2))
    assert np.diff(readings(s))[0] == pytest.approx(locked * whole, rel=2e-3)


def test_steady_light_does_not_care_when_a_generator_starts():
    s = driven("QPSK", 0.7, mode="cw")
    locked = readings(s)
    s["FG"].trigger = "free"
    assert readings(s) == pytest.approx(locked, rel=2e-3)
    assert readings(s).sum() == pytest.approx(locked.sum(), rel=1e-9)


def test_a_slow_drive_beside_a_fast_one():
    """1 Hz and √2 Hz never come round together, and near misses take a million seconds:
    too long a time to still tell where in its cycle a 1 GHz drive is."""
    im, pm, fast = (
        IntensityModulator("IM"),
        PhaseModulator("PM"),
        IntensityModulator("F"),
    )
    s = interferometer(0.0, before=[im, pm, fast], **LIGHT["short pulses"])
    drive(s, fast.rf, "FAST", ch1_shape="sine", ch1_freq=RATE, ch1_vpp=1.6)
    s["FAST"].ch1_offset, s["FAST"].ch1_phase = 2.0, 60.0
    alone = readings(s)
    fg = drive(s, im.rf, ch1_shape="sine", ch1_freq=1.0, ch1_vpp=4.0, ch1_offset=2.0)
    fg.set(ch2_shape="sine", ch2_freq=math.sqrt(2))
    s.connect(fg.ch2, pm.rf)
    assert readings(s) == pytest.approx(alone * im.mean_factor(), rel=0.01)


def test_the_two_inputs_of_a_balanced_detector_do_not_meet():
    """All its light is the sum of the two, whatever the cords' lengths."""
    pm = PhaseModulator("PM")
    s = interferometer(0.0, arm=pm, mode="cw")
    bpd = s.add(BalancedPhotodetector("BPD"))
    for out, meter, inp, more in (
        ("b1", "M1", bpd.inp_plus, 0.0),
        ("b2", "M2", bpd.inp_minus, 0.3e-6),
    ):
        s.disconnect(s[meter].inp)
        s.disconnect(s["OUT"].ports[out])
        s.connect(s["OUT"].ports[out], inp, length=1.0 + more)
    total = lambda *port: sum(trace(s).mean_powers(bpd, *port).values())  # noqa: E731
    for fg in (None, drive(s, pm.rf, volts=[0.0, 1.0, 3.0])):
        each = total("inp_plus") + total("inp_minus")
        assert total() == pytest.approx(each, rel=1e-9), fg


def test_a_warm_room_makes_the_pulses_late_for_their_symbols():
    """An aligned generator is calibrated at the reference temperature. Behind 500 m and
    22 K warmer, the pulses come 0.4 symbols late: with a rise time, on the edges."""
    im = IntensityModulator("IM")
    s = interferometer(1.0, before=[FiberSpool("SP", length=500.0), im])
    s["LD"].set(**LIGHT["short pulses"])
    drive(s, im.rf, volts=on_off(BITS, im), rise_time=300e-12)
    s.add(RoomTemperatureController("RTC"))
    cool = readings(s)
    s["RTC"].setpoint = 45.0
    want = light(s, n=100_000, periods=BITS.size)
    assert readings(s) == pytest.approx(want, abs=1e-7)
    assert abs(want[0] - cool[0]) > 0.05 * cool[0]


def test_random_phases_leave_driven_pulses_only_themselves():
    """Each pulse has a phase of its own, so it does not interfere with the next one, but
    in full with itself, drive included."""
    for kind in ("short pulses", "wide pulses"):
        pm = PhaseModulator("PM")
        s = interferometer(0.0, arm=pm, phase_randomized=True, **LIGHT[kind])
        drive(s, pm.rf, volts=[0.0, 1.5, 3.0])
        for spare in (0.0, 1.0, 0.4):
            s["OUT"].a2.peer.component.length = 1.0 + spare / RATE * SPEED
            want = np.mean(
                [light(s, n=3_000, periods=3, seed=k) for k in range(150)], axis=0
            )
            off = 1e-7 if spare == 0 else 1.2e-5  # what 150 records leave to chance
            assert readings(s) == pytest.approx(want, abs=off)


def test_readings_stand_still():
    """The same bench reads the same, whatever its instruments drew at random before."""
    pm = PhaseModulator("PM")
    s = interferometer(0.0, arm=pm, **LIGHT["short pulses"])
    fg = drive(s, pm.rf, volts=2.0 * RANDOM, trigger="free", jitter=100e-12)
    first = readings(s)
    fg.start(np.random.default_rng(7))
    held = fg._epoch, fg._jitter_key
    s.changes += 1  # nothing kept
    assert list(readings(s)) == list(first)
    assert (fg._epoch, fg._jitter_key) == held  # an acquisition goes on where it was


def test_the_average_is_taken_once_until_something_changes(monkeypatch):
    """Every frame of the lab reads the meters."""
    taken, moments = [], engine._moments
    monkeypatch.setattr(
        engine, "_moments", lambda *args: taken.append(args) or moments(*args)
    )
    s = driven("bits", 1.0, mode="cw")
    s.add(RoomTemperatureController("RTC", gain=1.0))
    drive(s, s["RTC"].mod, "SLOW", ch1_shape="sine", ch1_freq=0.01, ch1_vpp=2.0)
    first = readings(s)
    assert len(taken) == 1  # the two meters see the same two paths
    assert list(readings(s)) == list(first) and len(taken) == 1
    for clock in (5.0, 10.0, 20.0):  # the room moves without an edit
        s.clock = clock
        readings(s)
    assert len(taken) == 4
    assert len(vars(s["LD"])["_kept_driven_coherence"][1]) == 1  # the old ones are gone
    twin = s.copy()
    twin["FG"].ch1_vpp = 1.0
    here, there = readings(s), readings(twin)
    assert len(taken) == 5 and there[0] != here[0]


def ladder(s, port, delays):
    """An unbalanced interferometer in a row after ``port`` for each of ``delays`` [s];
    returns the last one's output."""
    for i, tau in enumerate(delays):
        a, b = s.add(Coupler(f"A{i}"), Coupler(f"B{i}"))
        s.connect(port, a.a1, length=1.0)
        s.connect(a.b1, b.a1, length=1.0)
        s.connect(a.b2, b.a2, length=1.0 + tau * SPEED)
        port = b.b1
    return port


def through_a_ladder(s, delays):
    """``s`` with the ``ladder`` between its first output and the meter there."""
    out, meter = s["OUT"].b1, s["M1"].inp
    s.disconnect(out)
    s.disconnect(meter)
    s.connect(ladder(s, out, delays), meter, length=1.0)
    s.terminate_spares()
    return s


def test_pulses_arrive_all_round_the_period():
    """Eight arrivals an eighth of a period apart, by pulses that still touch their
    neighbors: the last of one period meets the first of the next."""
    im = IntensityModulator("IM")
    s = interferometer(0.5, before=[im], mode="pulsed", pulse_width=0.11 / RATE)
    drive(s, im.rf, volts=on_off(BITS, im))
    through_a_ladder(s, [0.2501 / RATE, 0.125 / RATE])
    want = light(s, n=100_000, periods=BITS.size)
    assert readings(s) == pytest.approx(want, abs=1e-9)
    assert len(trace(s).paths[s["M1"]]) == 8


@pytest.mark.parametrize("off", [-1e-6, 1e-6])
def test_arms_trimmed_to_whole_periods(off):
    """A hair less than two periods is still two pulses later, not one."""
    im = IntensityModulator("IM")
    s = interferometer(2.0, before=[im], **LIGHT["short pulses"])
    drive(s, im.rf, volts=on_off(BITS, im))
    cord = s["OUT"].a2.peer.component
    for _ in range(4):
        cord.length += ((2.0 + off) / RATE - arms_apart(s)) * SPEED
    assert arms_apart(s) * RATE - 2.0 == pytest.approx(off, rel=1e-3)
    want = light(s, n=100_000, periods=BITS.size)
    assert readings(s) == pytest.approx(want, abs=1e-9)


def test_light_that_is_off_most_of_the_time():
    """An on-window of 2 % leaves few of the moments of a period lit. Arms that differ by
    a part of it meet for the rest of it only."""
    im = IntensityModulator("IM")
    s = interferometer(1.008, before=[im], mode="ook", duty=0.02)
    drive(s, im.rf, volts=on_off(BITS, im), rise_time=200e-12, ch1_delay=0.5e-9)
    want = light(s, n=1_000_000, periods=BITS.size)
    assert readings(s) == pytest.approx(want, rel=1e-3)


@pytest.mark.parametrize("kind", LIGHT)
def test_a_long_pattern_keeps_its_exact_mean_power(kind):
    im = IntensityModulator("IM")
    s = interferometer(0.0, before=[im], **LIGHT[kind])
    fg = drive(s, im.rf, volts=on_off(RANDOM, im))
    got = readings(s).sum()
    fg.ch1_enabled = False  # open
    share = im.mean_factor()
    fg.ch1_enabled = True
    want = im.mean_factor() / share
    assert want == pytest.approx(RANDOM.mean(), abs=1e-3)
    fg.ch1_enabled = False
    assert got == pytest.approx(want * readings(s).sum(), rel=1e-9)


def test_hundreds_of_paths_do_not_hold_the_lab_up(monkeypatch):
    """64 paths, whose pulses overlap in part on hundreds of pairs: only the strongest
    MOST_PARTLY pairs are read where they overlap."""
    read, let_through = [], engine._let_through
    monkeypatch.setattr(
        engine, "_let_through", lambda *args: read.append(args) or let_through(*args)
    )
    pm = PhaseModulator("PM")
    s = interferometer(0.03, arm=pm, mode="pulsed", pulse_width=50e-12)
    drive(s, pm.rf, ch1_shape="sine", ch1_freq=5e9, ch1_vpp=2.0)
    through_a_ladder(s, 20e-12 * 2.0 ** np.arange(5))
    got = trace(s).mean_powers(s["M1"])[1550e-9]
    assert len(trace(s).paths[s["M1"]]) == 64
    assert len(read) == 64 + 2 * MOST_PARTLY
    assert got == pytest.approx(light(s, n=100_000)[0], abs=1e-7)  # of 1 mW


def test_stray_light_does_not_take_the_place_of_the_light():
    """Two strong paths meet in part, beside 32 weak ones that do so on hundreds of
    pairs: the strong pair comes first."""
    pm, voa = PhaseModulator("PM"), Attenuator("VOA", attenuation_db=60.0)
    s = interferometer(0.025, arm=pm, mode="pulsed", pulse_width=50e-12)
    drive(s, pm.rf, ch1_shape="sine", ch1_freq=5e9, ch1_vpp=pm.v_pi)
    out, meter = s["OUT"].b1, s["M1"].inp
    s.disconnect(out)
    s.disconnect(meter)
    tap, back = s.add(Coupler("TAP"), Coupler("BACK"))
    s.connect(out, tap.a1, length=1.0)
    s.add(voa)
    s.connect(tap.b2, voa.p1, length=1.0)
    s.connect(ladder(s, voa.p2, 20e-12 * 2.0 ** np.arange(4)), back.a2, length=1.0)
    s.connect(tap.b1, back.a1, length=1.0)
    s.connect(back.b1, meter, length=1.0)
    s.terminate_spares()
    assert len(trace(s).paths[s["M1"]]) == 34
    want = light(s, n=100_000)[0]
    assert readings(s)[0] == pytest.approx(want, rel=2e-3)


def test_many_paths_share_the_work():
    """Stray light adds paths, not time: 16 of them read a quarter of the moments."""
    s = driven("bits", 1.0, mode="cw")
    s["FG"].set_pattern("ch1", RANDOM * 1.0, rate=RATE)
    drives = [(s["FG"], "ch1")]
    each = [_moments(s["LD"], n, drives).size for n in (1, 4, 16, 400)]
    assert each == [MOMENTS, MOMENTS, MOMENTS // 4, MOMENTS // 8]


def test_a_modulator_of_ones_own_may_not_know_whether_its_mean_is_exact(monkeypatch):
    s = driven("bits", 2.0, **LIGHT["short pulses"])
    known = readings(s)
    monkeypatch.delattr(type(s["IM"]).__mro__[1], "mean_is_exact")
    s.changes += 1
    assert readings(s) == pytest.approx(known, rel=1e-9)


@pytest.mark.parametrize(
    "light",
    [
        dict(mode="ook", duty=0.3),
        dict(mode="ook", duty=0.5),
        dict(mode="pulsed", pulse_width=80e-12),
    ],
)
def test_where_in_a_pulse_its_light_is(light):
    """And that of two pulses, where they overlap: √(P(t)·P(t − apart)), from halfway
    between them on."""
    laser = Laser("LD", rep_rate=RATE, power_dbm=0.0, **light)
    assert laser.pulses_apart
    n = 400_000
    t = ((np.arange(n) + 0.5) / n - 0.5) * 2 / RATE
    root = lambda x: laser.envelope(x, 1e-16) * (
        np.abs(x - 0.1 / RATE) < 0.45 / RATE
    )  # noqa: E731, E501
    share = np.array([0.02, 0.3, 0.5, 0.9])
    for apart in (0.0, 0.05 / RATE, -0.2 / RATE):
        both = np.cumsum(root(t + apart / 2) * root(t - apart / 2))
        want = np.interp(share, both / both[-1], t)
        assert laser.within_pulse(share, apart) == pytest.approx(want, abs=2e-14)


@pytest.mark.parametrize(
    "settings, exact",
    [
        (dict(volts=[0.0, 2.0, 4.0]), True),
        (dict(volts=[0.0, 2.0, 4.0], rate=RATE / 3), True),  # three pulses in each
        (dict(volts=[0.0, 2.0, 4.0], rate=2 * RATE), False),  # every other one dark
        (dict(volts=[0.0, 2.0, 4.0], rate=2 * RATE, trigger="free"), True),
        (dict(volts=[0.0, 2.0, 4.0], rise_time=100e-12), False),
        (dict(volts=[0.0, 2.0, 4.0], jitter=100e-12), False),
        (dict(ch1_shape="sine", ch1_freq=RATE), False),
    ],
)
def test_when_a_mean_over_the_symbols_is_exact(settings, exact):
    im = IntensityModulator("IM")
    s = interferometer(0.0, before=[im])
    fg = drive(s, im.rf, **settings)
    assert im.mean_is_exact(1 / RATE) is exact
    s.disconnect(im.rf)
    s.connect(fg.ch1, im.bias)  # taken at its mean there
    assert not im.mean_is_exact(1 / RATE)


def test_when_a_mean_over_both_quadratures_is_exact():
    s = driven("QPSK", 0.0)
    iq, fg = s["IQ"], s["FG"]
    assert iq.mean_is_exact(1 / RATE) and iq.mean_is_exact(None)
    fg.ch2_delay = 0.5e-9  # out of step
    assert not iq.mean_is_exact(1 / RATE)
    fg.ch2_delay = 0.0
    fg.set_pattern("ch2", [0.0, 1.0, 2.0], rate=RATE)
    assert not iq.mean_is_exact(1 / RATE)
