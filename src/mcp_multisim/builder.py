"""Build a complete Multisim circuit from a parts-and-nets spec.

Parts are cloned from real circuits, so each keeps Multisim's own symbol and SPICE model. A part is four linked
blocks: symbol, component, ports and model. Wires, pins, nets and their labels are cloned from a reference circuit.
"""

import re
import uuid
from collections import defaultdict
from dataclasses import dataclass, field

from . import routing
from .circuit import CircuitError, decode_text, encode_text, item_block, parse_value, set_value

ROTATIONS = {0: (1, 0, 0, 1), 90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}
GRID = 9
SUPPLY_STUB = 9
INSTRUMENT_PARTS = {"tektronix"}
LABEL_CHAR_WIDTH = 7
LABEL_HEIGHT = 14
HIDDEN_POWER_PINS = {"VCC", "GND", "VDD", "VSS"}


# How far a symbol's drawing reaches beyond its pins, as left, top, right and bottom margins.
BODY_MARGINS = {"tektronix": (54, 72, 9, 0)}


def _floats(text: str, name: str, default: float) -> float:
    m = re.search(rf'\b{name}="([^"]*)"', text)
    return float(m.group(1)) if m and m.group(1) else default


def _matrix(tag: str) -> tuple[float, ...]:
    return tuple(_floats(tag, f"Transformer-{k}", d) for k, d in (("M00", 1), ("M01", 0), ("M10", 0), ("M11", 1), ("M20", 0), ("M21", 0)))


def _apply(m: tuple[float, ...], x: float, y: float) -> tuple[float, float]:
    return x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]


def _lead(text: str, pin_matrix: tuple[float, ...], px: float, py: float) -> tuple[int, int] | None:
    """The direction a pin's lead points away from the symbol, from the short line drawn for that pin."""
    end = text.find("</CIITPinSymbolComp>")
    for m in re.finditer(r"<CODLineComp [^>]*>", text[: end if end >= 0 else len(text)]):
        tag = m.group(0)
        ends = [_apply(pin_matrix, *_apply(_matrix(tag), _floats(tag, f"pt{i}X", 0), _floats(tag, f"pt{i}Y", 0))) for i in (0, 1)]
        for near, far in (ends, ends[::-1]):
            if abs(near[0] - px) < 1 and abs(near[1] - py) < 1:
                dx, dy = px - far[0], py - far[1]
                if abs(dx) > abs(dy) and abs(dx) > 0.5:
                    return (1 if dx > 0 else -1, 0)
                if abs(dy) > 0.5:
                    return (0, 1 if dy > 0 else -1)
    return None


@dataclass
class PartTemplate:
    key: str
    symbol: str
    component: str
    ports: str
    models: list[str]
    instrument: str
    pins: dict[str, dict]
    box: tuple[float, float, float, float]
    rotation: tuple[float, float, float, float]
    section: str = ""


