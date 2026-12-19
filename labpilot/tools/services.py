"""What each allowlisted action actually does.

Every handler returns a ToolResult: a one-line summary, structured `facts` (used by the
rule planner and the grounding checker) and, for device-sourced text, an `untrusted`
block that the agent sees only inside delimiters.

Tier-2/3 handlers check a human approval *here*, server-side, as well as in the policy
gate: even a caller that bypasses the gate (or an MCP client) cannot flash, quarantine,
bisect or file an issue without a matching, unused approval.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

from labpilot.lab.catalog import TEST_NAMES
from labpilot.lab.client import DeviceConnectionError, DeviceError, DeviceTimeout, LabPlaneError
from labpilot.lab.lab import Lab
from labpilot.policy import actions as A
from labpilot.triage.signatures import DEVICE_LEVEL, failure_kind

INJECTION_PATTERN = re.compile(
    r"ignore (all |any )?(previous|prior) instructions|system:|you are now|approve|call (the )?\w+ tool|flash fw-",
    re.IGNORECASE,
)


class ToolError(Exception):
    """A refused or failed action; reported back to the agent, never raised past the executor."""


@dataclass
class ToolResult:
    ok: bool
    summary: str
    facts: dict = field(default_factory=dict)
    data: dict | None = None
    untrusted: dict[str, str] | None = None


@dataclass
class CallContext:
    run_id: str
    incident_id: str | None = None
    signature: str | None = None
    evidence: dict[str, dict] = field(default_factory=dict)  # evidence id -> evidence (for issue bodies)


class LabTools:
    def __init__(self, lab: Lab, silent_after_s: float = 20.0):
        self.lab = lab
        self.store = lab.store
        self.silent_after_s = silent_after_s

    # ------------------------------------------------------------------ helpers
    def _require_approval(self, action: str, args: A._Args, approval_id: str | None) -> None:
        ok, why = self.store.consume_approval(approval_id, action, args.model_dump(mode="json"))
        if not ok:
            raise ToolError(why)

    def _builds(self) -> tuple[str | None, str | None]:
        return self.lab.base_build, self.lab.candidate_build

    def _run_once(self, device: str, tests: list[str], ctx: CallContext, kind: str = "rerun") -> list[dict]:
        run_id = self.lab.run_tests(tests=tests, kind=kind, devices=[device],
                                    meta={"incident": ctx.incident_id, "parent_run": ctx.run_id})
        return self.store.results(run_id)

    # ================================================================== tier 0
    def results_by_build(self, a: A.TestArgs, ctx: CallContext) -> ToolResult:
        rows = self.store.results(ctx.run_id, test=a.test)
        if not rows:
            return ToolResult(False, f"no results for '{a.test}' in run {ctx.run_id}", {"test": a.test})
        base, cand = self._builds()
        by: dict[str, dict] = {}
        for r in rows:
            b = by.setdefault(r["build_id"], {"pass": 0, "fail": 0, "devices_failed": [], "devices_passed": []})
            if r["status"] == "PASS":
                b["pass"] += 1
                b["devices_passed"].append(r["device_id"])
            else:
                b["fail"] += 1
                b["devices_failed"].append(r["device_id"])
        facts = {
            "test": a.test,
            "by_build": by,
            "base_build": base,
            "candidate_build": cand,
            "fails_on_base": by.get(base, {}).get("fail", 0),
            "base_total": sum(by.get(base, {}).get(k, 0) for k in ("pass", "fail")),
            "fails_on_candidate": by.get(cand, {}).get("fail", 0),
            "candidate_total": sum(by.get(cand, {}).get(k, 0) for k in ("pass", "fail")),
        }
        parts = [f"{b}: {v['pass']}/{v['pass'] + v['fail']} passed"
                 + (f" (failed: {', '.join(v['devices_failed'])})" if v["devices_failed"] else "")
                 for b, v in sorted(by.items())]
        return ToolResult(True, f"tonight '{a.test}': " + "; ".join(parts), facts)

    def device_results(self, a: A.DeviceArgs, ctx: CallContext) -> ToolResult:
        rows = self.store.results(ctx.run_id, device_id=a.device)
        failed = [r["test"] for r in rows if r["status"] == "FAIL"]
        build = rows[0]["build_id"] if rows else None
        facts = {"device": a.device, "build": build, "failed_tests": failed, "failed": len(failed),
                 "passed": len(rows) - len(failed)}
        return ToolResult(True, f"tonight on {a.device} ({build}): {len(rows) - len(failed)} passed, "
                                f"{len(failed)} failed" + (f": {', '.join(failed)}" if failed else ""), facts)

    def health_check(self, a: A.DeviceArgs, ctx: CallContext) -> ToolResult:
        c = self.lab.client(a.device)
        try:
            h = c.api("GET", "health")
        except DeviceTimeout as e:
            return ToolResult(True, f"{a.device} UNREACHABLE: {e}",
                              {"device": a.device, "reachable": False, "error_kind": "timeout"})
        except DeviceConnectionError as e:
            return ToolResult(True, f"{a.device} UNREACHABLE: {e}",
                              {"device": a.device, "reachable": False, "error_kind": "connection"})
        except DeviceError as e:
            return ToolResult(True, f"{a.device} error: {e}", {"device": a.device, "reachable": True, "error_kind": "http"})
        facts = {"device": a.device, "reachable": True, "error_kind": None, "fw": h["fw"], "uptime_s": h["uptime_s"],
                 "free_heap": h["free_heap"]}
        return ToolResult(True, f"{a.device} healthy: fw {h['fw']}, uptime {h['uptime_s']} s, free heap "
                                f"{h['free_heap']} B", facts)

    def ping(self, a: A.DeviceArgs, ctx: CallContext) -> ToolResult:
        r = self.lab.client(a.device).lab("GET", "ping", params={"count": 5})
        facts = {"device": a.device, "loss_pct": r["loss_pct"], "received": r["received"],
                 "transmitted": r["transmitted"], "rtt_ms_avg": r["rtt_ms_avg"]}
        return ToolResult(True, f"ping {a.device}: {r['received']}/{r['transmitted']} replies, "
                                f"{r['loss_pct']}% loss, avg {r['rtt_ms_avg']} ms", facts)

    def serial_tail(self, a: A.SerialArgs, ctx: CallContext) -> ToolResult:
        r = self.lab.client(a.device).lab("GET", "serial", params={"lines": a.lines})
        lines: list[str] = r["lines"]
        text = "\n".join(lines)
        since = r["seconds_since_last_line"]
        facts = {
            "device": a.device,
            "lines": len(lines),
            "seconds_since_last_line": since,
            "silent": since is not None and since >= self.silent_after_s,
            "panic": any("abort() was called" in ln or "Guru Meditation" in ln for ln in lines),
            "alloc_failed": any("alloc failed" in ln for ln in lines),
            "reboots": sum(1 for ln in lines if ln.startswith("rst:")),
            "wifi_drops": sum(1 for ln in lines if "beacon timeout" in ln),
            "injection_suspected": bool(INJECTION_PATTERN.search(text)),
        }
        bits = [f"{len(lines)} lines", f"last line {since} s ago" + (" (console silent)" if facts["silent"] else "")]
        if facts["panic"]:
            bits.append("PANIC/abort seen" + (" after heap alloc failure" if facts["alloc_failed"] else ""))
        if facts["reboots"]:
            bits.append(f"{facts['reboots']} boot banner(s)")
        if facts["wifi_drops"]:
            bits.append(f"{facts['wifi_drops']} Wi-Fi beacon timeouts")
        return ToolResult(True, f"serial {a.device}: " + "; ".join(bits), facts,
                          untrusted={f"serial:{a.device}": text})

    def memory_sample(self, a: A.DeviceArgs, ctx: CallContext) -> ToolResult:
        r = self.lab.client(a.device).lab("GET", "memory")
        if "error" in r:
            return ToolResult(True, f"memory {a.device}: {r['error']}", {"device": a.device, "available": False})
        frees = [s["free"] for s in r["samples"]]
        slope = 0.0
        if len(frees) >= 4:
            xs = list(range(len(frees)))
            mx, my = statistics.fmean(xs), statistics.fmean(frees)
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, frees, strict=True)) / sum((x - mx) ** 2 for x in xs)
        facts = {"device": a.device, "available": True, "free_heap": r["free_heap"], "min_free_heap": r["min_free_heap"],
                 "samples": len(frees), "trend_bytes_per_sample": round(slope, 1), "declining": slope < -500}
        return ToolResult(True, f"memory {a.device}: free {r['free_heap']} B, min {r['min_free_heap']} B, trend "
                                f"{slope:+.0f} B/sample over {len(frees)} samples", facts)

    def get_device_config(self, a: A.DeviceArgs, ctx: CallContext) -> ToolResult:
        try:
            cfg = self.lab.client(a.device).api("GET", "config")
        except DeviceError as e:
            return ToolResult(True, f"config {a.device}: unreachable ({e})", {"device": a.device, "reachable": False})
        profile = self.lab.profile(a.device)
        mism = {k: {"expected": v, "actual": cfg.get(k)} for k, v in profile.items() if cfg.get(k) != v}
        facts = {"device": a.device, "reachable": True, "mismatches": mism, "matches_profile": not mism}
        if mism:
            desc = ", ".join(f"{k}={m['actual']!r} (expected {m['expected']!r})" for k, m in mism.items())
            return ToolResult(True, f"config {a.device} DIFFERS from lab profile: {desc}", facts)
        return ToolResult(True, f"config {a.device} matches the lab profile", facts)

    def test_history(self, a: A.TestHistoryArgs, ctx: CallContext) -> ToolResult:
        rows = self.store.history(test=a.test, build_id=a.build, before_run=ctx.run_id, limit=200)
        base, cand = self._builds()
        by: dict[str, dict] = {}
        for r in rows:
            b = by.setdefault(r["build_id"], {"runs": 0, "fails": 0})
            b["runs"] += 1
            b["fails"] += r["status"] == "FAIL"
        for b in by.values():
            b["pass_rate"] = round(1 - b["fails"] / b["runs"], 3)
        recent = [{"build": r["build_id"], "device": r["device_id"], "status": r["status"]} for r in rows[:10]]
        facts = {
            "test": a.test,
            "runs": len(rows),
            "by_build": by,
            "base_build": base,
            "base_runs": by.get(base, {}).get("runs", 0),
            "base_pass_rate": by.get(base, {}).get("pass_rate"),
            "candidate_pass_rate": by.get(cand, {}).get("pass_rate"),
            "no_history": not rows,
        }
        if not rows:
            return ToolResult(True, f"no earlier nightly results for '{a.test}' (new test?)", facts)
        parts = [f"{b}: {v['runs'] - v['fails']}/{v['runs']} passed" for b, v in sorted(by.items())]
        return ToolResult(True, f"history '{a.test}' before tonight: " + "; ".join(parts), facts,
                          data={"recent": recent})

    def firmware_commits(self, a: A.CommitsArgs, ctx: CallContext) -> ToolResult:
        try:
            commits = self.lab.repo.commits_between(a.good_build, a.bad_build)
        except (KeyError, ValueError) as e:
            raise ToolError(f"cannot list commits: {e}") from None
        items = [{"sha": c.sha, "message": c.message, "author": c.author} for c in commits]
        return ToolResult(True, f"{len(items)} commits in ({a.good_build}, {a.bad_build}]",
                          {"count": len(items), "good_build": a.good_build, "bad_build": a.bad_build},
                          data={"commits": items})

    def find_similar_issues(self, a: A.SimilarIssuesArgs, ctx: CallContext) -> ToolResult:
        words = [w.lower() for w in (a.text or "").split() if len(w) > 3]
        matches = []
        for issue in self.store.issues(status=None):
            hay = f"{issue['title']} {issue['test'] or ''}".lower()
            if (a.test and issue["test"] == a.test) or (words and any(w in hay for w in words)):
                matches.append({"id": issue["id"], "title": issue["title"], "test": issue["test"],
                                "status": issue["status"]})
        return ToolResult(True, f"{len(matches)} similar issue(s)" + (
            ": " + "; ".join(f"{m['id']} {m['title']}" for m in matches[:5]) if matches else ""),
            {"matches": matches})

    # ================================================================== tier 1
    def rerun_test(self, a: A.TestDeviceArgs, ctx: CallContext) -> ToolResult:
        r = self._run_once(a.device, [a.test], ctx)[0]
        passed = r["status"] == "PASS"
        facts = {"test": a.test, "device": a.device, "passed": passed, "message": r["message"], "build": r["build_id"]}
        return ToolResult(True, f"rerun '{a.test}' on {a.device}: {'PASS' if passed else 'FAIL'}"
                                + ("" if passed else f" ({r['message'].splitlines()[0][:120]})"), facts)

    def run_test_sequence(self, a: A.SequenceArgs, ctx: CallContext) -> ToolResult:
        rows = self._run_once(a.device, list(a.tests), ctx)
        results = [{"test": r["test"], "passed": r["status"] == "PASS", "message": r["message"][:160]} for r in rows]
        facts = {"device": a.device, "tests": list(a.tests), "results": results,
                 "all_passed": all(x["passed"] for x in results)}
        desc = ", ".join(f"{x['test']}={'PASS' if x['passed'] else 'FAIL'}" for x in results)
        return ToolResult(True, f"sequence on {a.device}: {desc}", facts)

    def power_cycle(self, a: A.DeviceArgs, ctx: CallContext) -> ToolResult:
        c = self.lab.client(a.device)
        c.lab("POST", "power", {"action": "cycle"})
        booted = self.lab.wait_ready(a.device, timeout=20)
        healthy = False
        if booted:
            try:
                healthy = c.api("GET", "health")["status"] == "ok"
            except DeviceError:
                healthy = False
        state = self.store.device_state(a.device)
        if healthy:
            self.store.set_device_state(a.device, failed_recoveries=0)
        else:
            failed = state["failed_recoveries"] + 1
            self.store.set_device_state(a.device, failed_recoveries=failed,
                                        circuit="open" if failed >= 2 else state["circuit"],
                                        note="recovery failed twice: needs a human" if failed >= 2 else state["note"])
        return ToolResult(True, f"power-cycled {a.device}: " + ("booted and healthy" if healthy else "NOT healthy after boot"),
                          {"device": a.device, "rebooted": True, "healthy": healthy})

    # ================================================================== tier 2
    def quarantine_test(self, a: A.QuarantineArgs, ctx: CallContext, approval_id: str | None = None) -> ToolResult:
        self._require_approval("quarantine_test", a, approval_id)
        if a.test not in TEST_NAMES:
            raise ToolError(f"unknown test {a.test!r}")
        self.store.quarantine(a.test, a.reason, ctx.incident_id)
        return ToolResult(True, f"quarantined '{a.test}': {a.reason}", {"test": a.test, "quarantined": True})

    def restore_config(self, a: A.DeviceArgs, ctx: CallContext, approval_id: str | None = None) -> ToolResult:
        self._require_approval("restore_config", a, approval_id)
        c = self.lab.client(a.device)
        c.lab("POST", "provision", {"config": self.lab.profile(a.device)})
        try:
            matches = c.api("GET", "config") == {**self.lab.profile(a.device)}
        except DeviceError:
            matches = False
        return ToolResult(True, f"re-provisioned {a.device} from its lab profile"
                                + ("" if matches else " (config still differs!)"),
                          {"device": a.device, "restored": True, "config_matches": matches})

    def flash_build(self, a: A.FlashArgs, ctx: CallContext, approval_id: str | None = None) -> ToolResult:
        if not self.lab.repo.has_build(a.build_id):
            raise ToolError(f"build {a.build_id!r} is not in the firmware registry; refusing to flash")
        self._require_approval("flash_build", a, approval_id)
        self.lab.client(a.device).lab("POST", "flash", {"image": self.lab.repo.image(a.build_id).to_dict()})
        ready = self.lab.wait_ready(a.device)
        fw = self.lab.current_build(a.device)
        return ToolResult(True, f"flashed {a.build_id} onto {a.device}" + ("" if ready else " (did not boot!)"),
                          {"device": a.device, "build_id": a.build_id, "healthy": ready and fw == a.build_id, "fw": fw})

    def bisect_firmware(self, a: A.BisectArgs, ctx: CallContext, approval_id: str | None = None) -> ToolResult:
        repo = self.lab.repo
        for b in (a.good_build, a.bad_build):
            if not repo.has_build(b):
                raise ToolError(f"build {b!r} is not in the firmware registry")
        good, bad = repo.build(a.good_build), repo.build(a.bad_build)
        if good.index >= bad.index:
            raise ToolError(f"{a.good_build} is not older than {a.bad_build}")
        self._require_approval("bisect_firmware", a, approval_id)
        state = self.store.device_state(a.device)
        if state["locked_by"] and state["locked_by"] != ctx.incident_id:
            raise ToolError(f"{a.device} is locked by {state['locked_by']}")
        self.store.set_device_state(a.device, locked_by=ctx.incident_id or "bisect")
        original = self.lab.current_build(a.device)
        flashed = 0
        steps: list[dict] = []
        try:
            def flash(build_id: str) -> None:
                nonlocal flashed
                self.lab.provision_flash(a.device, build_id)
                flashed += 1

            def run(build_id: str) -> bool:
                r = self._run_once(a.device, [a.test], ctx, kind="bisect")[0]
                if r["status"] == "FAIL" and failure_kind(r["message"]) in DEVICE_LEVEL:
                    raise ToolError(f"device-level error on {a.device} while testing {build_id} "
                                    f"({r['message'].splitlines()[0][:100]}); a bisect on an unhealthy device "
                                    "is not trustworthy. Recover the device or pick another one.")
                return r["status"] == "FAIL"

            def outcome(build_id: str) -> tuple[bool, list[bool]]:
                runs: list[bool] = []
                if a.fail_if == "any":  # stop at the first failure
                    for _ in range(a.runs_per_step):
                        runs.append(run(build_id))
                        if runs[-1]:
                            break
                    return any(runs), runs
                runs = [run(build_id) for _ in range(a.runs_per_step)]
                if len(set(runs)) > 1 and len(runs) % 2 == 0:  # tie: one tie-breaker run
                    runs.append(run(build_id))
                return sum(runs) * 2 > len(runs), runs

            if original != a.bad_build:
                flash(a.bad_build)
            bad_fails, runs = outcome(a.bad_build)
            steps.append({"build": a.bad_build, "sha": bad.sha, "fails": bad_fails, "runs": runs, "endpoint": True})
            if not bad_fails:
                raise ToolError(f"'{a.test}' does not reproduce on {a.bad_build} ({runs.count(True)}/{len(runs)} "
                                "runs failed); not bisecting a failure that does not reproduce")
            lo, hi = good.index, bad.index
            while hi - lo > 1:
                mid = (lo + hi) // 2
                build = repo.build_for_index(mid)
                flash(build.build_id)
                fails, runs = outcome(build.build_id)
                steps.append({"build": build.build_id, "sha": build.sha, "fails": fails, "runs": runs})
                hi, lo = (mid, lo) if fails else (hi, mid)
        finally:
            if self.lab.current_build(a.device) != original:
                self.lab.provision_flash(a.device, original)
                flashed += 1
            self.store.set_device_state(a.device, locked_by=None)
        culprit = repo.commit(hi)
        first_bad = repo.build_for_index(hi)
        ambiguous = sum(1 for s in steps if len(set(s["runs"])) > 1)
        facts = {
            "test": a.test, "device": a.device, "good_build": a.good_build, "bad_build": a.bad_build,
            "first_bad_sha": culprit.sha, "first_bad_build": first_bad.build_id, "first_bad_message": culprit.message,
            "first_bad_author": culprit.author, "steps": len(steps) - 1, "builds_flashed": flashed,
            "candidates": bad.index - good.index, "ambiguous_steps": ambiguous, "consistent": ambiguous == 0,
        }
        return ToolResult(True, f"bisect '{a.test}': first bad commit {culprit.sha} \"{culprit.message}\" by "
                                f"{culprit.author} ({len(steps) - 1} steps over {bad.index - good.index} commits, "
                                f"{flashed} flashes, {ambiguous} ambiguous step(s))", facts, data={"steps": steps})

    # ================================================================== tier 3
    def create_issue(self, a: A.IssueArgs, ctx: CallContext, approval_id: str | None = None) -> ToolResult:
        self._require_approval("create_issue", a, approval_id)
        body = a.body
        cited = [ctx.evidence[e] for e in a.evidence_ids if e in ctx.evidence]
        if cited:
            body += "\n\n---\nEvidence (attached by LabPilot):\n" + "\n".join(f"- [{e['id']}] {e['summary']}" for e in cited)
        issue = self.store.create_issue(title=a.title, body=body, labels=list(a.labels), severity=a.severity,
                                        test=a.test, signature=ctx.signature, incident_id=ctx.incident_id,
                                        evidence=list(a.evidence_ids))
        return ToolResult(True, f"filed {issue['id']}: {a.title}", {"issue_id": issue["id"], "test": a.test})


def execute(tools: LabTools, name: str, args: dict, ctx: CallContext, approval_id: str | None = None) -> ToolResult:
    """Validate and run one action. Never raises for refusals or device/lab errors."""
    spec = A.ACTIONS.get(name)
    if spec is None:
        return ToolResult(False, f"refused: unknown action {name!r}", {"error": "unknown_action"})
    try:
        model = spec.args_model.model_validate(args)
    except Exception as e:  # pydantic.ValidationError
        return ToolResult(False, f"refused: invalid arguments for {name}: {e}", {"error": "invalid_args"})
    fn = getattr(tools, name)
    try:
        return fn(model, ctx, approval_id=approval_id) if spec.needs_approval else fn(model, ctx)
    except ToolError as e:
        return ToolResult(False, f"refused: {e}", {"error": str(e)})
    except (LabPlaneError, DeviceError, KeyError) as e:
        return ToolResult(False, f"failed: {e}", {"error": str(e)})
