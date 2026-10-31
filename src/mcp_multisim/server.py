"""MCP tools for NI Multisim 14.0. Runs in WSL and reaches Multisim through PowerShell workers."""

import shutil
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from . import analysis, builder, circuit, codec, parts, scope, windows

PROBE_TEMPLATE = parts.SKELETON
SIM_WAIT_SECONDS = 180.0

mcp = MCPServer(
    "multisim",
    instructions=(
        "Drives NI Multisim 14.0 on this machine. Source circuits are never edited: prepare_copy writes copies. "
        "API simulation needs probes, so call prepare_copy with probes before simulate."
    ),
)


def _output_dir(path: str) -> Path:
    folder = windows.to_wsl(path)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _open_copy(session: windows.ComSession, source: Path, run: Path) -> Path:
    local = run / source.name
    shutil.copyfile(source, local)
    local.chmod(0o666)
    session.call("open", path=windows.to_windows(local), timeout=120)
    return local


@mcp.tool()
def status() -> dict:
    """Check that Multisim can be started, and list any Multisim already open on this machine."""
    result = {"multisim_open_pids": windows.multisim_pids(), "com": None, "probe_template": PROBE_TEMPLATE.exists()}
    result["com"] = windows.hidden_instance_ok()
    return result


@mcp.tool()
def inspect_circuit(circuit_path: str) -> dict:
    """List a .ms14 file's parts, values, probes, instruments and nets. Reads the file; Multisim is not started."""
    return circuit.summarize(codec.read_xml(windows.ensure_file(circuit_path))).to_dict()


@mcp.tool()
def prepare_copy(circuit_path: str, out_dir: str, name: str, values: dict[str, str] | None = None, probes: dict[str, str] | None = None) -> dict:
    """Write copies of a circuit with changed values and optional voltage probes; the source is never changed.

    values maps a part reference to a new value, like {"VDC4": "3.5", "R1": "4.7k"}. AC and clock sources take named
    settings, like {"V1.amplitude": "5", "V1.frequency": "1k"}.
    probes maps a new probe name to a net name from inspect_circuit, like {"TRI": "6"}.
    Returns `circuit`, with only the values changed, for figures and scope capture, and `probed`, with probes, for simulate.
    """
    source = windows.ensure_file(circuit_path)
    folder = _output_dir(out_dir)
    xml = codec.read_xml(source)
    for ref, value in (values or {}).items():
        xml = circuit.set_value(xml, ref, value)
    clean = folder / f"{name}.ms14"
    if clean.resolve() == source.resolve():
        raise circuit.CircuitError("The copy would overwrite the source circuit; choose another name or folder")
    codec.write_xml(clean, xml)
    result = {"circuit": str(clean), "probed": None}
    if probes:
        probed = folder / f"{name}_probed.ms14"
        codec.write_xml(probed, circuit.add_probes(xml, codec.read_xml(PROBE_TEMPLATE), probes))
        result["probed"] = str(probed)
    return result