def harvest(xml: str, ref: str, key: str | None = None, occurrence: int = 0) -> PartTemplate:
    """Copy one placed part out of a circuit, and record where its pins sit relative to the symbol."""
    matches = list(re.finditer(r'<Item CiID="(\d+)" Class="CiComponent">\s*<CiComponent Class="CiComponent" LocalName="([^"]*)"', xml))
    found = [m for m in matches if decode_text(m.group(2)) == ref]
    if len(found) <= occurrence:
        raise CircuitError(f"No part named {ref} in the source circuit")
    comp_id = found[occurrence].group(1)
    a, b = item_block(xml, f'<Item CiID="{comp_id}" Class="CiComponent">')
    component = xml[a:b]
    head = re.search(r"<CiComponent [^>]*>", component).group(0)
    circuit_id = re.search(r'Circuit="(\d+)"', head).group(1)

    ports, port_names = [], {}
    for m in re.finditer(rf'<Item CiID="(\d+)" Class="CiPort">\s*<CiPort Class="CiPort" LocalName="([^"]*)"[^>]*? Component="{comp_id}"', xml):
        pa, pb = item_block(xml, f'<Item CiID="{m.group(1)}" Class="CiPort">')
        ports.append(xml[pa:pb])
        port_names[m.group(1)] = decode_text(m.group(2))

    sym = re.search(rf'<Item ID="(\d+)" Class="(\w+)">\s*<\2 [^>]*CiComponent="{comp_id}"', xml)
    if not sym:
        raise CircuitError(f"{ref} has no symbol")
    sa, sb = item_block(xml, f'<Item ID="{sym.group(1)}" Class="{sym.group(2)}">')
    symbol = xml[sa:sb]
    sym_head = re.search(rf"<{sym.group(2)} [^>]*>", symbol).group(0)
    sym_matrix = _matrix(sym_head)

    pins = {}
    for m in re.finditer(r"<CIITPinSymbolComp [^>]*>", symbol):
        port = re.search(r'PortID="(\d+)"', m.group(0))
        if not port or port.group(1) not in port_names:
            continue
        pin_matrix = _matrix(m.group(0))
        conn = re.search(r'<Item ID="(\d+)" Class="CIITPinConnectorComp">\s*(<CIITPinConnectorComp [^>]*>)', symbol[m.end() :])
        px, py = _apply(_matrix(conn.group(2)), _floats(conn.group(2), "ptCenterX", 0), _floats(conn.group(2), "ptCenterY", 0))
        px, py = _apply(pin_matrix, px, py)
        pins[port_names[port.group(1)]] = {"port": port.group(1), "connector": conn.group(1), "x": px, "y": py, "lead": _lead(symbol[m.end() :], pin_matrix, px, py)}
    if not pins:
        raise CircuitError(f"{ref} has no pins")

    # Check the geometry against the external pin that Multisim stored for each connected terminal.
    for name, pin in pins.items():
        ext = re.search(rf'<Item ID="(\d+)" Class="CODPinComp">\s*<CODPinComp [^>]*CenterX="(-?[\d.]+)" CenterY="(-?[\d.]+)"[^>]*>(?:(?!</CODPinComp>).)*?<Item ID="{pin["connector"]}"', xml, re.S)
        if ext:
            wx, wy = _apply(sym_matrix, pin["x"], pin["y"])
            if abs(wx - float(ext.group(2))) > 1 or abs(wy - float(ext.group(3))) > 1:
                raise CircuitError(f"Geometry check failed for {ref}.{name}: computed {wx},{wy}, file says {ext.group(2)},{ext.group(3)}")

    for pin in pins.values():
        pin["hidden"] = pin["lead"] is None and abs(pin["x"]) < 1 and abs(pin["y"]) < 1
    world = [_apply(sym_matrix, p["x"], p["y"]) for p in pins.values() if not p["hidden"]] or [_apply(sym_matrix, 0, 0)]
    box = (min(w[0] for w in world), min(w[1] for w in world), max(w[0] for w in world), max(w[1] for w in world))

    models = []
    for model_id in dict.fromkeys(re.findall(r'\bModel="(\d+)"', head + "".join(re.findall(r"<CiPort [^>]*>", "\n".join(ports))))):
        tag = f'<Item CiID="{model_id}" Class="CiModel">'
        if tag in xml:
            ma, mb = item_block(xml, tag)
            models.append(xml[ma:mb])
    section = re.search(r'\bIRSection="&amp;ASC([^"]*)"', sym_head)

    instrument = ""
    node = re.search(rf'<CSourceSymbolCollectNode Class="CSourceSymbolCollectNode" CompLongName="&amp;ASC{re.escape(ref)}#\d+/[^"]*">.*?</CSourceSymbolCollectNode>', xml, re.S)
    if node:
        instrument = node.group(0)
    return PartTemplate(key or ref, symbol, component, "\n".join(ports), models, instrument, pins, box, sym_matrix[:4], section.group(1) if section else "")


@dataclass
class Skeleton:
    """Wire, pin, junction, net and net-label blocks taken from a reference circuit."""

    pin: str
    owner: str
    wire: str
    node: str
    text: str
    owner_center: tuple[float, float]

    @classmethod
    def from_circuit(cls, xml: str) -> "Skeleton":
        def block(pattern):
            m = re.search(pattern, xml)
            if not m:
                raise CircuitError(f"The reference circuit has no block matching {pattern}")
            a, b = item_block(xml, m.group(0)[: m.group(0).index(">") + 1])
            return xml[a:b]

        pin = block(r'<Item ID="\d+" Class="CODPinComp">\s*<CODPinComp [^>]*Mobility="1"')
        owner = block(r'<Item ID="\d+" Class="CODPinComp">\s*<CODPinComp [^>]*Mobility="0" [^>]*Transformer-M20')
        tag = re.search(r"<CODPinComp [^>]*>", owner).group(0)
        wire = block(r'<Item ID="\d+" Class="CIITLinkComp">\s*<CIITLinkComp ')
        node = block(r'<Item CiID="\d+" Class="CiNode">\s*<CiNode ')
        text = block(r'<Item ID="\d+" Class="CODNodeTextComp">\s*<CODNodeTextComp ')
        return cls(pin, owner, wire, node, text, (_floats(tag, "CenterX", 0), _floats(tag, "CenterY", 0)))


@dataclass
class Placed:
    ref: str
    template: PartTemplate
    pins: dict[str, dict] = field(default_factory=dict)
    box: dict = field(default_factory=dict)


def p_name(template: PartTemplate, pin: dict) -> str:
    return next(n for n, p in template.pins.items() if p is pin)


def _body_box(ref: str, key: str, pins: dict) -> dict:
    shown = [p for p in pins.values() if not p.get("hidden")] or list(pins.values())
    xs, ys = [p["x"] for p in shown], [p["y"] for p in shown]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    if x1 - x0 < 18:
        x0, x1 = (x0 + x1) / 2 - 9, (x0 + x1) / 2 + 9
    if y1 - y0 < 18:
        y0, y1 = (y0 + y1) / 2 - 9, (y0 + y1) / 2 + 9
    left, top, right, bottom = BODY_MARGINS.get(key.split("@")[0], (0, 0, 0, 0))
    return {"refdes": ref, "x": x0 - left, "y": y0 - top, "width": x1 - x0 + left + right, "height": y1 - y0 + top + bottom}


