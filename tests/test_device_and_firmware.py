import pytest

from labpilot.device.sim import SimHTTPError, SimTimeout, SimUnavailable, VirtualClock, VirtualDevice
from labpilot.firmware import FirmwareImage, FirmwareRepo, factory_image


@pytest.fixture
def dev():
    return VirtualDevice("device-01", clock=VirtualClock(), seed=1)


def test_registry_and_commit_ranges():
    repo = FirmwareRepo.generate(seed=3)
    assert len(repo.commits_between("fw-1.4.0-rc2", "fw-1.4.0-rc3")) == 11
    dev_build = repo.dev_build_id(40)
    assert repo.has_build(dev_build) and repo.build(dev_build).index == 40
    assert not repo.has_build("fw-9.9.9-hotfix")
    assert not repo.has_build(f"fw-1.4.0-dev.40+{'0' * 7}")  # right index, wrong sha
    with pytest.raises(ValueError):
        repo.commits_between("fw-1.4.0-rc3", "fw-1.4.0-rc2")


def test_planted_defect_is_active_from_its_commit():
    repo = FirmwareRepo.generate(seed=3)
    commit = repo.plant("supplies_permille", 41, sha="a1b2c3d")
    assert commit.sha == "a1b2c3d" and repo.commit_by_sha("a1b2c3d").index == 41
    assert "supplies_permille" not in repo.image("fw-1.4.0-rc2").defects
    assert "supplies_permille" in repo.image("fw-1.4.0-rc3").defects
    assert "supplies_permille" in repo.image(repo.dev_build_id(41)).defects
    assert "supplies_permille" not in repo.image(repo.dev_build_id(40)).defects


def test_flash_verifies_image_checksum(dev):
    good = FirmwareRepo.generate(seed=1).image("fw-1.4.0-rc2")
    dev.lab_flash(good.to_dict())
    assert dev.image.build_id == "fw-1.4.0-rc2"
    tampered = FirmwareImage("fw-9.9.9-hotfix", good.sha, "9.9.9", good.checksum).to_dict()
    with pytest.raises(SimHTTPError):
        dev.lab_flash(tampered)
    assert factory_image().verify()


def test_hang_is_one_shot_and_cleared_by_power_cycle(dev):
    dev.clock.advance(2)
    dev.set_faults(hang_after_writes=1)
    dev.handle_api("POST", "settings/reset")
    with pytest.raises(SimTimeout):
        dev.handle_api("POST", "jobs/print", {"pages": 1})
    with pytest.raises(SimTimeout):
        dev.handle_api("GET", "health")  # everything times out now
    assert dev.lab_ping()["loss_pct"] == 0  # but the network stack still answers
    dev.clock.advance(60)
    assert dev.lab_serial()["seconds_since_last_line"] >= 60  # and the console is silent
    dev.lab_power("cycle")
    with pytest.raises(SimUnavailable):
        dev.handle_api("GET", "health")  # still booting
    dev.clock.advance(2)
    assert dev.handle_api("GET", "health")["status"] == "ok"
    assert dev.faults.hang_after_writes is None


def test_heap_leak_panics_and_reboots(dev):
    repo = FirmwareRepo.generate(seed=1)
    repo.plant("scan_heap_leak", 40, params={"leak_bytes": 20_000})
    dev.lab_flash(repo.image("fw-1.4.0-rc3").to_dict())
    dev.clock.advance(2)
    with pytest.raises(SimUnavailable):
        for _ in range(20):
            dev.handle_api("POST", "jobs/scan", {"dpi": 300})
    lines = dev.lab_serial(80)["lines"]
    assert any("alloc failed" in ln for ln in lines) and any("abort() was called" in ln for ln in lines)
    assert dev.boot_count == 3  # power-on, flash, panic
    assert any(c.startswith("panic:scan_heap_leak") for _, c in dev.causes)


def test_config_drift_and_provisioning(dev):
    dev.clock.advance(2)
    dev.drift_config({"region": "US"})
    assert dev.handle_api("GET", "config")["region"] == "US"
    dev.lab_provision({"region": "SG"})
    assert dev.handle_api("GET", "config")["region"] == "SG" and not dev.drifted
