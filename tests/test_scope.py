import pytest
from PIL import Image

from circuits import VCO
from mcp_multisim import codec, scope, server, windows

needs_vco = pytest.mark.skipif(not VCO.exists(), reason="VCO.ms14 is not available")


@pytest.mark.parametrize("text,clicks", [("CH1 None", (0, 0)), ("CH1 Freq", (0, 1)), ("CH1 Max", (0, 7)), ("CH2 Min", (1, 6))])
def test_parse_measure_counts_clicks(text, clicks):
    assert scope.parse_measure(text) == clicks


@pytest.mark.parametrize("text", ["CH9 Max", "CH1 Biggest", "Max"])
def test_parse_measure_rejects_bad_input(text):
    with pytest.raises(ValueError):
        scope.parse_measure(text)


def test_find_symbol_locates_fill_colour(tmp_path):
    image = Image.new("RGB", (1000, 700), "white")
    image.paste(scope.SYMBOL_FILL, (600, 200, 660, 240))
    image.paste(scope.SYMBOL_FILL, (10, 10, 100, 60))
    path = tmp_path / "view.png"
    image.save(path)
    assert scope.find_symbol(path) == (629, 219)


def test_find_symbol_reports_a_missing_scope(tmp_path):
    path = tmp_path / "view.png"
    Image.new("RGB", (1000, 700), "white").save(path)
    with pytest.raises(windows.MultisimError, match="not visible"):
        scope.find_symbol(path)


@needs_vco
def test_apply_settings_changes_only_the_requested_fields():
    xml = codec.read_xml(VCO)
    edited = scope.apply_settings(xml, 0.01, {"CH2": 5})
    assert "[]]_0.01[]]_0[]]_10[]]_20[]]_5[]]_-10[]]_" in edited
    assert scope.apply_settings(xml, None, None) == xml
    with pytest.raises(ValueError, match="CH3"):
        scope.apply_settings(xml, None, {"CH3": 5})


def test_capture_refuses_when_multisim_is_open(monkeypatch, tmp_path):
    monkeypatch.setattr(windows, "multisim_pids", lambda: [4242])
    with pytest.raises(windows.MultisimError, match="Close Multisim"):
        scope.capture(VCO, tmp_path / "x.png")


@needs_vco
@pytest.mark.visible
def test_capture_saves_a_full_scope_window(tmp_path):
    made = server.prepare_copy(str(VCO), str(tmp_path), "vco", {"VDC4": "3.5"})
    out = server.capture_scope(made["circuit"], str(tmp_path / "scope.png"), time_per_div=0.01)
    image = Image.open(out["png"])
    assert image.size[0] > 700 and image.size[1] > 300
    assert len(set(image.convert("RGB").crop((30, 90, 260, 280)).get_flattened_data())) > 5
    assert windows.multisim_pids() == []