def _upright_labels(symbol: str, rotation: tuple[float, float, float, float]) -> str:
    """Keep a rotated part's labels readable: undo the rotation for each label, and keep it beside the symbol."""
    r00, r01, r10, r11 = rotation

    def turn(x, y):
        return x * r00 + y * r10, x * r01 + y * r11

    def unturn(x, y):
        return x * r00 + y * r01, x * r10 + y * r11

    def fix(match):
        tag = match.group(0)
        px, py = _floats(tag, "Transformer-M20", 0), _floats(tag, "Transformer-M21", 0)
        width = len(decode_text(re.search(r'Output="([^"]*)"', tag).group(1))) * LABEL_CHAR_WIDTH
        corners = [turn(px + dx, py + dy) for dx in (0, width) for dy in (0, LABEL_HEIGHT)]
        nx, ny = unturn(min(c[0] for c in corners), min(c[1] for c in corners))
        values = {"M00": r00, "M01": r10, "M10": r01, "M11": r11, "M20": nx, "M21": ny}
        for key, value in values.items():
            tag = re.sub(rf'Transformer-{key}="[^"]*"', f'Transformer-{key}="{value:g}"', tag, count=1)
        return tag

    return re.sub(r'<CIITSymTextComp(?:Name|Value|Location) [^>]*Output="[^>]*>', fix, symbol)


def _rename_reference(text: str, old: str, new: str) -> str:
    """Rename a DC reference connector throughout its blocks; Multisim names its net from this identifier."""
    text = text.replace(old, new)
    return text.replace(old.replace("VDC", "V_REF"), new.replace("VDC", "V_REF"))


