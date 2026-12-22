"""The bill of materials (phoq.bom): parts counted by class, product and specification,
the electrical connections, the room as environment, and the Markdown that the CLI,
the server and the lab's Export menu write."""

import datetime
import warnings
from pathlib import Path

import pytest

from phoq import (
    ArbitraryWaveformGenerator,
    Component,
    Fiber,
    Laser,
    Oscilloscope,
    Photodiode,
    Setup,
    SinglePhotonDetector,
    bill_of_materials,
)
from phoq.__main__ import main
from phoq.core import _ensure_registry
from phoq.loading import import_source

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "examples"
DAY = datetime.date(2026, 12, 9)


def link() -> Setup:
    return import_source(EXAMPLES / "modulated_link.py").setup


def by_part(bom) -> dict:
    return {line.part: line for line in bom.lines}


def test_every_phoq_part_says_what_its_bill_of_materials_lists():
    """Each class declares bom_params itself, naming its own parameters, so a new part
    can't reach a bill of materials with a blank specification by accident."""
    _ensure_registry()
    for name, cls in Component.registry.items():
        if not cls.__module__.startswith("phoq."):
            continue
        assert "bom_params" in vars(cls), name
        specs = cls.param_specs()
        assert set(cls.bom_params) <= set(specs), name
        assert set(cls.bom_if_set) <= set(cls.bom_params), name


def test_identical_parts_share_a_line_in_the_lights_order():
    bom = bill_of_materials(link(), date=DAY)
    parts = by_part(bom)
    assert parts["Fiber patch cord"].designators == ("FIB-1", "FIB-2", "FIB-3")
    assert parts["Fiber patch cord"].quantity == 3
    assert parts["Arbitrary waveform generator"].designators == ("FG-1", "FG-2")
    assert [line.part for line in bom.lines][:4] == [
        "Laser module",
        "Intensity modulator",
        "Fiber spool",
        "Fiber patch cord",
    ]
    assert bom.parts == 11 and len(bom.lines) == 8
    spool = dict(parts["Fiber spool"].spec)
    assert spool == {"Length": "10 km", "Splice loss": "0.2 dB", "Connectors": "FC/UPC"}


def test_the_room_is_environment_not_a_part():
    bom = bill_of_materials(link(), date=DAY)
    assert "Room temperature controller" not in by_part(bom)
    (sentence,) = bom.environment
    assert sentence.startswith("RTC-1, the room temperature controller")
    assert "MOD IN from FG-2 CH1" in sentence
    # the cable to MOD IN goes with the room, not with the parts
    assert all(
        "RTC-1" not in c.target and "RTC-1" not in c.source for c in bom.connections
    )


def test_electrical_connections_run_from_output_to_input():
    bom = bill_of_materials(link(), date=DAY)
    pairs = {(c.source, c.target) for c in bom.connections}
    assert pairs == {
        ("FG-1 CH1 out", "IM-1 RF drive in"),
        ("FG-1 CH2 out", "OSC-1 CH2 input"),
        ("PD-1 BNC out", "OSC-1 CH1 input"),
        ("PSU-1 CH1 out", "IM-1 DC bias in"),
    }


def test_specs_leave_out_what_the_settings_dont_use_and_ideal_defaults():
    cw = dict(Laser(mode="cw").bom_spec())
    pulsed = dict(Laser(mode="pulsed").bom_spec())
    assert "Pulse width (FWHM)" not in cw and pulsed["Pulse width (FWHM)"] == "5 ns"
    assert "Excess RIN" not in cw
    assert dict(Laser(mode="cw", rin_db_hz=-150).bom_spec())["Excess RIN"] == (
        "-150 dBc/Hz"
    )
    assert "ADC resolution (bits)" not in dict(Oscilloscope().bom_spec())
    assert dict(Oscilloscope(adc_bits=8).bom_spec())["ADC resolution (bits)"] == "8"
    assert ArbitraryWaveformGenerator().bom_spec() == []
    assert dict(ArbitraryWaveformGenerator(rise_time=50e-12).bom_spec()) == {
        "Rise time (10–90 %)": "50 ps"
    }


def test_connectors_are_always_listed_and_a_cords_ends_in_either_order():
    """The inspector hides connectors; an APC end against a UPC one is the column a
    fiber bench needs most."""
    assert dict(Photodiode(connector="FC/APC").bom_spec())["Connectors"] == "FC/APC"
    one = Fiber(connector_a="FC/APC").bom_spec()
    other = Fiber(connector_b="FC/APC").bom_spec()
    assert one == other == [("Length", "1 m"), ("Connectors", "FC/APC–FC/UPC")]
    assert dict(Fiber(length=0.5).bom_spec())["Length"] == "0.5 m"


