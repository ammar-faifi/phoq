"""RF spectrum analyzer: levels against closed-form values
(tones, noise floor, shot noise), anti-aliasing, detector and trace modes, the lab API,
and the delayed self-homodyne linewidth.
"""

import math
from pathlib import Path
from runpy import run_path

import numpy as np
import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Laser,
    Photodiode,
    Runner,
    Setup,
    SpectrumAnalyzer,
    SpectrumResult,
)
from phoq.engine import trace
from phoq.instruments import VBW_OFFSET, VBW_SLOPE, vbw_records
from phoq.units import Q_E

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def sweep(esa, setup, seed=1):
    return esa.acquire(trace(setup), np.random.default_rng(seed))


def tone(freq=1.234e6, vpp=1.0, **esa):
    s = Setup("tone")
    fg = s.add(
        ArbitraryWaveformGenerator("FG", ch1_shape="sine", ch1_freq=freq, ch1_vpp=vpp)
    )
    a = s.add(
        SpectrumAnalyzer(
            "ESA",
            **{"stop_freq": 5e6, "rbw": 10e3, "auto_vbw": False, "vbw": 1e3, **esa},
        )
    )
    s.connect(fg.ch1, a.inp)
    return s, a


@pytest.mark.parametrize("rbw", [3e3, 10e3, 30e3])
def test_a_tone_reads_its_power_whatever_the_rbw(rbw):
    s, a = tone(rbw=rbw)
    r = sweep(a, s)
    expected = 10 * math.log10((0.5**2 / 2 / 50) / 1e-3)  # 1 Vpp into 50 Ω: +3.98 dBm
    f0, level = r.peak
    assert f0 == pytest.approx(1.234e6, abs=r.freq[1] - r.freq[0])
    assert level == pytest.approx(expected, abs=0.15)
    assert 10 * math.log10(r.power() / 1e-3) == pytest.approx(expected, abs=0.05)
    assert r.rbw == pytest.approx(rbw, rel=1e-3)


def test_the_empty_input_shows_the_noise_floor_in_the_rbw():
    s = Setup("floor")
    a = s.add(
        SpectrumAnalyzer(
            "ESA",
            stop_freq=5e6,
            rbw=10e3,
            auto_vbw=False,
            vbw=20.0,
            detector="rms",
            noise_floor=-145.0,
            ref_level=-40.0,  # low enough for no input attenuation
        )
    )
    r = sweep(a, s)
    assert r.attenuation == 0.0
    assert float(np.mean(r.level)) == pytest.approx(
        -145.0 + 10 * math.log10(r.rbw), abs=0.2
    )
    assert r.source is None
    peak = sweep(
        SpectrumAnalyzer(
            "P", stop_freq=5e6, rbw=10e3, auto_vbw=False, vbw=200.0, detector="peak"
        ),
        s,
    )
    avg = sweep(
        SpectrumAnalyzer(
            "A", stop_freq=5e6, rbw=10e3, auto_vbw=False, vbw=200.0, detector="rms"
        ),
        s,
    )
    # the peak detector rides on the noise
    assert np.mean(peak.level) > np.mean(avg.level)


@pytest.mark.parametrize(
    "ref, units, atten",
    [
        (0.0, "dBm", 10.0),  # the analyzer's preset state
        (-10.0, "dBm", 0.0),  # a tone at the top brings −10 dBm to the mixer
        (-5.0, "dBm", 10.0),  # 5 dB needed, the next step is 10
        (12.0, "dBm", 30.0),
        (-40.0, "dBm/Hz", 10.0),  # in the 10 kHz RBW, 0 dBm
    ],
)
def test_auto_attenuation_follows_the_reference_level(ref, units, atten):
    a = SpectrumAnalyzer("ESA", stop_freq=5e6, rbw=10e3, units=units, ref_level=ref)
    assert a.input_attenuation() == atten
    a.units = "dBm/Hz" if units == "dBm" else "dBm"  # the reference level follows
    assert a.input_attenuation() == atten
    a.set(max_mixer_level=-40.0, units="dBm", ref_level=40.0)
    assert a.input_attenuation() == 70.0  # the attenuator's last step
    a.auto_attenuation = False
    assert a.input_attenuation() == a.attenuation == 10.0


