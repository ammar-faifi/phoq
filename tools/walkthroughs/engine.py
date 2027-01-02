"""Data for the engine walkthrough: ``setup.run()`` on examples/modulated_link.py, a
CW laser through an intensity modulator and a 10 km spool to a photodiode that a scope
watches, in a room an AWG swings. The walk goes from Runner.run through the room's
temperature at the lab clock, trace() and _enter() with the fiber's _span() at that
temperature, and the two reference traces _mark_room() adds, to synthesize() with the
room's motion over the record, the modulator's drive_voltage() and transmission(), and
Photodiode.detect() with its load at the room's temperature, every intermediate value
kept. trace() runs as it is, with every _enter() call recorded and tagged with the
trace it belongs to; the rest is replayed line by line with the scope's own time grid
and noise draws, checked against each function and, at the end, against the CH1 and
CH2 traces setup.run() itself returns. Last, fresh runs at other lab clocks show the
room's drift in the scope's traces."""

import cmath
import importlib
import inspect
import math
from fractions import Fraction
from pathlib import Path

import numpy as np
from scipy.signal import lfilter

from phoq import engine as E
from phoq import instruments as I
from phoq.environment import ROOM_RANGE
from phoq.labtime import LabTimes
from phoq.loading import import_source
from phoq.passive import _span
from phoq.runner import instruments_of
from phoq.units import C0, FIBER_TCD, K_B, Q_E, REFERENCE_TEMPERATURE, mating

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "modulated_link.py"
REFS = {
    "run": "phoq.runner:Runner.run",
    "temperatures_at": "phoq.environment:RoomTemperatureController.temperatures_at",
    "trace": "phoq.engine:trace",
    "_enter": "phoq.engine:_enter",
    "_span": "phoq.passive:_span",
    "_mark_room": "phoq.engine:_mark_room",
    "synthesize": "phoq.engine:synthesize",
    "_room_motion": "phoq.engine:_room_motion",
    "drive_voltage": "phoq.modulators:_Modulator.drive_voltage",
    "transmission": "phoq.modulators:IntensityModulator.transmission",
    "detect": "phoq.detectors:Photodiode.detect",
    "load_temperature": "phoq.detectors:Photodiode.load_temperature",
}
ANCHORS = {
    "run": ("run", "net = self.network()", "report=report(self.setup, net),", 0),
    "room": ("temperatures_at", "return np.clip(", "return np.clip(", 0),
    "stack": ("trace", "net = Network()", "MIN_GAIN_TWICE_REFLECTED)", 2),
    "mating": ("trace", "t, r_back, _ = mating(", "amp * math.sqrt(t), delay", 1),
    "scatter": (
        "_enter",
        "for tr in comp.scatter(port, wl):",
        "(tr.port, amp * tr.amp",
        1,
    ),
    "span": ("_span", "n = N_EFF + C0 * FIBER_TCD", "length * (FIBER_DELAY", 1),
    "path": ("_enter", "if isinstance(comp, _Detector):", "return", 0),
    "returned": ("_enter", "if isinstance(comp, Laser):", "net.returned[comp]", 1),
    "traced": ("trace", "if setup.room is not None:", "_mark_room(setup, net)", 0),
    "held": ("_mark_room", "if setup._held is not None:", "setup._room_traces =", 0),
    "marks": ("_mark_room", "ref, warm = setup._room_traces", "a1 - a0 for", 1),
    "grid": ("synthesize", "t = LabTimes.of(t)", "by_source[p.source].append(", 0),
    "motion": ("_room_motion", "if net.room is None:", "return setup.room.", 0),
    "slide": ("synthesize", "warming = _room_motion(", "slide = 0.0 if warming", 0),
    "emit": ("synthesize", "emit = t[None, :]", "mid = emit + dt / 2", 0),
    "field": (
        "synthesize",
        "field_ = src.envelope(emit, dt)",
        "field_ = field_ * noise",
        0,
    ),
    "factor": ("synthesize", "f = p.amp * field_[k]", "f = f * np.exp(-2j", 0),
    "aligned": (
        "synthesize",
        "# a drive aligned to the pulses",
        "f = f * mod.factor(",
        0,
    ),
    "volts": ("drive_voltage", "total = np.zeros(", "return total", 0),
    "cosine": ("transmission", "v = np.asarray(volts", "return 0.5 * (1.0 +", 0),
    "acc": ("synthesize", "acc = out[d]", "acc[key] = acc[key] + f", 0),
    "current": ("detect", "current = np.full(n,", "current += self.responsivity", 0),
    "load": (
        "load_temperature",
        "return self.temperature",
        "return self.temperature",
        0,
    ),
    "noise": ("detect", "density = (", "out = one_pole(out, self.bandwidth", 0),
    "acquire": ("run", "inst.acquire(net, self.rng)", "inst.acquire(net, self.rng)", 0),
}
"""The lines each step lights up: (function, the first line holds …, the last line
holds …, lines past that one). Found in the source as it is now, so they follow edits;
a missing anchor stops the build."""

