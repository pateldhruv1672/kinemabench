"""HTTP and WebSocket API, plus the built web UI."""

from __future__ import annotations

import asyncio
import contextlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import anyio
from fastapi import (
    Body,
    FastAPI,
    HTTPException,
    Query,
    Request,
    Response,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, TypeAdapter, ValidationError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import protocol as p
from . import replay
from .bench import CHANNELS, MAX_SPEED_MM_S, MAX_TRAVEL_MM, Bench, Refused
from .calibration import CalibrationError, load_schema

STATE_S = 0.1
QUEUE = 90  # about 1.5 s of telemetry for a slow client
Sensor = Query(ge=0, lt=p.SENSORS)


class ControlMessage(BaseModel):
    type: str
    axis: int = 0
    velocity: float = 0.0
    low: float = 0.0
    high: float = 0.0


class SimInput(BaseModel):
    estop_pressed: bool | None = None
    loads: list[float] | None = Field(None, min_length=p.SENSORS, max_length=p.SENSORS)
    unplug: bool = False


class Client:
    def __init__(self) -> None:
        self.id = uuid.uuid4().hex
        self.queue: asyncio.Queue[bytes | str] = asyncio.Queue(QUEUE)

    def offer(self, item: bytes | str) -> None:
        if self.queue.full():
            self.queue.get_nowait()  # a slow window loses old data, not the control loop
        self.queue.put_nowait(item)


def same_origin(origin: str | None, host: str | None) -> bool:
    """Browsers send Origin; without this any web page could move the hardware."""
    return origin is None or urlsplit(origin).netloc == host


def create_app(bench: Bench, allowed_hosts: list[str], autoconnect: bool = True) -> FastAPI:
    clients: set[Client] = set()
    library = replay.Library(bench.recordings)

    async def broadcast_state() -> None:
        while True:
            text = {
                who: json.dumps({"type": "state", "you": who, **bench.state()})
                for who in ("holder", "viewer")
            }
            for client in clients:
                client.offer(text["holder" if client.id == bench.holder else "viewer"])
            await asyncio.sleep(STATE_S)

    @contextlib.asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        def publish(data: bytes) -> None:
            for client in clients:
                client.offer(data)

        bench.on_block = publish
        if autoconnect:
            bench.connect()
        tasks = [asyncio.create_task(bench.run()), asyncio.create_task(broadcast_state())]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title="KinemaBench", lifespan=lifespan)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

    @app.middleware("http")
    async def check_origin(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.method not in ("GET", "HEAD") and not same_origin(
            request.headers.get("origin"), request.headers.get("host")
        ):
            return JSONResponse({"detail": "Cross-site request refused"}, 403)
        return await call_next(request)

    @app.exception_handler(Refused)
    @app.exception_handler(CalibrationError)
    async def refused(_: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 409)

    @app.exception_handler(OSError)
    async def failed(_: Request, error: Exception) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, 500)

    @app.get("/api/info")
    async def info() -> dict[str, Any]:
        return {
            "channels": [{"name": n, "unit": u} for n, u in CHANNELS],
            "rate_hz": bench.rate_hz,
            "max_speed_mm_s": MAX_SPEED_MM_S,
            "max_travel_mm": MAX_TRAVEL_MM,
        }

    @app.get("/api/state")
    async def state() -> dict[str, Any]:
        return bench.state()

    @app.post("/api/connect")
    async def connect() -> None:
        bench.connect()

    @app.post("/api/disconnect")
    async def disconnect() -> None:
        bench.disconnect()

    # Recordings

    @app.post("/api/recording/start")
    async def start(format: str = "parquet") -> dict[str, str]:
        return {"name": bench.start_recording(format)}

    @app.post("/api/recording/stop")
    async def stop() -> dict[str, str]:
        return {"name": bench.stop_recording()}

    @app.get("/api/recordings")
    async def recordings() -> list[dict[str, Any]]:
        return library.list()

    # Plain functions: these run in a worker thread, away from the control loop.
    def load(name: str) -> replay.Recording:
        try:
            return library.load(name)
        except FileNotFoundError as error:
            raise HTTPException(404, "No such recording") from error
        except (KeyError, ValueError) as error:
            raise HTTPException(422, f"Not a readable recording: {error}") from error

    @app.get("/api/recordings/{name}")
    def recording(name: str) -> dict[str, Any]:
        return replay.summary(load(name))

    @app.get("/api/recordings/{name}/window")
    def recording_window(
        name: str, start: float, end: float, points: int = Query(1000, ge=10, le=4000)
    ) -> dict[str, Any]:
        return replay.window(load(name), start, end, points)

    @app.get("/api/recordings/{name}/file")
    def recording_file(name: str) -> FileResponse:
        try:
            return FileResponse(library.path(name), filename=name)
        except FileNotFoundError as error:
            raise HTTPException(404, "No such recording") from error

    # Calibration

    @app.get("/api/calibration")
    async def calibration() -> JSONResponse:
        headers = {"content-disposition": 'attachment; filename="calibration.json"'}
        return JSONResponse(bench.calibration.export(), headers=headers)

    @app.put("/api/calibration")
    async def restore(document: Any = Body()) -> None:  # noqa: B008
        if bench.armed:
            raise Refused("Disarm before changing the calibration")
        bench.calibration.restore(document)

    @app.get("/api/calibration/schema")
    async def schema() -> dict[str, Any]:
        return load_schema()

    @app.post("/api/calibration/bias")
    async def bias(sensor: int = Sensor) -> None:
        bench.calibration.capture_bias(sensor, await bench.collect_adc(sensor))

    @app.post("/api/calibration/tare")
    async def tare(sensor: int = Sensor) -> None:
        bench.calibration.tare(sensor, await bench.collect_adc(sensor))

    @app.post("/api/calibration/point")
    async def point(sensor: int = Sensor, load_n: float = Query(allow_inf_nan=False)) -> None:
        bench.calibration.add_point(sensor, load_n, await bench.collect_adc(sensor))

    @app.delete("/api/calibration/points")
    async def clear(sensor: int = Sensor) -> None:
        bench.calibration.clear_points(sensor)

    @app.post("/api/calibration/fit")
    async def fit(sensor: int = Sensor) -> None:
        bench.calibration.fit(sensor)

    if bench.device.sim is not None:
        sim = bench.device.sim

        @app.post("/api/sim")
        async def simulate(change: SimInput) -> None:
            if change.estop_pressed is not None:
                sim.estop_pressed = change.estop_pressed
            if change.loads is not None:
                sim.loads = change.loads
            if change.unplug:
                sim.unplug()

    # Live socket

    message = TypeAdapter(ControlMessage)

    def handle(client: Client, m: ControlMessage) -> None:
        match m.type:
            case "take":
                bench.take_control(client.id)
            case "release":
                bench.release_control(client.id)
            case "arm":
                bench.arm(client.id)
            case "disarm":
                bench.disarm(client.id)
            case "jog":
                bench.jog(client.id, m.axis, m.velocity)
            case "stop":
                bench.stop()
            case "estop":
                bench.estop()
            case "reset":
                bench.reset_estop(client.id)
            case "limits":
                bench.set_limits(client.id, m.axis, m.low, m.high)
            case _:
                raise Refused(f"Unknown command {m.type!r}")

    @app.websocket("/ws")
    async def live(socket: WebSocket) -> None:
        if not same_origin(socket.headers.get("origin"), socket.headers.get("host")):
            await socket.close(1008)
            return
        await socket.accept()
        client = Client()
        clients.add(client)

        async def send() -> None:
            # If the peer is gone, receive() sees it too and ends the session.
            with contextlib.suppress(WebSocketDisconnect, RuntimeError):
                while True:
                    item = await client.queue.get()
                    if isinstance(item, bytes):
                        await socket.send_bytes(item)
                    else:
                        await socket.send_text(item)

        try:
            async with anyio.create_task_group() as tasks:
                tasks.start_soon(send)
                async for text in socket.iter_text():
                    try:
                        handle(client, message.validate_json(text))
                    except ValidationError:
                        client.offer(json.dumps({"type": "error", "message": "Malformed command"}))
                    except Refused as error:
                        client.offer(json.dumps({"type": "error", "message": str(error)}))
                tasks.cancel_scope.cancel()
        finally:
            # A closed window must never leave the bench armed.
            clients.discard(client)
            bench.release_control(client.id)

    static = Path(__file__).parent / "static"
    if static.is_dir():
        app.mount("/", StaticFiles(directory=static, html=True))
    return app
