# multisim-mcp

MCP server that drives NI Multisim 14.0 from WSL. See `README.md` for the tools and spec format.

## Commands

```bash
uv sync
uv run pytest              # offline; safe anywhere
uv run pytest -m live      # starts hidden Multisim instances
uv run pytest -m visible   # opens a visible Multisim; Multisim must be closed
uv run pytest -m slow      # every NI sample through the codec; about 3 minutes
```

Some tests need private circuits (`VCO.ms14`, `EGS.ms14`, `Design1.ms14`) in `$MCP_MULTISIM_TEST_CIRCUITS`, by default
`~/.local/share/mcp_multisim/test_circuits`. They skip when those are absent.

## Layout

- `src/mcp_multisim/server.py`: the MCP tools.
- `codec.py`: `.ms14` container, which is XML in PKWARE DCL blocks.
- `circuit.py`: read and edit circuit XML (values, probes).
- `builder.py`, `routing.py`: generate circuits. `routing.py` is vendored; keep its license header.
- `parts.py`: parts catalogue and default parts.
- `scope.py`: Tektronix capture through a visible instance.
- `windows.py`, `workers/*.ps1`: PowerShell workers, driven by JSON lines over stdio.

## Rules that must hold

- **Never launch `multisim.exe` with a file argument while any Multisim is open.** The file joins that window. Check
  `windows.multisim_pids()` first and refuse.
- **Never touch a process this project did not start.** Identify workers' Multisim by parent process id, and post
  window messages only to recorded process ids.
- **Never edit a source circuit.** Work on copies, in a run folder on the Windows side.
- **Capture with `PrintWindow` only.** Copying from the screen can record the user's desktop.
- **Never commit NI-derived data or real circuits:** no `.ms14`, circuit XML, parts data, or Multisim screenshots.
- A generated circuit is valid only if `ReportNetlist` matches the spec. Do not weaken that check.

## Things that will bite you

- The COM server is 32-bit and in-process, so the COM worker must use `SysWOW64` PowerShell.
- Smart App Control can block unsigned Windows executables, including uv's Python. Keep Python in WSL, and use only
  signed Windows hosts.
- The execution policy may be `Restricted`, so workers run through `-EncodedCommand`, limited to about 32,000 characters.
  Check `encoded_command`'s limit when a worker grows. Add-Type treats a method named `Main` as a build failure.
- The hidden automation instance does not draw instruments, and `PrintWindow` on its windows hangs.
- API simulation needs probes. A probe connects through its tip touching a wire, so the tip must not sit on a crossing.
- Edit circuit XML as text. Attribute values hold literal newlines that an XML round trip would normalise.
- `ChildWindowFromPointEx`-targeted posted clicks are sometimes dropped, so confirm each scope press by watching its label.
- `simulate` peaks can read about 1.5% low, at any sample rate, because data is interpolated between simulator steps.
- `GetOutputData` returns a few rows past the request, holding junk such as `-5e+235`. Keep only the requested samples.
  `analysis.check_plausible` is the backstop; do not remove it.
- Multisim's output for an unloaded floating node is numerical drift, and ideal 1 ns clock edges cause narrow spikes.
  If a reading looks impossible, investigate it before reporting it, and compare the scope with `simulate`.
- In the scope settings, CH1's scale is field 15 and CH2's is field 17, each followed by its position in volts.
- `Disconnect` returns before Multisim exits, so wait for the process to go before starting another session.
