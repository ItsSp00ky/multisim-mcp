import hashlib
import re

import pytest

from circuits import VCO
from mcp_multisim import analysis, circuit, codec, parts, windows

RLC = parts.SKELETON
needs_files = pytest.mark.skipif(not (VCO.exists() and RLC.exists()), reason="circuit files are not available")


def test_text_decoding_handles_ascii_and_unicode_forms():
    assert circuit.decode_text("&amp;ASC10k") == "10k"
    assert circuit.decode_text("&amp;UNI50k_uc03a9") == "50kΩ"


@pytest.mark.parametrize("text,number", [("4.7k", 4700.0), ("0.1u", 1e-7), ("3.5", 3.5), ("1meg", 1e6), ("2M", 2e6)])
def test_parse_value(text, number):
    assert circuit.parse_value(text) == pytest.approx(number)


def test_measure_finds_frequency_and_levels_after_settling():
    rows = [[i / 1000, (1.0 if int(i / 5) % 2 else -1.0) if i > 200 else 5.0] for i in range(1000)]
    m = analysis.measure(rows)
    assert m["max"] == 1.0 and m["min"] == -1.0
    assert m["frequency_hz"] == pytest.approx(100.0, rel=0.02)


def test_measure_reports_no_frequency_for_flat_signal():
    m = analysis.measure([[i / 100, 2.0] for i in range(100)])
    assert m["frequency_hz"] is None and m["peak_to_peak"] == 0


@pytest.mark.parametrize("rows", [[[0, 1.0], [1, -5e235]], [[0, 1.0], [1, float("nan")]], [[1, 1.0], [0, 1.0]]])
def test_impossible_data_is_refused(rows):
    with pytest.raises(ValueError):
        analysis.check_plausible(rows)


def test_bode_points_convert_to_db_and_degrees():
    p = analysis.bode_points([[100.0, 0.0, 10.0]])[0]
    assert p["magnitude_db"] == pytest.approx(20.0)
    assert p["phase_deg"] == pytest.approx(90.0)


@needs_files
def test_vco_summary_lists_parts_nets_and_scope():
    s = circuit.summarize(codec.read_xml(VCO))
    by_ref = {p.ref: p for p in s.parts}
    assert by_ref["R1"].value == "4.7k" and by_ref["C1"].value == "0.1u"
    assert by_ref["Q1"].name == "BC107BP" and by_ref["U1"].name == "741"
    assert by_ref["VDC4"].value == "7.5" and by_ref["VDC4"].kind == "supply"
    assert by_ref["XSC1"].kind == "instrument"
    assert s.probes == []
    assert {"Q1.E", "R8.1"} <= set(s.nets["3"])


@needs_files
def test_set_value_changes_only_the_named_part():
    xml = codec.read_xml(VCO)
    edited = circuit.set_value(xml, "VDC4", "3.5")
    before, after = circuit.summarize(xml), circuit.summarize(edited)
    changed = {p.ref for p, q in zip(before.parts, after.parts) if p.value != q.value}
    assert changed == {"VDC4"}
    assert {p.ref: p.value for p in after.parts}["VDC4"] == "3.5"


@needs_files
def test_set_value_updates_both_stores_in_files_with_doubles():
    edited = circuit.set_value(codec.read_xml(RLC), "R1", "20k")
    block = edited[edited.index('<CiComponent Class="CiComponent" LocalName="&amp;ASCR1"') :]
    params = block[: block.index("</CiaParamList>")]
    doubles = re.findall(r'Value="([^"]*)"', re.search(r"<doubles>(.*?)</doubles>", params, re.S).group(1))
    assert doubles[1] == "20000"
    assert "&amp;ASC20k" in params


@needs_files
@pytest.mark.parametrize("ref,value", [("NOPE", "1k"), ("R1", "1 kilo ohm"), ("Q1", "3")])
def test_bad_value_edits_are_rejected(ref, value):
    with pytest.raises(circuit.CircuitError):
        circuit.set_value(codec.read_xml(VCO), ref, value)