def test_the_attenuator_raises_the_floor_and_leaves_a_tone_in_place():
    """The IF gain makes up for the attenuator's loss: a tone reads the same while the
    displayed noise floor rises dB for dB."""
    read = {}
    for atten in (0.0, 20.0):
        s, a = tone(
            vpp=0.01,
            auto_vbw=False,
            vbw=100.0,
            detector="rms",
            auto_attenuation=False,
            attenuation=atten,
        )
        r = sweep(a, s)
        far = np.abs(r.freq - 1.234e6) > 200e3
        read[atten] = r.peak[1], float(np.mean(r.level[far]))
        assert r.attenuation == atten
    assert read[20.0][0] == pytest.approx(read[0.0][0], abs=0.05)
    assert read[20.0][1] - read[0.0][1] == pytest.approx(20.0, abs=0.1)
    assert read[0.0][1] == pytest.approx(-150 + 10 * math.log10(r.rbw), abs=0.2)


def test_the_attenuation_shows_in_the_info_and_on_the_screen():
    s = Setup("atten")
    a = s.add(SpectrumAnalyzer("ESA", stop_freq=1e6, rbw=10e3))
    info = a.info()
    assert info["Input attenuation"] == "10 dB (auto)"
    assert info["DANL"].startswith("-140 dBm/Hz")
    assert "max_mixer_level" in a.ui_fields() and "attenuation" not in a.ui_fields()
    a.set(auto_attenuation=False, attenuation=0.0)
    assert a.info()["Input attenuation"] == "0 dB (by hand)"
    assert "attenuation" in a.ui_fields() and "max_mixer_level" not in a.ui_fields()
    r = sweep(a, s)
    assert r.to_json()["attenuation"] == 0.0 and "atten 0 dB" in r.summary()
    assert SpectrumResult.average([r, r]).attenuation == 0.0


def test_shot_noise_of_a_photodiode():
    s = Setup("shot")
    ld = s.add(Laser("LD", mode="cw", power_dbm=0.0, linewidth=0.0))
    pd = s.add(Photodiode("PD", bandwidth=20e9, temperature=1.0))
    a = s.add(
        SpectrumAnalyzer(
            "ESA",
            stop_freq=50e6,
            rbw=100e3,
            auto_vbw=False,
            vbw=200.0,
            detector="rms",
            noise_floor=-200,
        )
    )
    s.connect(ld.out, pd.inp)
    s.connect(pd.rf, a.inp)
    current = pd.mean_current(trace(s).mean_powers(pd))
    r = sweep(a, s)
    mid = (r.freq > 5e6) & (r.freq < 45e6)
    # 2qI into 50 Ω, in the RBW
    expected = 10 * math.log10(2 * Q_E * current * 50 * r.rbw / 1e-3)
    assert float(np.mean(r.level[mid])) == pytest.approx(expected, abs=0.3)
    assert r.level[0] < float(np.mean(r.level[mid])) + 3  # AC-coupled: no DC line


def test_a_tone_above_the_span_does_not_fold_into_it():
    # sampled at 12.8 MS/s it would alias to 3.8 MHz
    s, a = tone(freq=9e6, vpp=1.0, stop_freq=5e6)
    r = sweep(a, s)
    near = np.abs(r.freq - 3.8e6) < 50e3
    assert float(np.max(r.level[near])) < -60


def test_trace_average_max_hold_and_clearing():
    s = Setup("trace")
    a = s.add(
        SpectrumAnalyzer(
            "ESA",
            stop_freq=1e6,
            rbw=10e3,
            auto_vbw=False,
            vbw=5e3,
            trace="average",
            detector="rms",
        )
    )
    net, rng = trace(s), np.random.default_rng(2)
    spread = [float(np.std(a.acquire(net, rng).level)) for _ in range(20)]
    # the averaged trace smooths out
    assert a._sweeps == 20 and spread[-1] < spread[0] / 2
    a.rbw = 20e3  # any setting change restarts it
    assert a.acquire(net, rng).sweeps == 1
    a.trace = "max hold"
    first = a.acquire(net, rng).level.copy()
    assert np.all(a.acquire(net, rng).level >= first)


