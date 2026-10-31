"""Checks that start a hidden Multisim. Run with: uv run pytest -m live"""

import hashlib
import re
from pathlib import Path

import pytest

from circuits import DESIGN1, EGS, VCO
from mcp_multisim import circuit, codec, parts, server, windows

pytestmark = pytest.mark.live
needs_private = pytest.mark.skipif(not VCO.exists(), reason="private test circuits are not available")
# Readings from the user's own screenshots of this circuit.
PHOTOS = {"3.5": dict(freq=122, tri_max=7.76, tri_min=0.234, sq=11.1), "7.5": dict(freq=259, tri_max=7.81, tri_min=0.173, sq=11.1)}


@needs_private
def test_inspect_agrees_with_multisim(tmp_path):
    for path in (VCO, EGS, DESIGN1):
        ours = circuit.summarize(codec.read_xml(path))
        out = server.export_schematic(str(path), str(tmp_path / f"{path.stem}.png"))
        listed = {p.ref for p in ours.parts if p.kind in ("passive", "device")}
        multisim = {re.sub(r"[A-Z]$", "", r) if re.match(r"^U\d+[A-Z]$", r) else r for r in out["multisim_components"]}
        multisim -= {p.ref for p in ours.parts if p.kind == "supply"}
        assert multisim == listed, path.name
        assert Path(out["png"]).stat().st_size > 1000


@needs_private
def test_vco_copy_matches_the_photos(tmp_path):
    digest = hashlib.sha256(VCO.read_bytes()).hexdigest()
    for volts, want in PHOTOS.items():
        made = server.prepare_copy(str(VCO), str(tmp_path), f"vco_{volts.replace('.', 'p')}", {"VDC4": volts}, {"TRI": "6", "SQ": "4"})
        got = server.simulate(made["probed"], str(tmp_path))["outputs"]
        tri, sq = got["V(TRI)"]["measured"], got["V(SQ)"]["measured"]
        assert tri["frequency_hz"] == pytest.approx(want["freq"], rel=0.02), volts
        assert sq["frequency_hz"] == pytest.approx(want["freq"], rel=0.02), volts
        assert tri["max"] == pytest.approx(want["tri_max"], abs=0.1), volts
        assert tri["min"] == pytest.approx(want["tri_min"], abs=0.1), volts
        assert sq["max"] == pytest.approx(want["sq"], abs=0.1), volts
        assert sq["min"] == pytest.approx(-want["sq"], abs=0.1), volts
    assert hashlib.sha256(VCO.read_bytes()).hexdigest() == digest


def test_analyses_on_ni_sample(tmp_path):
    sample = server.PROBE_TEMPLATE
    ac = server.simulate(str(sample), str(tmp_path), analysis_type="ac", points=10)["outputs"]["V(OutProbe)"]
    assert ac["points"] == 51 and ac["bode"][0]["frequency_hz"] == pytest.approx(10)
    dc = server.simulate(str(sample), str(tmp_path), analysis_type="dc")["values"]
    assert "V(OutProbe)" in dc


def test_circuit_without_probes_gets_a_clear_error(tmp_path):
    made = server.build_circuit(
        {"parts": [{"ref": "R1", "part": "resistor", "value": "1k", "at": [270, 180]}, {"ref": "R2", "part": "resistor", "value": "1k", "at": [432, 180]}], "nets": {"a": ["R1.2", "R2.1"]}, "supplies": {"0": {"pins": ["R1.1", "R2.2"]}}},
        str(tmp_path),
        "noprobes",
    )
    with pytest.raises(windows.MultisimError, match="no voltage probes"):
        server.simulate(made["circuit"], str(tmp_path))


def test_no_hidden_instance_is_left_behind(tmp_path):
    before = set(windows.multisim_pids())
    server.export_schematic(str(server.PROBE_TEMPLATE), str(tmp_path / "x.png"))
    assert set(windows.multisim_pids()) == before