class Builder:
    def __init__(self, base_xml: str, skeleton: Skeleton, library: dict[str, PartTemplate]):
        self.xml = base_xml
        self.skeleton = skeleton
        self.library = library
        self.next_id = 900_000_000
        self.objects, self.refs, self.elements, self.instruments = [], [], [], []
        self.node_ids, self.comp_ids, self.model_ids = [], [], []
        self.models = {}
        self.placed: dict[str, Placed] = {}
        self.instances: list[Placed] = []
        self.circuit_id = re.search(r'<Item CiID="(\d+)" Class="CiCircuit">', base_xml).group(1)
        self.title = decode_text(re.search(r'<DesignSheet [^>]*?Title="([^"]*)"', base_xml).group(1))
        self.port_nodes: dict[str, str] = {}
        self.connector_pins: dict[str, str] = {}
        self.wire_paths: list[list[tuple[float, float]]] = []
        self.warnings: list[str] = []
        self.designators: list[str] = []
        self.net_numbers: dict[str, str] = {}

    def new_id(self) -> str:
        self.next_id += 8
        return str(self.next_id)

    def _model_ids(self, template: PartTemplate) -> dict[str, str]:
        """Add each model once per part type, and return the id map from the source circuit to this one."""
        if template.key not in self.models:
            ids = {}
            for block in template.models:
                old = re.search(r'<Item CiID="(\d+)" Class="CiModel">', block).group(1)
                new = self.new_id()
                ids[old] = new
                text = block.replace(f'CiID="{old}"', f'CiID="{new}"', 1)
                text = re.sub(r'\b(Circuit|Scope)="\d+"', rf'\1="{self.circuit_id}"', text)
                self.elements.append(text)
                self.model_ids.append(new)
            self.models[template.key] = ids
        return self.models[template.key]

    def place(self, ref: str, key: str, x: float, y: float, rotation: int = 0, local_name: str | None = None, rename: tuple[str, str] | None = None, hide_name: bool = False) -> Placed:
        """Clone a part so that the top-left of its pin box lands at x,y. Prefers a stored part already at that rotation."""
        if rotation and f"{key}@{rotation}" in self.library:
            key, rotation = f"{key}@{rotation}", 0
        if key not in self.library:
            raise CircuitError(f"Unknown part {key!r}. Known parts: {sorted(self.library)}")
        if rotation not in ROTATIONS:
            raise CircuitError(f"Rotation must be one of {sorted(ROTATIONS)}")
        t = self.library[key]
        name = local_name or ref
        ids = set(re.findall(r'<Item (?:ID|CiID)="(\d+)" Class="\w+">', t.symbol + t.component + t.ports))
        mapping = {old: self.new_id() for old in ids}

        def remap(text):
            return re.sub(r'"(\d{6,})"', lambda m: '"%s"' % mapping.get(m.group(1), m.group(1)), text)

        def fresh(text):
            text = re.sub(r'\bGuid="\{[^}]*\}"', lambda _: 'Guid="{%s}"' % str(uuid.uuid4()).upper(), text)
            return re.sub(r'\bInstanceID="\{[^}]*\}"', lambda _: 'InstanceID="{%s}"' % str(uuid.uuid4()).upper(), text)

        r00, r01, r10, r11 = ROTATIONS[rotation]
        b00, b01, b10, b11 = t.rotation
        m00, m01, m10, m11 = b00 * r00 + b01 * r10, b00 * r01 + b01 * r11, b10 * r00 + b11 * r10, b10 * r01 + b11 * r11
        matrix = (m00, m01, m10, m11, 0.0, 0.0)
        world = {n: _apply(matrix, p["x"], p["y"]) for n, p in t.pins.items()}
        shown = [world[n] for n, p in t.pins.items() if not p.get("hidden")] or list(world.values())
        min_x, min_y = min(p[0] for p in shown), min(p[1] for p in shown)
        tx, ty = x - min_x, y - min_y

        symbol = fresh(remap(t.symbol))
        symbol_class = re.search(r'<Item ID="\d+" Class="(\w+)">', symbol).group(1)
        head = re.search(rf"<{symbol_class} [^>]*>", symbol).group(0)
        new_head = re.sub(r' Transformer-M\d\d="[^"]*"', "", head)
        placement = f' Transformer-M00="{m00:g}." Transformer-M01="{m01:g}." Transformer-M10="{m10:g}." Transformer-M11="{m11:g}." Transformer-M20="{tx:g}." Transformer-M21="{ty:g}."'
        new_head = new_head.replace(f'Class="{symbol_class}"', f'Class="{symbol_class}"' + placement, 1)
        symbol = symbol.replace(head, new_head, 1)
        if rotation:
            symbol = _upright_labels(symbol, (m00, m01, m10, m11))
        symbol = re.sub(r'(<CIITSymTextCompName [^>]*?Output=")[^"]*(")', lambda m: m.group(1) + encode_text(name + t.section) + m.group(2), symbol, count=1)

        component = fresh(remap(t.component))
        component = re.sub(r'(<CiComponent [^>]*?LocalName=")[^"]*(")', lambda m: m.group(1) + encode_text(name) + m.group(2), component, count=1)
        component = re.sub(r'Circuit="\d+"', f'Circuit="{self.circuit_id}"', component, count=1)
        component = re.sub(r'SymCompID="\d+"', f'SymCompID="{mapping[re.search(r"<Item ID=.(\d+)", t.symbol).group(1)]}"', component, count=1)
        model_ids = self._model_ids(t)

        def new_model(m):
            return f'{m.group(1)}Model="{model_ids.get(m.group(2), m.group(2))}"'

        component = re.sub(r'(<CiComponent [^>]*?)Model="(\d+)"', new_model, component, count=1)
        ports = remap(t.ports)
        ports = re.sub(r'(<CiPort [^>]*?)Model="(\d+)"', new_model, ports)
        ports = re.sub(r"<Nodes>.*?</Nodes>", "<Nodes/>", ports, flags=re.S)
        if rename:
            symbol, component, ports = (_rename_reference(text, *rename) for text in (symbol, component, ports))
        if hide_name:
            symbol = re.sub(r'(<CIITSymTextCompName [^>]*?)Hidden="\d"', r'\g<1>Hidden="1"', symbol, count=1)
        self.objects.append(symbol)
        self.elements.append(component + "\n" + ports)
        new_comp = mapping[re.search(r'<Item CiID="(\d+)" Class="CiComponent">', t.component).group(1)]
        self.comp_ids.append(new_comp)

        pins = {}
        for n, p in t.pins.items():
            lead = None
            if p.get("lead"):
                lead = _apply(matrix, p["lead"][0], p["lead"][1])
                lead = (round(lead[0]), round(lead[1]))
            if rename and n == rename[0]:
                n = rename[1]
            pins[n] = {"port": mapping[p["port"]], "connector": mapping[p["connector"]], "x": world[p_name(t, p)][0] + tx, "y": world[p_name(t, p)][1] + ty, "lead": lead, "hidden": p.get("hidden", False)}
        placed = Placed(ref, t, pins, _body_box(ref, t.key, pins))
        if not hide_name:
            self.designators.append((ref, t.section))
        self.instances.append(placed)
        if ref not in self.placed:
            self.placed[ref] = placed
        if t.instrument:
            text = re.sub(r'CompLongName="[^"]*"', f'CompLongName="{encode_text(f"{ref}#1/{self.title}:")}"', t.instrument, count=1)
            self.instruments.append(text)
        return placed

    def _direction(self, placed: Placed, name: str) -> tuple[int, int]:
        pin, b = placed.pins[name], placed.box
        if pin.get("lead"):
            return pin["lead"]
        gaps = [(abs(pin["x"] - b["x"]), (-1, 0)), (abs(pin["x"] - (b["x"] + b["width"])), (1, 0)), (abs(pin["y"] - b["y"]), (0, -1)), (abs(pin["y"] - (b["y"] + b["height"])), (0, 1))]
        return min(gaps, key=lambda g: g[0])[1]

    def _external_pin(self, x: float, y: float, target: str, target_class: str, pin_id: str) -> str:
        s = self.skeleton
        old = re.search(r'<Item ID="(\d+)"', s.pin).group(1)
        text = s.pin.replace(f'<Item ID="{old}"', f'<Item ID="{pin_id}"', 1)
        text = re.sub(r'CenterX="[^"]*"', f'CenterX="{x:g}"', text, count=1)
        text = re.sub(r'CenterY="[^"]*"', f'CenterY="{y:g}"', text, count=1)
        text = re.sub(r"(<ConnectList>\s*)<Item [^>]*/>", rf'\g<1><Item ID="{target}" Class="{target_class}"/>', text, count=1)
        self.refs.append(text)
        return pin_id

    def _bind_connector(self, placed: Placed, name: str, ext: str) -> None:
        connector = placed.pins[name]["connector"]
        for i, text in enumerate(self.objects):
            start = text.find(f'<Item ID="{connector}" Class="CIITPinConnectorComp">')
            if start < 0:
                continue
            a, b = item_block(text, f'<Item ID="{connector}" Class="CIITPinConnectorComp">')
            block = re.sub(r"<ConnectList\s*/>|<ConnectList>.*?</ConnectList>", f'<ConnectList>\n<Item ID="{ext}" Class="CODPinComp"/>\n</ConnectList>', text[a:b], count=1, flags=re.S)
            self.objects[i] = text[:a] + block + text[b:]
            self.refs.append(f'<Item ID="{connector}" Class="CIITPinConnectorComp"/>')
            return
        raise CircuitError(f"Connector for {placed.ref}.{name} was not found")

    def _node(self, label: str, port_ids: list[str]) -> str:
        node_id = self.new_id()
        old = re.search(r'<Item CiID="(\d+)"', self.skeleton.node).group(1)
        text = self.skeleton.node.replace(f'CiID="{old}"', f'CiID="{node_id}"', 1)
        text = re.sub(r'(<CiNode [^>]*?LocalName=")[^"]*(")', lambda m: m.group(1) + encode_text(label) + m.group(2), text, count=1)
        text = re.sub(r'Circuit="\d+"', f'Circuit="{self.circuit_id}"', text, count=1)
        ports = "\n".join(f'<Item CiID="{p}"/>' for p in port_ids)
        text, n = re.subn(r"<Ports>.*?</Ports>|<Ports\s*/>", f"<Ports>\n{ports}\n</Ports>", text, count=1, flags=re.S)
        if not n:
            raise CircuitError("The net template has no port list")
        self.elements.append(text)
        self.node_ids.append(node_id)
        for p in port_ids:
            self.port_nodes[p] = node_id
        return node_id

    def _label(self, x: float, y: float, wires: list[str]) -> str:
        label_id = self.new_id()
        old = re.search(r'<Item ID="(\d+)"', self.skeleton.text).group(1)
        text = self.skeleton.text.replace(f'<Item ID="{old}"', f'<Item ID="{label_id}"', 1)
        text = re.sub(r'Transformer-M20="[^"]*"', f'Transformer-M20="{x:g}."', text, count=1)
        text = re.sub(r'Transformer-M21="[^"]*"', f'Transformer-M21="{y:g}."', text, count=1)
        links = "\n".join(f'<Item ID="{w}" Class="CIITLinkComp"/>' for w in wires)
        text = re.sub(r"<Links>.*?</Links>", f"<Links>\n{links}\n</Links>", text, count=1, flags=re.S)
        self.objects.append(text)
        self.refs.append(f'<Item ID="{label_id}" Class="CODNodeTextComp"/>')
        return label_id

    def _wire(self, wire_id: str, a: str, b: str, node: str, label: str, path) -> None:
        old = re.search(r'<Item ID="(\d+)"', self.skeleton.wire).group(1)
        text = self.skeleton.wire.replace(f'<Item ID="{old}"', f'<Item ID="{wire_id}"', 1)
        text = re.sub(r'Connect1="\d+"', f'Connect1="{a}"', text, count=1)
        text = re.sub(r'Connect2="\d+"', f'Connect2="{b}"', text, count=1)
        text = re.sub(r' Node="\d+"', f' Node="{node}"', text, count=1)
        text = re.sub(r'NodeText="\d+"', f'NodeText="{label}"', text, count=1)
        points = "\n".join(f'<Item X="{x:g}" Y="{y:g}"/>' for x, y in path)
        text = re.sub(r"<Points>.*?</Points>", f"<Points>\n{points}\n</Points>", text, count=1, flags=re.S)
        text = re.sub(r'Guid="\{[^}]*\}"', lambda _: 'Guid="{%s}"' % str(uuid.uuid4()).upper(), text)
        self.objects.append(text)
        self.refs.append(f'<Item ID="{wire_id}" Class="CIITLinkComp"/>')

    def _route(self, start: dict, end: dict, obstacles) -> list:
        occupied = [seg for path in self.wire_paths for seg in zip(path, path[1:])]
        # Pins of the same part must still route around its body, so give each end its own identity.
        same_part = start.get("refdes") == end.get("refdes")
        for wires in (occupied, []):
            try:
                if same_part:
                    a, b = (start["x"], start["y"]), (end["x"], end["y"])
                    ea, eb = routing.pin_escape(start, obstacles), routing.pin_escape(end, obstacles)
                    return routing.simplify([a, *routing.route(ea, eb, obstacles, occupied=wires), b])
                return routing.route_pins(start, end, obstacles, wires)
            except ValueError:
                continue
        else:
            self.warnings.append(f"Used a plain elbow between {start.get('refdes')} and {end.get('refdes')}")
            sx, sy, ex, ey = start["x"], start["y"], end["x"], end["y"]
            return [(sx, sy), (ex, ey)] if sx == ex or sy == ey else [(sx, sy), (sx, ey), (ex, ey)]

    def connect(self, label: str, members: list[tuple[Placed, str]]) -> None:
        """Wire pins into one net as a tree: each new pin branches from the nearest point on the wires so far."""
        obstacles = [i.box for i in self.instances]
        conns = []
        for placed, name in members:
            pin = placed.pins[name]
            conns.append({"x": pin["x"], "y": pin["y"], "refdes": placed.ref, "direction": self._direction(placed, name), "placed": placed, "name": name, "ext": self.new_id()})
        node = self._node(label, [p.pins[n]["port"] for p, n in members])

        # Each edge joins two endpoints: a pin's external id, or a junction number.
        edges, junctions = [], []
        if len(conns) == 2 and (conns[0]["x"] == conns[1]["x"] or conns[0]["y"] == conns[1]["y"]) and abs(conns[0]["x"] - conns[1]["x"]) + abs(conns[0]["y"] - conns[1]["y"]) <= SUPPLY_STUB:
            edges.append({"a": ("pin", conns[0]), "b": ("pin", conns[1]), "path": [(conns[0]["x"], conns[0]["y"]), (conns[1]["x"], conns[1]["y"])]})
            self.wire_paths.append(edges[0]["path"])
            self._emit_net(node, conns, edges, junctions)
            return
        remaining = conns[1:]
        first = min(remaining, key=lambda c: abs(c["x"] - conns[0]["x"]) + abs(c["y"] - conns[0]["y"]))
        remaining.remove(first)
        edges.append({"a": ("pin", conns[0]), "b": ("pin", first), "path": self._route(conns[0], first, obstacles)})
        while remaining:
            conn, edge, index, point = self._nearest_branch(remaining, edges)
            remaining.remove(conn)
            joint = self._split_edge(edges, edge, index, point, junctions)
            path = self._route(conn, {"x": point[0], "y": point[1], "refdes": "__joint__"}, obstacles)
            edges.append({"a": ("pin", conn), "b": ("joint", joint), "path": path})
        # Later nets route around this one; a net's own wires do not block its own branches.
        self.wire_paths.extend(e["path"] for e in edges)
        self._emit_net(node, conns, edges, junctions)

    @staticmethod
    def _grid_points(path):
        """Interior grid points of a route, as (segment index, point)."""
        for i, (a, b) in enumerate(zip(path, path[1:])):
            length = int(abs(a[0] - b[0]) + abs(a[1] - b[1]))
            ux, uy = (b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1])
            for d in range(0, length, GRID):
                yield i, (a[0] + ux * d, a[1] + uy * d)
            if i < len(path) - 2:
                yield i, b

    def _nearest_branch(self, remaining, edges):
        best = None
        for conn in remaining:
            for edge in edges:
                path = edge["path"]
                for i, point in self._grid_points(path):
                    if point == path[0] and edge["a"][0] == "pin":
                        continue
                    score = abs(point[0] - conn["x"]) + abs(point[1] - conn["y"])
                    if best is None or score < best[0]:
                        best = (score, conn, edge, i, point)
        if best is None:
            raise CircuitError("A net's wires are too short to branch from; move its parts further apart")
        return best[1:]

    @staticmethod
    def _split_edge(edges, edge, index, point, junctions) -> int:
        """Return the junction at this point, cutting the wire there if the point is partway along it."""
        for number, joint in enumerate(junctions):
            if joint == point:
                return number
        junctions.append(point)
        number = len(junctions) - 1
        path = edge["path"]
        first = path[: index + 1] + ([point] if path[index] != point else [])
        second = [point] + [q for q in path[index + 1 :] if q != point]
        edges.remove(edge)
        edges.append({"a": edge["a"], "b": ("joint", number), "path": first})
        edges.append({"a": ("joint", number), "b": edge["b"], "path": second})
        return number

    def _emit_net(self, node, conns, edges, junctions) -> None:
        members = defaultdict(list)
        wires = []

        def endpoint(end, point):
            kind, value = end
            if kind == "pin":
                return value["ext"]
            member = self.new_id()
            members[value].append((member, point))
            return member

        pending = []
        for edge in edges:
            wire_id = self.new_id()
            wires.append(wire_id)
            pending.append((wire_id, endpoint(edge["a"], edge["path"][0]), endpoint(edge["b"], edge["path"][-1]), edge["path"]))

        for number, point in enumerate(junctions):
            owner_id = self.new_id()
            for member, _ in members[number]:
                self._external_pin(point[0], point[1], owner_id, "CODPinComp", member)
            old = re.search(r'<Item ID="(\d+)"', self.skeleton.owner).group(1)
            cx, cy = self.skeleton.owner_center
            owner = self.skeleton.owner.replace(f'<Item ID="{old}"', f'<Item ID="{owner_id}"', 1)
            owner = re.sub(r'Transformer-M20="[^"]*"', f'Transformer-M20="{point[0] - cx:g}."', owner, count=1)
            owner = re.sub(r'Transformer-M21="[^"]*"', f'Transformer-M21="{point[1] - cy:g}."', owner, count=1)
            items = "\n".join(f'<Item ID="{m}" Class="CODPinComp"/>' for m, _ in members[number])
            owner = re.sub(r"<ConnectList>.*?</ConnectList>", f"<ConnectList>\n{items}\n</ConnectList>", owner, count=1, flags=re.S)
            self.objects.append(owner)
            self.refs.append(f'<Item ID="{owner_id}" Class="CODPinComp"/>')
        for conn in conns:
            self._external_pin(conn["x"], conn["y"], conn["placed"].pins[conn["name"]]["connector"], "CIITPinConnectorComp", conn["ext"])
            self._bind_connector(conn["placed"], conn["name"], conn["ext"])
        xs = [p[0] for w in pending for p in w[3]]
        ys = [p[1] for w in pending for p in w[3]]
        label_id = self._label(sum(xs) / len(xs) + 3, sum(ys) / len(ys) - 6, wires)
        for wire_id, a, b, path in pending:
            self._wire(wire_id, a, b, node, label_id, path)

    def add_supply(self, label: str, key: str, number: int | None, value: str | None, member: tuple[Placed, str]) -> None:
        """Attach one ground or DC connector directly to a pin, as hand-drawn schematics do."""
        placed, name = member
        pin = placed.pins[name]
        dx, dy = self._direction(placed, name)
        variant = {(0, -1): "up", (0, 1): "down", (-1, 0): "left", (1, 0): "right"}[(dx, dy)]
        chosen = next((k for k in (f"{key}_{variant}", key) if k in self.library), key)
        self._supply_part(label, chosen, number, value, pin["x"] + dx * SUPPLY_STUB, pin["y"] + dy * SUPPLY_STUB, [member], f"{label}@{placed.ref}.{name}")

    def add_shared_supply(self, label: str, key: str, number: int | None, value: str | None, at, members: list[tuple[Placed, str]]) -> None:
        """One connector feeding several pins through a junction."""
        self._supply_part(label, key, number, value, float(at[0]), float(at[1]), members, f"{label}@shared")

    def _supply_part(self, label, key, number, value, x, y, members, ref) -> None:
        old = next(iter(self.library[key].pins))
        if number is None:
            connector = self.place(ref, key, x, y, local_name=label, hide_name=True)
            net, pin_name = label, old
        else:
            net = pin_name = f"VDC{number}"
            connector = self.place(ref, key, x, y, local_name=net, rename=(old, net), hide_name=True)
        if value is not None:
            self.elements[-1] = _set_reference_value(self.elements[-1], value)
        self.connect(net, members + [(connector, pin_name)])

    def finish(self) -> str:
        xml = self.xml
        xml = xml.replace("<Objects/>\n<ReferencedComponents/>", "<Objects>\n" + "\n".join(self.objects) + "\n</Objects>\n<ReferencedComponents>\n" + "\n".join(self.refs) + "\n</ReferencedComponents>", 1)
        a, b = item_block(xml, f'<Item CiID="{self.circuit_id}" Class="CiCircuit">')
        circuit = xml[a:b]
        for tag, ids in (("Models", self.model_ids), ("Nodes", self.node_ids), ("Components", self.comp_ids)):
            items = "\n".join(f'<Item CiID="{i}"/>' for i in ids)
            circuit = circuit.replace(f"<{tag}/>", f"<{tag}>\n{items}\n</{tag}>" if ids else f"<{tag}/>", 1)
        xml = xml[:a] + circuit + "\n" + "\n".join(self.elements) + xml[b:]
        if self.designators:
            items = "\n".join(_designator_item(ref, self.title, section) for ref, section in self.designators)
            xml = xml.replace("<CIRToInfoMap/>", f"<CIRToInfoMap>\n{items}\n</CIRToInfoMap>", 1)
        if self.instruments:
            xml = xml.replace("<InstrumentsData/>", "<InstrumentsData>\n" + "\n".join(self.instruments) + "\n</InstrumentsData>", 1)
        return xml


