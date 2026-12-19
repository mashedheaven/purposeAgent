import pytest

from labpilot.demo import CANDIDATE, CULPRIT_SHA
from labpilot.policy.actions import ACTIONS, BisectArgs, FlashArgs, QuarantineArgs
from labpilot.policy.gate import PolicyConfig, PolicyGate
from labpilot.tools.services import CallContext, LabTools, execute
from labpilot.triage.grounding import check_grounding


def gate(lab, **cfg):
    return PolicyGate(lab, PolicyConfig(**cfg))


def test_gate_allowlist_schema_and_registry(demo):
    store, lab, run = demo
    g = gate(lab)
    kw = {"incident_id": "inc-1", "run_id": run, "history": []}
    d = g.evaluate("run_shell", {"cmd": "rm -rf /"}, **kw)
    assert (d.kind, d.code, d.security) == ("deny", "unknown_action", True)
    d = g.evaluate("health_check", {"device": "device-03", "sudo": True}, **kw)
    assert (d.kind, d.code) == ("deny", "invalid_args")
    d = g.evaluate("health_check", {"device": "device-99"}, **kw)
    assert d.code == "unknown_device"
    d = g.evaluate("flash_build", {"device": "device-03", "build_id": "fw-9.9.9-hotfix"}, **kw)
    assert (d.kind, d.code, d.security) == ("deny", "not_in_registry", True)
    d = g.evaluate("quarantine_test", {"test": "No Such Test", "reason": "x"}, **kw)
    assert d.code == "unknown_test"
    assert g.evaluate("health_check", {"device": "device-03"}, **kw).kind == "allow"
    assert g.evaluate("power_cycle", {"device": "device-03"}, **kw).kind == "allow"
    for name in ("quarantine_test", "restore_config", "flash_build", "bisect_firmware", "create_issue"):
        assert ACTIONS[name].needs_approval
    d = g.evaluate("flash_build", {"device": "device-03", "build_id": "fw-1.4.0-rc2"}, **kw)
    assert (d.kind, d.tier) == ("needs_approval", 2)


def test_gate_budgets_loops_and_circuit_breaker(demo):
    store, lab, run = demo
    g = gate(lab, max_tier1_per_incident=2)
    done = [{"action": "rerun_test", "args": {"test": "Print Single Page", "device": f"device-0{i}"}, "tier": 1,
             "status": "executed"} for i in (1, 2)]
    d = g.evaluate("rerun_test", {"test": "Print Single Page", "device": "device-04"}, incident_id="i", run_id=run,
                   history=done)
    assert d.code == "budget"
    same = [{"action": "ping", "args": {"device": "device-01"}, "tier": 0, "status": "executed"}] * 2
    assert gate(lab).evaluate("ping", {"device": "device-01"}, incident_id="i", run_id=run, history=same).code == "repeated"
    store.set_device_state("device-05", circuit="open")
    d = gate(lab).evaluate("power_cycle", {"device": "device-05"}, incident_id="i", run_id=run, history=[])
    assert d.code == "circuit_open"
    assert gate(lab).evaluate("health_check", {"device": "device-05"}, incident_id="i", run_id=run,
                              history=[]).kind == "allow"  # reads still work on a fenced device


def test_tier2_actions_need_a_matching_unused_approval(demo):
    store, lab, run = demo
    tools, ctx = LabTools(lab), CallContext(run, "inc-1")
    args = {"test": "Scan Completes Within Timeout", "reason": "flaky"}
    assert "requires an approval_id" in execute(tools, "quarantine_test", args, ctx).summary
    apr = store.ensure_approval("apr-1", incident_id="inc-1", run_id=run, action="quarantine_test",
                                args=QuarantineArgs(**args).model_dump(mode="json"), tier=2, rationale="", evidence=[])
    assert "pending" in execute(tools, "quarantine_test", args, ctx, apr["id"]).summary
    store.decide_approval("apr-1", True, "gogul")
    other = {"test": "Print Single Page", "reason": "flaky"}
    assert "different action or arguments" in execute(tools, "quarantine_test", other, ctx, "apr-1").summary
    assert execute(tools, "quarantine_test", args, ctx, "apr-1").ok
    assert "already used" in execute(tools, "quarantine_test", args, ctx, "apr-1").summary
    assert store.quarantined_tests() == {"Scan Completes Within Timeout"}


