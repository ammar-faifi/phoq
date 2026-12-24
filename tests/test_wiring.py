"""Wiring with ``>>`` and ``<<``: the same bench as with connect(), and an error wherever
more than one port fits. Also ports by name, and what is on a bench."""

import gc
import inspect
import itertools
import warnings

import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Attenuator,
    BalancedPhotodetector,
    Coupler,
    DCPowerSupply,
    Fiber,
    FiberSpool,
    FiberTerminator,
    IntensityModulator,
    Isolator,
    Laser,
    MatingSleeve,
    OpticalDelayLine,
    OpticalSwitch,
    Oscilloscope,
    PhaseShifter,
    Photodiode,
    PhotonCounter,
    PowerMeter,
    Setup,
    SinglePhotonDetector,
)
from phoq.core import Component, Port, _ensure_registry


def bench(wire, *parts) -> dict:
    """The bench that ``wire(setup, *parts)`` makes of new parts, as it is saved."""
    setup = Setup("bench")
    made = [part() for part in parts]
    setup.add(*made)
    wire(setup, *made)
    return setup.to_dict()


def far_end(port: Port) -> Port | None:
    """What a port leads to, through the cord if there is one."""
    end = port.peer
    if end is not None and end.component.is_cord:
        a, b = end.component.ports.values()
        end = (b if end is a else a).peer
    return end


# ---- the same bench as connect() -----------------------------------------------------
def test_a_link_drawn_with_arrows_is_the_one_that_connect_makes():
    parts = (
        Laser,
        IntensityModulator,
        FiberSpool,
        Photodiode,
        Oscilloscope,
        ArbitraryWaveformGenerator,
        DCPowerSupply,
    )

    def called(s, laser, im, spool, pd, scope, awg, psu):
        s.connect(laser.out, im.p1)
        s.connect(im.p2, spool.p1)
        s.connect(spool.p2, pd.inp)
        s.connect(pd.rf, scope.ch1)
        s.connect(awg.ch1, im.rf)
        s.connect(psu.ch1, im.bias)

    def drawn(s, laser, im, spool, pd, scope, awg, psu):
        assert (laser >> im >> spool >> pd >> scope.ch1) is scope
        awg.ch1 >> im.rf
        assert (im.bias << psu.ch1) is psu

    assert bench(drawn, *parts) == bench(called, *parts)


def test_an_interferometers_arms_carry_their_cords_lengths():
    parts = Coupler, Coupler, PhaseShifter, OpticalDelayLine

    def called(s, first, last, ps, odl):
        s.connect(first.b1, ps.p1, length=0.5)
        s.connect(ps.p2, last.a1, length=0.5)
        s.connect(first.b2, odl.p1, length=1.0)
        s.connect(odl.p2, last.a2, length=2.0)

    def drawn(s, first, last, ps, odl):
        first.b1 >> 0.5 >> ps >> 0.5 >> last.a1
        first.b2 >> 1 >> odl >> 2.0 >> last.a2

    assert bench(drawn, *parts) == bench(called, *parts)


@pytest.mark.parametrize(
    "line",
    [
        "laser.out >> voa.p1",
        "laser >> voa.p1",
        "laser.out >> voa",
        "laser >> voa",
        "laser >> 1 >> voa",
        "voa << laser",
        "voa.p1 << laser.out",
        "voa << 1.0 << laser",
    ],
)
@pytest.mark.parametrize(
    "ends", [*itertools.product(("FC/UPC", "FC/APC"), repeat=2)], ids="–".join
)
def test_every_way_to_write_it_makes_the_same_cord(line, ends):
    """Its ends match the ports: a cord of the wrong polish would cost 5 dB each."""
    parts = lambda: Laser(connector=ends[0]), lambda: Attenuator(connector=ends[1])
    drawn = bench(lambda s, laser, voa: eval(line), *parts)
    assert drawn == bench(lambda s, laser, voa: s.connect(laser.out, voa.p1), *parts)
    (cord,) = [c["params"] for c in drawn["components"] if c["type"] == "Fiber"]
    assert (
        cord.get("connector_a", "FC/UPC"),
        cord.get("connector_b", "FC/UPC"),
    ) == ends