EVERY = 10
"""The sweep's curves keep every 10th bin."""

ZOOM = (2000, 2200)
"""20 ns of bins at full resolution, for the noise."""

SWING_RUNS = 9
"""Runs across one swing of FG-2, for the drift in the scope's traces."""

LAG_TOLERANCE = 1e-15
"""[s] How closely CH1's lag behind CH2, from sine fits, must match the path's delay
less the drift up to IM-1 and half a bin, plus the pole's group delay: tight enough to
tell the drift, tens of fs, from none."""


def _source(ref: str) -> list[str]:
    module, qual = ref.split(":")
    obj = importlib.import_module(module)
    for part in qual.split("."):
        obj = getattr(obj, part)
    obj = obj.fget if isinstance(obj, property) else obj  # a property: its getter
    return inspect.getsource(obj).rstrip("\n").split("\n")


def lines() -> dict:
    """Each step's [first, last] line, 0-based in its function's source."""
    out = {}
    for step, (fn, first, last, extra) in ANCHORS.items():
        src = _source(REFS[fn])
        a = next((i for i, ln in enumerate(src) if first in ln), None)
        b = next((i for i in range(a or 0, len(src)) if last in src[i]), None)
        if a is None or b is None:
            raise LookupError(
                f"engine walkthrough: step {step!r} lost its lines in {fn}"
            )
        out[step] = [a, b + extra]
    return out


def bench():
    """A fresh copy of the example's setup (the script runs again on every import)."""
    return import_source(EXAMPLE).setup


def _r(a, nd=5):
    return [float(f"{x:.{nd}g}") for x in np.asarray(a).ravel()]


def _sine(t, y, f):
    """Amplitude, phase [rad] and mean of y ≈ c + a·sin(2πft + φ)."""
    m = np.column_stack(
        [np.sin(2 * np.pi * f * t), np.cos(2 * np.pi * f * t), np.ones(t.size)]
    )
    (s, c, mean), *_ = np.linalg.lstsq(m, y, rcond=None)
    return math.hypot(s, c), math.atan2(c, s), mean


