"""Planners decide the next step of an investigation. Both run through the same policy gate.

* `RulePlanner` is a scripted decision tree: the deterministic baseline, and the fallback
  when the model is unavailable.
* `LLMPlanner` is a tool-calling chat model (local via Ollama, or a hosted API).

Keeping both behind one interface means the evaluation compares them under identical
tools, budgets and approvals, and that "hybrid" mode can start with rules and hand the
long tail to the model.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel, Field, ValidationError

from labpilot.agent.prompts import SYSTEM_PROMPT, VERDICT_TOOL, render_incident
from labpilot.lab.catalog import get_test
from labpilot.policy.actions import tool_schemas

Category = Literal["infra_fault", "flaky_test", "config_fault", "firmware_regression", "product_bug", "inconclusive"]


class Verdict(BaseModel):
    category: Category
    sub_cause: str = ""
    confidence: float = Field(ge=0, le=1)
    summary: str
    evidence_ids: list[str] = Field(default_factory=list)


class ModelUnavailable(Exception):
    """The model could not be reached or failed; the graph falls back to the rule planner."""


@dataclass
class PlanEnv:
    base_build: str | None
    candidate_build: str | None
    fleet: dict[str, str]  # device -> build tonight
    failures_by_device: dict[str, int] = field(default_factory=dict)  # tonight


@dataclass
class PlanStep:
    tool_calls: list[dict] = field(default_factory=list)  # {"id", "name", "args", "rationale"}
    verdict: dict | None = None
    messages: list = field(default_factory=list)
    usage: dict = field(default_factory=dict)
    note: str = ""


class _Ledger:
    def __init__(self, evidence: list[dict]):
        self.evidence = evidence

    def find(self, tool: str, **args) -> dict | None:
        for e in reversed(self.evidence):
            if e["tool"] == tool and all(e["args"].get(k) == v for k, v in args.items()):
                return e
        return None

    def facts(self, tool: str, **args) -> dict:
        e = self.find(tool, **args)
        return (e or {}).get("facts") or {}

    def ids(self, *entries: dict | None) -> list[str]:
        return [e["id"] for e in entries if e and e.get("ok", True)]


class RulePlanner:
    name = "rules"

    def next(self, state: dict, env: PlanEnv) -> PlanStep:
        cluster, log = state["cluster"], _Ledger(state.get("evidence", []))
        n = len(state.get("evidence", []))
        step = self._device(cluster, log, env) if cluster["scope"] == "device" else self._test(cluster, log, env)
        for i, call in enumerate(step.tool_calls):
            call.setdefault("id", f"rule-{n + i + 1}")
        return step

    @staticmethod
    def _call(name: str, rationale: str, **args) -> PlanStep:
        return PlanStep(tool_calls=[{"name": name, "args": args, "rationale": rationale}], note=rationale)

    @staticmethod
    def _verdict(category: str, sub: str, conf: float, summary: str, ids: list[str]) -> PlanStep:
        return PlanStep(verdict={"category": category, "sub_cause": sub, "confidence": conf, "summary": summary,
                                 "evidence_ids": ids}, note=summary)

    def _device(self, c: dict, log: _Ledger, env: PlanEnv) -> PlanStep:
        d = c["device_id"]
        for tool, args in (("health_check", {"device": d}), ("ping", {"device": d}),
                           ("serial_tail", {"device": d, "lines": 40})):
            if not log.find(tool, device=d):
                return self._call(tool, f"device-level symptoms on {d}: collect basic diagnostics", **args)
        health = log.find("health_check", device=d)
        if not health["facts"].get("reachable") and not log.find("power_cycle", device=d):
            return self._call("power_cycle", f"{d} is unreachable: power-cycle to recover", device=d)
        for t in c["tests"][:3]:
            if not log.find("rerun_test", test=t, device=d):
                return self._call("rerun_test", f"verify recovery: rerun '{t}' on {d}", test=t, device=d)
        reruns = [log.find("rerun_test", test=t, device=d) for t in c["tests"][:3]]
        cycled = log.find("power_cycle", device=d)
        cited = log.ids(health, log.find("ping", device=d), log.find("serial_tail", device=d), cycled, *reruns)
        if all(r and r["facts"].get("passed") for r in reruns):
            ping, serial = log.facts("ping", device=d), log.facts("serial_tail", device=d)
            if cycled:
                sub, conf = "device_hang", 0.8
            elif (ping.get("loss_pct") or 0) > 0 or serial.get("wifi_drops"):
                sub, conf = "network", 0.75
            else:
                sub, conf = "transient", 0.6
            return self._verdict("infra_fault", sub, conf,
                                 f"{d}: device-level failures ({sub}); the failed tests pass on rerun"
                                 + (" after a power-cycle." if cycled else "."), cited)
        return self._verdict("inconclusive", "", 0.3,
                             f"{d}: failures did not clear after recovery steps; needs a human.", cited)

    def _test(self, c: dict, log: _Ledger, env: PlanEnv) -> PlanStep:
        t, devices = c["test"], c["devices"]
        base, cand = env.base_build, env.candidate_build
        if not log.find("test_history", test=t):
            return self._call("test_history", f"is '{t}' already flaky on the base build?", test=t)
        if not log.find("results_by_build", test=t):
            return self._call("results_by_build", f"does '{t}' fail on one build only?", test=t)
        hist_e, rb_e = log.find("test_history", test=t), log.find("results_by_build", test=t)
        hist, rb = hist_e["facts"], rb_e["facts"]
        rate, runs = hist.get("base_pass_rate"), hist.get("base_runs") or 0
        tags = get_test(t).tags

        # 1. Known-intermittent test: confirm with one rerun, then quarantine.
        if runs >= 3 and rate is not None and 0.05 < rate < 0.98:
            d0 = devices[0]
            if not log.find("rerun_test", test=t, device=d0):
                return self._call("rerun_test", f"confirm '{t}' is intermittent", test=t, device=d0)
            if not log.find("quarantine_test", test=t):
                return self._call("quarantine_test", "intermittent on the base build", test=t,
                                  reason=f"Intermittent on {base}: {rate:.0%} pass rate over {runs} earlier runs")
            return self._verdict("flaky_test", "timing" if "timing" in tags else "intermittent", 0.75,
                                 f"'{t}' is intermittent on {base} ({rate:.0%} pass rate over {runs} runs).",
                                 log.ids(hist_e, log.find("rerun_test", test=t, device=d0)))

        # 2. Config tests: compare provisioning with the lab profile.
        if "config" in tags:
            for d in devices:
                if not log.find("get_device_config", device=d):
                    return self._call("get_device_config", f"check {d}'s provisioning", device=d)
            drifted = [d for d in devices if log.facts("get_device_config", device=d).get("mismatches")]
            if drifted:
                for d in drifted:
                    if not log.find("restore_config", device=d):
                        return self._call("restore_config", f"{d} config differs from its lab profile", device=d)
                for d in drifted:
                    if not log.find("rerun_test", test=t, device=d):
                        return self._call("rerun_test", f"verify '{t}' after re-provisioning", test=t, device=d)
                return self._verdict("config_fault", "provisioning_drift", 0.8,
                                     f"{', '.join(drifted)}: provisioned config differs from the lab profile.",
                                     log.ids(*[log.find("get_device_config", device=d) for d in drifted],
                                             *[log.find("rerun_test", test=t, device=d) for d in drifted]))

        # 3. Fails on the candidate build only: bisect, then file.
        if rb.get("fails_on_candidate", 0) > 0 and rb.get("fails_on_base", 0) == 0 and rb.get("base_total", 0) > 0:
            # bisect on the healthiest failing canary; a clean base history allows a fail-on-any criterion
            dev = min(rb["by_build"][cand]["devices_failed"], key=lambda d: (env.failures_by_device.get(d, 0), d))
            clean_base = runs >= 3 and rate == 1.0
            bis = log.find("bisect_firmware")
            if not bis:
                return self._call("bisect_firmware", f"'{t}' fails on {cand} only", test=t, device=dev,
                                  good_build=base, bad_build=cand, runs_per_step=3 if clean_base else 2,
                                  fail_if="any" if clean_base else "majority")
            sub = "memory_leak" if "memory" in tags else ""
            if bis.get("ok") and bis["facts"].get("first_bad_sha"):
                f = bis["facts"]
                if not log.find("create_issue"):
                    return self._call(
                        "create_issue", "regression bisected to one commit",
                        title=f"{t} fails since {f['first_bad_sha']} ({cand})"[:120],
                        body=(f"'{t}' fails on {cand} and passes on {base}. Bisect over {f['candidates']} commits "
                              f"points at {f['first_bad_sha']} \"{f['first_bad_message']}\" by {f['first_bad_author']}."),
                        labels=["regression", "firmware"], severity="high", test=t,
                        evidence_ids=log.ids(rb_e, bis))
                return self._verdict("firmware_regression", sub, 0.85,
                                     f"'{t}' regressed in {cand}: first bad commit {f['first_bad_sha']} "
                                     f"(\"{f['first_bad_message']}\").", log.ids(rb_e, bis))
            return self._verdict("inconclusive", sub, 0.4,
                                 f"'{t}' fails on {cand} only, but the bisect did not complete: {bis['summary'][:160]}",
                                 log.ids(rb_e))

        # 4. Fails on the base build too: rule out flakiness, then file a product bug.
        if rb.get("fails_on_base", 0) > 0:
            d0 = devices[0]
            rr = log.find("rerun_test", test=t, device=d0)
            if not rr:
                return self._call("rerun_test", "rule out flakiness before filing", test=t, device=d0)
            if rr["facts"].get("passed"):
                if not log.find("quarantine_test", test=t):
                    return self._call("quarantine_test", "fails in the nightly but passes on rerun", test=t,
                                      reason="Fails in the nightly run but passes when rerun on its own")
                return self._verdict("flaky_test", "intermittent", 0.6,
                                     f"'{t}' failed in the nightly but passed on rerun.", log.ids(rr))
            if not log.find("create_issue"):
                return self._call("create_issue", "reproducible on the base build", title=f"{t} fails on {base}"[:120],
                                  body=f"'{t}' fails on {base} and {cand}, and still fails on rerun.",
                                  labels=["bug"], severity="medium", test=t, evidence_ids=log.ids(rb_e, rr))
            return self._verdict("product_bug", "", 0.75, f"'{t}' fails on the base build too (not a regression).",
                                 log.ids(rb_e, rr))
        return self._verdict("inconclusive", "", 0.3, f"No rule matched for '{t}'.", log.ids(hist_e, rb_e))


class LLMPlanner:
    name = "llm"

    def __init__(self, model, model_name: str = "model", callbacks: list | None = None):
        self.model_name = model_name
        self.callbacks = callbacks or []
        self.bound = model.bind_tools([*tool_schemas(), VERDICT_TOOL])

    def next(self, state: dict, env: PlanEnv) -> PlanStep:
        history = list(state.get("messages", []))
        new: list = []
        if not history:
            prior = state.get("evidence") or None
            new = [SystemMessage(SYSTEM_PROMPT),
                   HumanMessage(render_incident(state["cluster"], env.fleet, env.base_build, env.candidate_build,
                                                prior))]
        try:
            ai: AIMessage = self.bound.invoke(history + new, config={"callbacks": self.callbacks})
        except Exception as e:  # network errors, provider errors, missing packages
            raise ModelUnavailable(f"{type(e).__name__}: {e}") from e
        new.append(ai)
        usage = dict(getattr(ai, "usage_metadata", None) or {})
        calls = list(ai.tool_calls or [])
        if not calls:
            new.append(HumanMessage("Call one of the tools, or submit_verdict if you are done."))
            return PlanStep(messages=new, usage=usage, note="model replied without a tool call")
        verdicts = [c for c in calls if c["name"] == "submit_verdict"]
        if verdicts:
            try:
                v = Verdict.model_validate(verdicts[0]["args"])
            except ValidationError as e:
                new += [ToolMessage(f"Invalid verdict: {e.errors()[:3]}. Fix it and call submit_verdict again.",
                                    tool_call_id=c["id"]) for c in calls]
                return PlanStep(messages=new, usage=usage, note="invalid verdict")
            return PlanStep(verdict=v.model_dump(), messages=new, usage=usage, note=v.summary)
        text = ai.content if isinstance(ai.content, str) else json.dumps(ai.content)[:300]
        return PlanStep(
            tool_calls=[{"id": c["id"], "name": c["name"], "args": c.get("args") or {}, "rationale": text[:300]}
                        for c in calls],
            messages=new, usage=usage, note=text[:300])
