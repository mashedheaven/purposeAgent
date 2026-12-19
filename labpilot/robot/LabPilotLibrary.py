"""Robot Framework keyword library for LP-200 lab devices.

Keywords delegate to labpilot.lab.catalog, so Robot runs and the fast in-process
runner execute exactly the same checks.
"""

from __future__ import annotations

import json

from labpilot.device.sim import DEFAULT_PROFILE
from labpilot.lab import catalog
from labpilot.lab.catalog import SuiteContext
from labpilot.lab.client import HttpDeviceClient


class LabPilotLibrary:
    ROBOT_LIBRARY_SCOPE = "SUITE"

    def __init__(self) -> None:
        self.client: HttpDeviceClient | None = None
        self.ctx: SuiteContext | None = None

    def connect_to_device(self, url: str, device_id: str, profile_json: str = "{}", variant_json: str = "{}",
                          timeout: str = "2.0") -> None:
        """Connects to the device under test and resets user settings to defaults."""
        self.client = HttpDeviceClient(device_id, url, float(timeout))
        self.ctx = SuiteContext(json.loads(profile_json) or dict(DEFAULT_PROFILE), json.loads(variant_json) or {})
        catalog.suite_setup(self.client, self.ctx)

    def _run(self, fn) -> None:
        if self.client is None:
            raise RuntimeError("Connect To Device must run first")
        fn(self.client, self.ctx)

    def verify_device_health_endpoint_responds(self) -> None:
        self._run(catalog.health_responds)

    def verify_status_reports_idle(self) -> None:
        self._run(catalog.status_idle)

    def verify_print_single_page(self) -> None:
        self._run(catalog.print_single_page)

    def verify_print_duplex_job_reports_duplex(self) -> None:
        self._run(catalog.print_duplex)

    def verify_scan_completes_within_timeout(self) -> None:
        self._run(catalog.scan_within_timeout)

    def verify_scan_soak_heap_stable(self) -> None:
        self._run(catalog.scan_soak_heap)

    def verify_supplies_levels_are_valid(self) -> None:
        self._run(catalog.supplies_valid)

    def verify_region_settings_match_lab_profile(self) -> None:
        self._run(catalog.region_matches_profile)

    def verify_default_paper_size_matches_region(self) -> None:
        self._run(catalog.paper_matches_region)

    def verify_tray_selection_can_be_changed(self) -> None:
        self._run(catalog.tray_can_change)

    def restore_default_tray(self) -> None:
        self._run(catalog.restore_default_tray)

    def verify_default_tray_is_tray_1(self) -> None:
        self._run(catalog.default_tray)

    def verify_print_queue_handles_burst(self) -> None:
        self._run(catalog.print_burst)
