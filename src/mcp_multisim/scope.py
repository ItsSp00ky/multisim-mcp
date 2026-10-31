"""Capture a real Tektronix screen from a visible Multisim, using messages posted only to its own windows.

The hidden automation instance does not draw instruments, so this path needs a normal launch. A file
launch joins any Multisim already open, so the worker refuses to start when one is open.
"""

import re
import shutil
import time
from pathlib import Path

from PIL import Image

from . import codec, windows

SYMBOL_FILL = (192, 220, 192)
MIN_SYMBOL_PIXELS = 200
TITLE = "Tektronix"
VK_F5 = 0x74
VK_F7 = 0x76

# Positions in the scope window, which has a fixed size.
MEASURE_BUTTON = (504, 47)
BEZEL_Y = (115, 150, 185, 222, 258)
BEZEL_X = 353
SINGLE_SEQ_BUTTON = (666, 75)
MENU_TITLE_BOX = (268, 88, 325, 104)
SOURCE_BOX = (268, 112, 325, 128)
TYPE_BOX = (268, 148, 325, 164)
CONFIRM_SECONDS = 1.5
CLICK_ATTEMPTS = 3

MEASURE_TYPES = ("None", "Freq", "Period", "Mean", "Pk-Pk", "Cyc RMS", "Min", "Max", "Rise", "Fall", "Pos Width", "Neg Width")
SOURCES = ("CH1", "CH2", "CH3", "CH4")
DEFAULT_MEASURES = ("CH1 Max", "CH1 Min", "CH1 Freq", "CH2 Max", "CH2 Min")

SETTINGS_KEY = r'(NI_EWB_SCOPETK_DATABASEDATA">\s*<CDataElement [^>]*Data="&amp;ASC)([^"]*)(")'
TIME_FIELDS = (13, 35)
# Each channel stores its scale, then its vertical position in volts.
SCALE_FIELD = {"CH1": 15, "CH2": 17}
SEPARATOR = "[]]_"


def apply_settings(xml: str, time_per_div: float | None, volts_per_div: dict[str, float] | None) -> str:
    """Write time base and channel scales into the file's scope settings."""
    if time_per_div is None and not volts_per_div:
        return xml
    m = re.search(SETTINGS_KEY, xml)
    if not m:
        raise windows.MultisimError("This circuit has no Tektronix scope settings to change")
    fields = m.group(2).split(SEPARATOR)
    if time_per_div is not None:
        for index in TIME_FIELDS:
            fields[index] = f"{time_per_div:g}"
    for channel, volts in (volts_per_div or {}).items():
        if channel not in SCALE_FIELD:
            raise ValueError(f"Setting the scale of {channel} is not supported; use one of {sorted(SCALE_FIELD)}")
        index = SCALE_FIELD[channel]
        # Scale the position too, so the trace stays on the same division.
        divisions = float(fields[index + 1]) / float(fields[index])
        fields[index] = f"{volts:g}"
        fields[index + 1] = f"{divisions * volts:g}"
    return xml[: m.start(2)] + SEPARATOR.join(fields) + xml[m.end(2) :]


def parse_measure(text: str) -> tuple[int, int]:
    """Turn 'CH1 Max' into clicks needed on the source and type rows."""
    source, _, kind = text.strip().partition(" ")
    if source not in SOURCES or kind not in MEASURE_TYPES:
        raise ValueError(f"Bad measure {text!r}: expected a source from {SOURCES} and a type from {MEASURE_TYPES}")
    return SOURCES.index(source), MEASURE_TYPES.index(kind)


def find_symbol(png: str | Path, skip_top: int = 100, skip_left: int = 200, skip_bottom: int = 150) -> tuple[int, int]:
    """Find the scope symbol on the schematic from its unique fill colour."""
    image = Image.open(png).convert("RGB")
    width, height = image.size
    pixels = image.load()
    xs, ys = [], []
    for y in range(skip_top, height - skip_bottom):
        for x in range(skip_left, width):
            if pixels[x, y] == SYMBOL_FILL:
                xs.append(x)
                ys.append(y)
    if len(xs) < MIN_SYMBOL_PIXELS:
        raise windows.MultisimError("The scope symbol is not visible on the schematic")
    return sum(xs) // len(xs), sum(ys) // len(ys)