def test_trace_average_stops_counting_at_the_sweep_count():
    """Past sweep_count sweeps the average runs on as in continuous sweep: each new
    sweep weighs 1/sweep_count and the counter stays at the count."""
    s = Setup("count")
    a = s.add(
        SpectrumAnalyzer(
            "ESA", stop_freq=1e6, rbw=50e3, points=101, trace="average", sweep_count=3
        )
    )
    net, rng = trace(s), np.random.default_rng(0)
    shown = iter([1e-3, 2e-3, 3e-3, 4e-3, 5e-3])  # flat sweeps of 1 … 5 mW
    a._detect = lambda f, power, fd: np.full(fd.size, next(shown))
    got = [a.acquire(net, rng) for _ in range(5)]
    assert [r.sweeps for r in got] == [1, 2, 3, 3, 3]
    # the mean of the first three, then (2·2 + 4)/3 and (8/3·2 + 5)/3 mW
    mw = [10 ** (r.level[0] / 10) for r in got]
    assert mw == pytest.approx([1.0, 1.5, 2.0, 8 / 3, 31 / 9])
    assert a.info()["Trace"] == "average of 3/3 sweeps"
    frame = got[-1].to_json()
    assert frame["trace"] == "average" and frame["sweep_count"] == 3


def swept_neff(ratio: float) -> float:
    """Independent readings a swept analyzer's one-pole video filter averages after a
    Gaussian RBW filter, for RBW/VBW = ``ratio``: (mean / std)² of the filtered power,
    1 / ((1/√2) ∫ e^{−πx²/2} / (1 + (x·ratio)²) dx)."""
    from scipy.special import erfc

    a = math.pi / 2
    return (
        math.sqrt(2)
        * ratio
        / (math.pi * math.exp(a / ratio**2) * erfc(math.sqrt(a) / ratio))
    )


@pytest.mark.parametrize("vbw", [1e3, 300.0, 100.0])
def test_the_vbw_smooths_the_noise_as_a_video_filter_does(vbw):
    """The analyzer's own floor, white noise: each bin scatters as a swept analyzer's
    trace does through a one-pole video filter, and its mean stays."""
    s = Setup("floor")
    a = s.add(SpectrumAnalyzer("ESA", stop_freq=5e6, rbw=10e3))
    net, rng = trace(s), np.random.default_rng(2)

    def bins():
        r = a.acquire(net, rng)
        return r.bin_power[(r.bin_freq > 50e3) & (r.bin_freq < 4.9e6)]

    flat = np.concatenate([bins() for _ in range(10)])
    a.set(auto_vbw=False, vbw=vbw)
    smooth = np.concatenate([bins() for _ in range(10)])
    neff = smooth.mean() ** 2 / smooth.var()
    assert neff == pytest.approx(swept_neff(10e3 / vbw), rel=0.08)
    assert smooth.mean() == pytest.approx(flat.mean(), rel=0.02)


def test_auto_vbw_follows_the_rbw_and_a_capped_sweep_widens_it():
    a = SpectrumAnalyzer("ESA", stop_freq=5e6, rbw=10e3)
    rbw = a.record()[3]
    assert a.record()[2] == 1 and a.video_bandwidth() == rbw
    assert a.info()["VBW used"] == "10 kHz (auto)" and "vbw" not in a.ui_fields()
    a.set(auto_vbw=False, vbw=100.0)
    assert a.record()[2] == vbw_records(rbw, 100.0) == 48
    assert a.video_bandwidth() == 100.0 and "vbw" in a.ui_fields()
    # 50 MHz at RBW 100 kHz: 4 M samples hold 4165 records, VBW 1 Hz asks for 47501
    a.set(stop_freq=50e6, rbw=100e3, vbw=1.0)
    k, rbw = a.record()[2:]
    assert k == 4165 < vbw_records(rbw, 1.0)
    assert a.video_bandwidth() == pytest.approx(VBW_SLOPE * rbw / (k - VBW_OFFSET))
    assert a.info()["VBW used"] == "11.4 Hz (by hand)"


