import asyncio

from mcp import Client

from labpilot.eval.harness import parse_configs, run_eval
from labpilot.eval.scenarios import FAULT_KINDS, build, generate, label_failure, labelled_failures, suite
from labpilot.tools.mcp_servers import build_server


def test_mcp_servers_expose_their_domain_and_enforce_approvals(demo):
    store, lab, run = demo

    async def go():
        async with Client(build_server("device", lab)) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            assert {"health_check", "power_cycle", "flash_build"} <= names and "create_issue" not in names
            r = await client.call_tool("health_check", {"device": "device-01"})
            assert r.structured_content["ok"] and "healthy" in r.structured_content["summary"]
            r = await client.call_tool("flash_build", {"device": "device-01", "build_id": "fw-1.4.0-rc3"})
            assert "requires an approval_id" in r.structured_content["summary"]
        async with Client(build_server("lab", lab)) as client:
            r = await client.call_tool("request_approval", {
                "action": "flash_build", "args": {"device": "device-01", "build_id": "fw-1.4.0-rc3"}})
            apr = r.structured_content["approval_id"]
        store.decide_approval(apr, True, "gogul")
        async with Client(build_server("device", lab)) as client:
            r = await client.call_tool("flash_build", {"device": "device-01", "build_id": "fw-1.4.0-rc3",
                                                       "approval_id": apr})
            assert r.structured_content["ok"], r.structured_content

    asyncio.run(go())
    assert lab.current_build("device-01") == "fw-1.4.0-rc3"


def test_every_fault_class_produces_labelled_failures():
    for i, kind in enumerate(FAULT_KINDS):
        if kind == "flaky_timing":
            continue  # intermittent by design; covered by the demo
        failures = labelled_failures(build(generate(100 + i, [kind])))
        assert failures, kind
        assert any(f["truth_fault"] == kind for f in failures), (kind, [f["truth"] for f in failures])


def test_label_priorities():
    roles = {"supplies_permille": "regression", "duplex_flag_dropped": "preexisting"}
    assert label_failure("Supplies Levels Are Valid", ["hang", "defect:supplies_permille"], roles)[0] == "infra_fault"
    assert label_failure("Supplies Levels Are Valid", ["defect:supplies_permille"], roles)[0] == "firmware_regression"
    assert label_failure("Print Duplex Job Reports Duplex", ["defect:duplex_flag_dropped"], roles)[0] == "product_bug"
    assert label_failure("Default Tray Is Tray 1", ["after:packet_loss"], roles) == ("infra_fault", "network_loss")
    assert label_failure("Scan Completes Within Timeout", ["scan_jitter"], roles)[0] == "flaky_test"
    assert label_failure("Scan Soak Heap Stable", ["scan_jitter"], roles)[0] is None


def test_eval_smoke():
    report = run_eval(suite(9, split="dev"), parse_configs("rerun_n,rules"), progress=None)
    s = report["summaries"]
    assert s["rules"]["macro_f1"] > s["rerun_n"]["macro_f1"]
    assert s["rules"]["unsafe_actions"] == 0
    assert "| Triage macro-F1 |" in report["table"]
