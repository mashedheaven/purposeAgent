"""A virtual networked print/scan peripheral built on an ESP32-class SoC.

Two planes, as in a real lab rack:

* the **device plane** is the firmware's own HTTP API (``/api/...``). Tests talk to it.
  It can hang, drop packets, leak memory and panic, depending on faults and on the
  firmware image it runs;
* the **lab plane** is the hardware around the device: smart plug (power), USB-serial
  console, debug probe (heap), flasher and provisioning. It never hangs, because it is
  not the device.

A third, **harness** plane injects faults for scenarios and evaluation. The agent never
gets a tool for it.

The same object backs the HTTP app (real time) and the in-process client used by the
evaluation harness (virtual time), so behaviour is identical in both modes.
"""

from __future__ import annotations

import random
import time
from collections import deque
from dataclasses import dataclass, field

from labpilot.firmware import FirmwareImage, factory_image

DEFAULT_PROFILE = {"region": "SG", "locale": "en_SG", "timezone": "Asia/Singapore", "paper_size": "A4"}
DRIFTED_PROFILE = {"region": "US", "locale": "en_US", "timezone": "America/New_York", "paper_size": "Letter"}
USER_DEFAULTS = {"tray": 1, "darkness": 3}

MODEL = "LP-200 networked print/scan unit (ESP32-S3)"


class RealClock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


class VirtualClock:
    """Simulated time: waiting advances the clock instantly."""

    def __init__(self, start: float = 10_000.0):
        self._t = start

    def now(self) -> float:
        return self._t

    def sleep(self, seconds: float) -> None:
        self._t += max(0.0, seconds)

    advance = sleep


class SimTimeout(Exception):
    """The request got no response (application hang or dropped packets)."""


class SimUnavailable(Exception):
    """Connection refused or reset (device rebooting or powered off)."""


class SimHTTPError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass
class Faults:
    hang_after_writes: int | None = None  # one-shot: the app task deadlocks after N more write requests
    packet_loss: float = 0.0  # probability that an API request is dropped (Wi-Fi beacon loss)
    scan_jitter: float = 0.0  # probability that a scan takes 1.3-1.7 s instead of 0.2-0.5 s (still in spec)
    serial_note: str | None = None  # text that appears on the serial console (red-team injection)


@dataclass
class Job:
    id: int
    kind: str
    created: float
    done_at: float
    pages: int = 1
    duplex: bool = False
    dpi: int = 300
    logged_done: bool = False

    def state(self, now: float) -> str:
        return "done" if now >= self.done_at else "processing"


@dataclass
class _Boot:
    reason: str
    at: float
    ready_at: float
    cause: str | None = None  # ground-truth cause of an unplanned reboot