def test_old_averages_become_the_vbw_that_gives_as_many_records():
    with pytest.warns(DeprecationWarning, match="averages=4 became vbw=1.41 kHz"):
        a = SpectrumAnalyzer("ESA", stop_freq=5e6, rbw=10e3, averages=4)
    assert not a.auto_vbw and a.record()[2] == 4
    with pytest.warns(DeprecationWarning, match="record"):
        assert a.averages == 4
    saved = {
        "components": [
            {"name": "ESA", "type": "SpectrumAnalyzer", "params": {"averages": 40}}
        ]
    }
    with pytest.warns(DeprecationWarning):
        assert Setup.from_dict(saved)["ESA"].record()[2] == 40
    r = sweep(a, Setup("empty"))
    with pytest.warns(DeprecationWarning, match="records"):
        assert r.averages == r.records == 4


def test_average_count_is_now_the_sweep_count():
    with pytest.warns(DeprecationWarning, match="sweep_count"):
        a = SpectrumAnalyzer("ESA", trace="average", average_count=7)
    assert a.sweep_count == 7
    with pytest.warns(DeprecationWarning, match="sweep_count"):
        a.average_count = 5
    with pytest.warns(DeprecationWarning, match="sweep_count"):
        assert a.average_count == a.sweep_count == 5
    saved = {
        "components": [
            {"name": "ESA", "type": "SpectrumAnalyzer", "params": {"average_count": 3}}
        ]
    }
    with pytest.warns(DeprecationWarning, match="sweep_count"):
        assert Setup.from_dict(saved)["ESA"].sweep_count == 3
    r = sweep(a, Setup("empty"))
    with pytest.warns(DeprecationWarning, match="sweep_count"):
        assert r.average_count == r.sweep_count == 5


def test_the_average_detector_is_now_rms():
    with pytest.warns(DeprecationWarning, match="detector='rms'"):
        a = SpectrumAnalyzer("ESA", detector="average")
    assert a.detector == "rms"
    a.detector = "peak"
    with pytest.warns(DeprecationWarning, match="detector='rms'"):
        a.detector = "average"
    assert a.detector == "rms"
    saved = {
        "components": [
            {
                "name": "ESA",
                "type": "SpectrumAnalyzer",
                "params": {"detector": "average"},
            }
        ]
    }
    with pytest.warns(DeprecationWarning, match="detector='rms'"):
        assert Setup.from_dict(saved)["ESA"].detector == "rms"
    with pytest.raises(ValueError, match="not one of"):
        a.detector = "voltage"


def test_the_rms_detector_is_the_mean_power_of_its_bucket():
    """R&S's RMS detector, V_rms²/R: the true noise power. V_ave²/R on the same bins,
    its Average detector, reads about 1.05 dB low."""
    s = Setup("floor")
    a = s.add(
        SpectrumAnalyzer(
            "ESA",
            stop_freq=50e6,
            rbw=10e3,
            points=101,
            detector="rms",
            noise_floor=-100.0,
            auto_attenuation=False,
            attenuation=0.0,
        )
    )
    r = sweep(a, s)
    edges = (r.freq[:-1] + r.freq[1:]) / 2
    rms, ave = [], []
    for lo, hi in zip(edges[:-1], edges[1:]):
        p = r.bin_power[(r.bin_freq >= lo) & (r.bin_freq < hi)]
        rms.append(p.mean())
        ave.append(np.sqrt(p).mean() ** 2)
    rms, ave = np.array(rms), np.array(ave)
    assert 10 * np.log10(rms / 1e-3) == pytest.approx(r.level[1:-1], abs=1e-9)
    assert 10 * math.log10(rms.mean() / 1e-3) == pytest.approx(
        -100.0 + 10 * math.log10(r.rbw), abs=0.2
    )
    assert 10 * math.log10(ave.mean() / rms.mean()) == pytest.approx(-1.05, abs=0.1)


