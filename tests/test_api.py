"""Read-only endpoints behind the dashboard's Fleet, Bisect and morning-report timeline views."""

from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from labpilot.api.app import Settings, create_app


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    app = create_app(Settings(mode="sim", data_dir=str(tmp_path_factory.mktemp("data"))))
    with TestClient(app) as c:
        deadline = time.time() + 60
        while not (c.get("/api/health").json()["ready"] and c.get("/api/health").json()["busy"] is None):
            assert time.time() < deadline, "demo setup did not finish"
            time.sleep(0.2)
        yield c


def test_device_detail_has_state_heap_and_serial(client):
    device = client.get("/api/devices").json()[0]["device_id"]
    d = client.get(f"/api/devices/{device}").json()
    assert d["device_id"] == device
    assert {"circuit", "failed_recoveries", "reset_reason", "memory", "serial", "incidents"} <= d.keys()
    assert "lines" in d["serial"] or "error" in d["serial"]
    assert client.get("/api/devices/no-such-device").status_code == 404


def test_device_ping(client):
    device = client.get("/api/devices").json()[0]["device_id"]
    p = client.get(f"/api/devices/{device}/ping").json()
    assert p["device_id"] == device
    assert "transmitted" in p or "error" in p


def test_firmware_commits_cover_the_bisect_range(client):
    state = client.get("/api/state").json()
    commits = client.get("/api/firmware/commits",
                         params={"good": state["base_build"], "bad": state["candidate_build"]}).json()
    assert commits and [c["index"] for c in commits] == sorted(c["index"] for c in commits)
    assert {"sha", "message", "author"} <= commits[0].keys()
    bad = client.get("/api/firmware/commits", params={"good": state["candidate_build"], "bad": state["base_build"]})
    assert bad.status_code == 400


def test_run_timeline_starts_with_the_run(client):
    run_id = client.get("/api/state").json()["latest_run"]
    timeline = client.get(f"/api/runs/{run_id}/timeline").json()
    assert timeline[0]["kind"] == "run_started" and timeline[0]["devices"] > 0
    assert all("payload" not in e for e in timeline)
    assert client.get("/api/runs/no-such-run/timeline").status_code == 404