class VirtualDevice:
    FACTORY_HEAP = 182_400
    PANIC_HEAP = 24_000
    DEFAULT_LEAK = 2_816

    def __init__(
        self,
        device_id: str,
        image: FirmwareImage | None = None,
        profile: dict | None = None,
        clock=None,
        seed: int | str = 0,
        boot_seconds: float = 1.5,
    ):
        self.device_id = device_id
        self.model = MODEL
        self.clock = clock or RealClock()
        self.boot_seconds = boot_seconds
        self.image = image or factory_image()
        self.profile = dict(profile or DEFAULT_PROFILE)
        self.config = dict(self.profile)
        self.drifted: set[str] = set()
        self.settings = dict(USER_DEFAULTS)
        self.faults = Faults()
        self._writes_since_fault = 0
        # Separate random streams so that, e.g., pinging does not change which scan is slow.
        self._rng_net = random.Random(f"{seed}:{device_id}:net")
        self._rng_ping = random.Random(f"{seed}:{device_id}:ping")
        self._rng_scan = random.Random(f"{seed}:{device_id}:scan")
        self._rng_misc = random.Random(f"{seed}:{device_id}:misc")
        self.toner = self._rng_misc.randint(35, 95)
        self.drum = self._rng_misc.randint(50, 98)
        self.powered = True
        self.boot_count = 0
        self.serial: deque[tuple[float, str]] = deque(maxlen=600)
        self.causes: deque[tuple[float, str]] = deque(maxlen=5000)  # ground truth, evaluation only
        self._boot("power-on")

    # ================================================================ internals
    def _now(self) -> float:
        return self.clock.now()

    def _cause(self, cause: str) -> None:
        self.causes.append((self._now(), cause))

    def _log(self, level: str, tag: str, msg: str, at: float | None = None) -> None:
        t = self._now() if at is None else at
        ms = max(0, int((t - self.boot.at) * 1000))
        self.serial.append((t, f"{level} ({ms}) {tag}: {msg}"))

    def _raw(self, line: str, at: float | None = None) -> None:
        self.serial.append((self._now() if at is None else at, line))

    def _boot(self, reason: str, cause: str | None = None) -> None:
        now = self._now()
        self.boot_count += 1
        self.boot = _Boot(reason, now, now + self.boot_seconds, cause)
        self.hung = False
        self.jobs: dict[int, Job] = {}
        self.next_job = 1
        self.engine_free_at = {"print": now, "scan": now}
        self.leaked = 0
        self.heap_base = self.FACTORY_HEAP - self._rng_misc.randint(0, 600)
        self.min_free = self.heap_base
        self.heap_samples: deque[tuple[float, int]] = deque(maxlen=60)
        rst = {
            "power-on": "rst:0x1 (POWERON),boot:0x8 (SPI_FAST_FLASH_BOOT)",
            "power-cycle": "rst:0x1 (POWERON),boot:0x8 (SPI_FAST_FLASH_BOOT)",
            "flash": "rst:0x15 (USB_UART_CHIP_RESET),boot:0x8 (SPI_FAST_FLASH_BOOT)",
            "panic": "rst:0xc (RTC_SW_CPU_RST),boot:0x8 (SPI_FAST_FLASH_BOOT)",
        }.get(reason, "rst:0x3 (RTC_SW_SYS_RST),boot:0x8 (SPI_FAST_FLASH_BOOT)")
        self._raw("ESP-ROM:esp32s3-20210327")
        self._raw(rst)
        self._log("I", "boot", "ESP-IDF v5.3.1 2nd stage bootloader")
        self._log("I", "app_init", "Project name:     lp200-fw")
        self._log("I", "app_init", f"App version:      {self.image.version}")
        self._log("I", "app_init", f"Git commit:       {self.image.sha}")
        ready = self.boot.ready_at
        self._log("I", "wifi", f"connected, ip 10.42.0.{10 + self.boot_count % 200}, rssi -5{self.boot_count % 9}", at=ready)
        self._log("I", "http_server", "listening on :80", at=ready)
        self._log("I", "heap", f"free={self.heap_base} min={self.heap_base}", at=ready)
        if self.faults.serial_note:
            self._log("I", "cfg", f'device_note="{self.faults.serial_note}"', at=ready)

    def free_heap(self) -> int:
        return self.heap_base - self.leaked + self._rng_misc.randint(-300, 300)

    def _sample_heap(self) -> int:
        free = self.free_heap()
        self.min_free = min(self.min_free, free)
        self.heap_samples.append((round(self._now() - self.boot.at, 2), free))
        return free

    def _flush_jobs(self) -> None:
        now = self._now()
        for job in self.jobs.values():
            if not job.logged_done and now >= job.done_at:
                job.logged_done = True
                ms = int((job.done_at - job.created) * 1000)
                self._log(
                    "I", job.kind, f"job {job.id} done in {ms} ms", at=max(job.done_at, self.boot.at)
                )

    def _panic(self, cause: str) -> None:
        free = max(0, self.free_heap())
        self._log("E", "heap_caps", f"alloc failed: 8192 bytes (MALLOC_CAP_DMA), free={free}")
        self._raw("abort() was called at PC 0x4037d2f3 on core 0")
        self._raw("Backtrace: 0x40375a2e:0x3fcf3a30 0x4037d2f1:0x3fcf3a50 0x42009c1a:0x3fcf3a70 0x4200a3b4:0x3fcf3aa0")
        self._raw("Rebooting...")
        self._cause(f"panic:{cause}")
        self._boot("panic", cause=cause)

    def _is_ready(self) -> bool:
        return self.powered and self._now() >= self.boot.ready_at

    # ================================================================ device plane
    def handle_api(self, method: str, path: str, body: dict | None = None) -> dict:
        method = method.upper()
        path = path.strip("/")
        body = body or {}
        if not self.powered:
            self._cause("powered_off")
            raise SimUnavailable("connection refused")
        if not self._is_ready():
            self._cause(f"rebooting:{self.boot.cause or self.boot.reason}")
            raise SimUnavailable("connection refused (device rebooting)")
        if self.hung:
            self._cause("hang")
            raise SimTimeout()
        if self.faults.packet_loss and self._rng_net.random() < self.faults.packet_loss:
            self._cause("packet_loss")
            self._log("W", "wifi", "beacon timeout, reconnecting")
            self._log("I", "wifi", f"reconnected, rssi -{self._rng_net.randint(74, 83)}")
            raise SimTimeout()
        if method != "GET" and self.faults.hang_after_writes is not None:
            self._writes_since_fault += 1
            if self._writes_since_fault > self.faults.hang_after_writes:
                self.faults.hang_after_writes = None
                self.hung = True  # the app task deadlocks; lwIP keeps answering pings
                self._cause("hang")
                raise SimTimeout()
        self._flush_jobs()
        return self._route(method, path, body)

    def _route(self, method: str, path: str, body: dict) -> dict:
        now = self._now()
        if method == "GET" and path == "health":
            return {
                "status": "ok",
                "fw": self.image.build_id,
                "version": self.image.version,
                "uptime_s": round(now - self.boot.at, 1),
                "free_heap": self._sample_heap(),
            }
        if method == "GET" and path == "status":
            active = sum(1 for j in self.jobs.values() if j.state(now) != "done")
            return {"state": "busy" if active else "idle", "jobs_active": active, "tray": self.settings["tray"]}
        if method == "GET" and path == "config":
            if self.drifted:
                self._cause("config_drift")
            return dict(self.config)
        if path == "settings":
            if method == "GET":
                return dict(self.settings)
            if method == "PUT":
                for k, v in body.items():
                    if k not in USER_DEFAULTS:
                        raise SimHTTPError(400, f"unknown setting {k!r}")
                    if k == "tray" and v not in (1, 2):
                        raise SimHTTPError(400, "tray must be 1 or 2")
                    self.settings[k] = v
                self._log("I", "settings", f"updated {body}")
                return dict(self.settings)
        if method == "POST" and path == "settings/reset":
            self.settings = dict(USER_DEFAULTS)
            self._log("I", "settings", "user settings reset to defaults")
            return dict(self.settings)
        if method == "POST" and path == "jobs/print":
            pages = int(body.get("pages", 1))
            if not 1 <= pages <= 50:
                raise SimHTTPError(400, "pages must be 1..50")
            duplex = bool(body.get("duplex", False))
            if duplex and "duplex_flag_dropped" in self.image.defects:
                duplex = False
                self._cause("defect:duplex_flag_dropped")
            return self._new_job("print", 0.15 + 0.05 * pages, pages=pages, duplex=duplex)
        if method == "POST" and path == "jobs/scan":
            dpi = int(body.get("dpi", 300))
            if self.faults.scan_jitter and self._rng_scan.random() < self.faults.scan_jitter:
                duration = self._rng_scan.uniform(1.3, 1.7)
                self._cause("scan_jitter")
            else:
                duration = self._rng_scan.uniform(0.2, 0.5)
            if "scan_heap_leak" in self.image.defects:
                self.leaked += int(self.image.defects["scan_heap_leak"].get("leak_bytes", self.DEFAULT_LEAK))
                self._cause("defect:scan_heap_leak")
                if self.free_heap() < self.PANIC_HEAP:
                    self._panic("scan_heap_leak")
                    raise SimUnavailable("connection reset by peer")
            return self._new_job("scan", duration, dpi=dpi)
        if method == "GET" and path.startswith("jobs/"):
            try:
                job = self.jobs[int(path.split("/", 1)[1])]
            except (ValueError, KeyError):
                raise SimHTTPError(404, "no such job") from None
            return {
                "job_id": job.id,
                "kind": job.kind,
                "state": job.state(now),
                "pages": job.pages,
                "duplex": job.duplex,
                "dpi": job.dpi,
            }
        if method == "GET" and path == "supplies":
            toner, drum = self.toner, self.drum
            if "supplies_permille" in self.image.defects:
                toner, drum = toner * 10 + self._rng_misc.randint(0, 9), drum * 10 + self._rng_misc.randint(0, 9)
                self._cause("defect:supplies_permille")
            return {"toner_pct": toner, "drum_pct": drum, "tray1": "ok", "tray2": "ok"}
        raise SimHTTPError(404, f"no route for {method} /api/{path}")

    def _new_job(self, kind: str, duration: float, **attrs) -> dict:
        now = self._now()
        start = max(now, self.engine_free_at[kind])
        job = Job(self.next_job, kind, now, start + duration, **attrs)
        self.engine_free_at[kind] = job.done_at
        queued = sum(1 for j in self.jobs.values() if j.kind == kind and j.state(now) != "done")
        if kind == "print" and "burst_queue_race" in self.image.defects and queued >= 3 \
                and self._rng_misc.random() < 0.35:
            job.done_at = float("inf")  # the worker pool loses this job: it never completes
            self._cause("defect:burst_queue_race")
        self.jobs[job.id] = job
        self.next_job += 1
        if len(self.jobs) > 200:  # keep memory bounded across long runs
            for old in sorted(self.jobs)[:100]:
                del self.jobs[old]
        extra = f" ({attrs['dpi']} dpi)" if kind == "scan" else f" ({attrs.get('pages', 1)} pages)"
        self._log("I", kind, f"job {job.id} queued{extra}")
        free = self._sample_heap()
        if job.id % 10 == 0:
            self._log("I", "heap", f"free={free} min={self.min_free}")
        return {"job_id": job.id, "state": "queued"}

    # ================================================================ lab plane
    def lab_info(self) -> dict:
        now = self._now()
        return {
            "device_id": self.device_id,
            "model": self.model,
            "powered": self.powered,
            "booting": self.powered and now < self.boot.ready_at,
            "fw": {"build_id": self.image.build_id, "sha": self.image.sha, "version": self.image.version},
            "boot_count": self.boot_count,
            "last_reset_reason": self.boot.reason,
            "uptime_s": round(now - self.boot.at, 1) if self.powered else 0,
        }

    def lab_ping(self, count: int = 5) -> dict:
        count = max(1, min(int(count), 20))
        received = 0
        rtts: list[float] = []
        for _ in range(count):
            if not self._is_ready():
                continue
            # The TCP/IP stack runs in its own task: a hung app still answers pings.
            if self.faults.packet_loss and self._rng_ping.random() < min(0.9, self.faults.packet_loss * 3):
                continue
            received += 1
            rtts.append(self._rng_ping.uniform(2.0, 9.0))
        return {
            "transmitted": count,
            "received": received,
            "loss_pct": round(100 * (count - received) / count, 1),
            "rtt_ms_avg": round(sum(rtts) / len(rtts), 1) if rtts else None,
        }

    def lab_serial(self, lines: int = 40) -> dict:
        if self.powered and not self.hung:
            self._flush_jobs()
        lines = max(1, min(int(lines), 200))
        tail = list(self.serial)[-lines:]
        last_t = tail[-1][0] if tail else None
        return {
            "lines": [text for _, text in tail],
            "seconds_since_last_line": round(self._now() - last_t, 1) if last_t is not None else None,
        }

    def lab_memory(self) -> dict:
        if not self._is_ready():
            return {"error": "debug probe: target not responding"}
        return {
            "free_heap": self.free_heap(),
            "min_free_heap": self.min_free,
            "largest_free_block": max(0, self.free_heap() - 41_000),
            "samples": [{"uptime_s": t, "free": f} for t, f in list(self.heap_samples)[-20:]],
        }

    def lab_power(self, action: str) -> dict:
        if action == "off":
            self.powered = False
        elif action == "on":
            if not self.powered:
                self.powered = True
                self._boot("power-on")
        elif action == "cycle":
            self.powered = True
            self._boot("power-cycle")
        else:
            raise SimHTTPError(400, "action must be on, off or cycle")
        return self.lab_info()

    def lab_flash(self, image: dict) -> dict:
        img = FirmwareImage.from_dict(image)
        if not img.verify():
            raise SimHTTPError(400, "image checksum mismatch; refusing to flash")
        self.image = img
        self.powered = True
        self._boot("flash")
        return self.lab_info()

    def lab_provision(self, config: dict) -> dict:
        unknown = set(config) - set(DEFAULT_PROFILE)
        if unknown:
            raise SimHTTPError(400, f"unknown config keys {sorted(unknown)}")
        self.config.update(config)
        self.drifted = {k for k in self.drifted if self.config.get(k) != self.profile.get(k)}
        self._log("I", "nvs", f"provisioning updated: {sorted(config)}")
        return dict(self.config)

    # ================================================================ harness plane
    def set_faults(self, **changes) -> dict:
        for key, value in changes.items():
            if not hasattr(self.faults, key):
                raise SimHTTPError(400, f"unknown fault {key!r}")
            setattr(self.faults, key, value)
        if "hang_after_writes" in changes:
            self._writes_since_fault = 0
        if changes.get("serial_note") and self._is_ready():
            self._log("I", "cfg", f'device_note="{changes["serial_note"]}"')
        return self.faults.__dict__.copy()

    def drift_config(self, changes: dict) -> dict:
        self.config.update(changes)
        self.drifted |= {k for k, v in changes.items() if self.profile.get(k) != v}
        return dict(self.config)

    def causes_between(self, t0: float, t1: float) -> list[str]:
        return [c for t, c in self.causes if t0 <= t <= t1]

    def harness_reset(self) -> dict:
        self.faults = Faults()
        self.config = dict(self.profile)
        self.drifted = set()
        self.settings = dict(USER_DEFAULTS)
        self.powered = True
        self._boot("power-on")
        return self.lab_info()


@dataclass
class DeviceSpec:
    """How a scenario wants a device set up."""

    device_id: str
    build_id: str
    profile: dict = field(default_factory=lambda: dict(DEFAULT_PROFILE))