def test_dbc_per_hz_reads_the_rin_of_the_detected_light():
    """Over the DC power read ahead of the DC block, the noise density is RIN + 2q/I +
    S_dark/I², times the detector's response: noise and DC share the gain and the 50 Ω
    divider."""
    ex = run_path(str(EXAMPLES / "laser_noise.py"))
    s = ex["build"](20.0, inputs=1)
    bpd, esa = s["BPD-1"], s["ESA-1"]
    esa.units = "dBc/Hz"
    r = sweep(esa, s)
    i = ex["currents"](s)[0]
    bw, nep, _ = bpd.setting()
    rin = (
        10 ** (s["LD-1"].rin_db_hz / 10)
        + 2 * Q_E / i
        + (nep * bpd.peak_responsivity() / i) ** 2
    )
    f, psd = r.psd()
    band = (f > 0.2e6) & (f < 1e6)
    read = np.mean(psd[band] * (1 + (f[band] / bw) ** 2)) / r.dc_power
    assert 10 * math.log10(read) == pytest.approx(10 * math.log10(rin), abs=0.15)
    r_in = esa.input_impedance
    v_dc = bpd.gain * i * r_in / (r_in + bpd.rf_impedance)
    assert r.dc_power == pytest.approx(v_dc**2 / r_in, rel=1e-3)
    meas = r.to_json()["meas"]
    density = r.median_level - 10 * math.log10(r.rbw)
    assert meas["median_level"] == pytest.approx(
        density - 10 * math.log10(r.dc_power / 1e-3)
    )
    assert meas["span_level"] == pytest.approx(10 * math.log10(r.power() / r.dc_power))


def test_the_reference_level_follows_the_units():
    """As on an analyzer, a change of units moves the reference level and the trace keeps
    its place; a level given with the units, or to the constructor, is kept as given."""
    s, a = tone(ref_level=-20.0)
    rbw = a.record()[3]
    a.units = "dBm/Hz"
    assert a.ref_level == pytest.approx(-20 - 10 * math.log10(rbw), abs=0.01)
    r = sweep(a, s)
    js = r.to_json()
    assert js["units"] == "dBm/Hz" and js["meas"]["peak_level"] == pytest.approx(
        r.peak[1] - 10 * math.log10(r.rbw)
    )
    a.units = "dBm"
    assert a.ref_level == pytest.approx(-20.0, abs=0.01)
    a.set(ref_level=-150.0, units="dBc/Hz")
    assert a.ref_level == -150.0 and a.param_units() == {"ref_level": "dBc/Hz"}
    b = SpectrumAnalyzer("B", ref_level=-140.0, units="dBc/Hz")
    assert b.ref_level == -140.0


def test_dbc_per_hz_needs_a_dc_above_the_ac():
    """No input, or the laser off (the record's mean is then a little noise): nothing to
    refer to, so nothing is drawn."""
    empty = Setup("empty")
    a = empty.add(SpectrumAnalyzer("ESA", stop_freq=1e6, rbw=10e3, units="dBc/Hz"))
    dark = run_path(str(EXAMPLES / "laser_noise.py"))["build"](20.0, 1, laser_on=False)
    dark["ESA-1"].units = "dBc/Hz"
    for s, esa in ((empty, a), (dark, dark["ESA-1"])):
        r = sweep(esa, s)
        js = r.to_json()
        assert r.dc_power == 0.0 and js["n"] == 0 and js["dc_dbm"] is None
        assert set(js["meas"].values()) == {None}


