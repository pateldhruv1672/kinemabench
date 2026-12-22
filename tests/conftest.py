from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from kinemabench.bench import Bench
from kinemabench.link import Device

Until = Callable[[Callable[[], bool]], None]


@pytest.fixture(params=["sim:serial", "sim:can"])
def bench(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Bench]:
    out = Bench(Device(request.param, 1000), 1000, tmp_path)
    yield out
    out.disconnect()
    if out.device.sim is not None:
        out.device.sim.unplug()


def tick_until(bench: Bench, done: Callable[[], bool], timeout: float = 4.0) -> None:
    end = time.monotonic() + timeout
    while not done():
        assert time.monotonic() < end, f"timed out: {bench.state()}"
        bench.tick()
        time.sleep(0.005)


def tick_for(bench: Bench, seconds: float) -> None:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        bench.tick()
        time.sleep(0.005)