@mcp.tool()
def export_schematic(circuit_path: str, png_path: str) -> dict:
    """Have Multisim draw a circuit to a PNG, and return its parts and netlist report."""
    source = windows.ensure_file(circuit_path)
    target = windows.to_wsl(png_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with windows.run_folder() as run, windows.ComSession() as session:
        _open_copy(session, source, run)
        local_png, local_net = run / "schematic.png", run / "netlist.txt"
        session.call("image", path=windows.to_windows(local_png))
        session.call("netlist", path=windows.to_windows(local_net))
        parts = session.call("components")["components"]
        shutil.copyfile(local_png, target)
        return {"png": str(target), "multisim_components": parts, "netlist_report": local_net.read_text(errors="replace")}


@mcp.tool()
def simulate(
    circuit_path: str,
    out_dir: str,
    analysis_type: str = "transient",
    sample_rate: float = 20000.0,
    samples: int = 8000,
    settle_fraction: float = 0.5,
    fstart: float = 10.0,
    fstop: float = 1e6,
    points: int = 10,
    sweep: str = "decade",
) -> dict:
    """Run a real Multisim analysis on a probed circuit, in a hidden instance that is closed afterwards.

    analysis_type is transient, ac or dc. Transient runs for samples/sample_rate seconds and measures max, min and
    frequency after settle_fraction of the run. ac sweeps fstart to fstop with `points` per decade or octave, or in total for linear.
    Waveforms are written as CSV to out_dir.
    """
    source = windows.ensure_file(circuit_path)
    folder = _output_dir(out_dir)
    sweeps = {"decade": 0, "octave": 1, "linear": 2}
    if analysis_type not in ("transient", "ac", "dc"):
        raise ValueError("analysis_type must be transient, ac or dc")
    if sweep not in sweeps:
        raise ValueError("sweep must be decade, octave or linear")
    with windows.run_folder() as run, windows.ComSession() as session:
        _open_copy(session, source, run)
        win_run = windows.to_windows(run)
        if analysis_type == "dc":
            return {"version": session.version, "values": session.call("dc", timeout=SIM_WAIT_SECONDS + 30, wait=SIM_WAIT_SECONDS)["values"]}
        if analysis_type == "transient":
            reply = session.call("transient", timeout=SIM_WAIT_SECONDS + 30, rate=sample_rate, samples=samples, dir=win_run, wait=SIM_WAIT_SECONDS)
        else:
            reply = session.call("ac", timeout=SIM_WAIT_SECONDS + 30, sweep=sweeps[sweep], points=points, fstart=fstart, fstop=fstop, dir=win_run, wait=SIM_WAIT_SECONDS)
        outputs = {}
        for item in reply["files"]:
            local = windows.to_wsl(item["csv"])
            target = folder / f"{source.stem}_{local.name}"
            shutil.copyfile(local, target)
            rows = analysis.read_csv(target)
            analysis.check_plausible(rows)
            entry = {"csv": str(target), "points": len(rows)}
            if analysis_type == "transient":
                entry["measured"] = analysis.measure(rows, settle_fraction)
            else:
                entry["bode"] = analysis.bode_points(rows)
            outputs[item["output"]] = entry
        return {"version": session.version, "outputs": outputs}


@mcp.tool()
def capture_scope(
    circuit_path: str,
    png_path: str,
    measures: list[str] | None = None,
    time_per_div: float | None = None,
    volts_per_div: dict[str, float] | None = None,
    acquire_seconds: float = 6.0,
) -> dict:
    """Save a real Tektronix screen with readouts. Opens a visible Multisim, so Multisim must be closed first.

    measures lists up to five readouts as source and type, like ["CH1 Max", "CH1 Freq"]; the default is
    CH1 Max, CH1 Min, CH1 Freq, CH2 Max, CH2 Min. time_per_div is in seconds, like 0.01. volts_per_div maps a
    channel to its scale, for CH1 and CH2 only, like {"CH1": 10}. The circuit needs a wired Tektronix scope but no probes.
    """
    return scope.capture(
        windows.ensure_file(circuit_path),
        windows.to_wsl(png_path),
        tuple(measures) if measures else scope.DEFAULT_MEASURES,
        time_per_div,
        volts_per_div,
        acquire_seconds,
    )


@mcp.tool()
def list_parts() -> dict:
    """List the parts build_circuit can place, with each part's pin names."""
    return parts.describe()


@mcp.tool()
def search_parts(query: str) -> list[dict]:
    """Find a part by name in Multisim's sample circuits, to pass to add_part. The first search takes about a minute."""
    return parts.search_samples(query)


@mcp.tool()
def add_part(circuit_path: str, ref: str, key: str, occurrence: int = 0) -> dict:
    """Add a part to the library by copying it from a circuit that contains it, like ("x.ms14", "U1", "LM358")."""
    return parts.add_part(circuit_path, ref, key, occurrence)


@mcp.tool()
def build_circuit(spec: dict, out_dir: str, name: str, probes: dict[str, str] | None = None) -> dict:
    """Generate a real Multisim schematic from parts and nets, then have Multisim verify and draw it.

    spec has:
    - parts: a list of {"ref": "R1", "part": "resistor", "value": "10k", "at": [x, y], "rotation": 0}. x,y is the
      top-left of the pin box, on a 9-unit grid, on an 800x600-unit sheet. rotation is 0, 90, 180 or 270. Use list_parts for names. AC and clock sources take
      "settings": {"amplitude": "5", "frequency": "1k"}.
    - nets: {"name": ["R1.2", "U1.IN-"]}, for nets of two or more pins.
    - supplies: {"0": {"pins": ["R2.1"]}} for ground, and {"VCC": {"volts": "12", "pins": ["U1.VS+"]}} for DC, with one connector
      per pin. Add "at": [x, y] to feed all the pins from one connector instead. DC supplies need a dc_reference part
      in the library (see add_part); otherwise place a dc_source part with "settings": {"voltage": "12"}.

    probes maps a probe name to a net name in spec, like {"OUT": "output"}.
    The tool fails if Multisim's own netlist does not match the spec.
    Returns `circuit` for figures and capture_scope, `probed` for simulate, and the drawn `png`.
    """
    folder = _output_dir(out_dir)
    xml, info = builder.build(spec, parts.blank_circuit(), parts.skeleton(), parts.load_library())
    clean = folder / f"{name}.ms14"
    codec.write_xml(clean, xml)
    drawn = export_schematic(str(clean), str(folder / f"{name}.png"))
    problems = builder.membership_differences(spec, drawn["netlist_report"])
    if problems:
        raise circuit.CircuitError("Multisim's netlist does not match the spec: " + "; ".join(problems))
    result = {"circuit": str(clean), "png": drawn["png"], "probed": None, "nets": info["nets"], "warnings": info["warnings"], "netlist_verified": True}
    if probes:
        unknown = set(probes.values()) - set(info["nets"])
        if unknown:
            raise circuit.CircuitError(f"Probes refer to nets that are not in the spec: {sorted(unknown)}")
        probed = folder / f"{name}_probed.ms14"
        codec.write_xml(probed, circuit.add_probes(xml, codec.read_xml(PROBE_TEMPLATE), {p: info["nets"][n] for p, n in probes.items()}))
        result["probed"] = str(probed)
    return result


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
