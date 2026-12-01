"""Read and edit decoded Multisim circuit XML.

Edits work on the raw text rather than a parsed tree, because attribute values hold literal
newlines that an XML round trip would normalise.
"""

import html
import re
import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field

VALUE_RE = re.compile(r"^[-+]?\d+(\.\d+)?([eE][-+]?\d+)?\s*[A-Za-z]*$")
SUFFIX = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12}
VALUE_INDEX = {"RESISTOR": 1, "CAPACITOR": 1, "INDUCTOR": 1}
REFERENCE_VALUE_INDEX = 2
# Rated parts keep a tolerance and a rating in the same list, so their value sits further along.
RATED_VALUE_INDEX = {"RESISTOR_RATED": 3, "CAPACITOR_RATED": 3, "INDUCTOR_RATED": 3, "POTENTIOMETER_RATED": 7}
# Named settings on signal sources, addressed as V1.frequency.
SOURCE_PARAMETERS = {
    "DC_POWER": {"voltage": 1},
    "AC_VOLTAGE": {"amplitude": 1, "offset": 3, "frequency": 5},
    "CLOCK_VOLTAGE": {"frequency": 1, "duty": 3, "amplitude": 5, "rise": 7, "fall": 9},
}
ITEM_TAG = re.compile(r"<(/?)Item\b[^<>]*?(/?)>")


class CircuitError(ValueError):
    """The requested edit does not fit this circuit."""


