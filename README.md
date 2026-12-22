# KinemaBench

KinemaBench is a control and telemetry console for benchtop actuators and multi-channel sensor rigs.
It streams 250 to 1,000 Hz telemetry to live plots, lets one operator jog axes within limits, records
to Parquet or HDF5, and replays recordings on a timeline that marks contacts, saturation and missing
data. It runs in a browser or in its own desktop window.

A simulated two-axis rig is included, so you can try everything without hardware.

> **Not a safety device.** The on-screen E-stop is a request sent over the same link as everything
> else. Always wire a hardware E-stop that cuts drive power by itself.

![Live view with position, force and motor current plots beside the jog, limit and recording controls](docs/images/live.png)

## Screenshots

**Replay.** Contacts, saturation and missing data are marked on the timeline and listed as events.

![Replay view with a marked timeline, three plots and a list of seven events](docs/images/replay.png)

**Calibration.** One sensor is calibrated, and another has three known loads ready to fit.

![Calibrate view with four force sensors and a table of loads and counts](docs/images/calibrate.png)

*All screenshots show the simulated rig.*

## Quick start

Needs Python 3.11+, Node 22+, CMake 3.20+ and a C++17 compiler, on Linux or macOS.

```bash
./scripts/install-local.sh
kinemabench serve
```

Open <http://127.0.0.1:8460>. Or use Docker:

```bash
docker build -t kinemabench .
docker run --rm -p 127.0.0.1:8460:8460 kinemabench
```

For a desktop window:

```bash
pip install '.[desktop]'
kinemabench desktop
```

## Connecting a device

| `--device` | Source |
| --- | --- |
| `sim:serial`, `sim:can` | Simulated rig over a pseudo-terminal or CAN-framed socket |
| `serial:/dev/ttyACM0@1000000` | Serial port, with optional baud rate |
| `can:can0` | SocketCAN interface (Linux) |

Set `--rate` to the device's telemetry rate. In Docker, pass the port through with
`--device /dev/ttyACM0` and give the `serve` arguments after the image name.

## How it works

```mermaid
flowchart LR
  D[Device] -->|serial or CAN| W[C++ reader thread]
  W -->|lock-free ring| B[Control loop, 60 Hz]
  B -->|commands| D
  B --> R[Recorder thread] --> F[(Parquet / HDF5)]
  B -->|WebSocket, binary| U[WebGL plots and controls]
  F --> P[Replay API] --> U
```

The C++17 worker decodes packets on its own thread, outside Python's global lock, and passes samples
through a single-producer, single-consumer ring. If the ring ever fills, samples are counted as lost
instead of overwriting others.

### Motion rules

- One window has control at a time. Anyone can stop or trip the E-stop.
- Jogging lasts only while a button is held. Commands expire on the device within 200 ms, so a frozen
  browser or lost link stops the axis.
- Speed is reduced near a soft limit so that braking fits in the room left, and commands expire sooner
  there, so a stalled console cannot run past the limit. The device enforces the limits as well.
- Late telemetry, an E-stop, a lost link or a closed controlling window all disarm the drives.
- Reconnecting is automatic; re-arming never is.
- Requests from other web origins are refused, so another page in your browser cannot move the rig.

There is no login. The server listens on `127.0.0.1` by default. To use it over a network, put it
behind an authenticating proxy, then pass `--host` and `--allow-host`.

### Recording and replay

Each recording begins with the two seconds before you pressed Record. It stores raw counts plus the
calibration in force at the time, and gets its final name only once it is complete. Replay plots the
minimum and maximum of every time bucket, so a one-sample spike stays visible at any zoom.

### Calibration

Capture a bias with the sensor unloaded, add two or more known loads, then fit a gain table; tare at
any time. Captures that are noisy, drifting or saturated are refused. Export and import use JSON
checked against [a published schema](python/kinemabench/schemas/calibration.schema.json).

## Device protocol

Little endian. Serial packets are COBS encoded, zero delimited, and end in CRC-16/CCITT-FALSE.

| Telemetry | Serial (type `0x01`) | CAN id |
| --- | --- | --- |
| seq `u16`, time in µs `u32`, status `u16` | bytes 1-8 | `0x100` |
| axis 1: position in µm `i32`, velocity in 0.1 mm/s `i16`, current in mA `i16` | bytes 9-16 | `0x110` |
| axis 2: the same | bytes 17-24 | `0x111` |
| four sensors `i16` | bytes 25-32 | `0x120` |

Status bits: 1 enabled, 2 E-stop pressed, 4 E-stop latched, 8 command watchdog tripped.

| Command (CAN id `0x200`) | Payload |
| --- | --- |
| `0x10` enable | `u8` on/off |
| `0x11` jog | axis `u8`, velocity in 0.1 mm/s `i16`, time to live in ms `u16` |
| `0x12` stop, `0x13` E-stop, `0x14` reset E-stop | none |
| `0x15` limit | axis `u8`, upper `u8`, position in µm `i32` |

## Development

```bash
pip install '.[dev]' && pytest && mypy && ruff check .
cmake -S . -B build/native && cmake --build build/native && ctest --test-dir build/native
cd web && npm run dev        # with `kinemabench serve` running
python scripts/smoke.py      # end-to-end check of a running simulator
```

CI runs the tests on Linux and macOS, the native tests under thread, address and undefined-behaviour
sanitizers, and the smoke test against the container over simulated serial and CAN.

Tested against the simulator only so far. The serial and SocketCAN paths share its framing and
decoding, but have not been tried on physical hardware.
