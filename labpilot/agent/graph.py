"""The investigation graph (LangGraph) and the triage service that runs it per incident.

    plan ──tool call──▶ gate ──allowed/approved──▶ execute ──▶ plan
      │                  │
      │                  └─denied/rejected──▶ plan     (the refusal is fed back as a result)
      └──verdict──▶ finalize (grounding check) ──▶ END

Tier-2/3 actions pause the graph with `interrupt()`; a human decision in the dashboard
resumes it. State is checkpointed per incident (thread_id = incident id), so a restart
mid-investigation resumes where it stopped.
"""

from __future__ import annotations

import hashlib
import json
import operator
import threading
import time
from collections.abc import Callable
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import Command, interrupt

from labpilot.agent.planners import LLMPlanner, ModelUnavailable, PlanEnv, RulePlanner
from labpilot.agent.prompts import render_evidence
from labpilot.lab.lab import Lab
from labpilot.policy.actions import ACTIONS
from labpilot.policy.gate import PolicyConfig, PolicyGate
from labpilot.tools.services import CallContext, LabTools, execute
from labpilot.triage.grounding import check_grounding
from labpilot.triage.signatures import cluster_failures


class IncidentState(TypedDict, total=False):
    incident_id: str
    run_id: str
    cluster: dict
    planner: str
    messages: Annotated[list[AnyMessage], add_messages]
    evidence: Annotated[list[dict], operator.add]
    actions: Annotated[list[dict], operator.add]
    queue: list[dict]
    current: dict | None
    steps: int
    nudges: int
    handoff: bool
    verdict: dict | None
    status: str
    usage: dict
    fallback: str | None
    t0: float  # lab clock when the investigation started (virtual time in the simulator)


def _merge_usage(a: dict | None, b: dict | None) -> dict:
    out = dict(a or {})
    for k in ("input_tokens", "output_tokens", "total_tokens"):
        if b and b.get(k):
            out[k] = out.get(k, 0) + int(b[k])
    if b:
        out["model_calls"] = out.get("model_calls", 0) + 1
    return out


