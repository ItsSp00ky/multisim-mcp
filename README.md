# multisim-mcp

An [MCP](https://modelcontextprotocol.io) server that lets an AI agent drive NI Multisim 14: run real simulations,
generate real schematics, and capture real Tektronix scope screens. It was built to automate the simulation part of
university lab reports.

Unofficial, not affiliated with NI, and tested on one machine: Multisim 14.0 Education on Windows 11 through WSL2.
You need your own licensed copy of Multisim. Not to be confused with the separate
[yxy050208/multisim-mcp](https://github.com/yxy050208/multisim-mcp) project.

## Requirements

- Windows with WSL2, and Multisim 14.x in its default location. The newest installed version is used; set
  `MCP_MULTISIM_VERSION` (for example `14.0`) to choose another
- [`uv`](https://docs.astral.sh/uv/) inside WSL

No Windows Python is needed, which helps because Smart App Control blocks unsigned executables.

## Setup

```bash
git clone https://github.com/ItsSp00ky/multisim-mcp.git
cd multisim-mcp
uv sync
claude mcp add --scope user multisim -- uv run --project "$PWD" mcp-multisim
```

Then ask your agent to call `status`. Other MCP clients can launch the same `uv run` command over stdio.

## Tools

| Tool | Purpose | Multisim |
|---|---|---|
| `status` | Check the setup and list any Multisim already open | Hidden |
| `inspect_circuit` | Parts, values, probes and nets in a `.ms14` | Not started |
| `prepare_copy` | Copy a circuit with new values and added probes | Not started |
| `export_schematic` | Drawn PNG and Multisim's netlist report | Hidden |
| `simulate` | Transient, AC or DC analysis, with CSV and measurements | Hidden |
| `capture_scope` | Real Tektronix screen with readouts | **Visible** |
| `list_parts`, `search_parts`, `add_part` | Manage the parts library | Not started |
| `build_circuit` | Generate a schematic from parts and nets, verified by Multisim | Hidden |

Source circuits are never edited. Hidden instances run alongside any Multisim you have open. `capture_scope` needs
Multisim closed, because launching with a file joins any open window, so it stops instead of doing that.

## Generating a circuit

```json
{
  "parts": [
    {"ref": "V1", "part": "ac_source", "at": [180, 216], "settings": {"amplitude": "5", "frequency": "50"}},
    {"ref": "D1", "part": "diode", "at": [324, 162]},
    {"ref": "R1", "part": "resistor", "value": "1k", "rotation": 270, "at": [504, 216]}
  ],
  "nets": {"in": ["V1.1", "D1.A"], "out": ["D1.K", "R1.1"]},
  "supplies": {"0": {"pins": ["V1.2", "R1.2"]}}
}
```

Pass this to `build_circuit` with `probes: {"OUT": "out"}`. It returns the circuit, a probed copy for `simulate`, and a PNG
drawn by Multisim. It fails if Multisim's own netlist differs from the spec, and reports any fallback wiring in `warnings`,
so you can move parts and rebuild.

## Parts

Default parts come from the samples installed with Multisim: resistor, capacitor, diode (1N4001 type), 741, 2N2222A, 7474,
74LS386, DC, AC and clock sources, ground, and the Tektronix scope. Run `list_parts` for pin names.

To add a part, use `search_parts`, then `add_part`, or pass `add_part` any circuit of your own containing it. The samples
have no zener diode and no DC reference connector, so for those, place one in a circuit, save it, and add it. Register the
connector as `dc_reference` to use supplies with `volts`.

## How it works

- **Files:** `.ms14` is XML in 900 KB blocks compressed with PKWARE DCL. `codec.py` reads and writes it.
- **Hidden runs:** a 32-bit PowerShell worker drives Multisim's COM API. Results come only from probes.
- **Scope screens:** the hidden instance does not draw instruments. A second worker launches a normal Multisim and posts
  messages only to that process's windows: F5 to run, a double-click to open the scope, and panel clicks confirmed by watching
  the on-screen label change. Each capture uses `PrintWindow`, never the screen.
- **Generated circuits:** the COM API cannot place parts, so `builder.py` writes the file directly. Each part is a clone of
  a real placed part, which keeps its symbol and SPICE model.

## Limits

- Developed on 14.0, and used with 14.3. The 14.3 samples have no 74LS386, so add one with `add_part`.
- `capture_scope` needs an unlocked desktop, and works with the Tektronix scope only.
- Values can be set on R, C, L, DC reference connectors, and DC, AC and clock sources. Anything else keeps the values of
  the part it was copied from.
- `simulate` peaks can read about 1.5% low, whatever the sample rate, because probe data is interpolated between the
  simulator's own time steps. Frequencies are reliable. For levels, prefer scope readouts.
- Multi-section ICs use one section per reference.
- `capture_scope` can set the scale of CH1 and CH2 only.
- A node with no DC path when idle, such as an unloaded totem-pole output, floats. Its transient values are numerical
  drift, even above the supply, so add a load. Use realistic edges on clock sources too: ideal 1 ns edges can produce
  sub-microsecond spikes that a scope's Max readout picks up.
- Automatic layout has been reviewed on circuits up to about 30 parts.

## Tests

```bash
uv run pytest              # offline
uv run pytest -m live      # starts hidden Multisim instances
uv run pytest -m visible   # opens a visible Multisim; close yours first, and leave the PC alone for a minute
uv run pytest -m slow      # every NI sample through the file codec; takes minutes
```

Tests needing private circuits skip themselves; see `CLAUDE.md`.

## Data and licensing

The parts library in `~/.local/share/mcp_multisim` holds copies of source circuits and a blank circuit saved by Multisim. Keep
it, generated `.ms14` files and Multisim's screens out of public repositories, because they derive from NI's files. This
repository contains none of them.

This project reads an undocumented file format for interoperability. Check NI's license terms for your own use; they
may restrict reverse engineering.

Code is under the [MIT license](LICENSE). `routing.py` is vendored from
[multisim-mcp](https://github.com/yxy050208/multisim-mcp) under its MIT license, with the notice kept in the file. That project's
source also guided how models and designators are stored.
