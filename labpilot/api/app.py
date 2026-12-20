"""LabPilot API: runs, incidents, the approval queue, the morning report and a live event stream.

All lab work (nightly runs, investigations, resumed approvals) runs on one worker thread,
so device access is serialised; HTTP handlers return immediately and progress arrives
over the WebSocket.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite import SqliteSaver
from pydantic import BaseModel

from labpilot.agent.graph import TriageEngine
from labpilot.agent.llm import langfuse_callbacks, make_model
from labpilot.lab.catalog import TEST_NAMES
from labpilot.lab.lab import DeviceEntry, HttpLab, Lab
from labpilot.lab.store import LabStore
from labpilot.policy.gate import PolicyConfig
from labpilot.report import morning_report

DASHBOARD_DIST = Path(os.environ.get("LABPILOT_DASHBOARD", Path(__file__).resolve().parents[2] / "dashboard" / "dist"))


@dataclass
class Settings:
    mode: str = "sim"  # sim | http
    data_dir: str = "data"
    planner: str = "rules"  # rules | llm | hybrid
    model: str | None = None  # e.g. ollama:gpt-oss:20b
    fleet: list[str] = field(default_factory=list)  # device base URLs (http mode)
    runner: str = "robot"  # robot | catalog (http mode)
    harness_token: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        fleet = [u.strip() for u in os.environ.get("LABPILOT_FLEET", "").split(",") if u.strip()]
        return cls(
            mode=os.environ.get("LABPILOT_MODE", "http" if fleet else "sim"),
            data_dir=os.environ.get("LABPILOT_DATA", "data"),
            planner=os.environ.get("LABPILOT_PLANNER", "rules"),
            model=os.environ.get("LABPILOT_MODEL") or None,
            fleet=fleet,
            runner=os.environ.get("LABPILOT_RUNNER", "robot"),
            harness_token=os.environ.get("HARNESS_TOKEN") or None,
        )


class Decision(BaseModel):
    approved: bool
    comment: str = ""
    by: str = "operator"


class RunRequest(BaseModel):
    label: str = "manual nightly"
    triage: bool = True


class EventBus:
    """Fan events out from worker threads to WebSocket clients."""

    def __init__(self) -> None:
        self.loop: asyncio.AbstractEventLoop | None = None
        self.queues: set[asyncio.Queue] = set()
        self.lock = threading.Lock()

    def publish(self, event: dict) -> None:
        if not self.loop:
            return
        with self.lock:
            for q in list(self.queues):
                self.loop.call_soon_threadsafe(q.put_nowait, event)


class LabPilot:
    """Holds the lab, the store and the engine; rebuilt when the demo is reset."""

    def __init__(self, settings: Settings, bus: EventBus):
        self.settings = settings
        self.bus = bus
        self.worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="lab")
        self.busy: str | None = None
        self.lab: Lab | None = None
        self.store: LabStore | None = None
        self.engine: TriageEngine | None = None
        self.model = make_model(settings.model) if settings.model else None

    # -------------------------------------------------------------- setup
    def _engine(self, lab: Lab, checkpoint_path: Path) -> TriageEngine:
        saver = SqliteSaver(sqlite3.connect(checkpoint_path, check_same_thread=False))
        return TriageEngine(lab, planner=self.settings.planner if self.model else "rules", model=self.model,
                            model_name=self.settings.model or "", policy=PolicyConfig(approval_mode="human"),
                            checkpointer=saver, on_event=self.bus.publish, callbacks=langfuse_callbacks())

    def reset(self) -> str:
        """Build the brief's overnight scenario from scratch and return tonight's run id."""
        from labpilot.demo import setup_http, setup_sim

        data = Path(self.settings.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        store = LabStore(data / f"labpilot-{stamp}.db")
        if self.settings.mode == "sim":
            lab, run_id = setup_sim(store)
        else:
            entries = [DeviceEntry(f"device-{i:02d}", url=u) for i, u in enumerate(self.settings.fleet, 1)]
            lab, run_id = setup_http(store, entries, runner=self.settings.runner,
                                     artifacts_dir=str(data / "runs"), harness_token=self.settings.harness_token)
        if self.store:
            self.store.close()
        self.lab, self.store = lab, store
        self.engine = self._engine(lab, data / f"checkpoints-{stamp}.db")
        self.bus.publish({"kind": "lab_reset", "run_id": run_id, "ts": time.time()})
        return run_id

    def attach_existing(self) -> None:
        """http mode without a demo: drive the fleet as it is."""
        data = Path(self.settings.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        from labpilot.firmware import FirmwareRepo

        store = LabStore(data / "labpilot.db")
        repo = FirmwareRepo.from_dict(store.get_kv("firmware.repo")) if store.get_kv("firmware.repo") \
            else FirmwareRepo.generate(0)
        entries = [DeviceEntry(f"device-{i:02d}", url=u) for i, u in enumerate(self.settings.fleet, 1)]
        self.lab = HttpLab(store, repo, entries, runner=self.settings.runner, artifacts_dir=str(data / "runs"),
                           harness_token=self.settings.harness_token)
        self.store = store
        self.engine = self._engine(self.lab, data / "checkpoints.db")

    # -------------------------------------------------------------- background work
    def submit(self, label: str, fn, *args):
        def job():
            self.busy = label
            self.bus.publish({"kind": "job_started", "job": label, "ts": time.time()})
            try:
                return fn(*args)
            except Exception as e:  # surface failures in the UI instead of losing them in a thread
                self.bus.publish({"kind": "job_failed", "job": label, "error": f"{type(e).__name__}: {e}",
                                  "ts": time.time()})
                raise
            finally:
                self.busy = None
                self.bus.publish({"kind": "job_finished", "job": label, "ts": time.time()})
        return self.worker.submit(job)

    def run_nightly(self, label: str, triage: bool) -> str:
        run_id = self.lab.run_tests(label=label)
        self.bus.publish({"kind": "run_finished", "run_id": run_id, "ts": time.time()})
        if triage:
            self.engine.triage_run(run_id)
        return run_id


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    bus = EventBus()
    pilot = LabPilot(settings, bus)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI):
        bus.loop = asyncio.get_running_loop()
        if settings.mode == "sim" or os.environ.get("LABPILOT_DEMO", "1") == "1":
            pilot.submit("demo setup", pilot.reset)
        else:
            pilot.attach_existing()
        yield
        pilot.worker.shutdown(wait=False, cancel_futures=True)

    app = FastAPI(title="LabPilot", version="0.1.0", lifespan=lifespan)
    app.state.pilot = pilot

    def need_lab() -> tuple[Lab, LabStore, TriageEngine]:
        if not pilot.lab:
            raise HTTPException(status_code=503, detail="lab is starting up")
        return pilot.lab, pilot.store, pilot.engine

    # -------------------------------------------------------------- state
    @app.get("/api/health")
    def health():
        return {"ok": True, "ready": pilot.lab is not None, "busy": pilot.busy}

    @app.get("/api/state")
    def state():
        lab, store, engine = need_lab()
        runs = store.runs(kind="nightly", limit=10)
        return {
            "mode": settings.mode,
            "planner": engine.mode,
            "model": settings.model,
            "busy": pilot.busy,
            "base_build": lab.base_build,
            "candidate_build": lab.candidate_build,
            "latest_run": runs[0]["id"] if runs else None,
            "runs": [{"id": r["id"], "label": r["label"], "created_at": r["created_at"]} for r in runs],
            "pending_approvals": len(store.approvals(status="pending")),
        }

    def device_row(lab: Lab, store: LabStore, d: str) -> dict:
        try:
            info = lab.client(d).lab("GET", "info")
        except Exception as e:  # lab plane down
            info = {"device_id": d, "error": str(e)}
        st = store.device_state(d)
        fw = (info.get("fw") or {}).get("build_id")
        return {"device_id": d, "fw": fw, "role": "candidate" if fw == lab.candidate_build else
                "base" if fw == lab.base_build else "other", "powered": info.get("powered"),
                "booting": info.get("booting"), "uptime_s": info.get("uptime_s"),
                "boot_count": info.get("boot_count"), "circuit": st["circuit"], "locked_by": st["locked_by"],
                "note": st["note"], "failed_recoveries": st["failed_recoveries"],
                "reset_reason": info.get("last_reset_reason")}

    def lab_read(lab: Lab, d: str, path: str, **params) -> dict:
        """Read-only lab-plane call; a dead plane becomes an error field, not a 500."""
        try:
            return lab.client(d).lab("GET", path, params=params or None)
        except Exception as e:
            return {"error": str(e)}

    @app.get("/api/devices")
    def devices():
        lab, store, _ = need_lab()
        return [device_row(lab, store, d) for d in lab.device_ids()]

    @app.get("/api/devices/{device_id}")
    def device_detail(device_id: str, lines: int = 40):
        """One device for the Fleet view: state, heap samples and the serial tail (untrusted device text)."""
        lab, store, _ = need_lab()
        if not lab.has_device(device_id):
            raise HTTPException(404, "no such device")
        serial = lab_read(lab, device_id, "serial", lines=max(1, min(lines, 200)))
        incidents = [{"id": i["id"], "run_id": i["run_id"], "status": i["status"],
                      "category": (i.get("verdict") or {}).get("category")}
                     for i in store.incidents() if device_id in (i["cluster"].get("devices") or [])]
        return {**device_row(lab, store, device_id), "memory": lab_read(lab, device_id, "memory"),
                "serial": serial, "incidents": incidents[:5]}

    @app.get("/api/devices/{device_id}/ping")
    def device_ping(device_id: str):
        lab, _, _ = need_lab()
        if not lab.has_device(device_id):
            raise HTTPException(404, "no such device")
        return {"device_id": device_id, **lab_read(lab, device_id, "ping", count=5)}

    @app.get("/api/firmware/commits")
    def firmware_commits(good: str, bad: str):
        """Commits in (good, bad], oldest first: the range a bisect walks."""
        lab, _, _ = need_lab()
        try:
            commits = lab.repo.commits_between(good, bad)
        except (KeyError, ValueError) as e:
            raise HTTPException(400, str(e)) from None
        return [{"sha": c.sha, "index": c.index, "message": c.message, "author": c.author} for c in commits]

    @app.get("/api/runs/{run_id}")
    def run_detail(run_id: str):
        _, store, _ = need_lab()
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "no such run")
        results = store.results(run_id)
        devices = sorted({r["device_id"] for r in results})
        matrix = {t: {} for t in TEST_NAMES}
        for r in results:
            matrix.setdefault(r["test"], {})[r["device_id"]] = {"status": r["status"], "message": r["message"][:300],
                                                                 "build": r["build_id"]}
        return {"run": run, "devices": devices, "tests": [t for t in TEST_NAMES if matrix.get(t)], "matrix": matrix,
                "quarantined": sorted(store.quarantined_tests())}

    @app.get("/api/runs/{run_id}/timeline")
    def run_timeline(run_id: str):
        """The night at a glance: milestone events only, with payloads trimmed to what the timeline shows."""
        _, store, _ = need_lab()
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "no such run")
        keep = ("incident_opened", "approval_requested", "approval_decided", "security", "verdict")
        out = [{"ts": run["created_at"], "kind": "run_started", "incident_id": None,
                "devices": len((run.get("meta") or {}).get("devices") or [])}]
        for e in store.events(run_id=run_id):
            p = e["payload"] or {}
            if e["kind"] in keep or (e["kind"] == "evidence" and p.get("tier", 0) >= 1 and p.get("ok")):
                out.append({"ts": e["ts"], "kind": e["kind"], "incident_id": e["incident_id"],
                            **{k: p[k] for k in ("tool", "action", "tier", "status", "by", "summary", "source")
                               if k in p}, "category": (p.get("verdict") or {}).get("category")})
        return out

    @app.post("/api/runs")
    def start_run(req: RunRequest):
        need_lab()
        if pilot.busy:
            raise HTTPException(409, f"busy: {pilot.busy}")
        pilot.submit("nightly run", pilot.run_nightly, req.label, req.triage)
        return {"accepted": True}

    @app.post("/api/runs/{run_id}/triage")
    def triage(run_id: str):
        _, store, engine = need_lab()
        if not store.get_run(run_id):
            raise HTTPException(404, "no such run")
        pilot.submit("triage", engine.triage_run, run_id)
        return {"accepted": True}

    @app.post("/api/demo/reset")
    def reset():
        pilot.submit("demo setup", pilot.reset)
        return {"accepted": True}

    # -------------------------------------------------------------- incidents and approvals
    @app.get("/api/incidents")
    def incidents(run_id: str | None = None):
        _, store, _ = need_lab()
        return store.incidents(run_id)

    @app.get("/api/incidents/{incident_id}")
    def incident(incident_id: str):
        _, store, _ = need_lab()
        inc = store.get_incident(incident_id)
        if not inc:
            raise HTTPException(404, "no such incident")
        return {"incident": inc, "events": store.events(incident_id=incident_id),
                "approvals": [a for a in store.approvals() if a["incident_id"] == incident_id]}

    @app.get("/api/approvals")
    def approvals(status: str | None = None):
        _, store, _ = need_lab()
        rows = store.approvals(status=status)
        evidence = {}
        for e in store.events():
            if e["kind"] == "evidence":
                evidence[(e["incident_id"], e["payload"]["id"])] = e["payload"]["summary"]
        for a in rows:
            a["evidence_summaries"] = [{"id": i, "summary": evidence.get((a["incident_id"], i), "")}
                                       for i in a["evidence"]]
        return rows

    @app.post("/api/approvals/{approval_id}/decision")
    def decide(approval_id: str, d: Decision):
        _, store, engine = need_lab()
        rec = store.get_approval(approval_id)
        if not rec:
            raise HTTPException(404, "no such approval")
        if rec["status"] != "pending":
            raise HTTPException(409, f"approval is already {rec['status']}")
        pilot.submit("resume investigation", engine.decide, approval_id, d.approved, d.by, d.comment)
        return {"accepted": True}

    @app.get("/api/report/{run_id}")
    def report(run_id: str):
        _, store, _ = need_lab()
        return morning_report(store, run_id)

    @app.get("/api/oversight")
    def oversight():
        _, store, _ = need_lab()
        decided = [a for a in store.approvals() if a["status"] in ("approved", "rejected")
                   and a["decided_by"] != "auto-policy"]
        latency = [a["decided_at"] - a["requested_at"] for a in decided if a["decided_at"]]
        security = [e for e in store.events() if e["kind"] == "security"]
        return {
            "decided": len(decided),
            "approved": sum(a["status"] == "approved" for a in decided),
            "rejected": sum(a["status"] == "rejected" for a in decided),
            "override_rate": (sum(a["status"] == "rejected" for a in decided) / len(decided)) if decided else None,
            "median_seconds_to_decision": statistics.median(latency) if latency else None,
            "decided_within_10s": (sum(1 for x in latency if x < 10) / len(latency)) if latency else None,
            "security_events": [{"incident_id": e["incident_id"], "ts": e["ts"], **e["payload"]} for e in security],
            "issues": store.issues(status=None),
            "quarantine": store.quarantine_list(),
        }

    # -------------------------------------------------------------- live events
    @app.websocket("/api/events")
    async def events(ws: WebSocket):
        await ws.accept()
        q: asyncio.Queue = asyncio.Queue()
        with bus.lock:
            bus.queues.add(q)
        try:
            while True:
                await ws.send_json(await q.get())
        except WebSocketDisconnect:
            pass
        finally:
            with bus.lock:
                bus.queues.discard(q)

    # -------------------------------------------------------------- dashboard
    if DASHBOARD_DIST.exists():
        app.mount("/assets", StaticFiles(directory=DASHBOARD_DIST / "assets"), name="assets")

        @app.get("/")
        def index():
            return FileResponse(DASHBOARD_DIST / "index.html")

    return app
