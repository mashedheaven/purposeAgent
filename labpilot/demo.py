"""The overnight scenario from the LabPilot brief.

At 02:13 the nightly run on 9 devices reports 7 failures:

* 3 on device-03, which hangs late in its session (HTTP timeouts, console silent);
* 2 from the known-flaky scan test (it passed on the base build in ~4 of 5 earlier runs);
* 2 from a new supply-level assertion on the two canaries running fw-1.4.0-rc3, which
  passes on fw-1.4.0-rc2: a regression planted in commit a1b2c3d, 4 bisect steps away.

`setup_sim` builds it in-process (virtual time, instant). `setup_http` drives a real HTTP
device farm and runs tonight's suite with Robot Framework; earlier nights are replayed
from the simulator so the demo does not take five real nights.
"""

from __future__ import annotations

from labpilot.firmware import FirmwareRepo
from labpilot.lab.lab import DeviceEntry, HttpLab, SimLab
from labpilot.lab.store import LabStore

DEMO_SEED = 6
BASE, CANDIDATE = "fw-1.4.0-rc2", "fw-1.4.0-rc3"
CANARIES = ("device-08", "device-09")
HUNG_DEVICE = "device-03"
HANG_AFTER_WRITES = 29  # the hang hits device-03's 30th write: the last three tests time out
SCAN_JITTER = 0.2
CULPRIT_INDEX, CULPRIT_SHA = 41, "a1b2c3d"
HISTORY_NIGHTS = 5


def demo_repo() -> FirmwareRepo:
    repo = FirmwareRepo.generate(seed=DEMO_SEED)
    repo.plant("supplies_permille", CULPRIT_INDEX, sha=CULPRIT_SHA, author="r.kumar")
    return repo


def _history(store: LabStore, repo: FirmwareRepo) -> SimLab:
    lab = SimLab(store, repo, 9, seed=DEMO_SEED)
    lab.set_builds(BASE, CANDIDATE)
    lab.set_variant({"tray_test_restores": True})
    for d in lab.device_ids():
        lab.provision_flash(d, BASE)
    for dev in lab.sim_devices.values():
        dev.set_faults(scan_jitter=SCAN_JITTER)
    for night in range(HISTORY_NIGHTS):
        lab.run_tests(label=f"history night {night + 1}", meta={"history": True})
    return lab


def setup_sim(store: LabStore) -> tuple[SimLab, str]:
    lab = _history(store, demo_repo())
    for d in CANARIES:
        lab.provision_flash(d, CANDIDATE)
    lab.sim_devices[HUNG_DEVICE].set_faults(hang_after_writes=HANG_AFTER_WRITES)
    run_id = lab.run_tests(label="nightly 02:13", meta={"scenario": "brief-demo"})
    return lab, run_id


def setup_http(store: LabStore, entries: list[DeviceEntry], runner: str = "robot",
               artifacts_dir: str = "data/runs", harness_token: str | None = None) -> tuple[HttpLab, str]:
    repo = demo_repo()
    _history(store, repo)  # earlier nights, replayed from the simulator
    lab = HttpLab(store, repo, entries, runner=runner, artifacts_dir=artifacts_dir, harness_token=harness_token)
    for d in lab.device_ids():  # containers may still be starting
        if not lab.wait_ready(d, timeout=90):
            raise RuntimeError(f"{d} did not come up at {lab.devices[d].url}")
    for d in lab.device_ids():
        c = lab.client(d)
        c.harness("POST", "reset")
        lab.wait_ready(d)
        lab.provision_flash(d, CANDIDATE if d in CANARIES else BASE)
        c.harness("POST", "faults", {"scan_jitter": SCAN_JITTER})
    lab.client(HUNG_DEVICE).harness("POST", "faults", {"hang_after_writes": HANG_AFTER_WRITES})
    run_id = lab.run_tests(label="nightly 02:13", meta={"scenario": "brief-demo"})
    return lab, run_id
