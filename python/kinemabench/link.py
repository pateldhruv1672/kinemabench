"""Opens a device from its address and writes commands to it."""

from __future__ import annotations

import os
import socket
import sys
from typing import Protocol

import numpy as np
import numpy.typing as npt

from . import protocol as p
from ._native import IngestWorker
from .sim import SimulatedRig


class LinkError(RuntimeError):
    pass


class Closeable(Protocol):
    def close(self) -> None: ...


class Link:
    """One open connection: a native reader thread plus a command writer."""

    def __init__(self, fd: int, framing: str, owner: Closeable | None = None) -> None:
        self._fd = fd
        self._framing = framing
        self._owner = owner
        self._worker = IngestWorker(fd, framing)

    def drain(self) -> npt.NDArray[np.void]:
        return self._worker.drain()

    @property
    def up(self) -> bool:
        return self._worker.link_up

    def stats(self) -> dict[str, int]:
        return self._worker.stats()

    def send(self, command: p.Command) -> None:
        body = command.body()
        data = p.pack_can(p.COMMAND_ID, body) if self._framing == "can" else p.pack_serial(body)
        try:
            if os.write(self._fd, data) != len(data):
                raise LinkError("the device is not accepting commands")
        except OSError as error:
            raise LinkError(f"cannot send to the device: {error.strerror}") from error

    def close(self) -> None:
        self._worker.stop()
        if self._owner is not None:
            self._owner.close()
        else:
            os.close(self._fd)


class Device:
    """`sim:serial`, `sim:can`, `serial:/dev/ttyACM0[@baud]` or `can:can0`."""

    def __init__(self, address: str, rate_hz: int) -> None:
        kind, _, target = address.partition(":")
        if kind not in ("sim", "serial", "can") or not target:
            raise ValueError(f"bad device address {address!r}")
        if kind == "sim" and target not in ("serial", "can"):
            raise ValueError("the simulator is sim:serial or sim:can")
        self.address = address
        self._kind, self._target = kind, target
        self.sim = SimulatedRig(target, rate_hz) if kind == "sim" else None

    def open(self) -> Link:
        try:
            if self.sim is not None:
                return Link(self.sim.open(), self._target)
            if self._kind == "serial":
                import serial

                path, _, baud = self._target.partition("@")
                port = serial.Serial(path, int(baud or 1_000_000), timeout=0, exclusive=True)
                return Link(port.fileno(), "serial", port)
            if sys.platform != "linux":
                raise LinkError("SocketCAN needs Linux")
            bus = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)
            try:
                bus.bind((self._target,))
            except OSError:
                bus.close()
                raise
            return Link(bus.fileno(), "can", bus)
        except (OSError, ValueError) as error:
            raise LinkError(f"cannot open {self.address}: {error}") from error
