"""The control loop: connection handling, motion interlocks and data fan-out.

Everything here runs on one thread. `tick()` is called about 60 times a second
and never waits on the device.
"""

from __future__ import annotations

import asyncio
import math
import struct
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from . import protocol as p
from .calibration import SENSOR_NAMES, Calibration
from .link import Device, Link, LinkError
from .recorder import FORMATS, Recorder

Block = dict[str, npt.NDArray[Any]]

TICK_S = 1 / 60
QUIET_S = 0.25  # telemetry this late disarms
LOST_S = 1.0  # telemetry this late counts as a lost connection
ARM_GRACE_S = 0.5
JOG_TTL_MS = 200  # the device stops by itself if jog commands dry up
BRAKING_MM_S2 = 400.0
REACTION_S = 0.1  # near a limit, a jog lasts this long minus the telemetry delay
TELEMETRY_DELAY_S = 0.02
PRETRIGGER_S = 2.0
MAX_SPEED_MM_S = 100.0
MAX_TRAVEL_MM = 60.0
CHANNELS: tuple[tuple[str, str], ...] = (
    *((f"position_{a}_mm", "mm") for a in range(p.AXES)),
    *((f"current_{a}_ma", "mA") for a in range(p.AXES)),
    *((name, "N") for name in SENSOR_NAMES),
)


class Refused(ValueError):
    """The bench will not do that now; the message says why."""


@dataclass
class Axis:
    position_mm: float = 0.0
    low_mm: float = -50.0
    high_mm: float = 50.0


