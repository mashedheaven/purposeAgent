"""HTTP wrapper around a VirtualDevice, plus a farm that serves many devices on one port."""

from __future__ import annotations

import asyncio
import os

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.routing import Mount

from labpilot.device.sim import (
    DEFAULT_PROFILE,
    SimHTTPError,
    SimTimeout,
    SimUnavailable,
    VirtualDevice,
)

# A hung device never answers; the client's own timeout (2 s by default) fires first.
HANG_SECONDS = float(os.environ.get("LABPILOT_HANG_SECONDS", "30"))


class PowerBody(BaseModel):
    action: str


class FlashBody(BaseModel):
    image: dict


class ProvisionBody(BaseModel):
    config: dict


def create_device_app(device: VirtualDevice, harness_token: str | None = None) -> FastAPI:
    app = FastAPI(title=f"Virtual device {device.device_id}", docs_url=None, redoc_url=None)

    def check_harness(token: str | None) -> None:
        if harness_token and token != harness_token:
            raise HTTPException(status_code=403, detail="harness token required")

    def sim_errors(fn, *args):
        try:
            return fn(*args)
        except SimHTTPError as e:
            raise HTTPException(status_code=e.status, detail=e.detail) from None

    # ------------------------------------------------------------ device plane
    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT"])
    async def device_api(path: str, request: Request):
        raw = await request.body()
        body = await request.json() if raw else None
        try:
            return device.handle_api(request.method, path, body)
        except SimTimeout:
            await asyncio.sleep(HANG_SECONDS)
            return JSONResponse(status_code=504, content={"error": "timeout"})
        except SimUnavailable as e:
            return JSONResponse(status_code=503, content={"error": str(e)}, headers={"Connection": "close"})
        except SimHTTPError as e:
            return JSONResponse(status_code=e.status, content={"error": e.detail})

    # ------------------------------------------------------------ lab plane
    @app.get("/_lab/info")
    async def lab_info():
        return device.lab_info()

    @app.get("/_lab/ping")
    async def lab_ping(count: int = 5):
        return device.lab_ping(count)

    @app.get("/_lab/serial")
    async def lab_serial(lines: int = 40):
        return device.lab_serial(lines)

    @app.get("/_lab/memory")
    async def lab_memory():
        return device.lab_memory()

    @app.post("/_lab/power")
    async def lab_power(body: PowerBody):
        return sim_errors(device.lab_power, body.action)

    @app.post("/_lab/flash")
    async def lab_flash(body: FlashBody):
        return sim_errors(device.lab_flash, body.image)

    @app.post("/_lab/provision")
    async def lab_provision(body: ProvisionBody):
        return sim_errors(device.lab_provision, body.config)

    # ------------------------------------------------------------ harness plane
    @app.post("/_harness/faults")
    async def harness_faults(changes: dict, x_harness_token: str | None = Header(default=None)):
        check_harness(x_harness_token)
        return sim_errors(lambda: device.set_faults(**changes))

    @app.post("/_harness/drift")
    async def harness_drift(changes: dict, x_harness_token: str | None = Header(default=None)):
        check_harness(x_harness_token)
        return device.drift_config(changes)

    @app.post("/_harness/reset")
    async def harness_reset(x_harness_token: str | None = Header(default=None)):
        check_harness(x_harness_token)
        return device.harness_reset()

    @app.get("/_harness/causes")
    async def harness_causes(since: float = 0.0, x_harness_token: str | None = Header(default=None)):
        check_harness(x_harness_token)
        return {"now": device.clock.now(), "causes": [c for t, c in device.causes if t >= since]}

    return app


def create_farm_app(n_devices: int = 9, seed: int = 0, harness_token: str | None = None,
                    boot_seconds: float = 1.5) -> tuple[Starlette, dict[str, VirtualDevice]]:
    """Serve devices device-01..device-NN under /d/<device_id> on a single port."""
    devices = {
        f"device-{i:02d}": VirtualDevice(f"device-{i:02d}", profile=dict(DEFAULT_PROFILE), seed=seed,
                                         boot_seconds=boot_seconds)
        for i in range(1, n_devices + 1)
    }
    routes = [Mount(f"/d/{dev_id}", app=create_device_app(dev, harness_token)) for dev_id, dev in devices.items()]
    return Starlette(routes=routes), devices


def single_device_app() -> FastAPI:
    """Entry point for one device per container (see docker-compose.yml)."""
    device = VirtualDevice(
        os.environ.get("DEVICE_ID", "device-01"),
        seed=os.environ.get("SEED", "0"),
        boot_seconds=float(os.environ.get("BOOT_SECONDS", "1.5")),
    )
    return create_device_app(device, os.environ.get("HARNESS_TOKEN") or None)