def capture() -> dict:
    setup = bench()
    # Runner.run acquires every instrument in turn on one rng: the replay's draws are
    # setup.run()'s only if the scope is the one instrument
    assert [i.name for i in instruments_of(setup)] == ["OSC-1"]
    ld, im, pd, osc, fg, psu, room, fg2 = (
        setup[n]
        for n in ("LD-1", "IM-1", "PD-1", "OSC-1", "FG-1", "PSU-1", "RTC-1", "FG-2")
    )
    cord, spool = setup["FIB-1"], setup["SPL-1"]

    # the room at the lab clock: temperatures_at() on FG-2 CH1's voltage there
    clock = setup.clock
    v_mod = room.voltages_at([clock])
    t_room = np.clip(room.setpoint + room.gain * v_mod, *ROOM_RANGE)
    assert np.array_equal(t_room, room.temperatures_at([clock]))
    t_room = float(t_room[0])
    assert t_room == setup.room_temperature() == room.temperature
    swing_t = np.linspace(0.0, 1 / fg2.ch1_freq, 201)
    swing = room.temperatures_at(swing_t)

    # trace(), with every _enter() call recorded: those of the network setup.run()
    # uses, and those of _mark_room()'s traces at 23 °C and 24 °C
    calls = []
    real_enter = E._enter

    def spy(net, stack, src, port, amp, delay, mods, hops, refl, site):
        calls.append(
            {
                "port": port.path,
                "w": src.power * abs(amp) ** 2,
                "delay": delay,
                "refl": refl,
                "mods": [[m.name, at] for m, at in mods],
                "stack": len(stack),
                "held": setup._held,
            }
        )
        real_enter(net, stack, src, port, amp, delay, mods, hops, refl, site)

    E._enter = spy
    try:
        net = E.trace(setup)
    finally:
        E._enter = real_enter
    ref_net, warm_net = setup._room_traces
    count = {
        held: sum(c["held"] == held for c in calls)
        for held in (None, REFERENCE_TEMPERATURE, REFERENCE_TEMPERATURE + 1.0)
    }
    # the room changes no loss: each trace makes the same calls
    assert len(set(count.values())) == 1 and sum(count.values()) == len(calls)
    calls = [c for c in calls if c["held"] is None]
    (path,) = net.paths[pd]
    ((mod, at),) = path.mods
    assert mod is im and not path.reflections
    assert net.room == t_room
    t_mate, r_back, _ = mating("FC/UPC", "FC/UPC")
    (through,) = cord.scatter(cord.ports["a"], ld.wavelength)
    (in_im,) = im.scatter(im.ports["p1"], ld.wavelength)

    # FIB-1's _span() at the room's temperature, and at the reference
    warming_now = cord.thermal_offset
    assert warming_now == t_room - REFERENCE_TEMPERATURE
    # the page says the room is above the reference, and warming
    assert warming_now > 0, "the page's text wants the room above 23 °C"
    amp_now, delay_now = _span(cord.length, ld.wavelength, warming=warming_now)
    assert amp_now == through.amp and delay_now == through.delay
    amp_ref, delay_ref = _span(cord.length, ld.wavelength)
    # the phase n·2πL/λ, unwrapped: 2πν·FIBER_TCD per meter and kelvin
    turn_per_k = 2 * math.pi * C0 * FIBER_TCD * cord.length / ld.wavelength
    turned = cmath.phase(amp_ref / amp_now)
    assert (
        abs((turned - turn_per_k * warming_now + math.pi) % (2 * math.pi) - math.pi)
        < 1e-6
    )

    # SPL-1's _span(): 10 km and its splices, at the room's temperature and at the
    # reference
    (through_spl,) = spool.scatter(spool.ports["p1"], ld.wavelength)
    spl_now = _span(spool.length, ld.wavelength, spool.splice_loss_db, warming_now)
    assert spl_now == (through_spl.amp, through_spl.delay)
    _, spl_ref = _span(spool.length, ld.wavelength, spool.splice_loss_db)
    # the path's power: six matings, IM-1's loss, SPL-1's and the three cords'
    matings = sum(1 for c in calls if c["refl"] == 0)
    cords_t = math.prod(
        abs(setup[n].scatter(setup[n].ports["a"], ld.wavelength)[0].amp) ** 2
        for n in ("FIB-1", "FIB-2", "FIB-3")
    )
    gain = t_mate**matings * abs(in_im.amp) ** 2 * abs(through_spl.amp) ** 2 * cords_t
    assert math.isclose(gain, abs(path.amp) ** 2, rel_tol=1e-12)

    # _mark_room(): what the room adds to the path, and how much more per kelvin
    (q,) = ref_net.paths[pd]
    (w,) = warm_net.paths[pd]
    ((_, a0),) = q.mods
    ((_, a1),) = w.mods
    assert path.drift == path.delay - q.delay
    assert path.delay_per_kelvin == w.delay - q.delay
    assert path.mod_drifts == (at - a0,) and path.mod_delay_per_kelvin == (a1 - a0,)
    (drift_im,), (slope_im,) = path.mod_drifts, path.mod_delay_per_kelvin

    # OSC-1.acquire() up to synthesize(): its grid (the oscilloscope walkthrough follows
    # these lines)
    # setup.run() seeds its Runner with the setup's seed
    rng = np.random.default_rng(setup.seed)
    fs, n, dt = osc.record()
    inputs = {ch: src for ch, src in osc._inputs().items() if src is not None}
    bins = osc._bins(inputs, n, dt)
    k, dts = bins.size, bins[0]
    assert np.all(bins == dts), "the page says equal bins"
    # sync, but CW light has no clock: the sweep starts at the lab clock, untriggered
    assert osc.trigger == "sync" and ld.period is None and not osc.h_position
    half = I.PRE_DIV * osc.timebase
    t0 = LabTimes(osc.next_start() + Fraction(half), 0.0) - half
    assert float(t0) == clock
    settle = [pd.settle_time, 6 / (2 * math.pi * osc.bandwidth)]
    ahead = I._warm_up(max(settle), dts)
    warm = ahead.size
    t, _, at_samples = I._time_grid(t0, n, dt, bins, ahead)

    # electrical_outputs(): synthesize(net, [PD-1], t, dts, {PD-1: -early})
    early = pd.early_light(dts)
    # _room_motion(): the grid's times are lab times
    warming = room.temperatures_at(t) - net.room
    assert np.array_equal(warming, E._room_motion(net, [pd], t))
    assert warming[-1] > 0, "the page's text wants the room warming over the record"
    slide = np.array([path.delay_per_kelvin])[:, None] * warming
    delays = np.array([path.delay + early])
    emit = t[None, :] - delays[:, None] - slide
    mid = emit + dts / 2
    env = ld.envelope(emit, dts)
    phi = ld.phase(mid)
    field_ = env * np.exp(1j * phi)
    assert ld.intensity_factor(emit, dts) is None  # no excess RIN
    f0 = path.amp * field_[0]
    # the carrier lags with the slide
    f0 = f0 * np.exp(-2j * math.pi * (C0 / ld.wavelength) * slide[0])
    # FG-1's aligned time base, calibrated at the reference: the light that passes IM-1
    # drift_im later meets the drive as if emitted that much later
    moved = slope_im * warming
    t_mod, t_emit = mid[0] + at + moved, mid[0] + drift_im + moved
    # drive_voltage(): rf, then bias
    v_rf = fg.voltage("ch1", t_mod, t_emit)
    v_bias = psu.voltage("ch1", t_mod, t_emit)
    volts = np.zeros(np.shape(t_mod)) + v_rf
    volts = volts + v_bias * im.bias_scale()
    assert np.array_equal(volts, im.drive_voltage(t_mod, t_emit))
    # transmission()
    trans = 0.5 * (1.0 + im.contrast * np.cos(np.pi * volts / im.v_pi + im.phi0))
    assert np.array_equal(trans, im.transmission(volts))
    field = f0 * np.sqrt(trans)
    assert np.array_equal(field, f0 * mod.factor(t_mod, t_emit))
    ref = E.synthesize(net, {pd}, t, dts, {pd: -early})
    assert np.array_equal(
        ref[pd][ld.wavelength], field
    ), "replay differs from synthesize()"
    fields = {ld.wavelength: field}
    # the slide against the rounding of the emission times, which LabTimes counts from
    # the middle of the screen
    still = (t[None, :] - delays[:, None]).after
    moved_emits = int(np.count_nonzero(emit.after != still))
    # in units of the spacing of float64 numbers there
    moved_ulps = float(np.max(np.abs(emit.after - still) / np.spacing(np.abs(still))))
    assert moved_emits > 0, "the page says the slide moves emission times"

    # Photodiode.detect(fields, dts, rng, t.size)
    before = rng.bit_generator.state
    nsim = t.size
    current = np.full(nsim, pd.dark_current)
    current += pd.responsivity(ld.wavelength) * np.abs(field) ** 2
    density = (
        2 * Q_E * np.clip(current, 0, None) + 4 * K_B * pd.load_temperature / pd.load
    )
    noisy = current + np.sqrt(density / (2 * dts)) * rng.standard_normal(nsim)
    alpha = -math.expm1(-dts * 2 * math.pi * pd.bandwidth)
    out, _ = lfilter([alpha], [1.0, alpha - 1.0], noisy, zi=[(1 - alpha) * current[0]])
    pos = out > 0
    out[pos] = out[pos] / (1 + (out[pos] / pd.saturation) ** 4) ** 0.25
    check = np.random.default_rng()
    check.bit_generator.state = before
    assert np.array_equal(pd.detect(fields, dts, check, nsim), out)
    # load_temperature: the photodiode's own temperature plus the room's offset
    assert pd.load_temperature == pd.temperature + pd.thermal_offset

    # the rest of OSC-1.acquire(): each input through the front end, one bin per sample;
    # CH2 reads FG-1's CH2 at the scope's own time
    ch1 = osc._front_end(out, dts)[at_samples]
    ch2 = osc._front_end(fg.voltage("ch2", t + dts / 2), dts)[at_samples]
    # a fresh copy's setup.run(): the first run the script's main block prints
    res = bench().run()["OSC-1"]
    assert not res.triggered
    assert np.array_equal(res["ch1"].data, ch1), "replay differs from setup.run()"
    assert np.array_equal(res["ch2"].data, ch2)

    # how CH1 follows the drive: the noiseless current through the same pole and front
    # end, and CH2, fitted to sines at the drive frequency
    f_rf = fg.ch1_freq
    t_s = t0 + np.arange(n) * dt
    clean, _ = lfilter(
        [alpha], [1.0, alpha - 1.0], current, zi=[(1 - alpha) * current[0]]
    )
    a1, p1, m1 = _sine(t_s, osc._front_end(clean, dts)[at_samples], f_rf)
    a2, p2, _ = _sine(t_s, ch2, f_rf)
    # CH1 is inverted: its phase is CH2's plus π, less the lag
    lag = ((p2 - (p1 + math.pi)) / (2 * math.pi * f_rf)) % (1 / f_rf)
    # the drive and CH2 are both read at each bin's center, and the aligned drive at the
    # emission time plus the drift up to IM-1; the pole is late by its time constant, of
    # which its light makes up the part that the bins lose
    pole_delay = (1 - alpha) / alpha * dts + early
    period = 1 / f_rf
    assert math.isclose(pole_delay, 1 / (2 * math.pi * pd.bandwidth), rel_tol=1e-9)
    behind = path.delay - drift_im + pole_delay
    periods = math.floor(behind / period)
    assert abs(lag - (behind - periods * period)) < LAG_TOLERANCE

    # the same bench at other lab clocks over one swing of FG-2, each run with the
    # setup's seed, so the noise repeats and the room changes: CH1's lag behind CH2
    # fitted to the scope's traces, against the run at 0 s, where the room is at 23 °C, and what the traced
    # paths predict, the drift after IM-1
    swing_bench = bench()
    fit_ref = None
    fit_clock = np.linspace(0.0, 1 / fg2.ch1_freq, SWING_RUNS)
    fitted, predicted = [], []
    for c in fit_clock:
        swing_bench.clock = float(c)
        res_c = swing_bench.run()["OSC-1"]
        _, q1, _ = _sine(res_c.t, res_c["ch1"].data, f_rf)
        _, q2, _ = _sine(res_c.t, res_c["ch2"].data, f_rf)
        lag_c = ((q2 - (q1 + math.pi)) / (2 * math.pi * f_rf)) % period
        fit_ref = lag_c if fit_ref is None else fit_ref
        fitted.append((lag_c - fit_ref + period / 2) % period - period / 2)
        (pc,) = E.trace(swing_bench).paths[swing_bench["PD-1"]]
        predicted.append(pc.drift - pc.mod_drifts[0])
    assert swing_bench.room.temperature_at(0.0) == REFERENCE_TEMPERATURE
    line_clock = np.linspace(0.0, 1 / fg2.ch1_freq, 81)
    line = []
    for c in line_clock:
        swing_bench.clock = float(c)
        (pc,) = E.trace(swing_bench).paths[swing_bench["PD-1"]]
        line.append(pc.drift - pc.mod_drifts[0])
    fit_err = max(abs(a - b) for a, b in zip(fitted, predicted, strict=True))

    returned = net.returned[ld]
    route = [c for c in calls if c["refl"] == 0]
    sl = slice(None, None, EVERY)
    z = slice(*ZOOM)
    rms_before = float(np.std((noisy - current)[warm:]))
    rms_after = float(np.std((out - current)[warm:]))
    span_t = float(t[-1] - t[0])
    return {
        "lines": lines(),
        "nums": {
            "seed": setup.seed,
            "power": ld.power,
            "power_dbm": ld.power_dbm,
            "wavelength": ld.wavelength,
            "linewidth": ld.linewidth,
            "t_mate": t_mate,
            "r_back": r_back,
            "cord_delay": through.delay,
            "spool_len": spool.length,
            "spool_t": abs(through_spl.amp) ** 2,
            "spool_db": -10 * math.log10(abs(through_spl.amp) ** 2),
            "splice_db": spool.splice_loss_db,
            "spool_delay": through_spl.delay,
            "spool_shift": through_spl.delay - spl_ref,
            "cords_t": cords_t,
            "matings": matings,
            "cord_t": abs(through.amp) ** 2,
            "im_amp": in_im.amp,
            "il_db": im.insertion_loss_db,
            "path_delay": path.delay,
            "early": early,
            "path_gain": abs(path.amp) ** 2,
            "path_amp": abs(path.amp),
            "mod_at": at,
            "n_paths": len(net.paths[pd]),
            "n_calls": len(calls),
            "max_hops": E.MAX_HOPS,
            "min_gain": E.MIN_GAIN,
            "min_twice": E.MIN_GAIN_TWICE_REFLECTED,
            "returned": [[where, w] for (own, where), w in returned.items()],
            "returned_total": sum(returned.values()),
            "port_power": dict(net.port_power),
            "fs": fs,
            "n": n,
            "dt": dt,
            "k": k,
            "dts": dts,
            "warm": warm,
            "nsim": nsim,
            "t0": float(t0),
            "timebase": osc.timebase,
            "scope_bw": osc.bandwidth,
            "envelope": float(env[0, 0]),
            "phase_span": float(np.ptp(phi)),
            "phase_rms": math.sqrt(2 * math.pi * ld.linewidth * n * dt),
            "v_pi": im.v_pi,
            "contrast": im.contrast,
            "extinction_db": im.extinction_db,
            "phi0": im.phi0,
            "bias": float(v_bias[0]),
            "rf_vpp": fg.ch1_vpp,
            "rf_freq": f_rf,
            "v_min": float(volts[warm:].min()),
            "v_max": float(volts[warm:].max()),
            "t_min": float(trans[warm:].min()),
            "t_max": float(trans[warm:].max()),
            "p_min": float(np.min(np.abs(field[warm:]) ** 2)),
            "p_max": float(np.max(np.abs(field[warm:]) ** 2)),
            "p_mean": float(np.mean(np.abs(field[warm:]) ** 2)),
            "resp": pd.responsivity(ld.wavelength),
            "dark": pd.dark_current,
            "i_min": float(current[warm:].min()),
            "i_max": float(current[warm:].max()),
            "i_mean": float(current[warm:].mean()),
            "shot": float(2 * Q_E * current[warm:].mean()),
            "thermal": 4 * K_B * pd.load_temperature / pd.load,
            "thermal_ref": 4 * K_B * pd.temperature / pd.load,
            "load": pd.load,
            "temperature": pd.temperature,
            "load_temperature": pd.load_temperature,
            "saturation": pd.saturation,
            "pd_bw": pd.bandwidth,
            "alpha": alpha,
            "rms_before": rms_before,
            "rms_after": rms_after,
            "ch1_mean": float(np.mean(ch1)),
            "ch1_amp": a1,
            "ch1_fit_mean": m1,
            "ch2_amp": a2,
            "lag": lag,
            "pole_delay": pole_delay,
            "ch1_scale": osc.ch1_scale,
            "ch2_scale": osc.ch2_scale,
            "triggered": bool(res.triggered),
            "every": EVERY,
            "zoom": list(ZOOM),
            # the room
            "clock": clock,
            "clock_source": setup.clock_source,
            "reference": REFERENCE_TEMPERATURE,
            "room_range": list(ROOM_RANGE),
            "setpoint": room.setpoint,
            "gain": room.gain,
            "time_lapse": room.time_lapse,
            "mod_freq": fg2.ch1_freq,
            "mod_vpp": fg2.ch1_vpp,
            "v_mod": float(v_mod[0]),
            "room": t_room,
            "warming": warming_now,
            "cord_len": cord.length,
            "tcd": FIBER_TCD,
            "cord_shift": delay_now - delay_ref,
            "turn_per_k": turn_per_k,
            "n_trace_calls": [count[None], count[REFERENCE_TEMPERATURE]],
            "delay_ref": q.delay,
            "delay_warm": w.delay,
            "drift": path.drift,
            "per_k": path.delay_per_kelvin,
            "mod_drift": drift_im,
            "mod_per_k": slope_im,
            "record": span_t,
            "motion_end": float(warming[-1]),
            "rate": float(warming[-1] - warming[0]) / span_t,
            "slide_max": float(np.max(np.abs(slide))),
            "carrier_max": float(
                2 * math.pi * (C0 / ld.wavelength) * np.max(np.abs(slide))
            ),
            "moved_max": float(np.max(np.abs(moved))),
            "moved_emits": moved_emits,
            "moved_ulps": moved_ulps,
            "period": period,
            "periods": periods,
            "behind": behind,
            "fit_err": fit_err,
            "t_step": float(np.spacing(np.min(np.abs(emit.after)))),
            "clock_step": float(np.spacing(clock)),
        },
        "route": [
            {"port": c["port"], "w": c["w"], "delay": c["delay"], "mods": c["mods"]}
            for c in route
        ],
        "swing_s": _r(swing_t, 6),
        "swing_C": _r(swing, 7),
        "warming_nK": _r(warming[sl] * 1e9, 5),
        "phase": _r(phi[0, sl] - phi[0, 0], 4),
        # × amp and the carrier's lag, before the modulator
        "amp_uW": _r(np.abs(f0[sl]) ** 2 * 1e6),
        # the drift in the scope's traces, across one swing of FG-2
        "fit_clock": _r(fit_clock, 6),
        "fit_ps": _r(np.array(fitted) * 1e12, 6),
        "line_clock": _r(line_clock, 6),
        "line_ps": _r(np.array(line) * 1e12, 6),
        "volts": _r(volts[sl], 5),
        "trans": _r(trans[sl], 5),
        "p_uW": _r(np.abs(field[sl]) ** 2 * 1e6),
        "i_uA": _r(current[sl] * 1e6),
        "zoom_clean_uA": _r(current[z] * 1e6),
        "zoom_noisy_uA": _r(noisy[z] * 1e6),
        "zoom_out_uA": _r(out[z] * 1e6),
        "scope_t_ns": _r((res.t[::5]) * 1e9, 6),
        "ch1_uA": _r(ch1[::5] * 1e6),
        "ch2_V": _r(ch2[::5]),
    }