def decode_text(value: str) -> str:
    """Turn a stored attribute such as &amp;ASC10k or &amp;UNI50k_uc103a9 into plain text."""
    text = html.unescape(value)
    if text.startswith(("&ASC", "&UNI")):
        text = text[4:]
    return re.sub(r"_uc([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)


def encode_text(value: str) -> str:
    return "&amp;ASC" + html.escape(value, quote=True)


def parse_value(text: str) -> float:
    """Convert 4.7k or 0.1u to a number."""
    m = re.match(r"^([-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*([A-Za-z]*)$", text.strip())
    if not m:
        raise CircuitError(f"Cannot read value {text!r}")
    unit = m.group(2)
    if unit[:3].lower() == "meg":
        return float(m.group(1)) * 1e6
    return float(m.group(1)) * SUFFIX.get(unit[:1], 1.0)


def item_block(text: str, open_tag: str, start: int = 0) -> tuple[int, int]:
    """Return the span of a balanced <Item ...> block that begins with open_tag."""
    begin = text.index(open_tag, start)
    depth = 0
    for m in ITEM_TAG.finditer(text, begin):
        if m.group(1):
            depth -= 1
        elif not m.group(2):
            depth += 1
        if depth == 0:
            return begin, m.end()
    raise CircuitError(f"Unbalanced block for {open_tag}")


@dataclass
class Part:
    ref: str
    kind: str
    family: str = ""
    name: str = ""
    value: str | None = None
    settings: dict = field(default_factory=dict)


@dataclass
class Summary:
    title: str
    saved_by: str
    schema: str
    parts: list[Part] = field(default_factory=list)
    probes: list[str] = field(default_factory=list)
    nets: dict[str, list[str]] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


def _component_blocks(xml: str):
    for m in re.finditer(r'<CiComponent Class="CiComponent" LocalName="([^"]*)"[^>]*>', xml):
        end = xml.index("</CiComponent>", m.end())
        yield decode_text(m.group(1)), m.start(), xml[m.end() : end]


def _param_list(block: str):
    m = re.search(r"<CiaParamList\b.*?</CiaParamList>", block, re.S)
    return m.group(0) if m else ""


def _parameters(params: str) -> list[str]:
    m = re.search(r"<parameters>(.*?)</parameters>", params, re.S)
    return [decode_text(v) for v in re.findall(r'Value="([^"]*)"', m.group(1))] if m else []


def _value_index(family: str, name: str) -> int | None:
    """Where a part keeps its value: R, C and L in slot 1, DC reference connectors such as V_REF4 in slot 2."""
    if family in VALUE_INDEX:
        return VALUE_INDEX[family]
    if name in RATED_VALUE_INDEX:
        return RATED_VALUE_INDEX[name]
    return REFERENCE_VALUE_INDEX if name.startswith("V_REF") else None


def _part(ref: str, block: str) -> Part:
    strings = [decode_text(v) for v in re.findall(r'<Item Value="([^"]*)"/>', re.sub(r"<CiaParamList\b.*?</CiaParamList>", "", block, flags=re.S))]
    strings = [s for s in strings if s]
    words = [s for s in strings if re.fullmatch(r"[A-Za-z0-9_/+-]{2,40}", s)]
    if any(re.fullmatch(r"X[A-Z]+%d", s) for s in strings):
        return Part(ref, "instrument", family=words[1] if len(words) > 1 else "", name=words[0] if words else "")
    family = words[0] if words else ""
    name = words[1] if len(words) > 1 else ""
    model = next((s for s in strings if s.lstrip().upper().startswith((".SUBCKT", ".MODEL"))), "")
    if model:
        name = model.split()[1]
    if name == "GROUND":
        return Part(ref, "ground", family, name)
    params = _parameters(_param_list(block))
    index = _value_index(family, name)
    value = params[index] if index is not None and index < len(params) else None
    settings = _settings(name, block, params)
    if name in ("VCC", "VEE") and family == "POWER_SOURCES" and value is None and params:
        value = params[0]
    kind = "supply" if family == "POWER_SOURCES" else "passive" if family in VALUE_INDEX else "device"
    return Part(ref, kind, family, name, value, settings)


def _settings(name: str, block: str, params: list[str]) -> dict:
    """Settings that are not a single value: source levels, a pot's wiper position, a PWL source's data."""
    if name in SOURCE_PARAMETERS:
        return {k: params[i] for k, i in SOURCE_PARAMETERS[name].items() if i < len(params)}
    if name == "POTENTIOMETER_RATED":
        # Saved as "<wiper ohms>;<percent>;". Pin 2 is the wiper.
        m = re.search(r'&amp;ASC(\d+(?:\.\d+)?);(\d+(?:\.\d+)?);"', block)
        return {"wiper_percent": float(m.group(2))} if m else {}
    if name == "PIECEWISE_LINEAR_VOLTAGE":
        # The source reads a file when one is named; otherwise it uses the table stored in the circuit.
        files = [decode_text(v) for v in re.findall(r'Value="([^"]*)"', re.sub(r"<parameters>.*?</parameters>", "", _param_list(block), flags=re.S))]
        named = next((f for f in files if re.match(r"[A-Za-z]:\\", f)), None)
        return {"file": named, "points": None} if named else {"file": None, "points": len(params) // 2}
    return {}


def summarize(xml: str) -> Summary:
    def attr(pattern):
        m = re.search(pattern, xml)
        return decode_text(m.group(1)) if m else ""

    summary = Summary(attr(r'<DesignSheet [^>]*?Title="([^"]*)"'), attr(r'AppExeVer="([^"]*)"'), attr(r'Schema="(\d+)"'))
    ids = {m.group(1): decode_text(m.group(2)) for m in re.finditer(r'<Item CiID="(\d+)" Class="CiComponent">\s*<CiComponent Class="CiComponent" LocalName="([^"]*)"', xml)}
    summary.parts = [_part(ref, block) for ref, _, block in _component_blocks(xml)]
    summary.probes = sorted({decode_text(v) for v in re.findall(r'<CiProbeExtComp [^>]*LocalName="([^"]*)"', xml)})
    ports = {}
    for m in re.finditer(r'<Item CiID="(\d+)" Class="CiPort">\s*<CiPort Class="CiPort" LocalName="([^"]*)"[^>]*? Component="(\d+)"', xml):
        owner = ids.get(m.group(3))
        if owner is not None:
            ports[m.group(1)] = f"{owner}.{decode_text(m.group(2))}"
    nets = defaultdict(set)
    for m in re.finditer(r'<CiNode Class="CiNode" LocalName="([^"]*)"[^>]*>(.*?)</CiNode>', xml, re.S):
        tail = re.search(r"<Ports>(.*?)</Ports>", m.group(2), re.S)
        for pid in re.findall(r'CiID="(\d+)"', tail.group(1)) if tail else []:
            if pid in ports:
                nets[decode_text(m.group(1))].add(ports[pid])
    summary.nets = {k: sorted(v) for k, v in sorted(nets.items())}
    return summary


def set_value(xml: str, ref: str, value: str) -> str:
    """Change a part's value everywhere that reference appears; supply connectors repeat across a sheet.

    Signal sources take a named setting after a dot, like V1.frequency.
    """
    ref, _, setting = ref.partition(".")
    if not VALUE_RE.match(value):
        raise CircuitError(f"Value {value!r} must be a number with an optional unit, like 4.7k")
    number = parse_value(value)
    changed = 0
    pieces, last = [], 0
    for name, start, block in _component_blocks(xml):
        if name != ref:
            continue
        part = _part(ref, block)
        if setting:
            index = SOURCE_PARAMETERS.get(part.name, {}).get(setting)
            if index is None:
                raise CircuitError(f"{ref} ({part.name}) has no setting {setting!r}. Known: {SOURCE_PARAMETERS.get(part.name, {})}")
        else:
            index = _value_index(part.family, part.name)
        # A pot also stores its wiper in ohms, which would no longer match a new total.
        if index is None or part.name == "POTENTIOMETER_RATED":
            raise CircuitError(f"Setting a value on {ref} ({part.family} {part.name}) is not supported")
        lo = xml.index("<CiaParamList", start)
        hi = xml.index("</CiaParamList>", lo)
        params = xml[lo:hi]

        def replace_nth(section, new):
            m = re.search(rf"<{section}>(.*?)</{section}>", params, re.S)
            if not m:
                return None
            items = list(re.finditer(r'Value="([^"]*)"', m.group(1)))
            if index >= len(items):
                raise CircuitError(f"{ref} has no value slot in {section}")
            item = items[index]
            a, b = m.start(1) + item.start(1), m.start(1) + item.end(1)
            return a, b, new

        edits = [replace_nth("parameters", encode_text(value)), replace_nth("doubles", f"{number:.15g}")]
        edits = sorted((e for e in edits if e), reverse=True)
        for a, b, new in edits:
            params = params[:a] + new + params[b:]
        pieces += [xml[last:lo], params]
        last = hi
        changed += 1
    if not changed:
        raise CircuitError(f"No part named {ref} in this circuit")
    pieces.append(xml[last:])
    return "".join(pieces)


def _segments(xml: str) -> list[tuple[str, tuple[int, int], tuple[int, int]]]:
    found = []
    for m in re.finditer(r'<CIITLinkComp [^>]*?\bNode="(\d+)"[^>]*>\s*<Points>(.*?)</Points>', xml, re.S):
        points = [(int(float(x)), int(float(y))) for x, y in re.findall(r'<Item X="([^"]*)" Y="([^"]*)"/>', m.group(2))]
        found += [(m.group(1), a, b) for a, b in zip(points, points[1:]) if a[0] == b[0] or a[1] == b[1]]
    return found


def _touches(point: tuple[int, int], a: tuple[int, int], b: tuple[int, int]) -> bool:
    return min(a[0], b[0]) <= point[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= point[1] <= max(a[1], b[1])


def _probe_tip(xml: str, node_ids: set[str]) -> tuple[int, int] | None:
    """A grid point on one of the net's straight wires, near its middle and clear of every other net.

    A probe connects through what its tip touches, so a tip on a crossing does not register.
    """
    segments = _segments(xml)
    others = [s for s in segments if s[0] not in node_ids]
    own = sorted((s for s in segments if s[0] in node_ids), key=lambda s: -(abs(s[1][0] - s[2][0]) + abs(s[1][1] - s[2][1])))
    for _, a, b in own:
        length = abs(a[0] - b[0]) + abs(a[1] - b[1])
        if length < 18:
            continue
        unit = ((b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1]))
        steps = sorted(range(9, length, 9), key=lambda d: abs(d - length / 2))
        for d in steps:
            point = (a[0] + unit[0] * d, a[1] + unit[1] * d)
            if not any(_touches(point, c, e) for _, c, e in others):
                return point
    return None


def add_probes(xml: str, probe_template_xml: str, probes: dict[str, str]) -> str:
    """Add voltage probes, given as {probe name: net name}. A probe connects through its tip touching a wire."""
    gfx = re.search(r'<Item ID="(\d+)" Class="CIITProbeExtComponent">.*?</CIITProbeExtComponent>\s*</Item>', probe_template_xml, re.S)
    ele = re.search(r'<Item CiID="(\d+)" Class="CiProbeExtComp">.*?</CiProbeExtComp>\s*</Item>', probe_template_xml, re.S)
    if not gfx or not ele:
        raise CircuitError("The probe template has no probe")
    template_circuit = re.search(r'<CiProbeExtComp [^>]*Circuit="(\d+)"', ele.group(0)).group(1)
    circuit = re.search(r'<CiComponent [^>]*Circuit="(\d+)"', xml).group(1)
    nodes = defaultdict(set)
    for m in re.finditer(r'<Item CiID="(\d+)" Class="CiNode">\s*<CiNode Class="CiNode" LocalName="([^"]*)"', xml):
        nodes[decode_text(m.group(2))].add(m.group(1))
    used = {int(v) for v in re.findall(r'\b(?:ID|CiID)="(\d+)"', xml)}
    next_id = max(used, default=0) + 8
    new_list = []
    for name, net in probes.items():
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,15}", name):
            raise CircuitError(f"Probe name {name!r} must be a short identifier")
        if net not in nodes:
            raise CircuitError(f"No net named {net!r}. Nets: {sorted(nodes)}")
        tip = _probe_tip(xml, nodes[net])
        if tip is None:
            raise CircuitError(f"Net {net!r} has no wire with a free spot for a probe")
        x, y = tip
        gid, eid = next_id, next_id + 8
        next_id += 16
        g = gfx.group(0).replace(f'ID="{gfx.group(1)}"', f'ID="{gid}"', 1)
        g = g.replace(f'Data="{gfx.group(1)}"', f'Data="{gid}"').replace(f'CiProbeExtComp="{ele.group(1)}"', f'CiProbeExtComp="{eid}"')
        g = re.sub(r'Transformer-M20="[^"]*"', f'Transformer-M20="{x}."', g, count=1)
        g = re.sub(r'Transformer-M21="[^"]*"', f'Transformer-M21="{y}."', g, count=1)
        g = re.sub(r'UniqueID="\d+"', f'UniqueID="{gid % 1000000}"', g, count=1)
        g = re.sub(r'ShowInfo="\d"', 'ShowInfo="0"', g, count=1)
        e = ele.group(0).replace(f'CiID="{ele.group(1)}"', f'CiID="{eid}"', 1)
        e = re.sub(r'LocalName="[^"]*"', f'LocalName="{encode_text(name)}"', e, count=1)
        e = e.replace(f'SymCompID="{gfx.group(1)}"', f'SymCompID="{gid}"').replace(f'Circuit="{template_circuit}"', f'Circuit="{circuit}"')
        e = re.sub(r'InstanceID="\{[^}]*\}"', "InstanceID=\"{%s}\"" % str(uuid.uuid4()).upper(), e, count=1)
        objects = re.search(r"<Components>\s*<CODComposite [^>]*>\s*<Objects>", xml)
        xml = xml[: objects.end()] + "\n" + g + xml[objects.end() :]
        tail = xml.index("</Elements>", xml.index('Class="CiNode"'))
        xml = xml[:tail] + e + "\n" + xml[tail:]
        new_list.append(f'<Item CiID="{eid}"/>')
    if "<ProbeExts/>" in xml:
        return xml.replace("<ProbeExts/>", "<ProbeExts>\n" + "\n".join(new_list) + "\n</ProbeExts>", 1)
    return xml.replace("</ProbeExts>", "\n".join(new_list) + "\n</ProbeExts>", 1)