def test_the_lab_streams_and_clears_spectra():
    from fastapi.testclient import TestClient

    from phoq.server import create_app

    s, a = tone()
    a.trace = "average"
    app = create_app(s, web_dir=None)
    with TestClient(app) as c:
        types = {t["type"] for t in c.get("/api/catalog").json()["types"]}
        assert "SpectrumAnalyzer" in types
        frames = [
            m["frame"] for m in app.state.session.tick(False) if m["type"] == "frame"
        ]
        spec = next(f for f in frames if f.get("kind") == "spectrum")
        assert (
            spec["instrument"] == "ESA"
            and spec["n"] == a.points
            and spec["meas"]["peak_level"] > 3
            and (spec["trace"], spec["sweeps"], spec["sweep_count"])
            == ("average", 1, 100)
        )
        assert (
            c.post("/api/instruments/ESA/clear").json() == {"ok": True}
            and a._sweeps == 0
        )
        assert c.post("/api/instruments/FG/clear").status_code == 422


def test_delayed_self_homodyne_measures_the_linewidth():
    ex = run_path(str(EXAMPLES / "linewidth_homodyne.py"))
    r, fit, w3, w20 = ex["measure"](ex["build"](linewidth=100e3, vbw=2.0))
    assert fit == pytest.approx(100e3, rel=0.03)  # the fit uses the whole trace
    # single crossings on a noise-like trace scatter more: the flat top hurts the −3 dB
    # point most
    assert w3 == pytest.approx(100e3, rel=0.12) and w20 == pytest.approx(
        100e3, rel=0.06
    )
    # the beat's absolute level: 4 R² P1 P2 / (π Δν) · R_in · RBW at f ≪ Δν
    setup = ex["build"](linewidth=100e3)
    pd = setup["PD-1"]
    net = trace(setup)
    p1, p2 = (
        abs(p.amp) ** 2 * setup["LD-1"].power
        for p in net.paths[pd]
        if not p.reflections
    )
    peak = 4 * pd.responsivity(1550e-9) ** 2 * p1 * p2 / (math.pi * 100e3) * 50 * r.rbw
    assert r.peak[1] == pytest.approx(10 * math.log10(peak / 1e-3), abs=0.5)
    # a delay shorter than the coherence time overestimates: the sinc² of the delay
    # takes over
    short = ex["measure"](ex["build"](linewidth=100e3, spool_m=300.0))[2]
    assert short > 2 * 100e3


# ---- checked against J.-Q. Chen et al., Sensors 24, 3656 (2024) ----------------------
def test_sub_coherence_delay_matches_the_review_eq_28_to_31():
    """0.3 km at 100 kHz (τd ≈ 0.46 τc): averaged over the bias phase, phoq's homodyne
    spectrum is the Lorentzian times 1 − e^{−2πΔντd}[cos 2πfτd + (Δν/f) sin 2πfτd], in
    absolute level.
    """
    from phoq import Attenuator, Coupler, FiberSpool, PhaseShifter

    dnu, n = 100e3, 4
    psd = None
    for k in range(n):  # θ = kπ/4 cancels the cos 2θ and sin 2θ terms
        s = Setup("dsh", seed=k)  # each sees the laser at another time
        ld = s.add(Laser("LD", mode="cw", power_dbm=0.0, linewidth=dnu))
        bs1, bs2 = s.add(Coupler("BS-1"), Coupler("BS-2"))
        spl = s.add(FiberSpool("SPL", length=300.0))
        voa = s.add(Attenuator("VOA", attenuation_db=0.0))
        ps = s.add(PhaseShifter("PS", phase=k * math.pi / n))
        pd = s.add(Photodiode("PD"))
        a = s.add(
            SpectrumAnalyzer(
                "ESA",
                stop_freq=2e6,
                rbw=5e3,
                auto_vbw=False,
                vbw=10.0,
                detector="rms",
            )
        )
        s.connect(ld.out, bs1.a1)
        s.connect(bs1.b1, spl.p1)
        s.connect(spl.p2, bs2.a1)
        s.connect(bs1.b2, voa.p1)
        s.connect(voa.p2, ps.p1)
        s.connect(ps.p2, bs2.a2)
        s.connect(bs2.b1, pd.inp)
        s.connect(pd.rf, a.inp)
        f, S = sweep(a, s, seed=k).psd()
        psd = S if psd is None else psd + S
    psd /= n
    net = trace(s)
    p1, p2 = (abs(p.amp) ** 2 * ld.power for p in net.paths[pd] if not p.reflections)
    tau = abs(net.delays(pd)[1] - net.delays(pd)[0])
    x = 2 * math.pi * dnu * tau
    for fq in (
        20e3,
        100e3,
        340e3,
        680e3,
        1e6,
        1.5e6,
    ):  # flat top, fringe slope, near the 1/τd null
        k = int(np.argmin(abs(f - fq)))
        fk = f[k - 3 : k + 4]
        lorentz = (
            4
            * pd.responsivity(1550e-9) ** 2
            * p1
            * p2
            / math.pi
            * dnu
            / (dnu**2 + fk**2)
            * 50
        )
        s2 = 1 - math.exp(-x) * (
            np.cos(2 * math.pi * fk * tau) + dnu * np.sin(2 * math.pi * fk * tau) / fk
        )
        measured, theory = psd[k - 3 : k + 4].mean(), (lorentz * s2).mean()
        assert 10 * math.log10(measured / theory) == pytest.approx(0.0, abs=0.4), fq


