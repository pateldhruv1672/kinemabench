from __future__ import annotations

import json
import struct
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from kinemabench.bench import CHANNELS, Bench
from kinemabench.link import Device
from kinemabench.server import create_app
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

BASE = "http://127.0.0.1"
SOCKET = "ws://127.0.0.1/ws"


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    bench = Bench(Device("sim:serial", 500), 500, tmp_path)
    with TestClient(create_app(bench, ["127.0.0.1"]), base_url=BASE) as out:
        wait(out, lambda s: s["connection"] == "connected")
        yield out


def wait(client: TestClient, done: Any, timeout: float = 5) -> dict[str, Any]:
    end = time.monotonic() + timeout
    while True:
        state: dict[str, Any] = client.get("/api/state").json()
        if done(state):
            return state
        assert time.monotonic() < end, state
        time.sleep(0.02)


def next_json(socket: WebSocketTestSession, kind: str) -> dict[str, Any]:
    while True:
        message = socket.receive()
        if message.get("text"):
            out: dict[str, Any] = json.loads(message["text"])
            if out["type"] == kind:
                return out


def test_binary_telemetry_layout(client: TestClient) -> None:
    with client.websocket_connect(SOCKET) as socket:
        while not (data := socket.receive().get("bytes")):
            pass
    n, channels, t0 = struct.unpack_from("<IId", data)
    assert channels == len(CHANNELS) == len(client.get("/api/info").json()["channels"])
    assert t0 >= 0
    assert len(data) == 16 + 4 * n * (channels + 1)


def test_control_session(client: TestClient) -> None:
    with client.websocket_connect(SOCKET) as socket:
        socket.send_json({"type": "jog", "axis": 1, "velocity": 40})
        assert next_json(socket, "error")["message"] == "Take control first"
        socket.send_text("nonsense")
        assert next_json(socket, "error")["message"] == "Malformed command"
        socket.send_json({"type": "take"})
        socket.send_json({"type": "arm"})
        for _ in range(8):
            socket.send_json({"type": "jog", "axis": 1, "velocity": 40})
            time.sleep(0.05)
        state = wait(client, lambda s: s["axes"][1]["position_mm"] > 3)
        assert state["armed"]
    # Closing the socket is all it takes to make the bench safe.
    wait(client, lambda s: not s["armed"] and not s["controlled"])


def test_other_sites_cannot_drive_the_bench(client: TestClient) -> None:
    evil = {"origin": "https://evil.example"}
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(SOCKET, headers=evil):
        pass
    assert client.post("/api/disconnect", headers=evil).status_code == 403
    assert client.get("/api/state", headers={"host": "rebound.example"}).status_code == 400
    assert client.post("/api/connect", headers={"origin": BASE}).status_code == 200


def test_calibration_workflow(client: TestClient) -> None:
    def ok(response: Any) -> None:
        assert response.status_code == 200, response.text

    ok(client.post("/api/calibration/bias?sensor=0"))
    for load in (0, 60, 120):
        ok(client.post("/api/sim", json={"loads": [load, 0, 0, 0]}))
        time.sleep(0.1)
        ok(client.post(f"/api/calibration/point?sensor=0&load_n={load}"))
    ok(client.post("/api/calibration/fit?sensor=0"))
    exported = client.get("/api/calibration").json()
    table = exported["sensors"][0]["gain_table"]
    assert [round(q["counts"] / 100) for q in table] == pytest.approx([0, 60, 120], abs=1)
    ok(client.put("/api/calibration", json=exported))
    assert client.put("/api/calibration", json={}).status_code == 409
    assert client.post("/api/calibration/bias?sensor=9").status_code == 422


def test_recording_through_the_api(client: TestClient) -> None:
    assert client.post("/api/recording/stop").status_code == 409
    name = client.post("/api/recording/start?format=hdf5").json()["name"]
    time.sleep(0.4)
    assert client.post("/api/recording/stop").json()["name"] == name
    assert [r["name"] for r in client.get("/api/recordings").json()] == [name]
    info = client.get(f"/api/recordings/{name}").json()
    view = client.get(
        f"/api/recordings/{name}/window",
        params={"start": info["start_s"], "end": info["end_s"], "points": 50},
    ).json()
    assert len(view["t"]) == 50
    assert client.get(f"/api/recordings/{name}/file").content[:4] == b"\x89HDF"
    assert client.get("/api/recordings/nope.h5").status_code == 404
