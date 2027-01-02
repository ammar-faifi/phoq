"""Data for the oscilloscope walkthrough: Oscilloscope.sweep, with the helpers it
calls, replayed line by line on a pulsed laser → photodiode bench with an edge trigger
and an 8-bit ADC, every intermediate array kept. The replay is checked against acquire()
itself."""

import math

import numpy as np
from scipy.signal import lfilter

from phoq import Laser, Oscilloscope, Photodiode, Setup
from phoq import instruments as I
from phoq.engine import synthesize, trace
from phoq.labtime import LabTimes

SEED = 11
REFS = {
    "record": "phoq.instruments:Oscilloscope.record",
    "sweep": "phoq.instruments:Oscilloscope.sweep",
    "_bins": "phoq.instruments:Oscilloscope._bins",
    "_warm_up": "phoq.instruments:_warm_up",
    "_simulate": "phoq.instruments:Oscilloscope._simulate",
    "_time_grid": "phoq.instruments:_time_grid",
    "electrical_outputs": "phoq.engine:electrical_outputs",
    "_front_end": "phoq.instruments:Oscilloscope._front_end",
    "two_poles": "phoq.detectors:two_poles",
    "_digitize": "phoq.instruments:Oscilloscope._digitize",
    "measure": "phoq.instruments:measure",
}


def bench(adc_bits=8, scale=None, level=None):
    s = Setup("Scope demo", seed=3)
    ld = s.add(
        Laser(
            "LD-1",
            mode="pulsed",
            rep_rate=50e6,
            pulse_width=1e-9,
            power_dbm=-10.0,
            rin_db_hz=-130.0,
        )
    )
    pd = s.add(Photodiode("PD-1"))
    osc = s.add(
        Oscilloscope(
            "OSC-1",
            timebase=10e-9,
            sample_rate=5e9,
            bandwidth=1e9,
            trigger="edge",
            trigger_source="ch1",
            adc_bits=adc_bits,
        )
    )
    s.connect(ld.out, pd.inp)
    s.connect(pd.rf, osc.ch1)
    if scale:
        osc.ch1_scale, osc.ch1_offset = scale, -3.0
    if level:
        osc.trigger_level = level
    return s


def _r(a, nd=5):
    return [float(f"{x:.{nd}g}") for x in np.asarray(a).ravel()]