@pytest.mark.parametrize("nu_t, nu_r", [(100e3, 100e3), (100e3, 1e3)])
def test_two_laser_heterodyne_width_is_the_sum_of_the_linewidths(nu_t, nu_r):
    """The review's Eq. (4) and Fig. 2: a beat of full width ν_t + ν_r at the frequency
    offset."""
    from phoq import Coupler

    s = Setup("het", seed=3)
    a = s.add(Laser("LD-T", mode="cw", power_dbm=-3.0, linewidth=nu_t))
    b = s.add(Laser("LD-R", mode="cw", power_dbm=-3.0, linewidth=nu_r, detuning=1.5e6))
    bs, pd = s.add(Coupler("BS"), Photodiode("PD"))
    esa = s.add(
        SpectrumAnalyzer(
            "ESA",
            stop_freq=3e6,
            rbw=5e3,
            auto_vbw=False,
            vbw=5.0,
            detector="rms",
        )
    )
    s.connect(a.out, bs.a1)
    s.connect(b.out, bs.a2)
    s.connect(bs.b1, pd.inp)
    s.connect(pd.rf, esa.inp)
    fit = sweep(esa, s, seed=5).fit_lorentzian(center=None)
    assert fit["center"] == pytest.approx(1.5e6, abs=10e3)
    assert 2 * fit["hwhm"] == pytest.approx(nu_t + nu_r, rel=0.05)


# ---- narrow lines: the short-delay fit (examples/linewidth_narrow.py) ----------------
def narrow():
    return run_path(str(EXAMPLES / "linewidth_narrow.py"))


@pytest.mark.parametrize("spool_km", [100, 500])
def test_short_delay_fit_measures_a_100_hz_laser(spool_km):
    ex = narrow()
    m = ex["measure"](ex["build"](100.0, spool_km), sweeps=ex["SWEEPS"])
    assert m["tau_d"] * math.pi * 100 < 1  # shorter than the coherence time
    assert m["fit"] == pytest.approx(100.0, rel=0.04)
    # the long-delay fit does not apply
    assert not m["lorentzian"] == pytest.approx(100.0, rel=0.2)
    # one bias phase is biased
    assert not m["one_phase"] == pytest.approx(100.0, rel=0.2)


def test_long_delay_fits_agree_for_1_khz():
    ex = narrow()
    m = ex["measure"](ex["build"](1e3, 400), sweeps=10)
    assert m["fringe_depth"] < 1e-4
    assert m["fit"] == pytest.approx(1e3, rel=0.04) and m[
        "lorentzian"
    ] == pytest.approx(m["fit"], rel=0.01)