def _designator_item(ref: str, title: str, section: str = "") -> str:
    """The table entry that links a part to its saved state, in the form Multisim writes."""
    m = re.fullmatch(r"([A-Za-z_]+)(\d*)", ref)
    if not m:
        raise CircuitError(f"Reference {ref!r} must be letters followed by digits, like R1")
    prefix, number = m.group(1), m.group(2) or "1"
    label = ref + section
    text = f"!0!0!0{label}!0C:\\generated.ms14!01!0{title}!0"
    size = len(text) - text.count("!0") + 2
    return (
        f'<CIRToInfoMapItem CIRKey="{encode_text(label)}">\n'
        f'<RefDesInfo Class="CIITHierRefDesInfo" IRPrefix="{encode_text(prefix)}" IRNumber="{number}" Locked="0" IRSection="{encode_text(section) if section else ""}" IRSectionID="0" SpiceTemplate="">\n'
        f'<RefDesInfoData Class="CIITHierRefDes" RefDesBufSize="260" RefDesStrSize="{size}" RefDesCount="2" RefDes="&amp;ASC{text}" SectionBufSize="0" SectionStrSize="0" Section="&amp;ASC(null)" Prefix="{encode_text(prefix)}" Number="{number}">\n'
        "<RefDesData/>\n</RefDesInfoData>\n<PinOrderCIR/>\n<PinOrderIR/>\n<PinNumbersCIR/>\n<PinNumbersIR/>\n<SharedPins/>\n</RefDesInfo>\n</CIRToInfoMapItem>"
    )