def capture() -> dict:
    # the scale and level Autoset would pick, from an ideal-ADC sweep
    s0 = bench(adc_bits=0, level=0.5e-3)
    r0 = s0["OSC-1"].acquire(trace(s0), np.random.default_rng(SEED))
    peak = float(np.max(r0["ch1"].data))
    scale, level = I._ceil125(peak / 6), round(0.5 * peak, 6)

    s = bench(scale=scale, level=level)
    osc, pd, ld = s["OSC-1"], s["PD-1"], s["LD-1"]
    net = trace(s)
    rng = np.random.default_rng(SEED)

    # sweep()
    inputs = {ch: src for ch, src in osc._inputs().items() if src is not None}
    dets = osc._detectors(inputs)
    fs, n, dt = osc.record()
    bins = osc._bins(inputs, n, dt)
    k, dts = bins.size, bins[0]
    assert k == 2 and np.all(bins == dts), "the page says two equal bins"
    pre = n * I.PRE_DIV // 10
    lead = round(osc.h_position / dt) - pre
    extra = max(lead, -lead - n, 0)
    near = extra * k <= I.EDGE_SEARCH
    before = max(0, -lead) if near or lead > 0 else pre
    after = max(0, lead + n) if near else n - pre
    span = max(n, extra) if near else n
    total = before + span + after  # edge trigger
    began = osc.next_start()
    assert began == 0 and near, "the page says the sweep starts at 0"
    t0 = LabTimes(began, 0.0)
    settle = [d.settle_time for d in dets] + [6 / (2 * math.pi * osc.bandwidth)]
    ahead = I._warm_up(max(settle), dts)
    warm = ahead.size
    t_sim, width, at = I._time_grid(t0, total, dt, bins, ahead)
    assert width == dts and at == slice(warm - 1, None, k)
    early = pd.early_light(dts)
    fields = synthesize(net, [pd], t_sim, dts, {pd: -early})
    popt = sum(np.abs(E) ** 2 for E in fields[pd].values())
    raw = pd.detect(fields[pd], dts, rng, t_sim.size)
    fe = osc._front_end(raw, dts)
    sig = fe[at]
    t_s = t0 + np.arange(total) * dt
    lv = osc.trigger_level
    spent = warm + (span + n) * k
    rising = (sig[1:] >= lv) & (sig[:-1] < lv)
    hits = np.flatnonzero(rising[before : before + span - 1])
    # what EDGE_SEARCH would still allow, had this stretch held no edge
    room = (I.EDGE_SEARCH - spent - warm) // k - n
    trig = before + int(hits[0]) + 1
    start, t_trig = trig + lead, t0 + trig * dt
    ends = t0 + (start + n) * dt
    tt = t_s[start : start + n] - t_trig
    data_an = sig[start : start + n]
    data = osc._digitize(data_an, osc.ch1_scale, osc.ch1_offset)
    meas = I.measure(data, dt)

    # measure() internals
    mn, mx = float(data.min()), float(data.max())
    noise = float(np.median(np.abs(np.diff(data)))) / (0.6745 * math.sqrt(2))
    lines = np.abs(np.fft.rfft(data - data.mean())) ** 2
    mid, h = (mx + mn) / 2, (mx - mn) * 0.2
    lo, hi = data < mid - h, data > mid + h
    rises, armed = [], False
    for i in np.flatnonzero(lo | hi):
        if lo[i]:
            armed = True
        elif armed:
            rises.append(int(i))
            armed = False

    # the front end's first pole alone, then both as two_poles() has them
    theta = dts * 2 * math.pi * 1.554 * osc.bandwidth
    alpha, weight = -math.expm1(-theta), theta / math.expm1(theta)
    one_pole, _ = lfilter([alpha], [1.0, alpha - 1.0], raw, zi=[(1 - alpha) * raw[0]])
    mean = weight * np.append(raw[0], one_pole[:-1]) + (1 - weight) * raw
    both, _ = lfilter([alpha], [1.0, alpha - 1.0], mean, zi=[(1 - alpha) * raw[0]])
    assert np.allclose(both, fe, rtol=1e-12, atol=0), "the two poles are not the code's"

    # the same bench at 1 ms/div, where the bins get unequal
    osc.timebase = 1e-3
    _, n_slow, dt_slow = osc.record()
    slow = osc._bins(inputs, n_slow, dt_slow)
    osc.timebase = 10e-9
    assert slow.size < 20 and dt_slow == 500e-9

    s2 = bench(scale=scale, level=level)
    res = s2["OSC-1"].acquire(trace(s2), np.random.default_rng(SEED))
    assert res.triggered
    assert np.array_equal(res["ch1"].data, data), "replay differs from acquire()"
    assert float(s2["OSC-1"].recorded_until) == float(ends)
    assert np.allclose(res.t, tt, rtol=0, atol=1e-18)
    assert res["ch1"].meas == meas

    top = 2**osc.adc_bits - 1
    codes = np.rint(
        (data_an / osc.ch1_scale + osc.ch1_offset + I.DIV_Y / 2) / I.DIV_Y * top
    )
    return {
        "nums": {
            "timebase": osc.timebase,
            "window": 10 * osc.timebase,
            "sample_rate": osc.sample_rate,
            "max_points": osc.max_points,
            "fs": fs,
            "n": n,
            "dt": dt,
            "k": k,
            "dts": float(dts),
            "full_grid": I.FULL_GRID,
            "k_slow": math.ceil(6 * osc.bandwidth * dt_slow),
            "total": total,
            "bandwidth": osc.bandwidth,
            "settle": settle,
            "warm": warm,
            "t0": float(t0),
            "ends": float(ends),
            "nsim": int(t_sim.size),
            "pre": pre,
            "lead": lead,
            "extra": extra,
            "near": near,
            "before": before,
            "after": after,
            "span": span,
            "reach": I.EDGE_SEARCH * dts,
            "level": lv,
            "hits": int(hits.size),
            "first_hit": int(hits[0]),
            "trig": trig,
            "start": start,
            "t_trig": float(t_trig),
            "scale": osc.ch1_scale,
            "offset": osc.ch1_offset,
            "adc_bits": osc.adc_bits,
            "top": top,
            "lsb": I.DIV_Y * osc.ch1_scale / top,
            "alpha": alpha,
            "weight": weight,
            "theta": theta,
            "early": early,
            "pd_bw": pd.bandwidth,
            "rep": ld.rep_rate,
            "fwhm": ld.pulse_width,
            "power_mw": ld.power * 1e3,
            "seed": SEED,
            "peak": peak,
            "noise": noise,
            "still": float(np.mean(np.diff(data) == 0)),
            "share": float((lines[1:] / lines[1:].sum()).max()),
            "mid": mid,
            "h": h,
            "rises": rises,
            "meas": {key: (None if v is None else float(v)) for key, v in meas.items()},
            "codes_min": int(codes.min()),
            "codes_max": int(codes.max()),
            "edge_search": I.EDGE_SEARCH,
            "spent": spent,
            "room": room,
            "triggered": bool(res.triggered),
        },
        "slow_bins_ns": _r(slow * 1e9),
        "popt_mW": _r(popt * 1e3),
        "raw_mA": _r(raw * 1e3),
        "one_pole_mA": _r(one_pole * 1e3),
        "fe_mA": _r(fe * 1e3),
        "sig_mA": _r(sig * 1e3),
        "data_an_mA": _r(data_an * 1e3),
        "data_mA": _r(data * 1e3, 6),
        "codes": [int(c) for c in codes],
    }
