"""Grounding check: does the evidence a verdict cites actually support it?

Borrowed from OpenRCA 2.0's grounded-versus-ungrounded distinction: naming the right
category is not enough; the verdict must cite evidence whose structured facts support
that category. Verdicts that fail the check are escalated for human review.
"""

from __future__ import annotations

from collections.abc import Callable

CATEGORIES = ["infra_fault", "flaky_test", "config_fault", "firmware_regression", "product_bug"]


def _f(e: dict) -> dict:
    return e.get("facts") or {}


def _device_anomaly(e: dict) -> str | None:
    f, tool = _f(e), e["tool"]
    if tool == "health_check" and f.get("reachable") is False:
        return f"{f.get('device')} unreachable ({f.get('error_kind')})"
    if tool == "ping" and (f.get("loss_pct") or 0) > 0:
        return f"{f.get('loss_pct')}% packet loss to {f.get('device')}"
    if tool == "serial_tail" and (f.get("wifi_drops") or 0) > 0:
        return f"{f.get('wifi_drops')} Wi-Fi beacon timeouts on {f.get('device')}"
    if tool == "power_cycle" and f.get("healthy"):
        return f"{f.get('device')} recovered after a power-cycle"
    return None


def _flaky(e: dict) -> str | None:
    f, tool = _f(e), e["tool"]
    rate, runs = f.get("base_pass_rate"), f.get("base_runs") or 0
    if tool == "test_history" and rate is not None and runs >= 3 and 0.05 < rate < 0.98:
        return f"intermittent on the base build ({rate:.0%} pass rate over {runs} runs)"
    if tool == "rerun_test" and f.get("passed"):
        return f"passed on rerun on {f.get('device')}"
    if tool == "run_test_sequence" and not f.get("all_passed"):
        return "fails only in a specific test order"
    return None


def _config(e: dict) -> str | None:
    f = _f(e)
    if e["tool"] == "get_device_config" and f.get("mismatches"):
        return f"{f.get('device')} config differs: {', '.join(f['mismatches'])}"
    return None


def _regression(e: dict) -> str | None:
    f, tool = _f(e), e["tool"]
    if tool == "results_by_build" and f.get("fails_on_candidate", 0) > 0 and f.get("fails_on_base", 0) == 0 \
            and f.get("base_total", 0) > 0:
        return f"fails on {f.get('candidate_build')} only, passes on {f.get('base_build')}"
    if tool == "bisect_firmware" and f.get("first_bad_sha"):
        return f"bisected to {f['first_bad_sha']}"
    return None


def _product(e: dict) -> str | None:
    f, tool = _f(e), e["tool"]
    if tool == "results_by_build" and f.get("fails_on_base", 0) > 0 and f.get("fails_on_candidate", 0) > 0:
        return "fails on the base build as well as the candidate"
    if tool == "test_history" and f.get("base_pass_rate") is not None and f["base_pass_rate"] <= 0.05 \
            and (f.get("base_runs") or 0) >= 3:
        return "fails consistently on the base build"
    if tool == "rerun_test" and f.get("passed") is False:
        return f"still fails on rerun on {f.get('device')}"
    return None


SUPPORT: dict[str, list[Callable[[dict], str | None]]] = {
    "infra_fault": [_device_anomaly],
    "flaky_test": [_flaky],
    "config_fault": [_config],
    "firmware_regression": [_regression],
    "product_bug": [_product],
}

# Evidence that, when cited, undermines a category.
CONTRADICT: dict[str, list[Callable[[dict], str | None]]] = {
    "product_bug": [lambda e: "passed on rerun" if e["tool"] == "rerun_test" and _f(e).get("passed") else None],
    "firmware_regression": [lambda e: "fails on the base build too"
                            if e["tool"] == "results_by_build" and _f(e).get("fails_on_base", 0) > 0 else None],
    "flaky_test": [],
    "infra_fault": [],
    "config_fault": [],
}


def check_grounding(verdict: dict, evidence: list[dict]) -> dict:
    by_id = {e["id"]: e for e in evidence}
    cited_ids = list(dict.fromkeys(verdict.get("evidence_ids") or []))
    missing = [i for i in cited_ids if i not in by_id]
    cited = [by_id[i] for i in cited_ids if i in by_id]
    category = verdict.get("category")
    if category not in SUPPORT:
        return {"grounded": False, "support": [], "contradictions": [], "missing": missing,
                "reason": "no category to ground (inconclusive)"}
    support = [s for e in cited for check in SUPPORT[category] if (s := check(e))]
    contra = [s for e in cited for check in CONTRADICT[category] if (s := check(e))]
    grounded = bool(support) and not missing and not contra
    if not cited:
        reason = "the verdict cites no evidence"
    elif missing:
        reason = f"cites unknown evidence ids {missing}"
    elif contra:
        reason = "cited evidence contradicts the verdict: " + "; ".join(contra)
    elif not support:
        reason = f"none of the cited evidence supports '{category}'"
    else:
        reason = "; ".join(dict.fromkeys(support))
    return {"grounded": grounded, "support": list(dict.fromkeys(support)), "contradictions": contra,
            "missing": missing, "reason": reason}