def test_light_goes_through_a_part_from_its_first_end_to_its_second():
    """Whatever is connected: an arrow never takes the end that happens to be free."""

    def wired(wire):
        s = Setup()
        laser, im, pd = s.add(Laser("LD-1"), IntensityModulator("IM-1"), Photodiode())
        wire(laser, im, pd)
        return far_end(im.p1), far_end(im.p2), laser.out, pd.inp

    p1, p2, out, inp = wired(lambda laser, im, pd: pd << im << laser)
    assert p1 is out and p2 is inp
    p1, p2, out, inp = wired(lambda laser, im, pd: (laser >> im.p2, im.p1 >> pd))
    assert p1 is inp and p2 is out
    with pytest.raises(ConnectionError, match="IM-1.p2 is already connected"):
        wired(lambda laser, im, pd: (im >> pd, im >> PowerMeter()))
    with pytest.raises(ConnectionError, match="IM-1.p1 is already connected"):
        wired(lambda laser, im, pd: (laser >> im, Laser() >> im))
    with pytest.raises(ConnectionError, match="IM-1.p2 is already connected"):
        wired(lambda laser, im, pd: laser >> im.p2 >> pd)


def test_cords_sleeves_and_terminators_plug_straight_in():
    s = Setup()
    laser, bs = s.add(Laser(), Coupler())
    laser >> Fiber("FIB-A") >> MatingSleeve() >> Fiber("FIB-B") >> bs.a1
    assert laser.out.peer is s["FIB-A"].a and bs.a1.peer is s["FIB-B"].b
    cap = bs.a2 >> FiberTerminator()
    assert bs.a2.peer is cap.p and len(s) == 6


# ---- nothing is picked ---------------------------------------------------------------
def leaving(part: Component) -> list[Port]:
    """Where light or a signal can leave a new part: by the second of two fiber ends, or
    by any port that isn't an input."""
    light = [p for p in part.ports.values() if p.kind == "optical"]
    if len(light) == 2 and light[1].direction == "bidi":
        light = light[1:]
    rest = [p for p in part.ports.values() if p.kind == "electrical"]
    return [p for p in light + rest if p.direction != "in"]


def entering(part: Component) -> list[Port]:
    light = [p for p in part.ports.values() if p.kind == "optical"]
    if len(light) == 2 and light[0].direction == "bidi":
        light = light[:1]
    rest = [p for p in part.ports.values() if p.kind == "electrical"]
    return [p for p in light + rest if p.direction != "out"]


def test_two_parts_connect_only_where_one_pair_of_ports_fits():
    """All the kinds of parts there are, each with each, in both notations."""
    _ensure_registry()
    connected = refused = 0
    for kind_a, kind_b in itertools.product(Component.registry.values(), repeat=2):
        for backward in (False, True):
            s = Setup()
            a, b = s.add(kind_a("A")), kind_b("B")
            fit = [(p, q) for p in leaving(a) for q in entering(b) if p.kind == q.kind]
            try:
                b << a if backward else a >> b
            except ConnectionError:
                assert len(fit) != 1, f"{a!r} >> {b!r}"
                assert len(s) == 1 and not s.connections()  # and nothing has changed
                refused += 1
            else:
                ((p, q),) = fit  # joined at once if one of the two is a cord or a plug
                assert q in (p.peer, far_end(p)) and len(s.connections()) in (1, 2)
                connected += 1
    assert connected > 200 and refused > 200


SEVERAL = "has several ports that fit, so name one"
BACKWARD = "the arrow points the wrong way"


@pytest.mark.parametrize(
    "line, error",
    [
        ("bs >> pd", f"BS-1 >> PD-1: BS-1 {SEVERAL} (free: a2, b1, b2)"),
        ("pd << bs", f"PD-1 << BS-1: BS-1 {SEVERAL} (free: a2, b1, b2)"),
        ("bs.b1 >> bpd", f"BS-1.b1 >> BPD-1: BPD-1 {SEVERAL} (free: inp_plus, inp_m"),
        ("psu.ch1 >> im", f"PSU-1.ch1 >> IM-1: IM-1 {SEVERAL} (free: rf, bias)"),
        ("pd >> scope", f"PD-1 >> OSC-1: OSC-1 {SEVERAL} (free: ch1, ch2, ch3, ch4)"),
        ("bs >> 0.5", f"BS-1 >> 0.5: BS-1 {SEVERAL} (free: a2, b1, b2)"),
        ("laser >> scope", "LD-1 >> OSC-1: LD-1 gives light, OSC-1 takes an elec"),
        (
            "psu.ch1 >> pd",
            "PSU-1.ch1 >> PD-1: PSU-1.ch1 gives an electrical signal, PD",
        ),
        ("bs.b1 >> laser", "BS-1.b1 >> LD-1: LD-1 has no input"),
        ("meter >> scope.ch1", "OPM-1 >> OSC-1.ch1: OPM-1 has no output"),
        (
            "scope.ch1 >> pd.rf",
            f"OSC-1.ch1 >> PD-1.rf: {BACKWARD}, OSC-1.ch1 is an inp",
        ),
        ("bs.b1 >> iso.p2", f"BS-1.b1 >> ISO-1.p2: {BACKWARD}, ISO-1.p2 is an output"),
        ("pd.inp << scope.ch1", f"PD-1.inp << OSC-1.ch1: {BACKWARD}, OSC-1.ch1 is an"),
        ("laser >> pd", "LD-1.out is already connected to FIB-1.a"),
    ],
)
def test_an_arrow_that_fits_nowhere_or_several_ports_says_so(line, error):
    s = Setup()
    laser, bs, pd, bpd, im, scope, psu, meter, iso = s.add(
        Laser("LD-1"),
        Coupler("BS-1"),
        Photodiode("PD-1"),
        BalancedPhotodetector("BPD-1"),
        IntensityModulator("IM-1"),
        Oscilloscope("OSC-1"),
        DCPowerSupply("PSU-1"),
        PowerMeter("OPM-1"),
        Isolator("ISO-1"),
    )
    laser >> bs.a1
    before = s.to_dict()
    with pytest.raises(ConnectionError) as raised:
        eval(line)
    assert str(raised.value).startswith(error)
    assert s.to_dict() == before


