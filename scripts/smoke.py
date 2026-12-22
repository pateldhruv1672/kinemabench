"""End-to-end check of a running console: `python scripts/smoke.py [URL]`.

Expects a simulated device. Uses only packages the console itself installs.
"""

from __future__ import annotations

import json
import sys
import time
import urllib.request
from collections.abc import Callable
from typing import Any

from websockets.sync.client import connect

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8460"


def call(path: str, method: str = "GET", body: Any = None) -> Any:
    data = None if body is None else json.dumps(body).encode()
    headers = {"content-type": "application/json"}
    request = urllib.request.Request(BASE + path, data, headers, method=method)
    with urllib.request.urlopen(request, timeout=10) as response:
        return json.load(response)


def wait(what: str, done: Callable[[dict[str, Any]], bool], timeout: float = 15) -> dict[str, Any]:
    end = time.monotonic() + timeout
    state: dict[str, Any] = {}
    while time.monotonic() < end:
        try:
            state = call("/api/state")
            if done(state):
                print(f"ok  {what}")
                return state
        except OSError:
            pass  # the server may still be starting
        time.sleep(0.1)
    raise SystemExit(f"FAILED  {what}: {json.dumps(state)}")


def main() -> None:
    wait("device connected", lambda s: s["connection"] == "connected")
    rate = call("/api/info")["rate_hz"]
    wait("telemetry at full rate", lambda s: abs(s["rate_hz"] / rate - 1) < 0.05)
    call("/api/calibration/bias?sensor=0", "POST")
    print("ok  bias captured")
    recording = call("/api/recording/start?format=parquet", "POST")["name"]

    with connect(BASE.replace("http", "ws", 1) + "/ws") as socket:
        socket.send('{"type": "take"}')
        socket.send('{"type": "arm"}')
        wait("armed", lambda s: s["armed"])
        for _ in range(12):
            socket.send('{"type": "jog", "axis": 1, "velocity": 30}')
            time.sleep(0.05)
        wait("axis moved", lambda s: s["axes"][1]["position_mm"] > 5)
        call("/api/sim", "POST", {"unplug": True})
        wait("disarmed when unplugged", lambda s: not s["armed"])
        wait("noticed the lost link", lambda s: s["connection"] == "connecting")
        state = wait("reconnected", lambda s: s["connection"] == "connected")
        if state["armed"]:
            raise SystemExit("FAILED  the bench re-armed itself after reconnecting")
        socket.send('{"type": "arm"}')
        wait("armed again", lambda s: s["armed"])
    state = wait("disarmed when the window closed", lambda s: not s["armed"])
    if state["stats"]["overflow"]:
        raise SystemExit("FAILED  samples overflowed the ring buffer")

    call("/api/recording/stop", "POST")
    summary = call(f"/api/recordings/{recording}")
    if [e["kind"] for e in summary["events"]].count("gap") < 1:
        raise SystemExit(f"FAILED  the disconnection is missing from {recording}")
    print(f"ok  recording replayed, {summary['samples']} samples")
    with urllib.request.urlopen(BASE, timeout=10) as page:
        if b"KinemaBench" not in page.read():
            raise SystemExit("FAILED  the web console is not being served")
    print("ok  web console served")


if __name__ == "__main__":
    main()
