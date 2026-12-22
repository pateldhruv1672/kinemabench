"""Device protocol shared by the host and the simulator. See docs in README."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum, IntFlag

from ._native import crc16

AXES = 2
SENSORS = 4
ADC_MAX = 32767
VELOCITY_SCALE = 0.1  # mm/s per count


class Status(IntFlag):
    ENABLED = 1
    ESTOP_PRESSED = 2
    ESTOP_LATCHED = 4
    WATCHDOG = 8


class Op(IntEnum):
    ENABLE = 0x10
    JOG = 0x11
    STOP = 0x12
    ESTOP = 0x13
    RESET = 0x14
    LIMIT = 0x15


@dataclass(frozen=True)
class Command:
    """At most eight bytes, so the same payload fits one CAN frame."""

    op: Op
    payload: bytes = b""

    def body(self) -> bytes:
        return bytes([self.op]) + self.payload


def enable(on: bool) -> Command:
    return Command(Op.ENABLE, bytes([on]))


def jog(axis: int, velocity_mm_s: float, ttl_ms: int) -> Command:
    counts = round(velocity_mm_s / VELOCITY_SCALE)
    return Command(Op.JOG, struct.pack("<BhH", axis, counts, ttl_ms))


def limit(axis: int, upper: bool, position_mm: float) -> Command:
    return Command(Op.LIMIT, struct.pack("<BBi", axis, upper, round(position_mm * 1000)))


STOP = Command(Op.STOP)
ESTOP = Command(Op.ESTOP)
RESET = Command(Op.RESET)

COMMAND_ID = 0x200
_CAN = struct.Struct("<IB3x8s")
CAN_FRAME_SIZE = _CAN.size


def pack_can(can_id: int, data: bytes) -> bytes:
    return _CAN.pack(can_id, len(data), data)


def unpack_can(frame: bytes) -> tuple[int, bytes]:
    can_id, length, data = _CAN.unpack(frame)
    return can_id, data[:length]


def cobs_encode(data: bytes) -> bytes:
    """Valid for packets under 254 bytes, which all of these are."""
    out = bytearray()
    for block in data.split(b"\0"):
        out.append(len(block) + 1)
        out += block
    return bytes(out)


def cobs_decode(data: bytes) -> bytes | None:
    out = bytearray()
    at = 0
    while at < len(data):
        code = data[at]
        if code == 0 or at + code > len(data):
            return None
        out += data[at + 1 : at + code]
        at += code
        if at < len(data):
            out.append(0)
    return bytes(out)


def pack_serial(body: bytes) -> bytes:
    return cobs_encode(body + struct.pack("<H", crc16(body))) + b"\0"


def unpack_serial(packet: bytes) -> bytes | None:
    data = cobs_decode(packet)
    if data is None or len(data) < 3:
        return None
    body = data[:-2]
    return body if struct.unpack("<H", data[-2:])[0] == crc16(body) else None