@needs_files
def test_probes_register_and_keep_parts_unchanged():
    xml = codec.read_xml(VCO)
    probed = circuit.add_probes(xml, codec.read_xml(RLC), {"TRI": "6", "SQ": "4"})
    assert circuit.summarize(probed).probes == ["SQ", "TRI"]
    assert [p.ref for p in circuit.summarize(probed).parts] == [p.ref for p in circuit.summarize(xml).parts]
    assert 'ShowInfo="0"' in probed
    tips = re.findall(r'<CIITProbeExtComponent [^>]*Transformer-M20="([^"]*)" Transformer-M21="([^"]*)"', probed)
    segments = circuit._segments(xml)
    for x, y in tips:
        point = (int(float(x)), int(float(y)))
        touching = {node for node, a, b in segments if circuit._touches(point, a, b)}
        assert len(touching) == 1


@needs_files
def test_probe_on_unknown_net_is_rejected():
    with pytest.raises(circuit.CircuitError):
        circuit.add_probes(codec.read_xml(VCO), codec.read_xml(RLC), {"X": "does-not-exist"})


@needs_files
def test_source_file_is_not_changed_by_reading():
    digest = hashlib.sha256(VCO.read_bytes()).hexdigest()
    circuit.summarize(codec.read_xml(VCO))
    assert hashlib.sha256(VCO.read_bytes()).hexdigest() == digest


@needs_files
def test_source_settings_are_addressed_by_name():
    edited = circuit.set_value(codec.read_xml(RLC), "V2.frequency", "1k")
    block = edited[edited.index('<CiComponent Class="CiComponent" LocalName="&amp;ASCV2"') :]
    params = re.findall(r'Value="&amp;ASC([^"]*)"', re.search(r"<parameters>(.*?)</parameters>", block, re.S).group(1))
    assert params[5] == "1k" and params[1] == "3"
    with pytest.raises(circuit.CircuitError, match="no setting"):
        circuit.set_value(codec.read_xml(RLC), "V2.colour", "1")


def _component(ref, family, name, parameters, extra="", strings=""):
    items = "".join(f'<Item Value="&amp;ASC{v}"/>' for v in parameters)
    doubles = "".join(f'<Item Value="{i}."/>' for i, _ in enumerate(parameters))
    return (
        f'<CiComponent Class="CiComponent" LocalName="&amp;ASC{ref}"><Item Value="&amp;ASC{family}"/><Item Value="&amp;ASC{name}"/>{extra}'
        f"<CiaParamList><doubles>{doubles}</doubles><strings>{strings}</strings><parameters>{items}</parameters></CiaParamList></CiComponent>"
    )


def test_rated_parts_report_their_value_and_can_be_set():
    xml = _component("R3", "RATED_VIRTUAL", "RESISTOR_RATED", ["0", "5", "0", "100k", "0", "0.25"])
    assert circuit.summarize(xml).parts[0].value == "100k"
    changed = circuit.set_value(xml, "R3", "4.7k")
    assert circuit.summarize(changed).parts[0].value == "4.7k"
    assert '<Item Value="4700"/>' in changed


def test_potentiometer_reports_wiper_and_refuses_a_new_value():
    xml = _component("R2", "RATED_VIRTUAL", "POTENTIOMETER_RATED", ["0", "Param", "0", "5", "0", "5", "0", "10k", "0", "1"], '<Item Value="&amp;ASC5000.000000;50.000000;"/>')
    part = circuit.summarize(xml).parts[0]
    assert part.value == "10k" and part.settings == {"wiper_percent": 50.0}
    with pytest.raises(circuit.CircuitError):
        circuit.set_value(xml, "R2", "100k")


def test_pwl_source_reports_its_data_file():
    strings = '<Item Value="&amp;ASCC:\\data\\ecg.txt"/>'
    xml = _component("V4", "SIGNAL_VOLTAGE_SOURCES", "PIECEWISE_LINEAR_VOLTAGE", ["0"] * 6, strings=strings)
    assert circuit.summarize(xml).parts[0].settings["file"] == "C:\\data\\ecg.txt"


def test_version_setting_wins_over_detection(monkeypatch):
    monkeypatch.setenv("MCP_MULTISIM_VERSION", "14.0")
    assert windows.suite_version() == "14.0" and "Suite 14.0" in windows.multisim_exe()


def test_newest_installed_version_is_detected(monkeypatch, tmp_path):
    monkeypatch.delenv("MCP_MULTISIM_VERSION", raising=False)
    for version in ("14.0", "14.3", "9.0"):
        (tmp_path / f"Circuit Design Suite {version}").mkdir()
        (tmp_path / f"Circuit Design Suite {version}" / "multisim.exe").touch()
    monkeypatch.setattr(windows, "SUITES", tmp_path)
    assert windows.suite_version() == "14.3"
