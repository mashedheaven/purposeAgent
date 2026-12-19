"""Synthetic firmware history for the virtual fleet.

The toy firmware repo is a linear list of commits. Every commit has a CI build in
the registry, as a per-commit CI pipeline would produce, which is what makes
bisection possible. Release candidates are tags on specific commits.

Defects are behaviour flags that a commit introduces (and a later commit may fix).
The virtual device firmware reads the flags of the image it was flashed with, so a
"regression planted in commit X" really does change device behaviour from X on.
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field

VERSION = "1.4.0"

# (index, build_id) of the release tags. rc2 -> rc3 spans 11 commits, as in the brief.
DEFAULT_RELEASES: dict[str, int] = {
    "fw-1.3.2": 8,
    "fw-1.4.0-rc1": 20,
    "fw-1.4.0-rc2": 36,
    "fw-1.4.0-rc3": 47,
}

AUTHORS = ["a.tan", "r.kumar", "m.lim", "j.wong", "s.devi", "k.ng", "p.chua"]

BENIGN_MESSAGES = [
    "wifi: retry association on beacon timeout",
    "http: raise server task stack to 6 KB",
    "scan: add 600 dpi mode behind a feature flag",
    "print: queue jobs in PSRAM when available",
    "nvs: migrate settings schema to v3",
    "ota: verify image signature before reboot",
    "ui: blink status LED while a job is active",
    "supplies: debounce toner sensor reads",
    "build: bump ESP-IDF to v5.3.1",
    "docs: update API reference for /api/jobs",
    "test: add unit tests for the job state machine",
    "mqtt: publish heap telemetry every 60 s",
    "log: reduce http_server verbosity",
    "power: enter light sleep after 5 min idle",
    "wifi: log RSSI on reconnect",
    "http: return 404 body as JSON",
    "scan: tune ADC gain for darker originals",
    "print: reject jobs over 50 pages",
    "core: move job IDs to a monotonic counter",
    "ci: cache the toolchain between builds",
    "settings: validate tray number on write",
    "sntp: resync clock every 6 h",
    "ota: show progress on the status LED",
    "refactor: split job handlers into separate files",
]

# Defects the virtual firmware knows how to exhibit, with the commit message used
# when a scenario plants one. Messages read like plausible, innocent changes.
DEFECTS: dict[str, dict] = {
    "supplies_permille": {
        "message": "supplies: report levels with 0.1% resolution",
        "summary": "/api/supplies reports per-mille values (0..1000) in the *_pct fields",
        "tests": ["Supplies Levels Are Valid"],
    },
    "scan_heap_leak": {
        "message": "scan: reuse DMA buffer between jobs to cut latency",
        "summary": "every scan job leaks a DMA buffer; free heap falls until the device panics",
        "tests": ["Scan Soak Heap Stable"],
    },
    "duplex_flag_dropped": {
        "message": "print: simplify job options parsing",
        "summary": "the duplex option of print jobs is silently dropped",
        "tests": ["Print Duplex Job Reports Duplex"],
    },
    "burst_queue_race": {
        "message": "print: drain the job queue from a worker pool",
        "summary": "a race in the print worker pool sometimes strands a queued job (intermittent)",
        "tests": ["Print Queue Handles Burst"],
    },
}


def _checksum(build_id: str, sha: str) -> str:
    return hashlib.sha256(f"{build_id}:{sha}".encode()).hexdigest()[:16]


@dataclass(frozen=True)
class Commit:
    sha: str
    index: int
    message: str
    author: str


@dataclass
class Defect:
    key: str
    introduced_at: int
    fixed_at: int | None = None
    params: dict = field(default_factory=dict)

    def active_at(self, index: int) -> bool:
        return self.introduced_at <= index and (self.fixed_at is None or index < self.fixed_at)


@dataclass(frozen=True)
class Build:
    build_id: str
    sha: str
    index: int
    version: str
    checksum: str
    release: bool


@dataclass(frozen=True)
class FirmwareImage:
    """What gets flashed onto a device."""

    build_id: str
    sha: str
    version: str
    checksum: str
    defects: dict = field(default_factory=dict)  # key -> params

    def to_dict(self) -> dict:
        return {
            "build_id": self.build_id,
            "sha": self.sha,
            "version": self.version,
            "checksum": self.checksum,
            "defects": {k: dict(v) for k, v in self.defects.items()},
        }

    @classmethod
    def from_dict(cls, d: dict) -> FirmwareImage:
        return cls(d["build_id"], d["sha"], d["version"], d["checksum"], dict(d.get("defects") or {}))

    def verify(self) -> bool:
        return self.checksum == _checksum(self.build_id, self.sha)


def factory_image() -> FirmwareImage:
    """The image a virtual device boots with before the lab flashes anything."""
    build_id, sha = "fw-1.3.2", "f00d132"
    return FirmwareImage(build_id, sha, "1.3.2", _checksum(build_id, sha), {})


class FirmwareRepo:
    def __init__(self, commits: list[Commit], releases: dict[str, int], defects: list[Defect] | None = None):
        self.commits = commits
        self.releases = dict(releases)
        self.defects: list[Defect] = list(defects or [])
        self._by_sha = {c.sha: c for c in commits}

    # ------------------------------------------------------------------ creation
    @classmethod
    def generate(cls, seed: int = 0, n_commits: int = 48, releases: dict[str, int] | None = None) -> FirmwareRepo:
        rng = random.Random(f"firmware:{seed}")
        commits: list[Commit] = []
        seen: set[str] = set()
        for i in range(n_commits):
            sha = f"{rng.getrandbits(28):07x}"
            while sha in seen:
                sha = f"{rng.getrandbits(28):07x}"
            seen.add(sha)
            commits.append(Commit(sha, i, rng.choice(BENIGN_MESSAGES), rng.choice(AUTHORS)))
        return cls(commits, releases or DEFAULT_RELEASES)

    def plant(self, key: str, index: int, *, fixed_at: int | None = None, params: dict | None = None,
              author: str | None = None, sha: str | None = None) -> Commit:
        """Plant a defect in the commit at `index`, rewriting that commit's message (and optionally its sha)."""
        if key not in DEFECTS:
            raise KeyError(f"unknown defect {key!r}")
        old = self.commits[index]
        if sha and sha != old.sha and sha in self._by_sha:
            raise ValueError(f"sha {sha} already exists")
        new = Commit(sha or old.sha, index, DEFECTS[key]["message"], author or old.author)
        self.commits[index] = new
        self._by_sha.pop(old.sha, None)
        self._by_sha[new.sha] = new
        self.defects.append(Defect(key, index, fixed_at, dict(params or {})))
        return new

    # ------------------------------------------------------------------ lookups
    def commit(self, index: int) -> Commit:
        return self.commits[index]

    def commit_by_sha(self, sha: str) -> Commit:
        return self._by_sha[sha]

    def dev_build_id(self, index: int) -> str:
        return f"fw-{VERSION}-dev.{index}+{self.commits[index].sha}"

    def build_for_index(self, index: int) -> Build:
        for build_id, idx in self.releases.items():
            if idx == index:
                return self._build(build_id, index, release=True)
        return self._build(self.dev_build_id(index), index, release=False)

    def _build(self, build_id: str, index: int, release: bool) -> Build:
        sha = self.commits[index].sha
        version = build_id.removeprefix("fw-")
        return Build(build_id, sha, index, version, _checksum(build_id, sha), release)

    def build(self, build_id: str) -> Build:
        if build_id in self.releases:
            return self._build(build_id, self.releases[build_id], release=True)
        prefix = f"fw-{VERSION}-dev."
        if build_id.startswith(prefix):
            try:
                index_s, sha = build_id[len(prefix):].split("+", 1)
                index = int(index_s)
            except ValueError:
                raise KeyError(build_id) from None
            if 0 <= index < len(self.commits) and self.commits[index].sha == sha:
                return self._build(build_id, index, release=False)
        raise KeyError(build_id)

    def has_build(self, build_id: str) -> bool:
        try:
            self.build(build_id)
            return True
        except KeyError:
            return False

    def active_defects(self, index: int) -> dict[str, dict]:
        return {d.key: dict(d.params) for d in self.defects if d.active_at(index)}

    def image(self, build_id: str) -> FirmwareImage:
        b = self.build(build_id)
        return FirmwareImage(b.build_id, b.sha, b.version, b.checksum, self.active_defects(b.index))

    def commits_between(self, good_build: str, bad_build: str) -> list[Commit]:
        """Commits in (good, bad], oldest first."""
        good, bad = self.build(good_build), self.build(bad_build)
        if good.index >= bad.index:
            raise ValueError(f"{good_build} is not older than {bad_build}")
        return self.commits[good.index + 1 : bad.index + 1]

    def defect_commit(self, key: str) -> Commit | None:
        for d in self.defects:
            if d.key == key:
                return self.commits[d.introduced_at]
        return None

    def to_dict(self) -> dict:
        return {
            "commits": [c.__dict__ for c in self.commits],
            "releases": self.releases,
            "defects": [d.__dict__ for d in self.defects],
        }

    @classmethod
    def from_dict(cls, d: dict) -> FirmwareRepo:
        return cls(
            [Commit(**c) for c in d["commits"]],
            d["releases"],
            [Defect(**x) for x in d.get("defects", [])],
        )