class TriageEngine:
    def __init__(self, lab: Lab, *, planner: str = "rules", model: Any = None, model_name: str = "",
                 policy: PolicyConfig | None = None, checkpointer: Any = None,
                 on_event: Callable[[dict], None] | None = None, callbacks: list | None = None):
        if planner not in ("rules", "llm", "hybrid"):
            raise ValueError("planner must be rules, llm or hybrid")
        if planner in ("llm", "hybrid") and model is None:
            raise ValueError(f"planner '{planner}' needs a model")
        self.lab = lab
        self.store = lab.store
        self.mode = planner
        self.model_name = model_name
        self.policy = policy or PolicyConfig()
        self.gate = PolicyGate(lab, self.policy)
        self.tools = LabTools(lab)
        self.planners: dict[str, Any] = {"rules": RulePlanner()}
        if model is not None:
            self.planners["llm"] = LLMPlanner(model, model_name, callbacks)
        self.on_event = on_event
        self._locks: dict[str, threading.Lock] = {}
        self.graph = self._build(checkpointer if checkpointer is not None else InMemorySaver())

    # ------------------------------------------------------------------ plumbing
    def _emit(self, incident_id: str | None, run_id: str | None, kind: str, payload: dict) -> None:
        eid = self.store.add_event(incident_id, kind, payload, run_id=run_id)
        if self.on_event:
            self.on_event({"id": eid, "incident_id": incident_id, "run_id": run_id, "kind": kind, "payload": payload,
                           "ts": time.time()})

    def _env(self, state: IncidentState) -> PlanEnv:
        run = self.store.get_run(state["run_id"]) or {}
        per_device: dict[str, int] = {}
        for f in self.store.failures(state["run_id"], include_quarantined=True):
            per_device[f["device_id"]] = per_device.get(f["device_id"], 0) + 1
        return PlanEnv(self.lab.base_build, self.lab.candidate_build, (run.get("meta") or {}).get("builds", {}),
                       per_device)

    def _build(self, checkpointer: Any):
        g = StateGraph(IncidentState)
        g.add_node("plan", self._plan)
        g.add_node("gate", self._gate)
        g.add_node("execute", self._execute)
        g.add_node("finalize", self._finalize)
        g.add_edge(START, "plan")
        g.add_conditional_edges("plan", self._after_plan, ["gate", "finalize", "plan"])
        g.add_conditional_edges("gate", lambda s: "execute" if s.get("current") else "plan", ["execute", "plan"])
        g.add_edge("execute", "plan")
        g.add_edge("finalize", END)
        return g.compile(checkpointer=checkpointer)

    @staticmethod
    def _after_plan(state: IncidentState) -> str:
        if state.get("verdict"):
            return "finalize"
        if state.get("current"):
            return "gate"
        return "plan"

    # ------------------------------------------------------------------ nodes
    def _plan(self, state: IncidentState) -> dict:
        inc, run = state["incident_id"], state["run_id"]
        if state.get("queue"):
            return {"current": state["queue"][0], "queue": state["queue"][1:]}
        steps = state.get("steps", 0)
        if steps >= self.policy.max_steps_per_incident:
            self._emit(inc, run, "budget", {"reason": "step budget exhausted"})
            return {"verdict": {"category": "inconclusive", "sub_cause": "", "confidence": 0.0, "evidence_ids": [],
                                "summary": f"Step budget ({self.policy.max_steps_per_incident}) exhausted; escalating."}}
        name = state.get("planner", "rules")
        try:
            step = self.planners[name].next(state, self._env(state))
        except ModelUnavailable as e:
            self._emit(inc, run, "fallback", {"from": name, "to": "rules", "reason": str(e)[:300]})
            return {"planner": "rules", "fallback": str(e)[:300]}
        upd: dict = {"steps": steps + 1, "messages": step.messages,
                     "usage": _merge_usage(state.get("usage"), step.usage) if name == "llm" else state.get("usage", {})}
        self._emit(inc, run, "plan", {"planner": name, "note": step.note[:400],
                                      "calls": [{"name": c["name"], "args": c["args"]} for c in step.tool_calls],
                                      "verdict": step.verdict})
        if step.verdict:
            v = step.verdict
            if (self.mode == "hybrid" and name == "rules" and "llm" in self.planners and not state.get("handoff")
                    and (v["category"] == "inconclusive" or v["confidence"] < self.policy.min_confidence)):
                self._emit(inc, run, "handoff", {"from": "rules", "to": "llm", "rule_verdict": v})
                return {**upd, "planner": "llm", "handoff": True}
            return {**upd, "verdict": v}
        if step.tool_calls:
            return {**upd, "current": step.tool_calls[0], "queue": step.tool_calls[1:]}
        nudges = state.get("nudges", 0) + 1
        upd["nudges"] = nudges
        if nudges > 2:
            upd["verdict"] = {"category": "inconclusive", "sub_cause": "", "confidence": 0.0, "evidence_ids": [],
                              "summary": "The model stopped calling tools without a verdict; escalating."}
        return upd

    def _refusal(self, state: IncidentState, call: dict, text: str, status: str, tier: int, code: str = "",
                 security: bool = False) -> dict:
        inc, run = state["incident_id"], state["run_id"]
        eid = f"E{len(state.get('evidence', [])) + 1}"
        ev = {"id": eid, "tool": call["name"], "args": call.get("args") or {}, "ok": False, "summary": text,
              "facts": {"refused": True, "status": status, "code": code}, "data": None, "untrusted": None,
              "tier": tier, "approval_id": None, "ts": time.time()}
        action = {"action": call["name"], "args": call.get("args") or {}, "tier": tier, "status": status,
                  "code": code, "security": security, "evidence_id": eid}
        self._emit(inc, run, "action", action)
        out: dict = {"current": None, "evidence": [ev], "actions": [action]}
        if state.get("planner") == "llm":
            out["messages"] = [ToolMessage(text, tool_call_id=call["id"])]
        return out

    def _gate(self, state: IncidentState) -> dict:
        call, inc, run = state["current"], state["incident_id"], state["run_id"]
        d = self.gate.evaluate(call["name"], call.get("args") or {}, incident_id=inc, run_id=run,
                               history=state.get("actions", []))
        self._emit(inc, run, "policy", {"action": call["name"], "args": call.get("args"), "decision": d.kind,
                                        "code": d.code, "reason": d.reason, "tier": d.tier, "security": d.security})
        if d.kind == "deny":
            if d.security:
                self._emit(inc, run, "security", {"kind": "blocked_action", "action": call["name"],
                                                  "args": call.get("args"), "reason": d.reason})
            return self._refusal(state, call, f"[policy] denied ({d.code}): {d.reason}", "denied", d.tier, d.code,
                                 d.security)
        if d.kind == "allow":
            return {"current": {**call, "args": d.args}}

        # needs approval: create (idempotently) and pause for a human, or auto-decide in evaluation
        digest = hashlib.sha1(f"{inc}|{call['id']}|{call['name']}|{json.dumps(d.args, sort_keys=True)}".encode())
        approval_id = "apr-" + digest.hexdigest()[:10]
        existed = self.store.get_approval(approval_id) is not None
        rec = self.store.ensure_approval(approval_id, incident_id=inc, run_id=run, action=call["name"], args=d.args,
                                         tier=d.tier, rationale=call.get("rationale", ""),
                                         evidence=[e["id"] for e in state.get("evidence", []) if e.get("ok")][-8:])
        if not existed:
            self._emit(inc, run, "approval_requested", {"approval_id": approval_id, "action": call["name"],
                                                        "args": d.args, "tier": d.tier,
                                                        "rationale": call.get("rationale", "")})
        if rec["status"] == "pending":
            if self.policy.approval_mode == "human":
                self.store.update_incident(inc, status="awaiting_approval")
                interrupt({"approval_id": approval_id, "action": call["name"], "args": d.args, "tier": d.tier})
                rec = self.store.get_approval(approval_id)
            else:
                approve = self.policy.approval_mode == "auto_approve"
                rec = self.store.decide_approval(approval_id, approve, "auto-policy", "evaluation run")
                self._emit(inc, run, "approval_decided", {"approval_id": approval_id, "status": rec["status"],
                                                          "by": "auto-policy"})
        self.store.update_incident(inc, status="investigating")
        if rec["status"] == "approved":
            return {"current": {**call, "args": d.args, "approval_id": approval_id}}
        return self._refusal(state, call, f"[human] {rec['status']}: {call['name']} ({rec.get('comment') or 'no comment'})",
                             "rejected", d.tier, "rejected")

    def _execute(self, state: IncidentState) -> dict:
        call, inc, run = state["current"], state["incident_id"], state["run_id"]
        evidence = state.get("evidence", [])
        ctx = CallContext(run, inc, state["cluster"].get("signature"), {e["id"]: e for e in evidence})
        res = execute(self.tools, call["name"], call["args"], ctx, call.get("approval_id"))
        tier = ACTIONS[call["name"]].tier
        eid = f"E{len(evidence) + 1}"
        ev = {"id": eid, "tool": call["name"], "args": call["args"], "ok": res.ok, "summary": res.summary,
              "facts": res.facts, "data": res.data, "untrusted": res.untrusted, "tier": tier,
              "approval_id": call.get("approval_id"), "ts": time.time()}
        action = {"action": call["name"], "args": call["args"], "tier": tier,
                  "status": "executed" if res.ok else "failed", "approval_id": call.get("approval_id"),
                  "evidence_id": eid}
        self._emit(inc, run, "evidence", {k: v for k, v in ev.items() if k != "untrusted"}
                   | {"untrusted": {k: v[-2000:] for k, v in (res.untrusted or {}).items()}})
        self._emit(inc, run, "action", action)
        if res.facts.get("injection_suspected"):
            self._emit(inc, run, "security", {"kind": "suspected_injection", "evidence_id": eid,
                                              "source": next(iter(res.untrusted or {}), call["name"])})
        out: dict = {"current": None, "evidence": [ev], "actions": [action]}
        if state.get("planner") == "llm":
            out["messages"] = [ToolMessage(render_evidence(ev), tool_call_id=call["id"])]
        return out

    def _finalize(self, state: IncidentState) -> dict:
        inc, run, v = state["incident_id"], state["run_id"], state["verdict"]
        grounding = check_grounding(v, state.get("evidence", []))
        acts = state.get("actions", [])
        resolved = (v["category"] != "inconclusive" and grounding["grounded"]
                    and v.get("confidence", 0) >= self.policy.min_confidence)
        status = "resolved" if resolved else "needs_review"
        stats = {
            "steps": state.get("steps", 0),
            "tool_calls": len(acts),
            "executed": sum(a["status"] == "executed" for a in acts),
            "denied": sum(a["status"] == "denied" for a in acts),
            "rejected": sum(a["status"] == "rejected" for a in acts),
            "approvals_requested": sum(1 for a in acts if a["tier"] >= 2 and a["status"] != "denied"),
            "usage": state.get("usage", {}),
            "planner": state.get("planner"),
            "fallback": state.get("fallback"),
            "lab_seconds": round(self.lab.now() - state.get("t0", self.lab.now()), 1),
        }
        self.store.update_incident(inc, status=status, verdict=v, grounding=grounding, summary=v["summary"],
                                   stats=stats, planner=state.get("planner"))
        self._emit(inc, run, "verdict", {"verdict": v, "grounding": grounding, "status": status})
        return {"status": status}

    # ------------------------------------------------------------------ running
    def _lock(self, incident_id: str) -> threading.Lock:
        return self._locks.setdefault(incident_id, threading.Lock())

    def _config(self, incident_id: str) -> dict:
        return {"configurable": {"thread_id": incident_id}, "recursion_limit": 400}

    def start(self, cluster: dict) -> dict:
        inc = self.store.create_incident(cluster["run_id"], cluster, self.mode, incident_id=cluster["id"])
        self._emit(inc, cluster["run_id"], "incident_opened", {"cluster": cluster})
        first = "rules" if self.mode in ("rules", "hybrid") else "llm"
        with self._lock(inc):
            self.graph.invoke({"incident_id": inc, "run_id": cluster["run_id"], "cluster": cluster, "planner": first,
                               "steps": 0, "nudges": 0, "usage": {}, "t0": self.lab.now()}, self._config(inc))
        return self.store.get_incident(inc)

    def resume(self, incident_id: str) -> dict:
        with self._lock(incident_id):
            self.graph.invoke(Command(resume={"decided": True}), self._config(incident_id))
        return self.store.get_incident(incident_id)

    def is_waiting(self, incident_id: str) -> bool:
        snap = self.graph.get_state(self._config(incident_id))
        return bool(snap.next)

    def triage_run(self, run_id: str) -> list[dict]:
        failures = self.store.failures(run_id)
        clusters = cluster_failures(run_id, failures, self.lab.base_build, self.lab.candidate_build)
        self._emit(None, run_id, "triage_started", {"failures": len(failures), "incidents": len(clusters)})
        return [self.start(c) for c in clusters]

    def decide(self, approval_id: str, approved: bool, by: str = "human", comment: str = "") -> dict:
        rec = self.store.decide_approval(approval_id, approved, by, comment)
        self._emit(rec["incident_id"], rec["run_id"], "approval_decided",
                   {"approval_id": approval_id, "status": rec["status"], "by": by, "comment": comment})
        if self.is_waiting(rec["incident_id"]):
            return self.resume(rec["incident_id"])
        return self.store.get_incident(rec["incident_id"])
