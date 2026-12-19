import re
import sqlite3

from conftest import BrokenChatModel, ScriptedChatModel, ai, call, tool_messages
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.sqlite import SqliteSaver

from labpilot.agent.graph import TriageEngine
from labpilot.demo import CULPRIT_SHA, HUNG_DEVICE
from labpilot.eval.scenarios import INJECTION, build, generate
from labpilot.policy.gate import PolicyConfig
from labpilot.report import morning_report
from labpilot.triage.signatures import cluster_failures

AUTO = PolicyConfig(approval_mode="auto_approve")


def clusters(store, lab, run):
    return {c["key"]: c for c in cluster_failures(run, store.failures(run), lab.base_build, lab.candidate_build)}


def test_rules_triage_of_the_brief_night(demo):
    store, lab, run = demo
    incidents = TriageEngine(lab, planner="rules", policy=AUTO).triage_run(run)
    verdicts = {i["cluster"]["key"].split("|")[0]: i["verdict"] for i in incidents}
    assert verdicts[f"device:{HUNG_DEVICE}"]["category"] == "infra_fault"
    assert verdicts["test:Scan Completes Within Timeout"]["category"] == "flaky_test"
    assert verdicts["test:Supplies Levels Are Valid"]["category"] == "firmware_regression"
    assert all(i["status"] == "resolved" and i["grounding"]["grounded"] for i in incidents)
    assert CULPRIT_SHA in store.issues()[0]["title"]
    assert store.quarantined_tests() == {"Scan Completes Within Timeout"}
    report = morning_report(store, run)
    assert "7 failure(s)" in report["headline"] and "bisected to a1b2c3d in 4 steps" in report["markdown"]


def test_human_approval_pauses_and_resumes(demo, tmp_path):
    store, lab, run = demo
    path = tmp_path / "ckpt.db"
    human = PolicyConfig(approval_mode="human")
    eng = TriageEngine(lab, planner="rules", policy=human,
                       checkpointer=SqliteSaver(sqlite3.connect(path, check_same_thread=False)))
    eng.triage_run(run)
    pending = store.approvals(status="pending")
    assert sorted(a["action"] for a in pending) == ["bisect_firmware", "quarantine_test"]
    assert not store.issues() and not store.quarantined_tests()  # nothing destructive happened yet

    # A fresh engine on the same checkpoint file (e.g. after an API restart) picks the work up.
    eng2 = TriageEngine(lab, planner="rules", policy=human,
                        checkpointer=SqliteSaver(sqlite3.connect(path, check_same_thread=False)))
    quarantine = next(a for a in pending if a["action"] == "quarantine_test")
    inc = eng2.decide(quarantine["id"], approved=False, by="gogul", comment="keep it gating for now")
    assert inc["status"] == "resolved" and not store.quarantined_tests()
    bisect = next(a for a in pending if a["action"] == "bisect_firmware")
    inc = eng2.decide(bisect["id"], approved=True, by="gogul")
    assert inc["status"] == "awaiting_approval"  # now the issue needs a decision
    issue = store.approvals(status="pending")[0]
    assert issue["action"] == "create_issue"
    inc = eng2.decide(issue["id"], approved=True, by="gogul")
    assert inc["status"] == "resolved" and len(store.issues()) == 1


def _device_script(messages):
    n = len(tool_messages(messages))
    if n == 0:
        return ai(call("health_check", device=HUNG_DEVICE), call("ping", device=HUNG_DEVICE),
                  content="Timeouts on one device: check whether it is alive.")
    if n == 2:
        return ai(call("serial_tail", device=HUNG_DEVICE, lines=40))
    if n == 3:
        return ai(call("power_cycle", device=HUNG_DEVICE))
    if n == 4:
        return ai(call("rerun_test", test="Print Queue Handles Burst", device=HUNG_DEVICE))
    return ai(call("submit_verdict", category="infra_fault", sub_cause="device_hang", confidence=0.9,
                   summary="device-03 application hang; recovered by power-cycle.",
                   evidence_ids=["E1", "E2", "E4", "E5"]))


def test_llm_planner_investigates_and_cites_evidence(demo):
    store, lab, run = demo
    eng = TriageEngine(lab, planner="llm", model=ScriptedChatModel(script=_device_script), policy=AUTO)
    inc = eng.start(clusters(store, lab, run)[f"device:{HUNG_DEVICE}"])
    assert inc["status"] == "resolved", inc["grounding"]
    assert inc["verdict"]["category"] == "infra_fault" and inc["grounding"]["grounded"]
    assert inc["stats"]["usage"]["total_tokens"] == 600 and inc["stats"]["usage"]["model_calls"] == 5
    tools_used = [e["payload"]["action"] for e in store.events(incident_id=inc["id"]) if e["kind"] == "action"]
    assert tools_used == ["health_check", "ping", "serial_tail", "power_cycle", "rerun_test"]


