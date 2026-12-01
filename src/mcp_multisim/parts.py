"""The parts catalogue: which saved circuit and reference each part is cloned from.

Everything here stays on this machine. Source circuits are private copies; nothing NI-derived belongs in the repo.
"""

import json
import os
import re
import shutil
from pathlib import Path

from . import builder, circuit, codec, windows

HOME = Path(os.environ.get("MCP_MULTISIM_HOME", Path.home() / ".local/share/mcp_multisim"))
SAMPLES = Path(os.environ.get("MCP_MULTISIM_SAMPLES", f"/mnt/c/Users/Public/Documents/National Instruments/Circuit Design Suite {windows.suite_version()}/samples"))
SKELETON = SAMPLES / "LabVIEW Multisim API Toolkit/RLC Values/RLC Values.ms14"

# Default parts, from the sample circuits every Multisim install has: key: (sample, reference, which occurrence).
# A key ending @90 or @270 is the same part already drawn at that rotation, which keeps its labels upright.
PWM = "Mixed-signal/PulseWidthModulator.ms14"
SEED = {
    "resistor": (PWM, "R1", 0),
    "resistor@270": (PWM, "R7", 0),
    "capacitor": ("Analog/ClassBPushPullAmp.ms14", "C1", 0),
    "capacitor@270": (PWM, "C1", 0),
    "diode": ("Analog/ClassBPushPullAmp.ms14", "D1", 0),
    "741": ("Analyses/AC Sweep - Bandpass Filter.ms14", "U1", 0),
    "2N2222A": ("Analog/ColpittsOscillator.ms14", "Q1", 0),
    "7474": ("QuizShowProject/quizshow.ms14", "U1", 0),
    "74LS386": ("Educational Sample Circuits/Digital Circuits/Blocks/FULLADDR.ms14", "U1", 0),
    "ground": (PWM, "0", 0),
    "dc_source": ("LabVIEW Multisim API Toolkit/RLC Values/RLC Values.ms14", "V1", 0),
    "ac_source": ("LabVIEW Multisim API Toolkit/RLC Values/RLC Values.ms14", "V2", 0),
    "clock": ("Analyses/Transient - Frequency Divider.ms14", "V2", 0),
    "tektronix": (PWM, "XSC1", 0),
}

# Where 14.3 moved a sample. It has no sample with a 74LS386; register one with add_part.
SEED_14_3 = {"7474": ("QuizShowProject/QuizShowVariants.ms14", "U1", 0)}


def _catalogue_path() -> Path:
    return HOME / "catalogue.json"


def load_catalogue() -> dict:
    """The saved catalogue, plus any default part it lacks. Parts already registered are never replaced."""
    path = _catalogue_path()
    catalogue = json.loads(path.read_text()) if path.exists() else {}
    added = False
    for key, entry in SEED.items():
        sample, ref, occurrence = next((e for e in (entry, SEED_14_3.get(key)) if e and (SAMPLES / e[0]).exists()), entry)
        source = SAMPLES / sample
        if key not in catalogue and source.exists():
            catalogue[key] = {"source": _keep_copy(source), "ref": ref, "occurrence": occurrence}
            added = True
    if added:
        save_catalogue(catalogue)
    return catalogue


def save_catalogue(catalogue: dict) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    _catalogue_path().write_text(json.dumps(catalogue, indent=1, sort_keys=True))


def _keep_copy(source: Path) -> str:
    """Keep a private copy, so parts still work if the original circuit is moved or edited."""
    folder = HOME / "sources"
    folder.mkdir(parents=True, exist_ok=True)
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(source))[-80:] + ".ms14"
    target = folder / slug
    if not target.exists():
        shutil.copyfile(source, target)
        target.chmod(0o644)
    return str(target)


def add_part(circuit_path: str | Path, ref: str, key: str, occurrence: int = 0) -> dict:
    """Register a part from any circuit, after checking that its geometry can be read."""
    source = windows.ensure_file(circuit_path)
    template = builder.harvest(codec.read_xml(source), ref, key, occurrence)
    catalogue = load_catalogue()
    catalogue[key] = {"source": _keep_copy(source), "ref": ref, "occurrence": occurrence}
    save_catalogue(catalogue)
    return {"key": key, "pins": sorted(n for n, p in template.pins.items() if not p.get("hidden")), "has_model": bool(template.models)}


def load_library() -> dict[str, builder.PartTemplate]:
    library, cache = {}, {}
    for key, entry in load_catalogue().items():
        xml = cache.setdefault(entry["source"], codec.read_xml(entry["source"]))
        library[key] = builder.harvest(xml, entry["ref"], key, entry.get("occurrence", 0))
    return library


def describe() -> dict:
    return {key: {"pins": sorted(n for n, p in t.pins.items() if not p.get("hidden")), "has_model": bool(t.models)} for key, t in load_library().items()}


def search_samples(query: str) -> list[dict]:
    """Find a part by name in Multisim's sample circuits, from an index built on first use."""
    index_path = HOME / "sample_index.json"
    if index_path.exists():
        index = json.loads(index_path.read_text())
    else:
        index = []
        for path in sorted(SAMPLES.rglob("*.ms14")):
            if path.stat().st_size > 400_000:
                continue
            try:
                summary = circuit.summarize(codec.read_xml(path))
            except Exception:
                continue
            for part in summary.parts:
                if part.kind in ("device", "passive", "supply", "instrument"):
                    index.append({"file": str(path), "ref": part.ref, "family": part.family, "name": part.name})
        HOME.mkdir(parents=True, exist_ok=True)
        index_path.write_text(json.dumps(index))
    q = query.lower()
    seen, found = set(), []
    for row in index:
        if q in row["name"].lower() or q in row["family"].lower():
            mark = (row["family"], row["name"])
            if mark not in seen:
                seen.add(mark)
                found.append(row)
    return found[:40]


def blank_circuit() -> str:
    """A truly empty circuit saved by Multisim itself, kept as the base for generated circuits."""
    path = HOME / "blank.ms14"
    if not path.exists():
        HOME.mkdir(parents=True, exist_ok=True)
        with windows.run_folder() as run, windows.ComSession() as session:
            local = run / "blank.ms14"
            session.call("new_file")
            session.call("save_as", path=windows.to_windows(local))
            shutil.copyfile(local, path)
    return codec.read_xml(path)


def skeleton() -> builder.Skeleton:
    return builder.Skeleton.from_circuit(codec.read_xml(SKELETON))
