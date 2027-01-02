"""When the oscilloscope shows a signal. A sample at the time t is what the detector and the
front end have made of the signal up to t, and of nothing that comes later. The scope used
to show light one to one and a half of its simulation's bins early and a generator's voltage
half a bin early, so the two were up to a bin apart on one screen."""

import math

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    BalancedPhotodetector,
    Laser,
    Oscilloscope,
    Photodiode,
    Setup,
    SinglePhotonDetector,
)
from phoq.detectors import _Detector, one_pole, pole_early_light
from phoq.engine import trace
from phoq.labtime import LabTimes

START = 3.7
"""The lab time at which the records here begin [s]: no round number of anything."""

PLACES = 48
"""How many places within a sample interval a flash or an edge is put at."""


class Flash(Laser):
    """1 fJ of light within 1 fs, at the lab time ``START + at``: shorter than any bin."""

    at = 0.0

    def envelope(self, t, dt):
        begins = LabTimes.of(t).since(START) - self.at
        lit = np.minimum(begins + dt, 1e-15) - np.maximum(begins, 0.0)
        return np.sqrt(np.clip(lit, 0.0, None) / dt)  # 1 W for 1 fs, over the bin


class Silent:
    """A generator of random numbers that are all zero, for detectors without noise. Every
    photon clicks."""

    def standard_normal(self, n):
        return np.zeros(n)

    def random(self, n):
        return np.zeros(n)


def bench(source, detector=None, output="", **scope):
    """``source`` → ``detector`` → a free-running scope, and how long light travels."""
    osc = Oscilloscope("OSC", trigger="free", **scope)
    s = Setup("times", seed=1)
    s.add(source, osc)
    if detector is None:
        s.connect(source.ch1, osc.ch1)
        return osc, 0.0
    s.add(detector)
    s.connect(source.out, detector.ports[detector.inputs[0]])
    s.connect(detector.ports[output or detector.outputs[0]], osc.ch1)
    return osc, min(trace(s).delays(detector))


def sweep(osc):
    """One record from START on: its times after START and what it shows."""
    osc.setup.clock = START
    osc.restart()
    r = osc.acquire(trace(osc.setup), Silent())
    return r.t, r["ch1"].data


def answer(flash, osc, travel, span):
    """What the scope shows of a flash, over the time since it arrived [s], up to
    ``span`` after it: the samples of ``PLACES`` sweeps, each with the flash at another
    place before the sample in the middle, evenly over the time it can show there."""
    _, n, dt = osc.record()
    since, seen, early = [], [], 3 * bin_width(osc)
    for k in range(PLACES):
        flash.at = n // 2 * dt - travel + early
        flash.at -= (k + 0.5) / PLACES * min(dt, early + span)
        t, v = sweep(osc)
        near = (t - flash.at - travel > -early) & (t - flash.at - travel < span)
        since.append((t - flash.at - travel)[near])
        seen.append((v - v[0])[near])
    return np.concatenate(since), np.concatenate(seen)


def bin_width(osc):
    """Of the bin that ends at a sample [s]."""
    _, n, dt = osc.record()
    inputs = {ch: x for ch, x in osc._inputs().items() if x}
    return osc._bins(inputs, n, dt)[-1]


SCOPES = [
    (dict(timebase=20e-9), 0.05),
    (dict(timebase=1e-6), 0.05),
    (dict(timebase=1e-6, bandwidth=1e8, sample_rate=1e9), 0.05),
    (dict(timebase=1e-9, bandwidth=2e10, sample_rate=5e10), 0.05),
    (dict(timebase=1e-5), 0.3),
    (dict(timebase=1e-3), 0.3),
]
"""Settings of the scope, and how far off a time may be, in bins. From 5 µs/div on, bins
are wide where no sample is near, which costs some of the accuracy."""

by_scope = pytest.mark.parametrize("scope, off", SCOPES)


