import pytest

from circuits import VCO
from mcp_multisim import builder, circuit, parts

needs_files = pytest.mark.skipif(not VCO.exists(), reason="private test circuits are not available")
SPEC = {
    "parts": [
        {"ref": "R1", "part": "resistor", "value": "1k", "at": [270, 180]},
        {"ref": "R2", "part": "resistor", "value": "3k", "at": [432, 180]},
    ],
    "nets": {"mid": ["R1.2", "R2.1"]},
    "supplies": {"0": {"pins": ["R2.2"]}, "VIN": {"volts": "8", "pins": ["R1.1"]}},
}


def test_report_parsing_drops_connectors_and_section_letters():
    report = """Net   Sheet   Component   Pin
-----
0     d       Ground      1
0     d       R2          2
1     d       U1A         1OUT
1     d       R1          2
VDC1  d       VDC1        VDC1
VDC1  d       R1          1
"""
    assert set(builder.report_membership(report)) == {frozenset({("R2", "2")}), frozenset({("U1", "1OUT"), ("R1", "2")}), frozenset({("R1", "1")})}


def test_membership_differences_reports_a_miswired_pin():
    report = "0 d R2 2\n1 d R1 1\n1 d R2 1\nVDC1 d R1 2\n"
    problems = builder.membership_differences(SPEC, report)
    assert any("missing" in p for p in problems) and any("unexpected" in p for p in problems)


def test_membership_differences_accepts_a_match():
    report = "0 d Ground 1\n0 d R2 2\n1 d R1 2\n1 d R2 1\nVDC1 d VDC1 VDC1\nVDC1 d R1 1\n"
    assert builder.membership_differences(SPEC, report) == []


def _blank():
    return parts.blank_circuit()


@needs_files
def test_unknown_part_and_bad_pin_are_rejected():
    with pytest.raises(circuit.CircuitError, match="Unknown part"):
        builder.build({"parts": [{"ref": "X1", "part": "flux_capacitor"}]}, _blank(), parts.skeleton(), parts.load_library())
    with pytest.raises(circuit.CircuitError, match="has pins"):
        builder.build({**SPEC, "nets": {"mid": ["R1.9", "R2.1"]}}, _blank(), parts.skeleton(), parts.load_library())


@needs_files
def test_pin_on_two_nets_is_rejected():
    with pytest.raises(circuit.CircuitError, match="more than one net"):
        builder.build({**SPEC, "supplies": {"0": {"pins": ["R2.1"]}, "VIN": {"volts": "8", "pins": ["R1.1"]}}}, _blank(), parts.skeleton(), parts.load_library())


@needs_files
def test_two_supplies_get_separate_identifiers():
    spec = {**SPEC, "supplies": {"VA": {"volts": "5", "pins": ["R1.1"]}, "VB": {"volts": "-5", "pins": ["R2.2"]}}}
    xml, _ = builder.build(spec, _blank(), parts.skeleton(), parts.load_library())
    summary = circuit.summarize(xml)
    values = {p.ref: p.value for p in summary.parts if p.kind == "supply"}
    assert values == {"VDC1": "5", "VDC2": "-5"}
    assert "R1.1" in summary.nets["VDC1"] and "R2.2" in summary.nets["VDC2"]


@needs_files
def test_every_id_in_a_generated_file_is_unique():
    import re

    xml, _ = builder.build(SPEC, _blank(), parts.skeleton(), parts.load_library())
    defined = re.findall(r'<Item (?:ID|CiID)="(\d+)" Class="\w+">', xml)
    assert len(defined) == len(set(defined))


@pytest.mark.skipif(not parts.SKELETON.exists(), reason="Multisim samples are not installed")
def test_default_parts_load_from_the_samples_and_keep_existing_entries(tmp_path, monkeypatch):
    monkeypatch.setattr(parts, "HOME", tmp_path)
    parts.save_catalogue({"resistor": {"source": str(parts.SKELETON), "ref": "R2", "occurrence": 0}})
    library = parts.load_library()
    expected = {k for k, e in parts.SEED.items() if (parts.SAMPLES / e[0]).exists()} | set(parts.SEED_14_3)
    assert expected <= set(library)
    assert parts.load_catalogue()["resistor"]["ref"] == "R2"
    assert {"IN+", "IN-", "OUT"} <= set(library["741"].pins)
    assert {"1D", "1CLK", "1Q"} <= set(library["7474"].pins)
    assert library["tektronix"].instrument


def test_missing_dc_reference_gives_a_useful_error():
    skeleton = builder.Skeleton("", "", "", "", "", (0, 0))
    base = '<Item CiID="1" Class="CiCircuit"></Item><DesignSheet Title="&amp;ASCt">'
    with pytest.raises(circuit.CircuitError, match="dc_source"):
        builder.build({"parts": [], "supplies": {"VCC": {"volts": "5", "pins": []}}}, base, skeleton, {})