class Bench:
    def __init__(self, device: Device, rate_hz: int, data: Path) -> None:
        self.device = device
        self.rate_hz = rate_hz
        self.recordings = data / "recordings"
        self.calibration = Calibration(data / "calibration.json")
        self.axes = [Axis() for _ in range(p.AXES)]
        self.holder: str | None = None
        self.armed = False
        self.connected = False
        self.notice = ""
        self.status = p.Status(0)
        self.recorder: Recorder | None = None
        self.on_block: Callable[[bytes], None] | None = None
        self._wanted = False
        self._link: Link | None = None
        self._retry_at = 0.0
        self._retry_delay = 0.5
        self._last_data = 0.0
        self._armed_at = 0.0
        self._start = time.monotonic()
        self._offset_s: float | None = None
        self._last_t = -math.inf
        self._history: deque[Block] = deque()
        self._collectors: list[list[npt.NDArray[Any]]] = []
        self._saturated = [False] * p.SENSORS
        self._measured_hz = 0.0
        self._stats: dict[str, int] = {}

    # Connection

    def connect(self) -> None:
        self._wanted = True
        self._retry_at = 0.0
        self._retry_delay = 0.5
        self.notice = ""

    def disconnect(self) -> None:
        """Stop, disable, then let go of the device."""
        self._wanted = False
        if self._link is not None:
            self._try_send(p.STOP)
            self._try_send(p.enable(False))
        self._drop("")

    def _open(self, now: float) -> None:
        try:
            self._link = self.device.open()
        except LinkError as error:
            self.notice = str(error)
            self._retry_at = now + self._retry_delay
            self._retry_delay = min(5.0, self._retry_delay * 2)
            return
        self._last_data = now
        self._offset_s = None
        # Reconnecting must never resume motion: assert a safe state first.
        self._try_send(p.STOP)
        self._try_send(p.enable(False))
        self._send_limits()

    def _drop(self, notice: str) -> None:
        link, self._link = self._link, None
        if link is not None:
            link.close()
        self.armed = False
        self.connected = False
        self.notice = notice
        self._measured_hz = 0.0
        self._retry_at = time.monotonic() + self._retry_delay

    def _send(self, *commands: p.Command) -> None:
        if self._link is None or not self.connected:
            raise Refused("The device is not connected")
        try:
            for command in commands:
                self._link.send(command)
        except LinkError as error:
            self._drop(str(error))
            raise Refused(str(error)) from error

    def _try_send(self, command: p.Command) -> None:
        if self._link is not None:
            try:
                self._link.send(command)
            except LinkError as error:
                self.notice = str(error)

    def _send_limits(self) -> None:
        for i, axis in enumerate(self.axes):
            self._try_send(p.limit(i, False, axis.low_mm))
            self._try_send(p.limit(i, True, axis.high_mm))

    # Control loop

    async def run(self) -> None:
        try:
            while True:
                self.tick()
                await asyncio.sleep(TICK_S)
        finally:
            self.disconnect()
            if self.recorder is not None:
                self.stop_recording()

    def tick(self) -> None:
        now = time.monotonic()
        if self._link is None:
            if self._wanted and now >= self._retry_at:
                self._open(now)
            return
        samples = self._link.drain()
        self._stats = self._link.stats()
        if samples.size:
            if not self.connected:
                self.connected = True
                self._retry_delay = 0.5
                self.notice = ""
            self._last_data = now
            self._ingest(samples)
        quiet = now - self._last_data
        if not self._link.up:
            self._drop("The device was unplugged. Reconnecting.")
        elif quiet > LOST_S:
            self._drop("The device stopped sending data. Reconnecting.")
        elif self.armed:
            if quiet > QUIET_S:
                self._disarm("Disarmed: telemetry is late")
            elif self.status & (p.Status.ESTOP_LATCHED | p.Status.ESTOP_PRESSED):
                self._disarm("Disarmed by the emergency stop")
            elif not self.status & p.Status.ENABLED and now - self._armed_at > ARM_GRACE_S:
                self._disarm("Disarmed: the device disabled its drives")

    def _ingest(self, samples: npt.NDArray[np.void]) -> None:
        device_s = samples["device_us"] / 1e6
        if self._offset_s is None:
            # Plot time follows the smooth device clock, re-aligned per connection.
            now = max(time.monotonic() - self._start, self._last_t + 1 / self.rate_hz)
            self._offset_s = now - float(device_s[0])
        t = device_s + self._offset_s
        if t.size > 1:
            hz = (t.size - 1) / max(1e-9, float(t[-1] - t[0]))
            self._measured_hz += 0.1 * (hz - self._measured_hz) if self._measured_hz else hz
        self._last_t = float(t[-1])
        block: Block = {
            "t_s": t,
            "host_ns": samples["host_ns"].copy(),
            "device_us": samples["device_us"].copy(),
            "seq": samples["seq"].copy(),
            "status": samples["status"].copy(),
        }
        for a, axis in enumerate(self.axes):
            block[f"position_{a}_mm"] = samples["position_um"][:, a] / 1000
            block[f"velocity_{a}_mm_s"] = samples["velocity"][:, a] * p.VELOCITY_SCALE
            block[f"current_{a}_ma"] = samples["current_ma"][:, a].copy()
            axis.position_mm = float(block[f"position_{a}_mm"][-1])
        for i in range(p.SENSORS):
            counts = samples["adc"][:, i].copy()
            block[f"adc_{i}"] = counts
            self._saturated[i] = bool(np.any(np.abs(counts.astype(np.int32)) >= p.ADC_MAX))
        self.status = p.Status(int(samples["status"][-1]))

        self._history.append(block)
        while self._last_t - self._history[0]["t_s"][-1] > PRETRIGGER_S:
            self._history.popleft()
        if self.recorder is not None:
            self.recorder.write(block)
        for collector in self._collectors:
            collector.append(samples["adc"].copy())
        if self.on_block is not None:
            self.on_block(self._encode(block))

    def _encode(self, block: Block) -> bytes:
        """u32 samples | u32 channels | f64 t0 | f32 dt[n] | f32 values[channels][n]"""
        t = block["t_s"]
        rows = [t - t[0]]
        for name, _ in CHANNELS:
            if name in block:
                rows.append(block[name])
            else:
                index = SENSOR_NAMES.index(name)
                rows.append(self.calibration.sensors[index].convert(block[f"adc_{index}"]))
        head = struct.pack("<IId", t.size, len(CHANNELS), t[0])
        return head + np.asarray(rows, dtype="<f4").tobytes()

    # Motion

    def _require_control(self, client: str) -> None:
        if self.holder != client:
            raise Refused("Take control first")

    def take_control(self, client: str) -> None:
        if self.holder not in (None, client):
            raise Refused("Another window has control")
        self.holder = client

    def release_control(self, client: str) -> None:
        """Also called when the client's connection drops."""
        if self.holder == client:
            self.holder = None
            if self.armed:
                self._disarm("Disarmed: the window in control closed or released it")

    def arm(self, client: str) -> None:
        self._require_control(client)
        if self.status & p.Status.ESTOP_PRESSED:
            raise Refused("The emergency stop button is pressed")
        if self.status & p.Status.ESTOP_LATCHED:
            raise Refused("Reset the emergency stop first")
        if self.connected and time.monotonic() - self._last_data > QUIET_S:
            raise Refused("Telemetry is late, so the bench cannot be armed")
        self._send(p.STOP, p.enable(True))
        self.armed = True
        self._armed_at = time.monotonic()
        self.notice = ""

    def disarm(self, client: str) -> None:
        self._require_control(client)
        self._disarm("")

    def _disarm(self, notice: str) -> None:
        self.armed = False
        self.notice = notice
        self._try_send(p.STOP)
        self._try_send(p.enable(False))

    def jog(self, client: str, index: int, velocity_mm_s: float) -> None:
        """Keep moving for one more TTL. The caller repeats this while held."""
        self._require_control(client)
        if not self.armed:
            raise Refused("Arm the drives first")
        axis = self._axis(index)
        if not math.isfinite(velocity_mm_s):
            raise Refused("Speed must be a number")
        speed = min(abs(velocity_mm_s), MAX_SPEED_MM_S)
        forward = velocity_mm_s > 0
        room = axis.high_mm - axis.position_mm if forward else axis.position_mm - axis.low_mm
        room = max(0.0, room)
        # Fastest speed that can still react and brake within the room that is
        # left: solves v * REACTION_S + v^2 / (2 * BRAKING) = room for v.
        reach = math.sqrt(REACTION_S**2 + 2 * room / BRAKING_MM_S2) - REACTION_S
        speed = min(speed, BRAKING_MM_S2 * reach)
        # Let the command expire while there is still room to brake, so the axis
        # stops short of the limit even if this process stalls.
        ttl_ms = JOG_TTL_MS
        if speed > 0:
            coast = (room - speed**2 / (2 * BRAKING_MM_S2)) / speed - TELEMETRY_DELAY_S
            ttl_ms = min(ttl_ms, int(coast * 1000))
        self._send(p.jog(index, speed if forward else -speed, ttl_ms))

    def stop(self) -> None:
        """Anyone may stop motion."""
        self._try_send(p.STOP)

    def estop(self) -> None:
        """Anyone may trip the emergency stop. Sent twice in case a frame is lost."""
        self.armed = False
        if self._link is None:
            raise Refused("The device is not connected. Use the hardware button")
        self._send(p.ESTOP, p.ESTOP)
        self.notice = "Emergency stop requested"

    def reset_estop(self, client: str) -> None:
        self._require_control(client)
        if self.status & p.Status.ESTOP_PRESSED:
            raise Refused("Release the emergency stop button first")
        self._send(p.RESET)
        self.notice = ""

    def set_limits(self, client: str, index: int, low_mm: float, high_mm: float) -> None:
        self._require_control(client)
        axis = self._axis(index)
        if self.armed:
            raise Refused("Disarm before changing limits")
        if not (-MAX_TRAVEL_MM <= low_mm < high_mm <= MAX_TRAVEL_MM):
            raise Refused(f"Limits must rise and stay within ±{MAX_TRAVEL_MM:g} mm")
        axis.low_mm, axis.high_mm = low_mm, high_mm
        if self.connected:
            self._send_limits()

    def _axis(self, index: int) -> Axis:
        if not 0 <= index < len(self.axes):
            raise Refused("No such axis")
        return self.axes[index]

    # Data

    async def collect_adc(self, sensor: int, seconds: float = 1.0) -> npt.NDArray[Any]:
        """Counts from one sensor over the next `seconds`, with the bench at rest."""
        if not self.connected:
            raise Refused("The device is not connected")
        if self.armed:
            raise Refused("Disarm before calibrating")
        blocks: list[npt.NDArray[Any]] = []
        self._collectors.append(blocks)
        try:
            await asyncio.sleep(seconds)
        finally:
            # By identity: comparing lists of arrays by value would raise.
            self._collectors = [c for c in self._collectors if c is not blocks]
        if self.armed:
            raise Refused("The drives were armed during the capture")
        if not blocks:
            raise Refused("No data arrived")
        return np.concatenate(blocks)[:, sensor]

    def start_recording(self, fmt: str) -> str:
        if self.recorder is not None:
            raise Refused("Already recording")
        if fmt not in FORMATS:
            raise Refused(f"Format must be one of {', '.join(FORMATS)}")
        if not self.connected:
            raise Refused("The device is not connected")
        started = datetime.now(UTC)
        metadata = {
            "schema_version": 1,
            "started_at": started.isoformat(timespec="seconds"),
            "device": self.device.address,
            "rate_hz": self.rate_hz,
            "pretrigger_s": PRETRIGGER_S,
            "limits_mm": [[a.low_mm, a.high_mm] for a in self.axes],
            "calibration": self.calibration.export(),
        }
        name = started.strftime("%Y%m%d-%H%M%S-%f")[:-3]
        recorder = Recorder(self.recordings, name, fmt, metadata)
        for block in self._history:
            recorder.write(block)  # what led up to pressing record
        self.recorder = recorder
        return recorder.path.name

    def stop_recording(self) -> str:
        if self.recorder is None:
            raise Refused("Not recording")
        recorder, self.recorder = self.recorder, None
        return recorder.finish().name

    def state(self) -> dict[str, Any]:
        recorder = self.recorder
        return {
            "address": self.device.address,
            "connection": "connected"
            if self.connected
            else ("connecting" if self._wanted else "disconnected"),
            "armed": self.armed,
            "controlled": self.holder is not None,
            "estop_pressed": self.connected and bool(self.status & p.Status.ESTOP_PRESSED),
            "estop_latched": self.connected and bool(self.status & p.Status.ESTOP_LATCHED),
            "notice": self.notice,
            "axes": [asdict(a) for a in self.axes],
            "rate_hz": round(self._measured_hz, 1),
            "stats": self._stats,
            "saturated": self._saturated if self.connected else [False] * p.SENSORS,
            "recording": None
            if recorder is None
            else {"name": recorder.path.name, "samples": recorder.samples, "error": recorder.error},
            "sensors": [
                {
                    "name": s.name,
                    "calibrated": s.calibrated,
                    "bias_counts": s.bias_counts,
                    "tare_n": s.tare_n,
                    "nonlinearity": s.nonlinearity,
                    "updated_at": s.updated_at,
                    "points": [{"counts": c, "load_n": n} for c, n in points],
                }
                for s, points in zip(self.calibration.sensors, self.calibration.points, strict=True)
            ],
            "sim": None
            if self.device.sim is None
            else {"estop_pressed": self.device.sim.estop_pressed, "loads": self.device.sim.loads},
        }
