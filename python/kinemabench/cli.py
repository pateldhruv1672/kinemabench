"""Command line entry point."""

from __future__ import annotations

import argparse
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path

import uvicorn

from .bench import Bench
from .calibration import CalibrationError
from .link import Device
from .server import create_app


def _rate(text: str) -> int:
    value = int(text)
    if not 10 <= value <= 1000:
        raise argparse.ArgumentTypeError("must be between 10 and 1000 Hz")
    return value


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="kinemabench", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("serve", "Serve the console to a browser."),
        ("desktop", "Open the console in its own window."),
    ):
        command = commands.add_parser(name, help=text, description=text)
        command.add_argument(
            "--device", default="sim:serial",
            help="sim:serial, sim:can, serial:/dev/ttyACM0[@baud] or can:can0",
        )  # fmt: skip
        command.add_argument("--rate", type=_rate, default=1000, help="telemetry rate in Hz")
        command.add_argument("--data", type=Path, default=Path("data"))
        command.add_argument("--port", type=int, default=8460)
        if name == "serve":
            command.add_argument("--host", default="127.0.0.1")
            command.add_argument(
                "--allow-host", action="append", default=[], metavar="NAME",
                help="extra host name the console may be opened under",
            )  # fmt: skip
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        bench = Bench(Device(args.device, args.rate), args.rate, args.data)
    except (CalibrationError, ValueError) as error:
        print(f"kinemabench: {error}", file=sys.stderr)
        return 2
    hosts = ["localhost", "127.0.0.1", *getattr(args, "allow_host", [])]
    host = getattr(args, "host", "127.0.0.1")
    config = uvicorn.Config(
        create_app(bench, hosts), host=host, port=args.port, log_level="warning"
    )
    server = uvicorn.Server(config)
    url = f"http://127.0.0.1:{args.port}"
    if args.command == "serve":
        print(f"KinemaBench on {url} ({args.device}, {args.rate} Hz)", flush=True)
        server.run()
        return 0
    return _desktop(server, url)


def _desktop(server: uvicorn.Server, url: str) -> int:
    try:
        import webview
    except ImportError:
        print("kinemabench: run pip install 'kinemabench[desktop]' first", file=sys.stderr)
        return 2
    thread = threading.Thread(target=server.run, name="server")
    thread.start()
    while not server.started:
        if not thread.is_alive():
            print("kinemabench: the server could not start", file=sys.stderr)
            return 1
        time.sleep(0.05)
    try:
        webview.create_window("KinemaBench", url, width=1360, height=900)
        webview.start()
    finally:
        # Shutting down the server stops motion and disables the drives.
        server.should_exit = True
        thread.join()
    return 0


if __name__ == "__main__":
    sys.exit(main())
