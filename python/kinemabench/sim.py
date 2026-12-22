"""A simulated two-axis rig that speaks the real protocol over a real descriptor.

Serial mode uses a pseudo-terminal. CAN mode uses a datagram socket pair that
carries `struct can_frame` records, which is what a raw SocketCAN socket reads.
"""

from __future__ import annotations

import contextlib
import math
import os
import random
import select
import socket
import struct
import threading
import time
import tty

from . import protocol as p

WALL_MM = 40.0  # axis 0 touches a fixture here
STIFFNESS_N_MM = 35.0
ACCELERATION = 800.0  # mm/s^2
COUNTS_PER_N = (100.0, 100.0, 250.0, 50.0)
BIAS_COUNTS = (310, -145, 72, 20)
NOISE_COUNTS = 4.0


class SimulatedRig:
    def __init__(self, transport: str, rate_hz: int, seed: int = 1) -> None:
        self.transport = transport
        self.rate_hz = rate_hz
        self.estop_pressed = False
        self.loads = [0.0] * p.SENSORS  # reference weights, for calibration
        self.drop_next = 0
        self._random = random.Random(seed)
        self._position = [0.0, 0.0]
        self._velocity = [0.0, 0.0]
        self._target = [0.0, 0.0]
        self._deadline = [0.0, 0.0]
        self._limits = [[-60.0, 60.0], [-60.0, 60.0]]
        self._enabled = False
        self._latched = False
        self._watchdog = False
        self._ring = 0.0  # decaying vibration after an impact
        self._touching = False
        self._tick = 0
        self._rx = bytearray()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fd = -1

    def open(self) -> int:
        """Plug in. Returns the host's descriptor, which the caller must close."""
        self.unplug()
        if self.transport == "serial":
            self._fd, host = os.openpty()
            tty.setraw(host)
        else:
            device, peer = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
            for end in (device, peer):
                end.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 18)
                end.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 18)
            self._fd, host = device.detach(), peer.detach()
        os.set_blocking(self._fd, False)
        self._rx.clear()
        self._enabled = False  # a rig that lost its host comes back disabled
        self._target = [0.0, 0.0]
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="simulated-rig", daemon=True)
        self._thread.start()
        return host

    def unplug(self) -> None:
        """Pull the cable."""
        if self._thread is not None:
            self._stop.set()
            self._thread.join()
            self._thread = None
            os.close(self._fd)

    def _run(self) -> None:
        start = time.monotonic()
        done = 0
        while not self._stop.is_set():
            self._receive()
            due = int((time.monotonic() - start) * self.rate_hz)
            for _ in range(due - done):
                self._step(1 / self.rate_hz)
                self._send()
            done = due
            select.select([self._fd], [], [], 0.002)

    # Physics

    def _step(self, dt: float) -> None:
        self._tick += 1
        now = time.monotonic()
        if self.estop_pressed:
            self._latched = True
        if self._latched:
            self._enabled = False
        for axis in range(p.AXES):
            if self._target[axis] != 0 and now > self._deadline[axis]:
                self._target[axis] = 0.0
                self._watchdog = True
            target = self._target[axis] if self._enabled else 0.0
            low, high = self._limits[axis]
            position = self._position[axis]
            if (position >= high and target > 0) or (position <= low and target < 0):
                target = 0.0
            # An emergency stop brakes much harder than a normal one.
            step = ACCELERATION * dt * (5 if self._latched else 1)
            self._velocity[axis] += max(-step, min(step, target - self._velocity[axis]))
            self._position[axis] += self._velocity[axis] * dt
        touching = self._position[0] > WALL_MM
        if touching and not self._touching:
            self._ring = 0.15 * abs(self._velocity[0])
        self._touching = touching
        self._ring *= math.exp(-dt / 0.03)

    def _adc(self) -> list[int]:
        t = self._tick / self.rate_hz
        contact = max(0.0, self._position[0] - WALL_MM) * STIFFNESS_N_MM
        contact += self._ring * math.sin(2 * math.pi * 60 * t)
        newtons = [
            contact,
            0.3 * math.sin(2 * math.pi * 0.7 * t),
            0.003 * self._velocity[1],
            0.2 * math.sin(2 * math.pi * 0.1 * t),
        ]
        if any(self.loads):
            newtons = [0.0] * p.SENSORS  # weights hang from a stationary, isolated cell
        out = []
        for i, force in enumerate(newtons):
            noise = self._random.gauss(0, NOISE_COUNTS)
            counts = BIAS_COUNTS[i] + (force + self.loads[i]) * COUNTS_PER_N[i] + noise
            out.append(round(max(-p.ADC_MAX - 1, min(p.ADC_MAX, counts))))
        return out

    # Link

    def _send(self) -> None:
        if self.drop_next > 0:
            self.drop_next -= 1
            return
        status = p.Status(0)
        for bit, on in (
            (p.Status.ENABLED, self._enabled),
            (p.Status.ESTOP_PRESSED, self.estop_pressed),
            (p.Status.ESTOP_LATCHED, self._latched),
            (p.Status.WATCHDOG, self._watchdog),
        ):
            status |= bit if on else p.Status(0)
        device_us = int(self._tick * 1e6 / self.rate_hz) & 0xFFFFFFFF
        head = struct.pack("<HIH", self._tick & 0xFFFF, device_us, status)
        axes = [
            struct.pack(
                "<ihh",
                round(self._position[a] * 1000),
                round(self._velocity[a] / p.VELOCITY_SCALE),
                round(self._velocity[a] * 6 + self._random.gauss(0, 3)),
            )
            for a in range(p.AXES)
        ]
        adc = struct.pack("<4h", *self._adc())
        # A full buffer means nobody is reading; real devices drop data too.
        with contextlib.suppress(OSError):
            if self.transport == "serial":
                os.write(self._fd, p.pack_serial(b"\x01" + head + b"".join(axes) + adc))
            else:
                parts = ((0x100, head), (0x110, axes[0]), (0x111, axes[1]), (0x120, adc))
                for can_id, data in parts:
                    os.write(self._fd, p.pack_can(can_id, data))

    def _receive(self) -> None:
        while True:
            try:
                data = os.read(self._fd, 4096 if self.transport == "serial" else p.CAN_FRAME_SIZE)
            except OSError:
                return
            if not data:
                return
            if self.transport == "can":
                can_id, body = p.unpack_can(data)
                if can_id == p.COMMAND_ID:
                    self._execute(body)
                continue
            self._rx += data
            while (end := self._rx.find(0)) >= 0:
                packet = bytes(self._rx[:end])
                del self._rx[: end + 1]
                if body_or_none := p.unpack_serial(packet):
                    self._execute(body_or_none)

    def _execute(self, body: bytes) -> None:
        op, payload = body[0], body[1:]
        if op == p.Op.ENABLE:
            self._enabled = bool(payload[0]) and not self._latched
            self._target = [0.0, 0.0]
            self._watchdog = False
        elif op == p.Op.JOG and self._enabled:
            axis, counts, ttl_ms = struct.unpack("<BhH", payload)
            self._target[axis] = counts * p.VELOCITY_SCALE
            self._deadline[axis] = time.monotonic() + ttl_ms / 1000
        elif op == p.Op.STOP:
            self._target = [0.0, 0.0]
        elif op == p.Op.ESTOP:
            self._latched = True
        elif op == p.Op.RESET and not self.estop_pressed:
            self._latched = False
        elif op == p.Op.LIMIT:
            axis, upper, value = struct.unpack("<BBi", payload)
            self._limits[axis][upper] = value / 1000
