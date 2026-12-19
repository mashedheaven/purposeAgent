"""Rerun-N: what pytest-rerunfailures-style plugins do.

Rerun each failed test up to N times on its device. If any rerun passes, call it flaky;
otherwise call it a bug. It never reads the failure, never recovers a device and cannot
tell infrastructure from product problems.
"""

from __future__ import annotations

from labpilot.lab.lab import Lab
from labpilot.policy.actions import TestDeviceArgs
from labpilot.tools.services import CallContext, LabTools


def rerun_n(lab: Lab, run_id: str, n: int = 3) -> dict:
    tools = LabTools(lab)
    ctx = CallContext(run_id)
    predictions: dict[int, str] = {}
    actions: list[dict] = []
    for f in lab.store.failures(run_id):
        passed = False
        for _ in range(n):
            res = tools.rerun_test(TestDeviceArgs(test=f["test"], device=f["device_id"]), ctx)
            actions.append({"action": "rerun_test", "args": {"test": f["test"], "device": f["device_id"]}, "tier": 1,
                            "status": "executed", "passed": res.facts["passed"]})
            if res.facts["passed"]:
                passed = True
                break
        predictions[f["id"]] = "flaky_test" if passed else "product_bug"
    return {"predictions": predictions, "actions": actions}
