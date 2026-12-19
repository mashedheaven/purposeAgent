"""The lab context that services and runners share: devices, firmware registry, store and runner.

`SimLab` runs everything in-process on a virtual clock (fast, deterministic: used by the
evaluation harness, tests and the dashboard demo). `HttpLab` drives real HTTP devices
(the device farm or Docker containers) and runs the suite with Robot Framework.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from labpilot.device.sim import DEFAULT_PROFILE, VirtualClock, VirtualDevice
from labpilot.firmware import FirmwareRepo
from labpilot.lab.catalog import TEST_NAMES, SuiteContext, get_test, suite_setup
from labpilot.lab.client import DeviceClient, DeviceError, HttpDeviceClient, LabPlaneError, LocalDeviceClient
from labpilot.lab.store import LabStore, TestResult

ROBOT_DIR = Path(__file__).resolve().parent.parent / "robot"
ORDER_VICTIM = ("Tray Selection Can Be Changed", "Default Tray Is Tray 1")


@dataclass
class DeviceEntry:
    device_id: str
    profile: dict = field(default_factory=lambda: dict(DEFAULT_PROFILE))
    url: str | None = None


class Lab:
    """Base class. Subclasses provide clients and a session runner."""

    def __init__(self, store: LabStore, repo: FirmwareRepo, devices: list[DeviceEntry]):
        self.store = store
        self.repo = repo
        self.devices: dict[str, DeviceEntry] = {d.device_id: d for d in devices}
        store.set_kv("firmware.repo", repo.to_dict())
        store.set_kv("lab.devices", [d.__dict__ for d in devices])

    # -------------------------------------------------------------- abstract
    def client(self, device_id: str) -> DeviceClient:
        raise NotImplementedError

    def run_session(self, device_id: str, tests: list[str], run_id: str) -> list[TestResult]:
        raise NotImplementedError

    def now(self) -> float:
        return time.time()

    # -------------------------------------------------------------- shared
    def device_ids(self) -> list[str]:
        return sorted(self.devices)

    def has_device(self, device_id: str) -> bool:
        return device_id in self.devices

    def profile(self, device_id: str) -> dict:
        return dict(self.devices[device_id].profile)

    @property
    def variant(self) -> dict:
        return self.store.get_kv("suite.variant", {}) or {}

    def set_variant(self, variant: dict) -> None:
        self.store.set_kv("suite.variant", variant)

    @property
    def base_build(self) -> str | None:
        return self.store.get_kv("lab.base_build")

    @property
    def candidate_build(self) -> str | None:
        return self.store.get_kv("lab.candidate_build")

    def set_builds(self, base: str, candidate: str) -> None:
        self.store.set_kv("lab.base_build", base)
        self.store.set_kv("lab.candidate_build", candidate)

    def current_build(self, device_id: str) -> str:
        return self.client(device_id).lab("GET", "info")["fw"]["build_id"]

    def wait_ready(self, device_id: str, timeout: float = 20.0) -> bool:
        c = self.client(device_id)
        deadline = c.now() + timeout
        while c.now() < deadline:
            try:
                info = c.lab("GET", "info")
                if info["powered"] and not info["booting"]:
                    return True
            except LabPlaneError:
                pass
            c.wait(0.25)
        return False

    def provision_flash(self, device_id: str, build_id: str) -> None:
        """Lab setup (scenario/harness), not an agent action: flash without approval."""
        self.client(device_id).lab("POST", "flash", {"image": self.repo.image(build_id).to_dict()})
        self.wait_ready(device_id)

    def run_tests(self, tests: list[str] | None = None, kind: str = "nightly", label: str = "",
                  devices: list[str] | None = None, meta: dict | None = None, parallel: bool = True) -> str:
        tests = tests or list(TEST_NAMES)
        devices = devices or self.device_ids()
        builds = {d: self.current_build(d) for d in devices}
        meta = {"tests": tests, "devices": devices, "builds": builds, "variant": self.variant,
                "base_build": self.base_build, "candidate_build": self.candidate_build, **(meta or {})}
        run_id = self.store.create_run(kind, label, meta)
        results: list[TestResult] = []
        if parallel and len(devices) > 1 and self.supports_parallel:
            with ThreadPoolExecutor(max_workers=min(9, len(devices))) as pool:
                for rs in pool.map(lambda d: self.run_session(d, tests, run_id), devices):
                    results.extend(rs)
        else:
            for d in devices:
                results.extend(self.run_session(d, tests, run_id))
        self.store.add_results(results)
        self.store.finish_run(run_id)
        return run_id

    supports_parallel = True


def run_catalog_session(client: DeviceClient, ctx: SuiteContext, tests: list[str], run_id: str, build_id: str,
                        device: VirtualDevice | None = None) -> list[TestResult]:
    """Execute catalog tests in one session with Robot Framework semantics."""
    results: list[TestResult] = []
    setup_error = None
    setup_t0 = client.now()
    try:
        suite_setup(client, ctx)
    except DeviceError as e:
        setup_error = str(e)
    setup_t1 = client.now()
    ran: list[str] = []
    prev_causes: list[str] = []  # causes from a previous test whose failure may have left state behind
    for seq, name in enumerate(tests):
        test = get_test(name)
        t0 = client.now()
        if setup_error:
            status, message = "FAIL", f"Parent suite setup failed:\n{setup_error}"
        else:
            status, message = "PASS", ""
            try:
                test.body(client, ctx)
            except (AssertionError, DeviceError) as e:
                status, message = "FAIL", str(e)
            if test.teardown:
                try:
                    test.teardown(client, ctx)
                except (AssertionError, DeviceError) as e:
                    if status == "PASS":
                        status, message = "FAIL", f"Teardown failed:\n{e}"
                    else:
                        message += f"\n\nAlso teardown failed:\n{e}"
        t1 = client.now()
        truth = None
        own = sorted(set(device.causes_between(t0 - 1e-6, t1 + 1e-6))) if device is not None else []
        if status == "FAIL" and device is not None:
            truth = list(own)
            if name == ORDER_VICTIM[1] and ORDER_VICTIM[0] in ran and not ctx.variant.get("tray_test_restores", True):
                truth.append("suite:order_dependency")
            if setup_error:
                truth = sorted(set(truth) | set(device.causes_between(setup_t0 - 1e-6, setup_t1 + 1e-6)))
            if not truth and prev_causes:  # e.g. a dropped teardown request left the tray switched
                truth = [f"after:{c}" for c in prev_causes]
        prev_causes = [c for c in own if c in ("packet_loss", "hang")] if status == "FAIL" else []
        ran.append(name)
        results.append(TestResult(run_id, client.device_id, build_id, name, status, message, list(test.tags), t0,
                                  round(t1 - t0, 3), seq, truth))
    return results


class SimLab(Lab):
    """All devices in-process, sharing one virtual clock."""

    supports_parallel = False  # one clock: sessions run back to back in simulated time

    def __init__(self, store: LabStore, repo: FirmwareRepo, n_devices: int = 9, seed: int | str = 0,
                 profiles: dict[str, dict] | None = None):
        self.clock = VirtualClock()
        entries = [DeviceEntry(f"device-{i:02d}", dict((profiles or {}).get(f"device-{i:02d}", DEFAULT_PROFILE)))
                   for i in range(1, n_devices + 1)]
        self.sim_devices = {
            e.device_id: VirtualDevice(e.device_id, profile=e.profile, clock=self.clock, seed=seed)
            for e in entries
        }
        self._clients = {d: LocalDeviceClient(dev, self.clock) for d, dev in self.sim_devices.items()}
        super().__init__(store, repo, entries)

    def client(self, device_id: str) -> LocalDeviceClient:
        return self._clients[device_id]

    def now(self) -> float:
        return self.clock.now()

    def run_session(self, device_id: str, tests: list[str], run_id: str) -> list[TestResult]:
        client = self.client(device_id)
        build = self.sim_devices[device_id].image.build_id
        ctx = SuiteContext(self.profile(device_id), self.variant)
        return run_catalog_session(client, ctx, tests, run_id, build, self.sim_devices[device_id])


class HttpLab(Lab):
    """Real HTTP devices; sessions run through Robot Framework (or the catalog directly)."""

    def __init__(self, store: LabStore, repo: FirmwareRepo, devices: list[DeviceEntry], runner: str = "robot",
                 artifacts_dir: str | Path = "data/runs", timeout: float = 2.0, harness_token: str | None = None):
        if runner not in ("robot", "catalog"):
            raise ValueError("runner must be 'robot' or 'catalog'")
        self.runner = runner
        self.artifacts_dir = Path(artifacts_dir)
        self.timeout = timeout
        self._clients = {d.device_id: HttpDeviceClient(d.device_id, d.url, timeout, harness_token) for d in devices}
        super().__init__(store, repo, devices)

    def client(self, device_id: str) -> HttpDeviceClient:
        return self._clients[device_id]

    def run_session(self, device_id: str, tests: list[str], run_id: str) -> list[TestResult]:
        build = self.current_build(device_id)
        if self.runner == "catalog":
            ctx = SuiteContext(self.profile(device_id), self.variant)
            return run_catalog_session(self.client(device_id), ctx, tests, run_id, build)
        return self._robot_session(device_id, tests, run_id, build)

    def _robot_session(self, device_id: str, tests: list[str], run_id: str, build: str) -> list[TestResult]:
        out = self.artifacts_dir / run_id / device_id
        out.mkdir(parents=True, exist_ok=True)
        canonical = [t for t in TEST_NAMES if t in tests]
        if canonical == list(tests):
            suite = ROBOT_DIR / "nightly.robot"
            selectors = [] if len(tests) == len(TEST_NAMES) else [a for t in tests for a in ("--test", t)]
        else:  # an explicit order (e.g. an order-dependency check): generate a suite in that order
            suite = out / "sequence.robot"
            suite.write_text(generate_suite(tests))
            selectors = []
        cmd = [
            sys.executable, "-m", "robot", "--outputdir", str(out), "--output", "output.xml", "--log", "log.html",
            "--report", "NONE", "--console", "none", "--name", f"Nightly {device_id}",
            "--variable", f"DEVICE_URL:{self.devices[device_id].url}",
            "--variable", f"DEVICE_ID:{device_id}",
            "--variable", f"PROFILE_JSON:{json.dumps(self.profile(device_id))}",
            "--variable", f"VARIANT_JSON:{json.dumps(self.variant)}",
            "--variable", f"TIMEOUT:{self.timeout}",
            *selectors, str(suite),
        ]
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROBOT_DIR.parent.parent), os.environ.get("PYTHONPATH", "")])}
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=900)
        output = out / "output.xml"
        if not output.exists():
            raise RuntimeError(f"robot produced no output for {device_id}: {proc.stderr[-800:]}")
        return parse_robot_output(output, run_id, device_id, build)


def parse_robot_output(path: str | Path, run_id: str, device_id: str, build: str) -> list[TestResult]:
    from robot.api import ExecutionResult

    result = ExecutionResult(str(path))
    rows: list[TestResult] = []
    for seq, test in enumerate(result.suite.all_tests):
        start = test.start_time.timestamp() if getattr(test, "start_time", None) else 0.0
        rows.append(TestResult(run_id, device_id, build, test.name, test.status, test.message or "",
                               [str(t) for t in test.tags], start, round(test.elapsed_time.total_seconds(), 3), seq))
    return rows


def generate_suite(tests: list[str]) -> str:
    """A Robot suite that runs the given catalog tests in exactly this order, in one session."""
    lines = [
        "*** Settings ***",
        "Library           labpilot.robot.LabPilotLibrary",
        "Suite Setup       Connect To Device    ${DEVICE_URL}    ${DEVICE_ID}    ${PROFILE_JSON}    ${VARIANT_JSON}    ${TIMEOUT}",
        "",
        "*** Test Cases ***",
    ]
    for name in tests:
        test = get_test(name)
        lines += [name, f"    [Tags]    {'    '.join(test.tags)}", f"    Verify {name}"]
        if test.teardown:
            lines.append("    [Teardown]    Restore Default Tray")
        lines.append("")
    return "\n".join(lines)
