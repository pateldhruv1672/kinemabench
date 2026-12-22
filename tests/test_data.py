from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from kinemabench import protocol as p
from kinemabench import replay
from kinemabench.bench import Bench
from kinemabench.calibration import Calibration, CalibrationError
from kinemabench.recorder import COLUMNS, Recorder

from .conftest import tick_for, tick_until

RNG = np.random.default_rng(3)


def noisy(level: float, n: int = 1000, sigma: float = 4) -> Any:
    return np.round(level + RNG.normal(0, sigma, n))


def calibrated(path: Path | None = None) -> Calibration:
    out = Calibration(path)
    out.capture_bias(0, noisy(300))
    for load in (0, 50, 100):
        out.add_point(0, load, noisy(300 + load * 100))
    out.fit(0)
    return out


# Calibration


def test_gain_table_converts_and_extrapolates() -> None:
    sensor = calibrated().sensors[0]
    got = sensor.convert([300, 300 + 7500, 300 + 12000, 300 - 1000])
    assert got == pytest.approx([0, 75, 120, -10], abs=0.2)
    assert sensor.nonlinearity is not None and sensor.nonlinearity < 0.001


def test_tare_and_a_new_bias_keep_the_gain() -> None:
    cal = calibrated()
    cal.tare(0, noisy(300 + 2000))
    assert float(cal.sensors[0].convert(300 + 5000)) == pytest.approx(30, abs=0.1)
    cal.tare(0, noisy(300 + 3000))
    assert float(cal.sensors[0].convert(300 + 3000)) == pytest.approx(0, abs=0.1)
    cal.capture_bias(0, noisy(500))
    assert float(cal.sensors[0].convert(500 + 1000)) == pytest.approx(10, abs=0.1)
    with pytest.raises(CalibrationError, match="gain table"):
        cal.tare(1, noisy(0))


@pytest.mark.parametrize(
    ("counts", "reason"),
    [
        (noisy(0, 20), "only 20"),
        (np.full(500, 32767), "saturated"),
        (noisy(0, sigma=200), "not steady"),
        (np.linspace(0, 100, 1000), "drifting"),
    ],
)
def test_unsteady_captures_are_refused(counts: Any, reason: str) -> None:
    with pytest.raises(CalibrationError, match=reason):
        Calibration().capture_bias(0, counts)


def test_loads_must_be_monotonic() -> None:
    cal = Calibration()
    cal.add_point(0, 0, noisy(0))
    with pytest.raises(CalibrationError, match="at least two"):
        cal.fit(0)
    cal.add_point(0, 50, noisy(5000))
    cal.add_point(0, 100, noisy(3000))
    with pytest.raises(CalibrationError, match="steadily"):
        cal.fit(0)


def test_export_round_trip_and_validation(tmp_path: Path) -> None:
    cal = calibrated(tmp_path / "cal.json")
    again = Calibration(tmp_path / "cal.json")
    assert again.export() == cal.export()
    broken = json.loads(json.dumps(cal.export()))
    broken["sensors"][0]["gain_table"].reverse()
    with pytest.raises(CalibrationError, match="increase"):
        again.restore(broken)
    broken["sensors"][0]["extra"] = 1
    with pytest.raises(CalibrationError, match="extra"):
        again.restore(broken)
    assert again.export() == cal.export()


# Recording and replay


def make_block(n: int, **changes: Any) -> dict[str, Any]:
    tick = np.arange(n)
    block: dict[str, Any] = {name: np.zeros(n, kind) for name, kind in COLUMNS.items()}
    block["t_s"] = tick / 1000
    block["device_us"] = tick * 1000
    block["seq"] = (tick & 0xFFFF).astype("u4")
    for i in range(p.SENSORS):
        block[f"adc_{i}"] = noisy(0, n).astype("i2")
    return {**block, **changes}


@pytest.mark.parametrize("fmt", ["parquet", "hdf5"])
def test_recording_round_trip_and_events(tmp_path: Path, fmt: str) -> None:
    n = 12000
    adc = noisy(300, n)
    adc[4000:4400] += 3000 * np.exp(-np.arange(400) / 80)
    adc[9000:9050] = p.ADC_MAX
    block = make_block(n, adc_0=adc.astype("i2"))
    kept = np.ones(n, bool)
    kept[6000:6010] = False
    metadata = {"calibration": calibrated().export()}
    recorder = Recorder(tmp_path, "run", fmt, metadata)
    for start in range(0, n, 500):
        part = slice(start, start + 500)
        recorder.write({k: v[part][kept[part]] for k, v in block.items()})
    assert not recorder.path.exists()  # only complete files get the final name
    path = recorder.finish()

    got = replay.Library(tmp_path).load(path.name)
    for name in COLUMNS:
        assert np.array_equal(got.data[name], block[name][kept]), name
    assert got.units["force_0"] == "N" and got.units["force_1"] == "counts"
    found = {(e.kind, e.channel) for e in got.events}
    assert found == {("contact", "force_0"), ("saturation", "force_0"), ("gap", None)}
    contact = next(e for e in got.events if e.kind == "contact")
    assert contact.start_s == pytest.approx(3.995, abs=0.006)
    assert contact.peak == pytest.approx(30, abs=1)
    saturation = next(e for e in got.events if e.kind == "saturation")
    assert (saturation.start_s, saturation.end_s) == pytest.approx((9.0, 9.049))
    gap = next(e for e in got.events if e.kind == "gap")
    assert gap.peak == 10


def test_quiet_recording_has_no_events(tmp_path: Path) -> None:
    recorder = Recorder(tmp_path, "quiet", "parquet", {"calibration": Calibration().export()})
    recorder.write(make_block(20000))
    assert replay.read(recorder.finish()).events == []


def test_window_never_hides_a_spike(tmp_path: Path) -> None:
    adc = np.zeros(10000)
    adc[7777] = 900
    recorder = Recorder(tmp_path, "s", "parquet", {"calibration": Calibration().export()})
    recorder.write(make_block(10000, adc_2=adc.astype("i2")))
    recording = replay.read(recorder.finish())
    view = replay.window(recording, 0, 10, 100)
    assert len(view["t"]) == 100
    assert max(view["channels"]["force_2"]["max"]) == 900
    assert replay.window(recording, 50, 60, 100)["t"] == []


def test_library_only_serves_its_own_files(tmp_path: Path) -> None:
    folder = tmp_path / "recordings"
    folder.mkdir()
    (tmp_path / "secret.h5").write_text("x")
    library = replay.Library(folder)
    for name in ("../secret.h5", "missing.h5", ".h5", "a/b.h5"):
        with pytest.raises(FileNotFoundError):
            library.path(name)


def test_live_recording_includes_the_moments_before(bench: Bench) -> None:
    bench.connect()
    tick_until(bench, lambda: bench.connected)
    tick_for(bench, 0.6)
    bench.start_recording("parquet")
    tick_for(bench, 0.4)
    name = bench.stop_recording()
    recording = replay.Library(bench.recordings).load(name)
    assert recording.t[-1] - recording.t[0] > 0.85
    assert not [e for e in recording.events if e.kind == "gap"]
    assert recording.metadata["device"] == bench.device.address


def test_disk_errors_are_reported(tmp_path: Path) -> None:
    recorder = Recorder(tmp_path, "bad", "hdf5", {})
    recorder.write({"t_s": np.zeros(1)})
    with pytest.raises(OSError, match="incomplete"):
        recorder.finish()
    assert not recorder.path.exists()