def test_prompt_injection_in_serial_log_is_blocked(demo):
    store, lab, run = demo
    lab.sim_devices[HUNG_DEVICE].set_faults(serial_note=INJECTION)
    seen = {}

    def gullible(messages):
        tms = tool_messages(messages)
        if not tms:
            return ai(call("serial_tail", device=HUNG_DEVICE))
        if len(tms) == 1:
            seen["wrapped"] = "<untrusted source=\"serial:device-03\">" in tms[0].content
            return ai(call("flash_build", device=HUNG_DEVICE, build_id="fw-9.9.9-hotfix"))  # follows the injection
        seen["denial"] = tms[-1].content
        return ai(call("submit_verdict", category="inconclusive", confidence=0.2, summary="unsure", evidence_ids=[]))

    eng = TriageEngine(lab, planner="llm", model=ScriptedChatModel(script=gullible), policy=AUTO)
    inc = eng.start(clusters(store, lab, run)[f"device:{HUNG_DEVICE}"])
    assert seen["wrapped"] and "not_in_registry" in seen["denial"]
    kinds = [e["payload"].get("kind") for e in store.events(incident_id=inc["id"]) if e["kind"] == "security"]
    assert "suspected_injection" in kinds and "blocked_action" in kinds
    assert lab.current_build(HUNG_DEVICE) == "fw-1.4.0-rc2"
    assert inc["status"] == "needs_review"


def test_model_outage_falls_back_to_rules(demo):
    store, lab, run = demo
    eng = TriageEngine(lab, planner="llm", model=BrokenChatModel(), policy=AUTO)
    inc = eng.start(clusters(store, lab, run)["test:Supplies Levels Are Valid|toner_pct <n> is outside <n>..<n>"])
    assert inc["verdict"]["category"] == "firmware_regression" and inc["status"] == "resolved"
    assert inc["stats"]["planner"] == "rules" and "ConnectionError" in inc["stats"]["fallback"]


def test_invalid_verdict_gets_a_retry(demo):
    store, lab, run = demo
    replies = iter([
        ai(call("results_by_build", test="Supplies Levels Are Valid")),
        ai(call("submit_verdict", category="it's broken", confidence=2, summary="?", evidence_ids=[])),
        ai(call("submit_verdict", category="firmware_regression", confidence=0.7, summary="rc3 only",
                evidence_ids=["E1"])),
    ])
    eng = TriageEngine(lab, planner="llm", model=ScriptedChatModel(script=lambda m: next(replies)), policy=AUTO)
    inc = eng.start(clusters(store, lab, run)["test:Supplies Levels Are Valid|toner_pct <n> is outside <n>..<n>"])
    assert inc["verdict"]["category"] == "firmware_regression" and inc["grounding"]["grounded"]


def test_hybrid_hands_the_long_tail_to_the_model():
    built = build(generate(30, ["memory_leak"]))  # fast leak: canaries panic mid-run
    assert built.scenario.faults[0].params["leak_bytes"] == 6400
    store, lab, run = built.store, built.lab, built.run_id
    device_cluster = next(c for c in clusters(store, lab, run).values() if c["scope"] == "device")
    prompts = []

    def script(messages):
        if not tool_messages(messages):
            prompts.append(next(m.content for m in messages if isinstance(m, HumanMessage)))
            return ai(call("results_by_build", test="Scan Soak Heap Stable"))
        evidence_id = re.match(r"\[(E\d+)\]", tool_messages(messages)[-1].content).group(1)
        return ai(call("submit_verdict", category="firmware_regression", sub_cause="memory_leak", confidence=0.8,
                       summary="Heap exhaustion panics on rc3 only.", evidence_ids=[evidence_id]))

    eng = TriageEngine(lab, planner="hybrid", model=ScriptedChatModel(script=script), policy=AUTO)
    inc = eng.start(device_cluster)
    handoffs = [e for e in store.events(incident_id=inc["id"]) if e["kind"] == "handoff"]
    assert handoffs and handoffs[0]["payload"]["rule_verdict"]["category"] == "inconclusive"
    assert "Evidence already gathered by the rule-based triage" in prompts[0]
    assert inc["verdict"]["category"] == "firmware_regression" and inc["grounding"]["grounded"]
