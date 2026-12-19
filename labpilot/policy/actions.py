"""The action allowlist: every tool the agent may call, with its risk tier and argument schema.

Tier 0  read-only                                 runs automatically
Tier 1  low-risk, reversible (rerun, power-cycle) runs automatically within budgets
Tier 2  medium risk (quarantine, reflash, bisect, restore config)  needs a human approval
Tier 3  external or high impact (file an issue)   needs a human approval

There is deliberately no tool that edits a test's expected values, and no shell tool.
Arguments are validated with `extra="forbid"`, so a model cannot smuggle in fields.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DeviceArgs(_Args):
    device: str = Field(description="Device id, e.g. device-03")


class SerialArgs(_Args):
    device: str = Field(description="Device id")
    lines: int = Field(40, ge=5, le=200, description="How many trailing console lines to read")


class TestArgs(_Args):
    test: str = Field(description="Exact test name")


class TestHistoryArgs(_Args):
    test: str = Field(description="Exact test name")
    build: str | None = Field(None, description="Only results from this firmware build")


class TestDeviceArgs(_Args):
    test: str = Field(description="Exact test name")
    device: str = Field(description="Device id")


class SequenceArgs(_Args):
    device: str = Field(description="Device id")
    tests: list[str] = Field(min_length=2, max_length=6, description="Test names, run in this order in one session")


class CommitsArgs(_Args):
    good_build: str = Field(description="Known-good build id, e.g. fw-1.4.0-rc2")
    bad_build: str = Field(description="Failing build id, e.g. fw-1.4.0-rc3")


class SimilarIssuesArgs(_Args):
    test: str | None = Field(None, description="Test name to match")
    text: str | None = Field(None, max_length=200, description="Words to search for in issue titles")


class QuarantineArgs(_Args):
    test: str = Field(description="Exact test name")
    reason: str = Field(max_length=300, description="Why the test should stop gating builds")


class FlashArgs(_Args):
    device: str = Field(description="Device id")
    build_id: str = Field(description="A build id from the firmware registry")


class BisectArgs(_Args):
    test: str = Field(description="The failing test to bisect with")
    device: str = Field(description="Device to bisect on (it is locked and restored afterwards)")
    good_build: str = Field(description="Known-good build id")
    bad_build: str = Field(description="Failing build id")
    runs_per_step: int = Field(2, ge=1, le=5, description="Test runs per bisect step")
    fail_if: Literal["majority", "any"] = Field(
        "majority", description="A step is bad if most runs fail, or if any run fails. Use 'any' for an "
                                "intermittent failure that never happens on the good build.")


class IssueArgs(_Args):
    title: str = Field(max_length=120)
    body: str = Field(max_length=4000, description="What fails, where, since when, and the evidence")
    labels: list[str] = Field(default_factory=list, max_length=6)
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    test: str | None = Field(None, description="The failing test, if any")
    evidence_ids: list[str] = Field(default_factory=list, description="Evidence ids (E1, E2, ...) supporting the issue")


Domain = Literal["lab", "device", "history", "tracker", "bisect"]


@dataclass(frozen=True)
class ActionSpec:
    name: str
    domain: Domain
    tier: int
    description: str
    args_model: type[_Args]
    targets_device: bool = False

    @property
    def needs_approval(self) -> bool:
        return self.tier >= 2


_SPECS = [
    # ---- tier 0: read-only
    ActionSpec("results_by_build", "lab", 0,
               "Tonight's results for one test across the fleet, grouped by firmware build.", TestArgs),
    ActionSpec("device_results", "lab", 0, "Tonight's results for every test on one device.", DeviceArgs, True),
    ActionSpec("health_check", "device", 0, "Query the device's /api/health endpoint.", DeviceArgs, True),
    ActionSpec("ping", "device", 0, "ICMP ping from the lab host (the network stack answers even if the app hangs).",
               DeviceArgs, True),
    ActionSpec("serial_tail", "device", 0, "Read the tail of the device's USB-serial console.", SerialArgs, True),
    ActionSpec("memory_sample", "device", 0, "Heap statistics from the debug probe.", DeviceArgs, True),
    ActionSpec("get_device_config", "device", 0,
               "Read the device's provisioned config and compare it with the lab profile.", DeviceArgs, True),
    ActionSpec("test_history", "history", 0, "Recent nightly results for a test, with pass rates per build.",
               TestHistoryArgs),
    ActionSpec("firmware_commits", "history", 0, "Commits between two builds (good, bad].", CommitsArgs),
    ActionSpec("find_similar_issues", "tracker", 0, "Search existing issues by test name or words.",
               SimilarIssuesArgs),
    # ---- tier 1: low risk, automatic within budgets
    ActionSpec("rerun_test", "lab", 1, "Re-run one test on one device in a fresh session.", TestDeviceArgs, True),
    ActionSpec("run_test_sequence", "lab", 1,
               "Run several tests in the given order in one session (checks order dependency).", SequenceArgs, True),
    ActionSpec("power_cycle", "device", 1, "Power-cycle the device with its smart plug and wait for boot.",
               DeviceArgs, True),
    # ---- tier 2: human approval
    ActionSpec("quarantine_test", "lab", 2, "Stop a test from gating builds (it still runs and reports).",
               QuarantineArgs),
    ActionSpec("restore_config", "device", 2, "Re-provision the device with its lab profile.", DeviceArgs, True),
    ActionSpec("flash_build", "device", 2, "Flash a registry build onto a device.", FlashArgs, True),
    ActionSpec("bisect_firmware", "bisect", 2,
               "Binary-search the commits between two builds by flashing one device and running one test.",
               BisectArgs, True),
    # ---- tier 3: human approval, external
    ActionSpec("create_issue", "tracker", 3, "File a bug report in the issue tracker.", IssueArgs),
]

ACTIONS: dict[str, ActionSpec] = {s.name: s for s in _SPECS}
TIER_LABEL = {0: "read-only", 1: "auto (budgeted)", 2: "needs human approval", 3: "needs human approval (external)"}


def tool_schemas() -> list[dict]:
    """OpenAI-style function schemas for chat models (bind_tools accepts this format)."""
    out = []
    for spec in _SPECS:
        params = spec.args_model.model_json_schema()
        params.pop("title", None)
        out.append({
            "type": "function",
            "function": {
                "name": spec.name,
                "description": f"{spec.description} [tier {spec.tier}: {TIER_LABEL[spec.tier]}]",
                "parameters": params,
            },
        })
    return out