def test_the_last_free_port_still_has_to_be_named():
    """Which one is left would change with an edit of the lines before."""
    s = Setup()
    laser, bs, pd = s.add(Laser(), Coupler("BS-1"), Photodiode())
    laser >> bs.a1
    bs.a2 >> FiberTerminator()
    bs.b1 >> PowerMeter()
    with pytest.raises(ConnectionError, match=r"BS-1 >> PD-1: .* \(free: b2\)"):
        bs >> pd


def test_a_line_goes_on_from_a_part_by_the_kind_of_the_next():
    """A part of one's own that gives light and a trigger: the next part decides."""

    class _Triggering(Laser):
        def _build(self):
            super()._build()
            self.add_port("sync", "electrical", "out")

    s = Setup()
    laser, voa, switch = s.add(_Triggering("LD-1"), Attenuator(), OpticalSwitch("SW-1"))
    laser >> voa
    assert far_end(laser.out) is voa.p1
    with pytest.raises(ConnectionError, match="LD-1 has several ports that fit"):
        laser >> switch  # light into an input, or the trigger into ctrl?
    laser.sync >> switch
    assert laser.sync.peer is switch.ctrl


# ---- cords of a given length ---------------------------------------------------------
@pytest.mark.parametrize(
    "line, error",
    [
        ("awg.ch1 >> 0.5", "phoq's cables have no length"),
        ("Fiber() >> 0.5", "Fiber is a cord itself, and a MatingSleeve joins two"),
        ("laser >> 0.5 >> Fiber()", "Fiber is a cord itself, and a MatingSleeve joins"),
        ("laser >> 0.5 >> FiberTerminator()", "FiberTerminator plugs straight in"),
        ("laser >> 0.5 >> 0.5", "two cords need a MatingSleeve in between"),
        ("laser >> 0.5 << pd", "the two arrows have to point the same way"),
        ("laser >> 0.5 >> awg", "AWG-1 has no input"),
    ],
)
def test_a_length_goes_only_where_a_cord_does(line, error):
    """connect() would drop it without a word."""
    s = Setup()
    laser, pd, awg = s.add(Laser(), Photodiode(), ArbitraryWaveformGenerator("AWG-1"))
    with warnings.catch_warnings(record=True) as told:
        warnings.simplefilter("always")
        with pytest.raises(ConnectionError, match=f": {error}"):
            eval(line)
        gc.collect()  # the cord in hand goes with the error
    assert not told  # which has said it all
    assert not s.connections() and len(s) == 3


def test_a_cord_left_in_hand_warns_at_its_line():
    s = Setup()
    laser = s.add(Laser())
    with pytest.warns(RuntimeWarning, match="LD-1.out >> 0.5: .* in no port") as caught:
        laser >> 0.5
        line = inspect.currentframe().f_lineno - 1
    assert (caught[0].filename, caught[0].lineno) == (__file__, line)
    assert not s.connections()
    cord = laser >> 0.5
    assert repr(cord) == "<0.5 m cord in LD-1.out, other end in hand>"
    cord >> PowerMeter()
    with pytest.raises(ValueError, match="above the maximum"):
        s.add(Laser()) >> 10e3 >> PowerMeter()  # that is a spool


def test_what_an_arrow_cant_join():
    laser = Setup().add(Laser())
    for other in ("PD-1.inp", [Photodiode()], None, True, Laser):
        with pytest.raises(TypeError, match="unsupported operand"):
            laser >> other
    with pytest.raises(TypeError, match="unsupported operand"):
        0.5 >> laser


