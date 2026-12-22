from __future__ import annotations

import time
from pathlib import Path

import numpy as np
import pytest
from kinemabench import protocol as p
from kinemabench.bench import Bench, Refused
from kinemabench.link import Device
from kinemabench.replay import Library
from kinemabench.sim import SimulatedRig

from .conftest import tick_for, tick_until


def sim(bench: Bench) -> SimulatedRig:
    assert bench.device.sim is not None
    return bench.device.sim


def connect(bench: Bench, *, arm: bool = False) -> None:
    bench.connect()
    tick_until(bench, lambda: bench.connected)
    if arm:
        bench.take_control("me")
        bench.arm("me")
        tick_until(bench, lambda: bool(bench.status & p.Status.ENABLED))


@pytest.mark.parametrize("rate", [250, 1000])
@pytest.mark.parametrize("address", ["sim:serial", "sim:can"])
def test_stream_arrives_complete(address: str, rate: int, tmp_path: Path) -> None:
    bench = Bench(Device(address, rate), rate, tmp_path)
    connect(bench)
    tick_for(bench, 1.5)
    state = bench.state()
    bench.disconnect()
    sim(bench).unplug()
    assert state["rate_hz"] == pytest.approx(rate, rel=0.02)
    assert state["stats"]["samples"] > rate * 1.2
    assert state["stats"]["sequence_lost"] == 0
    assert state["stats"]["overflow"] == 0
    assert state["stats"]["bad_packets"] == 0


def test_lost_samples_are_counted(bench: Bench) -> None:
    connect(bench)
    sim(bench).drop_next = 7
    tick_until(bench, lambda: bench.state()["stats"]["sequence_lost"] == 7)


def test_jog_needs_control_and_arming(bench: Bench) -> None:
    connect(bench)
    with pytest.raises(Refused, match="Take control"):
        bench.jog("me", 0, 10)
    bench.take_control("me")
    with pytest.raises(Refused, match="Another window"):
        bench.take_control("you")
    with pytest.raises(Refused, match="Arm"):
        bench.jog("me", 0, 10)


def test_jog_moves_and_stops_without_further_commands(bench: Bench) -> None:
    connect(bench, arm=True)
    for _ in range(10):
        bench.jog("me", 1, 30)
        tick_for(bench, 0.05)
    assert bench.axes[1].position_mm > 5
    assert abs(bench.axes[0].position_mm) < 0.01
    tick_for(bench, 0.4)  # longer than the jog's time to live
    resting = bench.axes[1].position_mm
    tick_for(bench, 0.2)
    assert bench.axes[1].position_mm == pytest.approx(resting, abs=0.01)
    assert bench.status & p.Status.WATCHDOG


def test_travel_ends_at_the_soft_limit(bench: Bench) -> None:
    connect(bench)
    bench.take_control("me")
    bench.set_limits("me", 1, -10, 8)
    bench.arm("me")
    for _ in range(30):
        bench.jog("me", 1, 100)
        tick_for(bench, 0.04)
    assert 7 < bench.axes[1].position_mm < 8.5
    bench.jog("me", 1, -20)  # moving back inside is still allowed
    tick_for(bench, 0.15)
    assert bench.axes[1].position_mm < 8
    with pytest.raises(Refused, match="Disarm"):
        bench.set_limits("me", 1, -50, 50)
    bench.disarm("me")
    with pytest.raises(Refused, match="Limits"):
        bench.set_limits("me", 1, 5, -5)


@pytest.mark.parametrize("velocity", [20, 100])
def test_a_stalled_console_cannot_run_past_the_soft_limit(bench: Bench, velocity: float) -> None:
    connect(bench)
    bench.take_control("me")
    bench.set_limits("me", 1, -10, 3)
    bench.arm("me")
    bench.jog("me", 1, velocity)
    time.sleep(0.2)  # the command is never renewed, and nothing is read
    tick_for(bench, 0.3)
    assert 1 < bench.axes[1].position_mm < 3.05