class _Panel:
    """Press scope buttons and confirm each press, because posted clicks are sometimes dropped."""

    def __init__(self, session: windows.WindowSession, run: Path):
        self.session = session
        self.shot_path = run / "panel.png"

    def _label(self, box) -> bytes:
        self.session.call("shot", title=TITLE, path=windows.to_windows(self.shot_path))
        return Image.open(self.shot_path).convert("RGB").crop(box).tobytes()

    def press(self, x: int, y: int, watch) -> None:
        """Click until the watched label changes, waiting long enough that a slow update is not clicked twice."""
        before = self._label(watch)
        for _ in range(CLICK_ATTEMPTS):
            self.session.call("click", title=TITLE, x=x, y=y, twice=False)
            deadline = time.monotonic() + CONFIRM_SECONDS
            while time.monotonic() < deadline:
                time.sleep(0.05)
                if self._label(watch) != before:
                    return
        raise windows.MultisimError(f"The scope did not respond to a button press at {x},{y}")

    def set_measures(self, measures) -> None:
        # This button shows no change if the measure menu is already open, so press it twice instead of confirming.
        for _ in range(2):
            self.session.call("click", title=TITLE, x=MEASURE_BUTTON[0], y=MEASURE_BUTTON[1], twice=False)
            time.sleep(0.7)
        for slot, text in enumerate(measures):
            source_clicks, type_clicks = parse_measure(text)
            self.press(BEZEL_X, BEZEL_Y[slot], MENU_TITLE_BOX)
            for _ in range(source_clicks):
                self.press(BEZEL_X, BEZEL_Y[0], SOURCE_BOX)
            for _ in range(type_clicks):
                self.press(BEZEL_X, BEZEL_Y[1], TYPE_BOX)
            self.press(BEZEL_X, BEZEL_Y[4], MENU_TITLE_BOX)


def capture(
    source: Path,
    png_path: Path,
    measures=DEFAULT_MEASURES,
    time_per_div: float | None = None,
    volts_per_div: dict[str, float] | None = None,
    acquire_seconds: float = 6.0,
    reacquire_seconds: float = 4.0,
) -> dict:
    """Open a copy of the circuit, run it, set the readouts and save the scope window as a PNG."""
    if len(measures) > 5:
        raise ValueError("The scope shows at most five measurements")
    for text in measures:
        parse_measure(text)
    already_open = windows.multisim_pids()
    if already_open:
        raise windows.MultisimError(f"Close Multisim before capturing the scope (open process ids: {already_open}). A file launch would join that window.")
    xml = apply_settings(codec.read_xml(source), time_per_div, volts_per_div)
    if "SCOPE_TK" not in xml:
        raise windows.MultisimError("This circuit has no Tektronix scope")
    stem = re.sub(r"[^A-Za-z0-9_]+", "_", source.stem)
    with windows.run_folder() as run, windows.WindowSession() as session:
        local = run / f"{stem}.ms14"
        codec.write_xml(local, xml)
        session.launch(local, stem)
        main = f"{stem} - Multisim"
        time.sleep(1.5)
        session.call("key", title=main, vk=VK_F7)
        time.sleep(1.0)
        view = run / "view.png"
        session.call("shot", title=main, path=windows.to_windows(view))
        x, y = find_symbol(view)
        session.call("click", title=main, x=x, y=y, twice=True)
        deadline = time.monotonic() + 10
        while not any(TITLE in t for t in session.call("titles")["titles"]):
            if time.monotonic() > deadline:
                raise windows.MultisimError("The Tektronix window did not open from the schematic")
            time.sleep(0.25)
        session.call("key", title=main, vk=VK_F5)
        time.sleep(acquire_seconds)
        # The first sweep can include start-up; take a new one now that the circuit has settled.
        session.call("click", title=TITLE, x=SINGLE_SEQ_BUTTON[0], y=SINGLE_SEQ_BUTTON[1], twice=False)
        time.sleep(reacquire_seconds)
        panel = _Panel(session, run)
        try:
            panel.set_measures(measures)
        except windows.MultisimError:
            if panel.shot_path.exists():
                png_path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(panel.shot_path, png_path.with_suffix(".failed.png"))
            raise
        time.sleep(1.0)
        shot = run / "scope.png"
        session.call("shot", title=TITLE, path=windows.to_windows(shot))
        png_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(shot, png_path)
        session.call("stop")
    return {"png": str(png_path), "measures": list(measures), "time_per_div": time_per_div}