@by_scope
@pytest.mark.parametrize("ratio", [0.3, 1.0, 5.0])
def test_light_shows_when_it_has_passed_the_filters(scope, off, ratio):
    """Behind a photodiode ``ratio`` times as fast as the scope."""
    flash, osc = Flash("LD", mode="cw", linewidth=0.0), Oscilloscope(**scope)
    pd = Photodiode("PD", bandwidth=ratio * osc.bandwidth, saturation=1.0)
    osc, travel = bench(flash, pd, **scope)
    delays = (1 / ratio + 2 / 1.554) / (2 * math.pi * osc.bandwidth)
    since, seen = answer(flash, osc, travel, 14 * delays)
    assert seen.max() > 0 and not seen[since <= 0].any()  # nothing before its time
    shown_at = np.sum(since * seen) / np.sum(seen)
    assert shown_at - delays == pytest.approx(0.0, abs=off * bin_width(osc))


@pytest.mark.parametrize("output", ["rf", "mon_plus"])
def test_so_does_the_light_on_a_balanced_detector(output):
    flash, scope = Flash("LD", mode="cw", linewidth=0.0), dict(timebase=1e-6)
    bpd = BalancedPhotodetector("BPD", gain=1e3, monitor_bandwidth=1e7)
    osc, travel = bench(flash, bpd, output, **scope)
    pole = bpd.bandwidth if output == "rf" else bpd.monitor_bandwidth
    delays = (1 / pole + 2 / 1.554e9) / (2 * math.pi)
    since, seen = answer(flash, osc, travel, 14 * delays)
    assert seen.max() > 0 and not seen[since <= 0].any()
    shown_at = np.sum(since * seen) / np.sum(seen)
    assert shown_at - delays == pytest.approx(0.0, abs=0.1 * bin_width(osc))


class Receiver(Photodiode):
    """A detector of one's own, made as ``_Detector.early_light`` says: the photodiode's
    pole and that of an amplifier behind it."""

    amplifier = 7e8

    def detect(self, fields, dt, rng, n):
        current = super().detect(fields, dt, rng, n)
        return one_pole(current, self.amplifier, dt, current[0])

    def early_light(self, dt):
        return super().early_light(dt) + pole_early_light(self.amplifier, dt)

    def delay(self):
        return (1 / self.bandwidth + 1 / self.amplifier) / (2 * math.pi)


@pytest.mark.parametrize("timebase", [20e-9, 1e-6])
def test_so_does_the_light_on_a_detector_of_your_own(timebase):
    flash = Flash("LD", mode="cw", linewidth=0.0)
    receiver = Receiver("RX", bandwidth=2e9, saturation=1.0)
    osc, travel = bench(flash, receiver, timebase=timebase)
    delays = receiver.delay() + 2 / (2 * math.pi * 1.554e9)
    since, seen = answer(flash, osc, travel, 14 * delays)
    assert seen.max() > 0 and not seen[since <= 0].any()
    shown_at = np.sum(since * seen) / np.sum(seen)
    dt = bin_width(osc)
    assert shown_at - delays == pytest.approx(0.0, abs=0.05 * dt)
    # the general rule there: the delay it should have minus the one detect() gives it
    n = np.arange(-10, 300)
    out = receiver.detect({1550e-9: 1e-2 * (n == 0)}, dt, Silent(), n.size)
    out -= receiver.dark_current
    early = receiver.delay() - dt * np.sum(n * out) / np.sum(out)
    assert receiver.early_light(dt) == pytest.approx(early, abs=1e-3 * dt)


def test_a_detector_has_to_say_how_it_delays_its_light():
    """Any default would be wrong for some detectors, and nothing would show it."""

    class Mine(_Detector):
        pass

    with pytest.raises(NotImplementedError, match="Mine has to define early_light"):
        Mine("D").early_light(1e-10)
    with pytest.raises(NotImplementedError, match="Mine has to define detail"):
        Mine("D").detail("rf", 1e-9)


