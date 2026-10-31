"""Measure waveforms that Multisim wrote to CSV."""

import csv
import math
from pathlib import Path


def read_csv(path: str | Path) -> list[list[float]]:
    with open(path, newline="") as f:
        return [[float(x) for x in row] for row in csv.reader(f) if row]


def check_plausible(rows: list[list[float]], limit: float = 1e6) -> None:
    """Refuse data with impossible values or backward time, rather than let it reach a report."""
    previous = None
    for row in rows:
        if any(not math.isfinite(v) or abs(v) > limit for v in row[1:]):
            raise ValueError(f"Multisim returned an impossible value at t={row[0]}: {row[1:]}")
        if previous is not None and row[0] <= previous:
            raise ValueError(f"Multisim returned time going backward at t={row[0]}")
        previous = row[0]


def measure(rows: list[list[float]], settle_fraction: float = 0.5) -> dict:
    """Max, min, mean, RMS and frequency over the part of the run after start-up has settled."""
    if not rows:
        raise ValueError("No samples to measure")
    start = rows[-1][0] * settle_fraction
    window = [r for r in rows if r[0] >= start] or rows
    values = [r[1] for r in window]
    high, low = max(values), min(values)
    mean = sum(values) / len(values)
    result = {
        "max": high,
        "min": low,
        "peak_to_peak": high - low,
        "mean": mean,
        "rms": math.sqrt(sum(v * v for v in values) / len(values)),
        "frequency_hz": None,
        "cycles": 0,
        "window_start_s": window[0][0],
        "window_end_s": window[-1][0],
    }
    spread = high - low
    if spread < 1e-3:
        return result
    mid, band = (high + low) / 2, spread * 0.1
    rising, armed = [], False
    for t0, v0, t1, v1 in ((a[0], a[1], b[0], b[1]) for a, b in zip(window, window[1:])):
        if v1 < mid - band:
            armed = True
        if armed and v0 < mid <= v1:
            rising.append(t0 + (mid - v0) / (v1 - v0) * (t1 - t0))
            armed = False
    if len(rising) >= 3:
        result["frequency_hz"] = (len(rising) - 1) / (rising[-1] - rising[0])
        result["cycles"] = len(rising) - 1
    return result


def bode_points(rows: list[list[float]]) -> list[dict]:
    """Frequency, magnitude in dB and phase in degrees from AC rows of (f, real, imaginary)."""
    points = []
    for f, re, im in rows:
        mag = math.hypot(re, im)
        points.append({"frequency_hz": f, "magnitude_db": 20 * math.log10(mag) if mag > 0 else None, "phase_deg": math.degrees(math.atan2(im, re))})
    return points
