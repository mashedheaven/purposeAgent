"""Run a farm of virtual devices over HTTP, on one port: http://HOST:PORT/d/device-NN."""

from __future__ import annotations

import socket
import threading
import time

import uvicorn

from labpilot.device.app import create_farm_app
from labpilot.lab.lab import DeviceEntry


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def device_entries(base_url: str, n_devices: int) -> list[DeviceEntry]:
    return [DeviceEntry(f"device-{i:02d}", url=f"{base_url.rstrip('/')}/d/device-{i:02d}")
            for i in range(1, n_devices + 1)]


def serve_farm(host: str = "127.0.0.1", port: int = 8100, n_devices: int = 9, seed: int = 0,
               harness_token: str | None = None) -> None:
    app, _ = create_farm_app(n_devices, seed, harness_token)
    print(f"Serving {n_devices} virtual devices at http://{host}:{port}/d/device-01 .. device-{n_devices:02d}")
    uvicorn.run(app, host=host, port=port, log_level="warning", timeout_graceful_shutdown=1)


class FarmThread:
    """A device farm on a background thread (tests and the local demo)."""

    def __init__(self, n_devices: int = 9, seed: int = 0, port: int | None = None, boot_seconds: float = 0.5):
        self.port = port or free_port()
        self.app, self.devices = create_farm_app(n_devices, seed, boot_seconds=boot_seconds)
        config = uvicorn.Config(self.app, host="127.0.0.1", port=self.port, log_level="warning",
                                timeout_graceful_shutdown=1, lifespan="off")
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.base_url = f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> FarmThread:
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("device farm did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)

    def entries(self) -> list[DeviceEntry]:
        return device_entries(self.base_url, len(self.devices))
