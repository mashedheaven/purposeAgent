"""Clients for talking to a device: over HTTP, or in-process with simulated time.

Both clients raise the same exceptions with the same messages, so failure
signatures look identical whether a run used the HTTP farm or the fast simulator.
"""

from __future__ import annotations

import time
from typing import Protocol

import httpx

from labpilot.device.sim import SimHTTPError, SimTimeout, SimUnavailable, VirtualClock, VirtualDevice

DEFAULT_TIMEOUT = 2.0


class DeviceError(Exception):
    kind = "error"
    ROBOT_SUPPRESS_NAME = True  # Robot reports the message alone, matching the in-process runner


class DeviceTimeout(DeviceError):
    kind = "timeout"


class DeviceConnectionError(DeviceError):
    kind = "connection"


class DeviceHTTPError(DeviceError):
    kind = "http"


class LabPlaneError(Exception):
    """The lab hardware itself (plug, serial adapter, flasher) failed or refused."""


class DeviceClient(Protocol):
    device_id: str
    timeout: float

    def api(self, method: str, path: str, json: dict | None = None) -> dict: ...

    def lab(self, method: str, path: str, json: dict | None = None, params: dict | None = None) -> dict: ...

    def harness(self, method: str, path: str, json: dict | None = None, params: dict | None = None) -> dict: ...

    def wait(self, seconds: float) -> None: ...

    def now(self) -> float: ...


def _timeout_msg(timeout: float, method: str, path: str) -> str:
    return f"HTTP timeout after {timeout:g}s on {method} /api/{path}"


class HttpDeviceClient:
    def __init__(self, device_id: str, base_url: str, timeout: float = DEFAULT_TIMEOUT,
                 harness_token: str | None = None):
        self.device_id = device_id
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._http = httpx.Client()
        self._harness_headers = {"X-Harness-Token": harness_token} if harness_token else {}

    def api(self, method: str, path: str, json: dict | None = None) -> dict:
        method, path = method.upper(), path.strip("/")
        try:
            r = self._http.request(method, f"{self.base_url}/api/{path}", json=json, timeout=self.timeout)
        except httpx.TimeoutException:
            raise DeviceTimeout(_timeout_msg(self.timeout, method, path)) from None
        except httpx.TransportError as e:
            raise DeviceConnectionError(f"Connection error on {method} /api/{path}: {e}") from None
        if r.status_code == 503:
            raise DeviceConnectionError(f"Connection error on {method} /api/{path}: {r.json().get('error')}")
        if r.status_code >= 400:
            raise DeviceHTTPError(f"HTTP {r.status_code} on {method} /api/{path}: {r.json().get('error')}")
        return r.json()

    def _plane(self, plane: str, method: str, path: str, json=None, params=None, headers=None) -> dict:
        try:
            r = self._http.request(method.upper(), f"{self.base_url}/{plane}/{path.strip('/')}", json=json,
                                   params=params, timeout=15.0, headers=headers)
        except httpx.HTTPError as e:
            raise LabPlaneError(f"lab plane unreachable for {self.device_id}: {e}") from None
        if r.status_code >= 400:
            raise LabPlaneError(f"{plane}/{path} -> HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def lab(self, method: str, path: str, json: dict | None = None, params: dict | None = None) -> dict:
        return self._plane("_lab", method, path, json, params)

    def harness(self, method: str, path: str, json: dict | None = None, params: dict | None = None) -> dict:
        return self._plane("_harness", method, path, json, params, self._harness_headers)

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)

    def now(self) -> float:
        return time.monotonic()


class LocalDeviceClient:
    """Calls a VirtualDevice directly; waits and timeouts advance a virtual clock."""

    def __init__(self, device: VirtualDevice, clock: VirtualClock, timeout: float = DEFAULT_TIMEOUT,
                 latency: float = 0.004):
        self.device_id = device.device_id
        self.device = device
        self.clock = clock
        self.timeout = timeout
        self.latency = latency

    def api(self, method: str, path: str, json: dict | None = None) -> dict:
        method, path = method.upper(), path.strip("/")
        self.clock.advance(self.latency)
        try:
            return self.device.handle_api(method, path, json)
        except SimTimeout:
            self.clock.advance(self.timeout)
            raise DeviceTimeout(_timeout_msg(self.timeout, method, path)) from None
        except SimUnavailable as e:
            raise DeviceConnectionError(f"Connection error on {method} /api/{path}: {e}") from None
        except SimHTTPError as e:
            raise DeviceHTTPError(f"HTTP {e.status} on {method} /api/{path}: {e.detail}") from None

    def lab(self, method: str, path: str, json: dict | None = None, params: dict | None = None) -> dict:
        d, method, path, json, params = self.device, method.upper(), path.strip("/"), json or {}, params or {}
        self.clock.advance(self.latency)
        try:
            if method == "GET" and path == "info":
                return d.lab_info()
            if method == "GET" and path == "ping":
                count = int(params.get("count", 5))
                self.clock.advance(1.0 * count)  # one echo request per second
                return d.lab_ping(count)
            if method == "GET" and path == "serial":
                return d.lab_serial(int(params.get("lines", 40)))
            if method == "GET" and path == "memory":
                return d.lab_memory()
            if method == "POST" and path == "power":
                self.clock.advance(0.5)
                return d.lab_power(json["action"])
            if method == "POST" and path == "flash":
                self.clock.advance(25.0)  # esptool write + verify at 921600 baud
                return d.lab_flash(json["image"])
            if method == "POST" and path == "provision":
                return d.lab_provision(json["config"])
        except SimHTTPError as e:
            raise LabPlaneError(f"_lab/{path} -> HTTP {e.status}: {e.detail}") from None
        raise LabPlaneError(f"no lab route {method} {path}")

    def harness(self, method: str, path: str, json: dict | None = None, params: dict | None = None) -> dict:
        d, path, json = self.device, path.strip("/"), json or {}
        if path == "faults":
            return d.set_faults(**json)
        if path == "drift":
            return d.drift_config(json)
        if path == "reset":
            return d.harness_reset()
        if path == "causes":
            since = float((params or {}).get("since", 0.0))
            return {"now": self.clock.now(), "causes": [c for t, c in d.causes if t >= since]}
        raise LabPlaneError(f"no harness route {path}")

    def wait(self, seconds: float) -> None:
        self.clock.advance(seconds)

    def now(self) -> float:
        return self.clock.now()