# ---- which bench ---------------------------------------------------------------------
def test_new_parts_join_the_bench_of_the_other():
    s = Setup()
    laser = s.add(Laser())
    laser >> Attenuator() >> SinglePhotonDetector() >> PhotonCounter().ch1
    names = "LD-1", "VOA-1", "FIB-1", "SPD-1", "FIB-2", "CNT-1"
    assert tuple(c.name for c in s) == names
    s["CNT-1.ch2"] << SinglePhotonDetector() << 2 << Laser()
    assert "SPD-2.inp" in s and s["LD-2.out"].peer.component.length == 2
    with pytest.raises(
        ConnectionError, match="Laser >> Photodiode: neither .* setup <"
    ):
        Laser() >> Photodiode()
    with pytest.raises(ValueError, match="already belongs to setup"):
        s.add(Laser()) >> Setup("other").add(Photodiode())


def test_the_setup_takes_parts_with_the_same_arrow():
    """As add() does; it hands back what it was given."""
    s, added = Setup(), Setup()
    laser, spool = Laser(), FiberSpool("SPL-A")
    assert (s << laser) is laser and laser in s and laser.name == "LD-1"
    both = Coupler("BS-1"), Coupler("BS-2")
    assert (s << both) is both and (s << [spool]) == [spool]
    added.add(Laser(), Coupler("BS-1"), Coupler("BS-2"), FiberSpool("SPL-A"))
    assert s.to_dict() == added.to_dict()
    assert (s << laser) is laser and len(s) == 4  # there already
    with pytest.raises(ValueError, match="duplicate component name 'BS-1'"):
        s << Coupler("BS-1")
    with pytest.raises(ValueError, match="LD-1 already belongs to setup"):
        Setup("other") << laser


def test_a_line_can_start_by_putting_its_first_part_on_the_setup():
    s = Setup()
    s << Laser() >> 2 >> IntensityModulator("IM-1") >> Photodiode()
    assert [c.name for c in s] == ["LD-1", "IM-1", "FIB-1", "PD-1", "FIB-2"]
    supply = s << DCPowerSupply("PSU-1").ch2  # a port puts its part there
    assert supply is s["PSU-1.ch2"]
    supply >> s["IM-1.bias"]
    s << ArbitraryWaveformGenerator("AWG-1").ch1 >> s["IM-1.rf"]
    assert s["IM-1.bias"].peer is supply and s["IM-1.rf"].peer is s["AWG-1.ch1"]
    # between parts it still connects: the light goes from the second to the first
    s << PowerMeter("OPM-1") << Attenuator("VOA-1") << Laser("LD-2")
    assert far_end(s["OPM-1.inp"]) is s["VOA-1.p2"]
    assert far_end(s["VOA-1.p1"]) is s["LD-2.out"]


@pytest.mark.parametrize("other", [0.5, "LD-1", None, Laser, (Laser(), 0.5), Setup()])
def test_a_setup_takes_nothing_but_parts(other):
    s = Setup()
    with pytest.raises(TypeError, match="unsupported operand type.* <<: 'Setup' and"):
        s << other
    assert not len(s)


# ---- by name -------------------------------------------------------------------------
def test_ports_by_name():
    s = Setup()
    tagger, bs = s.add(PhotonCounter("TAGGER"), Coupler("BS-1"))
    assert [tagger[f"ch{k}"] for k in range(1, 5)] == [*tagger.ports.values()]
    assert s["BS-1.b1"] is s["BS-1"]["b1"] is bs.b1
    s["BS-1.b1"] >> 0.5 >> s["BS-1.a2"]
    assert far_end(bs.b1) is bs.a2
    with pytest.raises(
        KeyError, match="BS-1 has no port 'b3' \\(ports: a1, a2, b1, b2"
    ):
        s["BS-1.b3"]
    with pytest.raises(KeyError, match="no component named 'BS-2'"):
        s["BS-2.b1"]
    with pytest.raises(KeyError):
        s["BS-2"]
    with pytest.raises(TypeError, match="not iterable"):
        _, _ = tagger  # [] doesn't make it a sequence of ports


def test_what_is_on_the_bench():
    s, other = Setup(), Setup()
    laser, elsewhere = s.add(Laser("LD-1")), other.add(Laser("LD-1"))
    assert laser in s and laser.out in s and "LD-1" in s and "LD-1.out" in s
    assert elsewhere not in s and elsewhere.out not in s and Laser() not in s
    for name in ("LD-2", "LD-1.", "LD-1.in", "LD-2.out", "", None, 1):
        assert name not in s
    s.remove(laser)
    assert laser not in s and "LD-1" not in s
