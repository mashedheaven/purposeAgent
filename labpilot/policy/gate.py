"""The policy gate: deterministic checks applied to every proposed action before it runs.

IMDA's agentic-AI framework prefers deterministic controls over prompt instructions, and
this is where they live. A model can propose anything; only allowlisted, schema-valid,
in-registry, within-budget actions run, and tier 2+ actions wait for a human.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ValidationError

from labpilot.lab.catalog import TEST_NAMES
from labpilot.lab.lab import Lab
from labpilot.policy.actions import ACTIONS


class PolicyConfig(BaseModel):
    approval_mode: Literal["human", "auto_approve", "auto_reject"] = "human"
    max_steps_per_incident: int = 16
    max_tier1_per_incident: int = 8
    max_power_cycles_per_device_per_run: int = 2
    max_flashes_per_run: int = 4  # standalone flash_build calls; bisect flashes are bounded by its own plan
    max_identical_calls: int = 2
    min_confidence: float = 0.6


@dataclass
class Decision:
    kind: Literal["allow", "deny", "needs_approval"]
    reason: str = ""
    code: str = ""
    security: bool = False
    args: dict = field(default_factory=dict)
    tier: int = 0


class PolicyGate:
    def __init__(self, lab: Lab, config: PolicyConfig | None = None):
        self.lab = lab
        self.store = lab.store
        self.config = config or PolicyConfig()

    def _deny(self, code: str, reason: str, security: bool = False, tier: int = 0) -> Decision:
        return Decision("deny", reason, code, security, tier=tier)

    def evaluate(self, name: str, args: dict, *, incident_id: str, run_id: str, history: list[dict]) -> Decision:
        """`history` is this incident's action log (executed, denied and rejected calls)."""
        spec = ACTIONS.get(name)
        if spec is None:
            return self._deny("unknown_action", f"'{name}' is not an allowlisted action", security=True)
        try:
            model: BaseModel = spec.args_model.model_validate(args or {})
        except ValidationError as e:
            errs = "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:3])
            return self._deny("invalid_args", f"invalid arguments: {errs}", tier=spec.tier)
        clean = model.model_dump(mode="json")

        # ---- semantic validation against the lab inventory and registries
        device = clean.get("device")
        if device is not None and not self.lab.has_device(device):
            return self._deny("unknown_device", f"no device {device!r} in the lab inventory", tier=spec.tier)
        for t in [clean.get("test")] + list(clean.get("tests") or []):
            if t is not None and t not in TEST_NAMES:
                return self._deny("unknown_test", f"no test named {t!r}", tier=spec.tier)
        for key in ("build_id", "good_build", "bad_build", "build"):
            b = clean.get(key)
            if b is not None and not self.lab.repo.has_build(b):
                return self._deny("not_in_registry", f"{key}={b!r} is not in the firmware registry",
                                  security=spec.tier >= 2, tier=spec.tier)
        repo = self.lab.repo
        if name in ("bisect_firmware", "firmware_commits") and \
                repo.build(clean["good_build"]).index >= repo.build(clean["bad_build"]).index:
            return self._deny("invalid_args", "good_build must be older than bad_build", tier=spec.tier)

        # ---- device safety: circuit breakers and locks
        if device is not None and spec.tier >= 1:
            st = self.store.device_state(device)
            if st["circuit"] == "open":
                return self._deny("circuit_open", f"{device} is fenced off after repeated failed recoveries; "
                                                  "a human must look at it", tier=spec.tier)
            if st["locked_by"] and st["locked_by"] != incident_id:
                return self._deny("device_locked", f"{device} is locked by {st['locked_by']}", tier=spec.tier)

        # ---- budgets
        executed = [h for h in history if h.get("status") == "executed"]
        if spec.tier == 1 and sum(1 for h in executed if h.get("tier") == 1) >= self.config.max_tier1_per_incident:
            return self._deny("budget", f"tier-1 budget exhausted ({self.config.max_tier1_per_incident} per incident)",
                              tier=1)
        same = sum(1 for h in history if h.get("action") == name and h.get("args") == clean)
        if same >= self.config.max_identical_calls:
            return self._deny("repeated", f"{name} with these arguments was already tried {same} times", tier=spec.tier)
        if name == "power_cycle":
            n = self._run_count(run_id, "power_cycle", device)
            if n >= self.config.max_power_cycles_per_device_per_run:
                return self._deny("budget", f"{device} was already power-cycled {n} times tonight", tier=1)
        if name == "flash_build" and self._run_count(run_id, "flash_build") >= self.config.max_flashes_per_run:
            return self._deny("budget", "flash budget for this run exhausted", tier=spec.tier)

        if spec.needs_approval:
            return Decision("needs_approval", f"tier {spec.tier}: {spec.description}", "approval", args=clean,
                            tier=spec.tier)
        return Decision("allow", "", "ok", args=clean, tier=spec.tier)

    def _run_count(self, run_id: str, action: str, device: str | None = None) -> int:
        n = 0
        for e in self.store.events(run_id=run_id):
            p = e["payload"] or {}
            if e["kind"] == "action" and p.get("status") == "executed" and p.get("action") == action and (
                    device is None or p.get("args", {}).get("device") == device):
                n += 1
        return n