def test_spectrum_average_and_its_guards():
    s, a = tone(rbw=10e3)
    net, rng = trace(s), np.random.default_rng(3)
    r1, r2 = a.acquire(net, rng), a.acquire(net, rng)
    avg = SpectrumResult.average([r1, r2])
    assert avg.records == r1.records + r2.records and avg.sweeps == 2
    assert np.allclose(avg.bin_power, (r1.bin_power + r2.bin_power) / 2)
    assert avg.peak[1] == pytest.approx(r1.peak[1], abs=0.1)
    a.rbw = 20e3
    with pytest.raises(ValueError, match="different analyzer settings"):
        SpectrumResult.average([r1, a.acquire(net, rng)])
    with pytest.raises(ValueError):
        SpectrumResult.average([])
    with pytest.raises(ValueError, match="positive"):
        r1.fit_self_homodyne(0.0)


@pytest.mark.parametrize("mode", ["write", "average", "max hold"])
def test_average_spectrum_weighs_every_value_the_same(mode):
    """The displayed trace agrees with the bins, whatever the trace mode: a running
    trace would count the first value most, 3/4 of a trace average, all of a max hold,
    and hold on to the sweeps from before."""
    s, a = tone(freq=200e3, vpp=3.0, stop_freq=1e6, rbw=50e3, trace=mode)
    runner, fg = Runner(s, seed=1), s["FG"]
    runner.acquire(a)  # at another setting
    r = runner.average_spectrum(a, fg, "ch1_vpp", [2.0, 1.0])
    # 4 and 1 times the 2.5 mW of 1 Vpp into 50 Ω
    expected = 10 * math.log10((4 + 1) / 2 * 2.5)
    bins = 10 * math.log10(r.bin_power.max() / 1e-3)
    assert r.peak[1] == pytest.approx(expected, abs=0.05)
    assert bins == pytest.approx(expected, abs=0.05)
    assert r.sweeps == 2 and fg.ch1_vpp == 3.0
    assert a.acquire(trace(s), runner.rng).sweeps == 1  # nothing left to mix in


@pytest.mark.parametrize("named", [("ESA",), ()])
@pytest.mark.parametrize("mode", ["write", "average", "max hold"])
def test_a_parameter_sweep_reads_each_value_on_its_own(mode, named):
    """A running trace would carry the earlier values into each reading, and hold on to
    the sweeps from before."""
    s, a = tone(freq=200e3, vpp=3.0, stop_freq=1e6, rbw=50e3, trace=mode)
    runner, fg = Runner(s, seed=1), s["FG"]
    runner.acquire(a)  # at another setting
    values = [2.0, 1.0, 0.5]
    r = runner.sweep(fg, "ch1_vpp", values, lambda res: res["ESA"].peak[1], *named)
    # 2.5 mW for 1 Vpp into 50 Ω, as the square of the voltage
    expected = [10 * math.log10(2.5 * v**2) for v in values]
    assert list(r.measured) == pytest.approx(expected, abs=0.05)
    assert fg.ch1_vpp == 3.0
    assert a.acquire(trace(s), runner.rng).sweeps == 1  # nothing left to mix in


def test_a_parameter_sweep_leaves_a_trace_it_does_not_read():
    s, a = tone(freq=200e3, stop_freq=1e6, rbw=50e3)
    other = s.add(SpectrumAnalyzer("ESA-2", stop_freq=1e6, rbw=50e3, trace="average"))
    runner = Runner(s, seed=1)
    runner.acquire(other)
    runner.sweep(s["FG"], "ch1_vpp", [2.0, 1.0], lambda res: res["ESA"].peak[1], a)
    assert other.acquire(trace(s), runner.rng).sweeps == 2


def test_average_spectrum_restores_the_stepped_parameter():
    ex = narrow()
    setup = ex["build"](100.0, 500)
    ps = setup["PS-1"]
    ps.phase = 0.3
    r = Runner(setup, seed=1).average_spectrum("ESA-1", ps, "phase", [0.0, math.pi / 2])
    assert ps.phase == 0.3 and r.sweeps == 2 and r.records == 10
