import pytest

from labpilot.device.farm import FarmThread
from labpilot.firmware import FirmwareRepo
from labpilot.lab.catalog import TEST_NAMES
from labpilot.lab.lab import HttpLab, SimLab
from labpilot.lab.store import LabStore
from labpilot.triage.signatures import cluster_failures, failure_kind, signature


def sim_lab(n=3, seed=7):
    repo = FirmwareRepo.generate(seed=1)
    repo.plant("supplies_permille", 41)
    lab = SimLab(LabStore(), repo, n, seed=seed)
    lab.set_builds("fw-1.4.0-rc2", "fw-1.4.0-rc3")
    for d in lab.device_ids():
        lab.provision_flash(d, "fw-1.4.0-rc2")
    return lab


def test_clean_night_passes_everywhere():
    lab = sim_lab()
    run = lab.run_tests()
    results = lab.store.results(run)
    assert len(results) == 3 * len(TEST_NAMES)
    assert all(r["status"] == "PASS" for r in results)


def test_faults_produce_labelled_failures():
    lab = sim_lab()
    lab.provision_flash("device-03", "fw-1.4.0-rc3")
    lab.sim_devices["device-02"].set_faults(hang_after_writes=29)
    run = lab.run_tests()
    fails = lab.store.failures(run, include_truth=True)
    by_device = {}
    for f in fails:
        by_device.setdefault(f["device_id"], []).append(f)
    assert [f["test"] for f in by_device["device-02"]] == TEST_NAMES[-3:]
    assert all(f["truth"] == ["hang"] for f in by_device["device-02"])
    assert [f["test"] for f in by_device["device-03"]] == ["Supplies Levels Are Valid"]
    assert by_device["device-03"][0]["truth"] == ["defect:supplies_permille"]
    assert "truth" not in lab.store.failures(run)[0]  # hidden unless asked for


def test_order_dependency_only_in_sequence():
    lab = sim_lab(n=1)
    lab.set_variant({"tray_test_restores": False})
    run = lab.run_tests(tests=["Tray Selection Can Be Changed", "Default Tray Is Tray 1"])
    assert [r["status"] for r in lab.store.results(run)] == ["PASS", "FAIL"]
    alone = lab.run_tests(tests=["Default Tray Is Tray 1"], kind="rerun")
    assert lab.store.results(alone)[0]["status"] == "PASS"


def test_signatures_and_clustering():
    assert signature("toner_pct 724 is outside 0..100") == signature("toner_pct 981 is outside 0..100")
    assert failure_kind("HTTP timeout after 2s on GET /api/x") == "timeout"
    assert failure_kind("Teardown failed:\nHTTP timeout after 2s on PUT /api/settings") == "timeout"
    assert failure_kind("Expected tray 1 but device reports tray 2") == "assertion"
    fails = [
        {"id": 1, "device_id": "d1", "build_id": "b", "test": "A", "message": "HTTP timeout after 2s on GET /api/a"},
        {"id": 2, "device_id": "d1", "build_id": "b", "test": "B", "message": "Connection error on GET /api/b: x"},
        {"id": 3, "device_id": "d2", "build_id": "b", "test": "C", "message": "toner_pct 724 is outside 0..100"},
        {"id": 4, "device_id": "d3", "build_id": "b", "test": "C", "message": "toner_pct 981 is outside 0..100"},
    ]
    clusters = cluster_failures("r", fails)
    assert [(c["scope"], len(c["failures"])) for c in clusters] == [("device", 2), ("test", 2)]
    assert clusters[0]["id"] == cluster_failures("r", fails)[0]["id"]  # stable ids


@pytest.mark.integration
def test_robot_and_catalog_runners_agree_over_http():
    repo = FirmwareRepo.generate(seed=1)
    repo.plant("supplies_permille", 41)
    with FarmThread(n_devices=2, seed=7) as farm:
        outcomes = {}
        for runner in ("robot", "catalog"):
            for d in farm.devices.values():
                d.harness_reset()
            lab = HttpLab(LabStore(), repo, farm.entries(), runner=runner, artifacts_dir="data/test-runs")
            for d in lab.device_ids():
                lab.wait_ready(d)
            lab.provision_flash("device-02", "fw-1.4.0-rc3")
            run = lab.run_tests(tests=["Device Health Endpoint Responds", "Supplies Levels Are Valid",
                                       "Default Tray Is Tray 1"])
            outcomes[runner] = [(r["device_id"], r["test"], r["status"], r["message"].split(" ")[0])
                                for r in lab.store.results(run)]
    assert outcomes["robot"] == outcomes["catalog"]
    assert ("device-02", "Supplies Levels Are Valid", "FAIL", "toner_pct") in outcomes["robot"]
