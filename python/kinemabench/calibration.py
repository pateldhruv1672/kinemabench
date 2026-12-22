"""Sensor calibration: bias, tare and gain tables, with a JSON Schema for export."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib import resources
from itertools import pairwise
from pathlib import Path
from typing import Any

import jsonschema
import numpy as np
import numpy.typing as npt

from . import protocol as p

Floats = npt.NDArray[np.float64]
SENSOR_NAMES = tuple(f"force_{i}" for i in range(p.SENSORS))
MIN_SAMPLES = 100
MAX_NOISE_COUNTS = 60.0
MAX_DRIFT_COUNTS = 15.0


class CalibrationError(ValueError):
    pass


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def load_schema() -> dict[str, Any]:
    text = (resources.files("kinemabench") / "schemas" / "calibration.schema.json").read_text()
    schema: dict[str, Any] = json.loads(text)
    return schema


@dataclass
class Sensor:
    name: str
    bias_counts: float = 0.0
    tare_n: float = 0.0
    # Points of (counts above bias, newtons), strictly increasing in counts.
    table: list[tuple[float, float]] = field(default_factory=list)
    nonlinearity: float | None = None  # worst deviation from a line, fraction of span
    updated_at: str | None = None

    @property
    def calibrated(self) -> bool:
        return len(self.table) >= 2

    def convert(self, counts: npt.ArrayLike) -> Floats:
        """Newtons, or counts above bias until a gain table exists."""
        x = np.asarray(counts, dtype=np.float64) - self.bias_counts
        if not self.calibrated:
            return x
        cx, cy = np.array(self.table).T
        y = np.interp(x, cx, cy)
        # np.interp is flat outside the table; continue the end slopes instead.
        low, high = x < cx[0], x > cx[-1]
        y = np.where(low, cy[0] + (x - cx[0]) * (cy[1] - cy[0]) / (cx[1] - cx[0]), y)
        y = np.where(high, cy[-1] + (x - cx[-1]) * (cy[-1] - cy[-2]) / (cx[-1] - cx[-2]), y)
        return np.asarray(y - self.tare_n, dtype=np.float64)


def steady_mean(counts: npt.ArrayLike) -> float:
    """Mean of a capture, refused unless the signal is quiet, settled and unclipped."""
    x = np.asarray(counts, dtype=np.float64)
    if x.size < MIN_SAMPLES:
        raise CalibrationError(f"only {x.size} samples arrived, need {MIN_SAMPLES}")
    if np.any(np.abs(x) >= p.ADC_MAX):
        raise CalibrationError("the sensor is saturated")
    noise = float(x.std())
    if noise > MAX_NOISE_COUNTS:
        raise CalibrationError(f"the signal is not steady ({noise:.0f} counts of noise)")
    half = x.size // 2
    drift = abs(float(x[:half].mean() - x[half:].mean()))
    if drift > MAX_DRIFT_COUNTS:
        raise CalibrationError(f"the signal is still drifting ({drift:.0f} counts)")
    return float(x.mean())


class Calibration:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path
        self.sensors = [Sensor(name) for name in SENSOR_NAMES]
        self.points: list[list[tuple[float, float]]] = [[] for _ in self.sensors]
        if path is not None and path.exists():
            self.restore(json.loads(path.read_text()))

    def capture_bias(self, index: int, counts: npt.ArrayLike) -> None:
        sensor = self.sensors[index]
        sensor.bias_counts = steady_mean(counts)
        sensor.tare_n = 0.0
        self._changed(sensor)

    def tare(self, index: int, counts: npt.ArrayLike) -> None:
        sensor = self.sensors[index]
        if not sensor.calibrated:
            raise CalibrationError("tare needs a gain table; capture the bias instead")
        sensor.tare_n += float(sensor.convert(steady_mean(counts)))
        self._changed(sensor)

    def add_point(self, index: int, load_n: float, counts: npt.ArrayLike) -> None:
        self.points[index].append((steady_mean(counts), load_n))

    def clear_points(self, index: int) -> None:
        self.points[index].clear()

    def fit(self, index: int) -> None:
        """Turn the collected points into the sensor's gain table."""
        sensor = self.sensors[index]
        points = sorted((c - sensor.bias_counts, load) for c, load in self.points[index])
        if len(points) < 2:
            raise CalibrationError("a gain table needs at least two reference loads")
        x, y = np.array(points).T
        steps = np.diff(y)
        if np.any(np.diff(x) < 20) or not (np.all(steps > 0) or np.all(steps < 0)):
            raise CalibrationError("readings do not rise or fall steadily with load")
        slope, offset = np.polyfit(x, y, 1)
        worst = float(np.max(np.abs(slope * x + offset - y)))
        sensor.table = [(float(a), float(b)) for a, b in points]
        sensor.nonlinearity = worst / float(abs(y[-1] - y[0]))
        sensor.tare_n = 0.0
        self.points[index].clear()
        self._changed(sensor)

    def export(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "sensors": [
                {
                    "name": s.name,
                    "unit": "N" if s.calibrated else "counts",
                    "bias_counts": s.bias_counts,
                    "tare_n": s.tare_n,
                    "gain_table": [{"counts": c, "load_n": n} for c, n in s.table],
                    "nonlinearity": s.nonlinearity,
                    "updated_at": s.updated_at,
                }
                for s in self.sensors
            ],
        }

    def restore(self, document: Any) -> None:
        """Replace everything, or raise and change nothing."""
        try:
            jsonschema.validate(document, load_schema())
        except jsonschema.ValidationError as error:
            raise CalibrationError(f"{error.json_path}: {error.message}") from error
        sensors = []
        for item in document["sensors"]:
            table = [(float(q["counts"]), float(q["load_n"])) for q in item["gain_table"]]
            if any(b[0] <= a[0] for a, b in pairwise(table)):
                raise CalibrationError(f"{item['name']}: gain table counts must increase")
            sensors.append(
                Sensor(
                    item["name"], item["bias_counts"], item["tare_n"], table,
                    item["nonlinearity"], item["updated_at"],
                )
            )  # fmt: skip
        if tuple(s.name for s in sensors) != SENSOR_NAMES:
            raise CalibrationError(f"sensors must be {', '.join(SENSOR_NAMES)}, in order")
        self.sensors = sensors
        self._save()

    def _changed(self, sensor: Sensor) -> None:
        sensor.updated_at = _now()
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.export(), indent=2) + "\n")
        os.replace(temporary, self.path)