class Step(ArbitraryWaveformGenerator):
    """A generator whose output goes from 0 to 1 V at the lab time ``START + at``."""

    at = 0.0

    def voltage(self, ch, t):
        return 1.0 * (LabTimes.of(t).since(START) >= self.at)


@by_scope
def test_a_voltage_shows_when_it_has_passed_the_front_end(scope, off):
    """A step is late by the area between it and what the scope shows of it."""
    step = Step("FG")
    osc, _ = bench(step, **scope)
    delays = 2 / (2 * math.pi * 1.554 * osc.bandwidth)
    span = 14 * delays
    since, seen = answer(step, osc, 0.0, span)
    assert not seen[since <= 0].any() and seen.max() == pytest.approx(1.0, abs=1e-3)
    order = np.argsort(since)
    since, missing = since[order], 1 - seen[order]
    late = np.trapezoid(missing, since) + since[0]
    assert late - delays == pytest.approx(0.0, abs=off * bin_width(osc))


@pytest.mark.parametrize("timebase, off", [(20e-9, 0.06), (1e-6, 0.06), (1e-5, 0.4)])
def test_a_click_shows_when_its_photon_came(timebase, off):
    """To half a time bin, as where in the bin it came is not resolved, and right on
    average. In time bins longer than the front end's answer, 1 ns at 10 µs/div, it is
    late by up to half a bin on average."""
    flash = Flash("LD", mode="cw", linewidth=0.0)
    spd = SinglePhotonDetector(
        "SPD", efficiency=1.0, dark_count_rate=0.0, rise_time=0.0
    )
    osc, travel = bench(flash, spd, timebase=timebase)
    bins, width = osc._click_bins()[1], spd.pulse_width
    delays = width / 2 + 2 / (2 * math.pi * 1.554e9)
    since, seen = answer(flash, osc, travel, width + 4e-9)
    assert seen.max() > 0.9 and not seen[since <= -bins / 2 * (1 + 1e-9)].any()
    shown_at = np.sum(since * seen) / np.sum(seen)
    assert shown_at - delays == pytest.approx(0.0, abs=off * bins)


@pytest.mark.parametrize("timebase", [20e-9, 1e-6, 1e-5])
@pytest.mark.parametrize("trigger", ["free", "edge"])
def test_light_and_voltage_keep_their_distance_on_the_screen(timebase, trigger):
    """Both step up at one moment. The photodiode's own delay is all that is between
    them, whatever the trigger."""

    class Lamp(Laser):
        at = 0.0

        def envelope(self, t, dt):
            begins = LabTimes.of(t).since(START) - self.at
            return np.sqrt(1e-3 * np.clip((begins + dt) / dt, 0.0, 1.0))

    lamp, step = Lamp("LD", mode="cw", linewidth=0.0), Step("FG")
    pd = Photodiode("PD", bandwidth=1e9)
    osc, travel = bench(lamp, pd, timebase=timebase, trigger_source="ch2")
    osc.setup.add(step)
    osc.setup.connect(step.ch1, osc.ch2)
    osc.set(trigger=trigger, trigger_level=0.5)
    _, n, dt = osc.record()
    apart = []
    for k in range(PLACES):
        step.at = (n // 2 + 0.3 + (k + 0.5) / PLACES) * dt
        lamp.at = step.at - travel
        osc.setup.clock = START
        osc.restart()
        r = osc.acquire(trace(osc.setup), Silent())
        late = []
        for ch in ("ch1", "ch2"):
            v = r[ch].data
            late.append(np.sum(1 - (v - v[0]) / (v[-1] - v[0])) * dt)
        apart.append(late[0] - late[1])
    bins = bin_width(osc)
    assert np.mean(apart) == pytest.approx(1 / (2 * math.pi * 1e9), abs=0.2 * bins)