def vco_spec(volts="3.5"):
    xml = codec.read_xml(VCO)
    values = {p.ref: p.value for p in circuit.summarize(xml).parts}
    from mcp_multisim import builder

    def at(ref):
        box = builder.harvest(xml, ref).box
        return [box[0], box[1]]

    def turn(ref):
        t = builder.harvest(xml, ref)
        if abs(t.box[0] - t.box[2]) >= 1:
            return 0
        return 90 if t.pins["2"]["y"] < t.pins["1"]["y"] else 270

    parts = [{"ref": r, "part": "resistor", "rotation": turn(r), "value": values[r], "at": at(r)} for r in ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8")]
    parts += [{"ref": "C1", "part": "capacitor", "value": "0.1u", "at": at("C1")}, {"ref": "U1", "part": "741", "at": at("U1")}, {"ref": "U2", "part": "741", "at": at("U2")}]
    parts += [{"ref": "Q1", "part": "BC107BP", "at": at("Q1")}, {"ref": "XSC1", "part": "tektronix", "at": at("XSC1")}]
    return {
        "parts": parts,
        "nets": {
            "a": ["R1.2", "R2.2", "U1.IN+"],
            "b": ["C1.1", "R3.2", "R8.2", "U1.IN-"],
            "c": ["Q1.E", "R8.1"],
            "sq": ["R6.2", "R7.2", "U2.OUT", "XSC1.2"],
            "tri": ["C1.2", "U1.OUT", "U2.IN-", "XSC1.1"],
            "d": ["Q1.B", "R7.1"],
            "e": ["R4.2", "R5.1", "R6.1", "U2.IN+"],
        },
        "supplies": {
            "0": {"pins": ["Q1.C", "R1.1", "R5.2", "XSC1.7"]},
            "VEE": {"volts": "-12", "pins": ["U1.VS-", "U2.VS-"]},
            "VCC": {"volts": "12", "pins": ["R4.1", "U1.VS+", "U2.VS+"]},
            "VIN": {"volts": volts, "pins": ["R2.1", "R3.1"], "at": [108, 234]},
        },
    }


@needs_private
def test_generated_vco_matches_the_original_and_the_photos(tmp_path):
    from mcp_multisim import builder

    original = server.export_schematic(str(VCO), str(tmp_path / "original.png"))["netlist_report"]
    for volts, want in PHOTOS.items():
        made = server.build_circuit(vco_spec(volts), str(tmp_path), f"gen_{volts.replace('.', 'p')}", {"TRI": "tri", "SQ": "sq"})
        assert made["netlist_verified"] and not made["warnings"]
        drawn = server.export_schematic(made["circuit"], str(tmp_path / "again.png"))["netlist_report"]
        assert set(builder.report_membership(drawn)) == set(builder.report_membership(original))
        got = server.simulate(made["probed"], str(tmp_path))["outputs"]
        tri, sq = got["V(TRI)"]["measured"], got["V(SQ)"]["measured"]
        assert tri["frequency_hz"] == pytest.approx(want["freq"], rel=0.02), volts
        assert tri["max"] == pytest.approx(want["tri_max"], abs=0.1), volts
        assert tri["min"] == pytest.approx(want["tri_min"], abs=0.1), volts
        assert sq["max"] == pytest.approx(want["sq"], abs=0.1), volts
        assert sq["min"] == pytest.approx(-want["sq"], abs=0.1), volts


@needs_private
def test_miswired_spec_fails_verification_by_multisim(tmp_path, monkeypatch):
    from mcp_multisim import builder

    spec = vco_spec()
    monkeypatch.setattr(builder, "expected_membership", lambda s: [frozenset({("R1", "2"), ("R9", "1")})])
    with pytest.raises(circuit.CircuitError, match="does not match"):
        server.build_circuit(spec, str(tmp_path), "bad")


def test_generated_digital_circuit_divides_the_clock(tmp_path):
    spec = {
        "parts": [{"ref": "V1", "part": "clock", "at": [126, 180]}, {"ref": "U1", "part": "7474", "at": [300, 144]}],
        "nets": {"clk": ["V1.1", "U1.1CLK"], "fb": ["U1.1D", "U1.~1Q"]},
        "supplies": {"0": {"pins": ["V1.2"]}, "VHI": {"volts": "5", "pins": ["U1.~1PR", "U1.~1CLR"]}},
    }
    made = server.build_circuit(spec, str(tmp_path), "div2", {"NQ": "fb", "CK": "clk"})
    got = server.simulate(made["probed"], str(tmp_path), sample_rate=1e6, samples=2000, settle_fraction=0.2)["outputs"]
    assert got["V(CK)"]["measured"]["frequency_hz"] == pytest.approx(10000, rel=0.01)
    assert got["V(NQ)"]["measured"]["frequency_hz"] == pytest.approx(5000, rel=0.01)


@needs_private
def test_two_generated_supplies_stay_separate(tmp_path):
    spec = {
        "parts": [{"ref": "R1", "part": "resistor", "value": "1k", "at": [270, 180]}, {"ref": "R2", "part": "resistor", "value": "1k", "at": [432, 180]}],
        "nets": {"mid": ["R1.2", "R2.1"]},
        "supplies": {"VA": {"volts": "9", "pins": ["R1.1"]}, "VB": {"volts": "-3", "pins": ["R2.2"]}},
    }
    made = server.build_circuit(spec, str(tmp_path), "two", {"MID": "mid"})
    values = server.simulate(made["probed"], str(tmp_path), analysis_type="dc")["values"]
    assert values["V(MID)"] == pytest.approx(3.0, abs=0.001)


def test_fresh_install_builds_a_rectifier_from_default_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(parts, "HOME", tmp_path / "home")
    spec = {
        "parts": [
            {"ref": "V1", "part": "ac_source", "at": [180, 216], "settings": {"amplitude": "5", "frequency": "50"}},
            {"ref": "D1", "part": "diode", "at": [324, 162]},
            {"ref": "R1", "part": "resistor", "value": "1k", "rotation": 270, "at": [504, 216]},
        ],
        "nets": {"in": ["V1.1", "D1.A"], "out": ["D1.K", "R1.1"]},
        "supplies": {"0": {"pins": ["V1.2", "R1.2"]}},
    }
    made = server.build_circuit(spec, str(tmp_path), "halfwave", {"VIN": "in", "VOUT": "out"})
    got = server.simulate(made["probed"], str(tmp_path), sample_rate=20000, samples=4000)["outputs"]
    assert got["V(VIN)"]["points"] == 4000 and got["V(VOUT)"]["points"] == 4000
    vin, vout = got["V(VIN)"]["measured"], got["V(VOUT)"]["measured"]
    # Probe peaks read about 1.5% low at any sample rate: the data is interpolated between the simulator's own steps.
    assert vin["max"] == pytest.approx(5, rel=0.02) and vin["frequency_hz"] == pytest.approx(50, rel=0.01)
    assert 4 < vout["max"] < 4.8 and abs(vout["min"]) < 0.05


def test_fresh_install_dc_source_setting_takes_effect(tmp_path, monkeypatch):
    monkeypatch.setattr(parts, "HOME", tmp_path / "home")
    spec = {
        "parts": [
            {"ref": "V1", "part": "dc_source", "at": [180, 216], "settings": {"voltage": "8"}},
            {"ref": "R1", "part": "resistor", "value": "1k", "at": [324, 162]},
            {"ref": "R2", "part": "resistor", "value": "3k", "rotation": 270, "at": [504, 216]},
        ],
        "nets": {"top": ["V1.1", "R1.1"], "mid": ["R1.2", "R2.1"]},
        "supplies": {"0": {"pins": ["V1.2", "R2.2"]}},
    }
    made = server.build_circuit(spec, str(tmp_path), "divider", {"MID": "mid"})
    assert server.simulate(made["probed"], str(tmp_path), analysis_type="dc")["values"]["V(MID)"] == pytest.approx(6.0, abs=0.001)