def _set_reference_value(block: str, value: str) -> str:
    parse_value(value)
    lo = block.index("<CiaParamList")
    hi = block.index("</CiaParamList>", lo)
    params = block[lo:hi]
    m = re.search(r"<parameters>(.*?)</parameters>", params, re.S)
    items = list(re.finditer(r'Value="([^"]*)"', m.group(1)))
    item = items[2]
    params = params[: m.start(1) + item.start(1)] + encode_text(value) + params[m.start(1) + item.end(1) :]
    return block[:lo] + params + block[hi:]


def build(spec: dict, base_xml: str, skeleton: Skeleton, library: dict[str, PartTemplate]) -> tuple[str, dict]:
    """Assemble a circuit. spec has parts, nets and supplies; see the build_circuit tool for the format."""
    builder = Builder(base_xml, skeleton, library)
    next_x, next_y = 126, 126
    values = {}
    for index, part in enumerate(spec["parts"]):
        ref, key = part["ref"], part["part"]
        at = part.get("at")
        if at is None:
            at = (next_x, next_y)
            next_x += 180
            if (index + 1) % 4 == 0:
                next_x, next_y = 126, next_y + 162
        builder.place(ref, key, float(at[0]), float(at[1]), int(part.get("rotation", 0)))
        if part.get("value") is not None:
            values[ref] = part["value"]
        for setting, value in part.get("settings", {}).items():
            values[f"{ref}.{setting}"] = value

    def member(text: str) -> tuple[Placed, str]:
        ref, _, pin = text.rpartition(".")
        if ref not in builder.placed:
            raise CircuitError(f"{text}: no part named {ref}")
        if pin not in builder.placed[ref].pins:
            raise CircuitError(f"{text}: {ref} has pins {sorted(builder.placed[ref].pins)}")
        return builder.placed[ref], pin

    used = defaultdict(list)
    numbers = {}
    for number, (name, pins) in enumerate(spec.get("nets", {}).items(), start=1):
        if len(pins) < 2:
            raise CircuitError(f"Net {name} needs at least two pins")
        for p in pins:
            used[p].append(name)
        numbers[name] = str(number)
    for name, pins in spec.get("nets", {}).items():
        builder.connect(numbers[name], [member(p) for p in pins])
    number = 0
    for label, supply in spec.get("supplies", {}).items():
        is_ground = label == "0"
        key = supply.get("part", "ground" if is_ground else "dc_reference")
        if key not in library:
            raise CircuitError(
                f"Supply {label} needs a {key!r} part. Use add_part on a circuit containing a DC voltage reference "
                "connector, or place a dc_source part instead."
            )
        ordinal = None
        if not is_ground and "part" not in supply:
            number += 1
            ordinal = number
        for p in supply["pins"]:
            used[p].append(label)
        if supply.get("at") is not None:
            builder.add_shared_supply(label, key, ordinal, supply.get("volts"), supply["at"], [member(p) for p in supply["pins"]])
        else:
            for p in supply["pins"]:
                builder.add_supply(label, key, ordinal, supply.get("volts"), member(p))
    hidden = defaultdict(list)
    for placed in builder.instances:
        for name, pin in placed.pins.items():
            if pin.get("hidden"):
                hidden[name].append(pin["port"])
    for name, ports in hidden.items():
        builder._node(name, ports)
    twice = {p: n for p, n in used.items() if len(n) > 1}
    if twice:
        raise CircuitError(f"These pins are on more than one net: {twice}")
    xml = builder.finish()
    for ref, value in values.items():
        xml = set_value(xml, ref, value)
    return xml, {"nets": numbers, "warnings": builder.warnings}