def test_paired_values_read_as_a_datasheet_quotes_them():
    plain = dict(Photodiode().bom_spec())
    assert "Responsivity" not in plain and "Reference wavelength λ_ref" not in plain
    quoted = dict(Photodiode(ref_responsivity=0.9).bom_spec())
    assert quoted["Responsivity"] == "0.9 A/W at 1550 nm"
    assert dict(SinglePhotonDetector().bom_spec())["Detection efficiency"] == "25 %"


def test_a_preset_part_names_its_product_and_its_datasheet():
    s = Setup("preset")
    s.add(Photodiode("PD-1", preset="thorlabs/det08cfc"))
    s.add(Photodiode("PD-2", preset="thorlabs/det08cfc"))
    s.add(Photodiode("PD-3", preset="thorlabs/det08cfc", bandwidth=1e9))
    bom = bill_of_materials(s, date=DAY)
    lines = sorted(bom.lines, key=lambda line: line.quantity)
    edited, same = lines
    assert same.product == "Thorlabs DET08CFC" and same.designators == ("PD-1", "PD-2")
    assert edited.edited == ("Bandwidth (−3 dB)",)
    assert edited.product_text() == "Thorlabs DET08CFC, edited: Bandwidth (−3 dB)"
    (citation,) = bom.citations
    assert citation.preset == "thorlabs/det08cfc"
    assert "TTN020103-D02 Rev. F" in citation.source


def test_the_markdown_has_every_section():
    text = bill_of_materials(link(), date=DAY).to_markdown()
    assert text.startswith("# Bill of materials: Modulated link\n")
    assert "Generated by phoq" in text and "on 2026-12-09: 11 parts on 8 lines" in text
    for heading in ("## Parts", "## Electrical connections", "## Environment"):
        assert heading in text
    assert "## Not listed" in text and "Laptops and the network" in text
    row = next(r for r in text.splitlines() if "Fiber patch cord" in r)
    assert row.startswith("| 4 | 3 | Fiber patch cord |")
    assert row.endswith("| generic | FIB-1, FIB-2, FIB-3 |")


def test_cells_escape_what_markdown_or_github_would_read():
    from phoq.bom import _cell

    assert _cell("a|b") == "a\\|b"
    assert _cell("line\nbreak") == "line break"
    # a lone $ or a < before a letter would start math or a tag on GitHub
    assert _cell("$PI-010 <x") == "\\$PI-010 &lt;x"


def test_names_sort_by_their_numbers():
    s = Setup("cords")
    for n in (10, 2, 1):
        s.add(Fiber(f"FIB-{n}"))
    (line,) = bill_of_materials(s, date=DAY).lines
    assert line.designators == ("FIB-1", "FIB-2", "FIB-10")


def test_the_cli_writes_utf8_markdown(tmp_path, capsys):
    out = tmp_path / "bom.md"
    main(
        [
            "export",
            str(EXAMPLES / "modulated_link.py"),
            "--format",
            "bom",
            "-o",
            str(out),
        ]
    )
    text = out.read_text(encoding="utf-8")
    assert text.startswith("# Bill of materials: Modulated link")
    assert "50 Ω" in text and "Vπ: 4 V" in text
    main(["export", str(EXAMPLES / "modulated_link.py"), "--format", "bom"])
    assert "## Parts" in capsys.readouterr().out


def test_the_server_serves_the_bill_of_materials():
    from fastapi.testclient import TestClient

    from phoq.server import create_app

    with TestClient(create_app(link(), web_dir=None)) as client:
        r = client.get("/api/export/bom")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/markdown")
        assert r.text.startswith("# Bill of materials: Modulated link")


def _example_setups():
    out = sorted(p for p in EXAMPLES.glob("*.py"))
    out += sorted(p for p in EXAMPLES.iterdir() if (p / "__init__.py").exists())
    return out


@pytest.mark.parametrize("path", _example_setups(), ids=lambda p: p.name)
def test_every_example_has_a_bill_of_materials(path):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            setup = Setup.load(path)
        except ValueError as e:
            if "defines no Setup" in str(e):
                pytest.skip("a helper module, no setup")
            raise
    bom = bill_of_materials(setup, date=DAY)
    assert bom.parts == sum(1 for c in setup if not getattr(c, "is_room", False))
    assert "## Parts" in bom.to_markdown()