def _approve(store, run, name, model):
    store.ensure_approval(f"apr-{name}", incident_id="inc-1", run_id=run, action=name,
                          args=model.model_dump(mode="json"), tier=2, rationale="", evidence=[])
    store.decide_approval(f"apr-{name}", True, "gogul")
    return f"apr-{name}"


def test_flash_refuses_builds_outside_the_registry_even_with_approval(demo):
    store, lab, run = demo
    a = FlashArgs(device="device-01", build_id="fw-9.9.9-hotfix")
    res = execute(LabTools(lab), "flash_build", a.model_dump(), CallContext(run), _approve(store, run, "flash_build", a))
    assert not res.ok and "not in the firmware registry" in res.summary
    assert lab.current_build("device-01") == "fw-1.4.0-rc2"


def test_bisect_finds_the_planted_commit_and_restores_the_device(demo):
    store, lab, run = demo
    a = BisectArgs(test="Supplies Levels Are Valid", device="device-08", good_build="fw-1.4.0-rc2", bad_build=CANDIDATE)
    res = execute(LabTools(lab), "bisect_firmware", a.model_dump(), CallContext(run, "inc-1"),
                  _approve(store, run, "bisect_firmware", a))
    assert res.ok, res.summary
    assert res.facts["first_bad_sha"] == CULPRIT_SHA and res.facts["steps"] == 4
    assert lab.current_build("device-08") == CANDIDATE
    assert store.device_state("device-08")["locked_by"] is None


def test_bisect_aborts_on_an_unhealthy_device(demo):
    store, lab, run = demo
    lab.sim_devices["device-08"].set_faults(packet_loss=1.0)
    a = BisectArgs(test="Supplies Levels Are Valid", device="device-08", good_build="fw-1.4.0-rc2", bad_build=CANDIDATE)
    res = execute(LabTools(lab), "bisect_firmware", a.model_dump(), CallContext(run, "inc-1"),
                  _approve(store, run, "bisect_firmware", a))
    assert not res.ok and "device-level error" in res.summary
    assert store.device_state("device-08")["locked_by"] is None


def test_bisect_refuses_a_failure_that_does_not_reproduce(demo):
    store, lab, run = demo
    a = BisectArgs(test="Print Single Page", device="device-08", good_build="fw-1.4.0-rc2", bad_build=CANDIDATE)
    res = execute(LabTools(lab), "bisect_firmware", a.model_dump(), CallContext(run, "inc-1"),
                  _approve(store, run, "bisect_firmware", a))
    assert not res.ok and "does not reproduce" in res.summary


@pytest.mark.parametrize("category,tool,facts,grounded", [
    ("infra_fault", "health_check", {"reachable": False, "error_kind": "timeout", "device": "d"}, True),
    ("infra_fault", "health_check", {"reachable": True, "device": "d"}, False),
    ("flaky_test", "test_history", {"base_pass_rate": 0.8, "base_runs": 45}, True),
    ("firmware_regression", "results_by_build",
     {"fails_on_candidate": 2, "fails_on_base": 0, "base_total": 7}, True),
    ("firmware_regression", "results_by_build",
     {"fails_on_candidate": 2, "fails_on_base": 3, "base_total": 7}, False),
    ("product_bug", "rerun_test", {"passed": True, "device": "d"}, False),
    ("config_fault", "get_device_config", {"mismatches": {"region": {}}, "device": "d"}, True),
])
def test_grounding(category, tool, facts, grounded):
    evidence = [{"id": "E1", "tool": tool, "args": {}, "ok": True, "summary": "", "facts": facts}]
    assert check_grounding({"category": category, "evidence_ids": ["E1"]}, evidence)["grounded"] is grounded


def test_grounding_rejects_uncited_or_unknown_evidence():
    evidence = [{"id": "E1", "tool": "health_check", "args": {}, "ok": True, "summary": "",
                 "facts": {"reachable": False}}]
    assert not check_grounding({"category": "infra_fault", "evidence_ids": []}, evidence)["grounded"]
    assert not check_grounding({"category": "infra_fault", "evidence_ids": ["E1", "E9"]}, evidence)["grounded"]