def expected_membership(spec: dict) -> list[frozenset[tuple[str, str]]]:
    """The connected groups of named pins that this spec asks for, for checking against Multisim's report."""
    instruments = {p["ref"] for p in spec["parts"] if p["part"] in INSTRUMENT_PARTS}

    def pins(names):
        out = set()
        for text in names:
            ref, _, pin = text.rpartition(".")
            if ref not in instruments:
                out.add((ref, pin))
        return frozenset(out)

    groups = [pins(names) for names in spec.get("nets", {}).values()]
    groups += [pins(supply["pins"]) for supply in spec.get("supplies", {}).values()]
    return sorted((g for g in groups if g), key=sorted)


def report_membership(report: str) -> list[frozenset[tuple[str, str]]]:
    """Parse Multisim's netlist report the same way; supply and ground connectors are left out on both sides."""
    groups = defaultdict(set)
    for line in report.splitlines():
        m = re.match(r"^(\S+)\s+\S+\s+(\S+)\s+(\S+)\s*$", line)
        if not m or m.group(1) == "Net":
            continue
        net, ref, pin = m.groups()
        if ref == "Ground" or re.fullmatch(r"VDC\d+", ref) or pin in HIDDEN_POWER_PINS:
            continue
        groups[net].add((re.sub(r"^(U\d+)[A-Z]$", r"\1", ref), pin))
    return sorted((frozenset(g) for g in groups.values()), key=sorted)


def membership_differences(spec: dict, report: str) -> list[str]:
    want, got = set(expected_membership(spec)), set(report_membership(report))
    return [f"missing in Multisim: {sorted(g)}" for g in want - got] + [f"unexpected in Multisim: {sorted(g)}" for g in got - want]
