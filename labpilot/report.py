"""The morning report: one line per incident instead of a wall of red tests."""

from __future__ import annotations

from collections import Counter

from labpilot.lab.store import LabStore
from labpilot.triage.signatures import describe_cluster

LABELS = {
    "infra_fault": "Infra fault",
    "flaky_test": "Flaky test",
    "config_fault": "Config fault",
    "firmware_regression": "Firmware regression",
    "product_bug": "Product bug",
    "inconclusive": "Inconclusive",
}


def _actions_line(events: list[dict]) -> str:
    done, waiting = [], []
    reruns = Counter()
    facts = {e["payload"]["id"]: e["payload"].get("facts") or {} for e in events if e["kind"] == "evidence"}
    for e in events:
        p = e["payload"] or {}
        if e["kind"] == "action" and p.get("status") == "executed":
            a, args, f = p["action"], p.get("args", {}), facts.get(p.get("evidence_id"), {})
            if a == "rerun_test":
                reruns[args.get("device")] += 1
            elif a == "power_cycle":
                done.append(f"power-cycled {args['device']}")
            elif a == "quarantine_test":
                done.append(f"quarantined '{args['test']}'")
            elif a == "restore_config":
                done.append(f"re-provisioned {args['device']}")
            elif a == "flash_build":
                done.append(f"flashed {args['build_id']} on {args['device']}")
            elif a == "bisect_firmware":
                done.append(f"bisected to {f.get('first_bad_sha')} in {f.get('steps')} steps")
            elif a == "create_issue":
                done.append(f"filed {f.get('issue_id', 'an issue')}")
        if e["kind"] == "action" and p.get("status") == "rejected":
            done.append(f"{p['action']} rejected by a human")
        if e["kind"] == "approval_requested":
            waiting.append(p["approval_id"])
        if e["kind"] == "approval_decided" and p.get("approval_id") in waiting:
            waiting.remove(p["approval_id"])
    for dev, n in reruns.items():
        done.append(f"reran {n} test{'s' if n > 1 else ''} on {dev}")
    if waiting:
        done.append(f"{len(waiting)} action(s) awaiting approval")
    return "; ".join(dict.fromkeys(done)) or "no actions"


def morning_report(store: LabStore, run_id: str) -> dict:
    run = store.get_run(run_id) or {"label": run_id, "meta": {}}
    meta = run.get("meta") or {}
    results = store.results(run_id)
    failures = store.failures(run_id, include_quarantined=True)
    incidents = store.incidents(run_id)
    builds = Counter((meta.get("builds") or {}).values())
    items = []
    for inc in incidents:
        v = inc.get("verdict") or {}
        events = store.events(incident_id=inc["id"])
        items.append({
            "incident_id": inc["id"],
            "status": inc["status"],
            "category": v.get("category"),
            "label": LABELS.get(v.get("category"), "Investigating"),
            "scope": describe_cluster(inc["cluster"]),
            "summary": v.get("summary") or "investigation in progress",
            "actions": _actions_line(events),
            "grounded": (inc.get("grounding") or {}).get("grounded"),
        })
    headline = (f"{run.get('label') or run_id}: {len(failures)} failure(s) in {len(results)} results across "
                f"{len(meta.get('devices') or [])} devices ({', '.join(f'{n}x {b}' for b, n in builds.items())}) "
                f"-> {len(incidents)} incident(s)")
    md = [f"### {headline}", ""]
    for i, it in enumerate(items, 1):
        mark = {"resolved": "OK", "needs_review": "REVIEW", "awaiting_approval": "WAITING"}.get(it["status"], it["status"])
        md.append(f"{i}. **{it['label']}** [{mark}]: {it['summary']}  \n   _{it['scope']}_; {it['actions']}.")
    return {"run_id": run_id, "headline": headline, "items": items, "markdown": "\n".join(md)}
