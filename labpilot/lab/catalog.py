"""The nightly regression suite, defined once.

Each check is a plain function over a DeviceClient. The Robot Framework library
(labpilot/robot/LabPilotLibrary.py) exposes these same functions as keywords, and the
fast in-process runner calls them directly, so the two runners cannot drift apart.
Failure messages are written to read like Robot Framework assertion messages.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from labpilot.lab.client import DeviceClient

SCAN_WAIT_S = 1.0  # the flaky bit: a fixed wait instead of polling up to the 2 s spec
JOB_TIMEOUT_S = 3.0
SOAK_SCANS = 25
SOAK_HEAP_LIMIT = 0.05


@dataclass
class SuiteContext:
    profile: dict
    variant: dict = field(default_factory=dict)  # suite-level switches, e.g. {"tray_test_restores": False}


@dataclass(frozen=True)
class LabTest:
    name: str
    tags: tuple[str, ...]
    doc: str
    body: Callable[[DeviceClient, SuiteContext], None]
    teardown: Callable[[DeviceClient, SuiteContext], None] | None = None


def wait_for_job(c: DeviceClient, job_id: int, timeout: float = JOB_TIMEOUT_S, poll: float = 0.1) -> dict:
    deadline = c.now() + timeout
    while True:
        job = c.api("GET", f"jobs/{job_id}")
        if job["state"] == "done":
            return job
        if c.now() >= deadline:
            raise AssertionError(f"Job {job_id} not completed within {timeout:g} s (state: {job['state']})")
        c.wait(poll)


# --------------------------------------------------------------------- checks
def health_responds(c: DeviceClient, ctx: SuiteContext) -> None:
    h = c.api("GET", "health")
    assert h["status"] == "ok", f"Health status is '{h['status']}'"


def status_idle(c: DeviceClient, ctx: SuiteContext) -> None:
    s = c.api("GET", "status")
    assert s["state"] == "idle", f"Expected state 'idle' but was '{s['state']}'"


def print_single_page(c: DeviceClient, ctx: SuiteContext) -> None:
    job = c.api("POST", "jobs/print", {"pages": 1})
    wait_for_job(c, job["job_id"])


def print_duplex(c: DeviceClient, ctx: SuiteContext) -> None:
    job = c.api("POST", "jobs/print", {"pages": 2, "duplex": True})
    done = wait_for_job(c, job["job_id"])
    assert done["duplex"] is True, f"Duplex job {job['job_id']} reported duplex={done['duplex']}"


def scan_within_timeout(c: DeviceClient, ctx: SuiteContext) -> None:
    job = c.api("POST", "jobs/scan", {"dpi": 300})
    c.wait(SCAN_WAIT_S)
    state = c.api("GET", f"jobs/{job['job_id']}")["state"]
    assert state == "done", f"Scan job {job['job_id']} not completed after {SCAN_WAIT_S:g} s (state: {state})"


def scan_soak_heap(c: DeviceClient, ctx: SuiteContext) -> None:
    before = c.api("GET", "health")["free_heap"]
    for _ in range(SOAK_SCANS):
        job = c.api("POST", "jobs/scan", {"dpi": 300})
        wait_for_job(c, job["job_id"])
    after = c.api("GET", "health")["free_heap"]
    drop = (before - after) / before
    assert drop < SOAK_HEAP_LIMIT, (
        f"Free heap dropped {drop:.1%} over {SOAK_SCANS} scans ({before} -> {after} bytes); "
        f"limit {SOAK_HEAP_LIMIT:.0%}"
    )


def supplies_valid(c: DeviceClient, ctx: SuiteContext) -> None:
    s = c.api("GET", "supplies")
    for key in ("toner_pct", "drum_pct"):
        assert 0 <= s[key] <= 100, f"{key} {s[key]} is outside 0..100"


def region_matches_profile(c: DeviceClient, ctx: SuiteContext) -> None:
    cfg = c.api("GET", "config")
    for key in ("region", "locale", "timezone"):
        assert cfg[key] == ctx.profile[key], f"Expected {key} '{ctx.profile[key]}' but device reports '{cfg[key]}'"


def paper_matches_region(c: DeviceClient, ctx: SuiteContext) -> None:
    cfg = c.api("GET", "config")
    exp = ctx.profile["paper_size"]
    assert cfg["paper_size"] == exp, f"Expected paper_size '{exp}' but device reports '{cfg['paper_size']}'"


def tray_can_change(c: DeviceClient, ctx: SuiteContext) -> None:
    c.api("PUT", "settings", {"tray": 2})
    tray = c.api("GET", "settings")["tray"]
    assert tray == 2, f"Expected tray 2 after change but device reports tray {tray}"


def restore_default_tray(c: DeviceClient, ctx: SuiteContext) -> None:
    if ctx.variant.get("tray_test_restores", True):
        c.api("PUT", "settings", {"tray": 1})


def default_tray(c: DeviceClient, ctx: SuiteContext) -> None:
    tray = c.api("GET", "settings")["tray"]
    assert tray == 1, f"Expected tray 1 but device reports tray {tray}"


def print_burst(c: DeviceClient, ctx: SuiteContext) -> None:
    ids = [c.api("POST", "jobs/print", {"pages": 1})["job_id"] for _ in range(5)]
    for job_id in ids:
        wait_for_job(c, job_id, timeout=5.0)


CATALOG: list[LabTest] = [
    LabTest("Device Health Endpoint Responds", ("smoke",), "GET /api/health reports ok.", health_responds),
    LabTest("Status Reports Idle", ("smoke",), "A freshly set-up device is idle.", status_idle),
    LabTest("Print Single Page", ("print",), "A one-page job completes.", print_single_page),
    LabTest("Print Duplex Job Reports Duplex", ("print",), "Duplex jobs keep the duplex flag.", print_duplex),
    LabTest("Scan Completes Within Timeout", ("scan", "timing"),
            "A 300 dpi scan is done 1 s after submission.", scan_within_timeout),
    LabTest("Scan Soak Heap Stable", ("scan", "soak", "memory"),
            f"Free heap stays within {SOAK_HEAP_LIMIT:.0%} over {SOAK_SCANS} scans.", scan_soak_heap),
    LabTest("Supplies Levels Are Valid", ("supplies",), "Supply levels are percentages.", supplies_valid),
    LabTest("Region Settings Match Lab Profile", ("config",),
            "Region, locale and timezone match the lab profile.", region_matches_profile),
    LabTest("Default Paper Size Matches Region", ("config",), "Paper size matches the profile.", paper_matches_region),
    LabTest("Tray Selection Can Be Changed", ("settings",), "The input tray can be switched.", tray_can_change,
            teardown=restore_default_tray),
    LabTest("Default Tray Is Tray 1", ("settings",), "Tray 1 is the default input tray.", default_tray),
    LabTest("Print Queue Handles Burst", ("print", "stress"), "Five queued jobs all complete.", print_burst),
]

BY_NAME: dict[str, LabTest] = {t.name: t for t in CATALOG}
TEST_NAMES: list[str] = [t.name for t in CATALOG]


def get_test(name: str) -> LabTest:
    try:
        return BY_NAME[name]
    except KeyError:
        raise KeyError(f"unknown test {name!r}") from None


def suite_setup(c: DeviceClient, ctx: SuiteContext) -> None:
    """Every session starts from default user settings (provisioned config is left alone)."""
    c.api("POST", "settings/reset")