def test_hardware_estop_disarms_and_latches(bench: Bench) -> None:
    connect(bench, arm=True)
    bench.jog("me", 1, 50)
    sim(bench).estop_pressed = True
    tick_until(bench, lambda: not bench.armed)
    assert bench.state()["estop_pressed"]
    with pytest.raises(Refused, match="pressed"):
        bench.arm("me")
    with pytest.raises(Refused, match="Release"):
        bench.reset_estop("me")
    sim(bench).estop_pressed = False
    tick_until(bench, lambda: not bench.state()["estop_pressed"])
    with pytest.raises(Refused, match="Reset"):
        bench.arm("me")
    bench.reset_estop("me")
    tick_until(bench, lambda: not bench.state()["estop_latched"])
    assert not bench.armed  # a reset alone never re-arms
    bench.arm("me")


def test_anyone_can_trip_the_estop(bench: Bench) -> None:
    connect(bench, arm=True)
    bench.estop()
    assert not bench.armed
    tick_until(bench, lambda: bool(bench.state()["estop_latched"]))


def test_unplugging_disarms_and_reconnects_disarmed(bench: Bench) -> None:
    connect(bench, arm=True)
    bench.jog("me", 1, 50)
    sim(bench).unplug()
    tick_until(bench, lambda: not bench.connected)
    assert not bench.armed
    with pytest.raises(Refused, match="not connected"):
        bench.arm("me")
    before = bench.state()
    assert before["connection"] == "connecting"
    tick_until(bench, lambda: bench.connected)
    tick_for(bench, 0.2)
    assert not bench.armed
    assert not bench.status & p.Status.ENABLED
    resting = bench.axes[1].position_mm
    tick_for(bench, 0.2)
    assert bench.axes[1].position_mm == pytest.approx(resting, abs=0.01)


def test_a_disconnection_shows_up_in_the_recording(bench: Bench) -> None:
    connect(bench)
    tick_for(bench, 0.2)
    bench.start_recording("parquet")
    sim(bench).unplug()
    tick_until(bench, lambda: not bench.connected)
    tick_until(bench, lambda: bench.connected)
    tick_for(bench, 0.2)
    recording = Library(bench.recordings).load(bench.stop_recording())
    (gap,) = [e for e in recording.events if e.kind == "gap"]
    assert gap.end_s - gap.start_s > 0.3


def test_arming_needs_fresh_telemetry(bench: Bench) -> None:
    connect(bench)
    bench.take_control("me")
    sim(bench).unplug()
    time.sleep(0.3)  # the link has not been declared lost yet
    with pytest.raises(Refused, match="late"):
        bench.arm("me")


def test_losing_the_controlling_window_disarms(bench: Bench) -> None:
    connect(bench, arm=True)
    bench.release_control("someone else")
    assert bench.armed
    bench.release_control("me")
    assert not bench.armed
    tick_until(bench, lambda: not bench.status & p.Status.ENABLED)


def test_time_never_runs_backwards_across_reconnects(bench: Bench) -> None:
    times: list[np.ndarray] = []
    bench.on_block = lambda data: times.append(
        np.frombuffer(data, "<f8", 1, 8)
        + np.frombuffer(data, "<f4", np.frombuffer(data, "<u4", 1)[0], 16)
    )
    connect(bench)
    tick_for(bench, 0.2)
    sim(bench).unplug()
    tick_until(bench, lambda: not bench.connected)
    tick_until(bench, lambda: bench.connected)
    tick_for(bench, 0.2)
    assert np.all(np.diff(np.concatenate(times)) > 0)


def test_missing_device_is_reported_and_retried(tmp_path: Path) -> None:
    bench = Bench(Device("serial:/dev/does-not-exist", 1000), 1000, tmp_path)
    bench.connect()
    bench.tick()
    assert "cannot open" in bench.notice
    assert bench.state()["connection"] == "connecting"
    first = bench._retry_at
    time.sleep(0.55)
    bench.tick()
    assert bench._retry_at - first > 0.9  # backing off


@pytest.mark.parametrize("address", ["", "usb:1", "sim:usb", "serial:"])
def test_bad_addresses(address: str) -> None:
    with pytest.raises(ValueError):
        Device(address, 1000)
