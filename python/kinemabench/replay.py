"""Loads recordings, finds events in them and serves zoomable envelopes."""

from __future__ import annotations

import json
import re
from collections import OrderedDict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import h5py
import numpy as np
import numpy.typing as npt
import pyarrow.parquet as pq

from . import protocol as p
from .calibration import Calibration
from .recorder import COLUMNS, FORMATS

Floats = npt.NDArray[np.float64]
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
CLIP_RUN = 3
MERGE_S = 0.1
EDGE_S = 0.005
MIN_JUMP_COUNTS = 60.0
CACHE = 2


@dataclass(frozen=True)
class Event:
    kind: str  # contact, saturation or gap
    channel: str | None
    start_s: float
    end_s: float
    peak: float
    detail: str


@dataclass(frozen=True)
class Recording:
    name: str
    metadata: dict[str, Any]
    data: dict[str, npt.NDArray[Any]]
    channels: dict[str, Floats]
    units: dict[str, str]
    events: list[Event]

    @property
    def t(self) -> Floats:
        return self.data["t_s"]


class Library:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._cache: OrderedDict[tuple[str, int], Recording] = OrderedDict()

    def list(self) -> list[dict[str, Any]]:
        if not self.folder.is_dir():
            return []
        files = [f for f in self.folder.iterdir() if f.suffix in FORMATS.values()]
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        return [{"name": f.name, "bytes": f.stat().st_size} for f in files]

    def path(self, name: str) -> Path:
        path = self.folder / name
        if not NAME.match(name) or path.suffix not in FORMATS.values() or not path.is_file():
            raise FileNotFoundError(name)
        return path

    def load(self, name: str) -> Recording:
        path = self.path(name)
        key = (name, path.stat().st_mtime_ns)
        if key not in self._cache:
            self._cache[key] = read(path)
            while len(self._cache) > CACHE:
                self._cache.popitem(last=False)
        self._cache.move_to_end(key)
        return self._cache[key]


def read(path: Path) -> Recording:
    if path.suffix == ".parquet":
        table = pq.read_table(path)
        metadata = json.loads(table.schema.metadata[b"kinemabench"])
        data = {name: table[name].to_numpy() for name in COLUMNS}
    else:
        with h5py.File(path, "r") as file:
            metadata = json.loads(file.attrs["kinemabench"])
            data = {name: file[name][()] for name in COLUMNS}
    # Raw counts are stored, so old data can always be converted again.
    calibration = Calibration()
    calibration.restore(metadata["calibration"])
    channels: dict[str, Floats] = {}
    units: dict[str, str] = {}
    for a in range(p.AXES):
        for column, unit in (
            (f"position_{a}_mm", "mm"),
            (f"velocity_{a}_mm_s", "mm/s"),
            (f"current_{a}_ma", "mA"),
        ):
            channels[column] = data[column].astype(np.float64)
            units[column] = unit
    for i, sensor in enumerate(calibration.sensors):
        channels[sensor.name] = sensor.convert(data[f"adc_{i}"])
        units[sensor.name] = "N" if sensor.calibrated else "counts"
    return Recording(path.name, metadata, data, channels, units, find_events(data, channels, units))


def find_events(
    data: dict[str, npt.NDArray[Any]], channels: dict[str, Floats], units: dict[str, str]
) -> list[Event]:
    t: Floats = data["t_s"]
    events: list[Event] = []
    if t.size < 2:
        return events
    period = float(np.median(np.diff(t)))
    for i in range(p.SENSORS):
        name = f"force_{i}"
        counts = data[f"adc_{i}"].astype(np.float64)
        events += _saturation(name, t, counts)
        events += _contacts(name, t, counts, channels[name], units[name], period)
    # t_s follows the device clock and is re-aligned after a reconnect, so it
    # shows both samples lost on the link and time spent disconnected.
    steps = np.diff(t)
    for at in np.flatnonzero(steps > 1.5 * period):
        missing = round(float(steps[at]) / period) - 1
        detail = f"{missing} samples missing"
        events.append(Event("gap", None, float(t[at]), float(t[at + 1]), missing, detail))
    return sorted(events, key=lambda e: e.start_s)


def _runs(mask: npt.NDArray[np.bool_]) -> npt.NDArray[np.int64]:
    """Rows of (first, last) index for each run of True."""
    edges = np.diff(np.concatenate(([0], mask.astype(np.int8), [0])))
    return np.column_stack((np.flatnonzero(edges == 1), np.flatnonzero(edges == -1) - 1))


def _saturation(name: str, t: Floats, counts: Floats) -> list[Event]:
    out = []
    for first, last in _runs((counts >= p.ADC_MAX) | (counts <= -p.ADC_MAX - 1)):
        n = int(last - first + 1)
        if n >= CLIP_RUN:
            peak = float(counts[first])
            detail = f"{n} samples at the rail"
            out.append(Event("saturation", name, float(t[first]), float(t[last]), peak, detail))
    return out


def _contacts(
    name: str, t: Floats, counts: Floats, values: Floats, unit: str, period: float
) -> list[Event]:
    """Fast changes in force that stand well clear of the channel's own noise."""
    k = max(1, round(EDGE_S / period))
    if counts.size <= 2 * k:
        return []
    jump = np.abs(counts[k:] - counts[:-k])
    noise = 1.4826 * float(np.median(np.abs(jump - np.median(jump))))
    runs = _runs(jump > max(MIN_JUMP_COUNTS, 10 * noise))
    merged: list[list[int]] = []
    for first, last in runs:
        if merged and t[first] - t[merged[-1][1]] < MERGE_S:
            merged[-1][1] = int(last) + k
        else:
            merged.append([int(first), int(last) + k])
    out = []
    for first, last in merged:
        last = min(last, counts.size - 1)
        window = values[first : last + 1]
        peak = float(window[np.argmax(np.abs(window - values[first]))])
        change = peak - float(values[first])
        out.append(
            Event("contact", name, float(t[first]), float(t[last]), peak, f"{change:+,.1f} {unit}")
        )
    return out


def summary(recording: Recording) -> dict[str, Any]:
    t = recording.t
    return {
        "name": recording.name,
        "metadata": recording.metadata,
        "samples": int(t.size),
        "start_s": float(t[0]) if t.size else 0.0,
        "end_s": float(t[-1]) if t.size else 0.0,
        "units": recording.units,
        "events": [asdict(e) for e in recording.events],
    }


def window(recording: Recording, start: float, end: float, points: int) -> dict[str, Any]:
    """Min/max per bucket, so a one-sample spike stays visible at any zoom."""
    first = int(np.searchsorted(recording.t, start, "left"))
    last = int(np.searchsorted(recording.t, end, "right"))
    t = recording.t[first:last]
    if t.size == 0:
        return {"t": [], "channels": {name: {"min": [], "max": []} for name in recording.channels}}
    starts = np.unique(np.linspace(0, t.size, min(points, t.size), endpoint=False).astype(np.int64))
    channels = {}
    for name, values in recording.channels.items():
        part = values[first:last]
        channels[name] = {
            "min": np.minimum.reduceat(part, starts).round(6).tolist(),
            "max": np.maximum.reduceat(part, starts).round(6).tolist(),
        }
    return {"t": t[starts].round(6).tolist(), "channels": channels}
