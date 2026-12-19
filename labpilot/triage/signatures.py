"""Failure signatures and clustering (deterministic, no model involved).

Device-level symptoms (timeouts, refused connections, failed suite setup) are grouped
per device, because one sick device fails many unrelated tests. Everything else is
grouped per test and normalised message, because one product or test problem fails the
same test on many devices.
"""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict

_NORMALISERS = [
    (re.compile(r"0x[0-9a-fA-F]+"), "<hex>"),
    (re.compile(r"\b[0-9a-f]{7,40}\b"), "<sha>"),
    (re.compile(r"\d+(?:\.\d+)?"), "<n>"),
    (re.compile(r"\s+"), " "),
]

DEVICE_LEVEL = {"timeout", "connection", "setup"}


def signature(message: str) -> str:
    first = (message or "").strip().splitlines()[0] if message and message.strip() else ""
    if first.startswith("Parent suite setup failed") and len(message.splitlines()) > 1:
        first = "setup: " + message.splitlines()[1]
    for pattern, repl in _NORMALISERS:
        first = pattern.sub(repl, first)
    return first.strip()[:140]


def failure_kind(message: str) -> str:
    m = message or ""
    if m.startswith("Parent suite setup failed"):
        return "setup"
    if m.startswith("Teardown failed:"):  # classify by what broke the teardown
        inner = failure_kind(m.split("\n", 1)[1] if "\n" in m else "")
        return inner if inner in ("timeout", "connection") else "teardown"
    if m.startswith("HTTP timeout"):
        return "timeout"
    if m.startswith("Connection error"):
        return "connection"
    if "Also teardown failed:" in m:
        return failure_kind(m.split("\n", 1)[0])
    return "assertion"


def _cluster_id(run_id: str, key: str) -> str:
    return "inc-" + hashlib.sha1(f"{run_id}|{key}".encode()).hexdigest()[:8]


def cluster_failures(run_id: str, failures: list[dict], base_build: str | None = None,
                     candidate_build: str | None = None) -> list[dict]:
    groups: OrderedDict[str, list[dict]] = OrderedDict()
    for f in failures:
        kind = failure_kind(f["message"])
        key = f"device:{f['device_id']}" if kind in DEVICE_LEVEL else f"test:{f['test']}|{signature(f['message'])}"
        groups.setdefault(key, []).append({**f, "kind": kind, "signature": signature(f["message"])})

    clusters = []
    for key, items in groups.items():
        device_scoped = key.startswith("device:")
        devices = sorted({i["device_id"] for i in items})
        tests = list(OrderedDict.fromkeys(i["test"] for i in items))
        builds = sorted({i["build_id"] for i in items})
        clusters.append({
            "id": _cluster_id(run_id, key),
            "run_id": run_id,
            "key": key,
            "scope": "device" if device_scoped else "test",
            "device_id": devices[0] if device_scoped else None,
            "test": None if device_scoped else tests[0],
            "signature": items[0]["signature"],
            "failure_kind": items[0]["kind"],
            "devices": devices,
            "tests": tests,
            "builds": builds,
            "base_build": base_build,
            "candidate_build": candidate_build,
            "failures": [
                {"result_id": i["id"], "device_id": i["device_id"], "build_id": i["build_id"], "test": i["test"],
                 "message": i["message"], "kind": i["kind"]}
                for i in items
            ],
        })
    return clusters


def describe_cluster(c: dict) -> str:
    """One line for reports and the dashboard."""
    n = len(c["failures"])
    if c["scope"] == "device":
        return f"{n} failure(s) on {c['device_id']} ({c['failure_kind']}): {', '.join(c['tests'][:4])}" + (
            "..." if len(c["tests"]) > 4 else "")
    return f"'{c['test']}' failed on {len(c['devices'])} device(s): {c['signature']}"
