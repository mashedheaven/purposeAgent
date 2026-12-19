import { useEffect, useState } from "react";
import { postJSON, useData, useLive } from "./api";
import { Empty } from "./components";
import type { Device, LabState } from "./types";
import { ApprovalsView } from "./views/Approvals";
import { IncidentsView } from "./views/Incidents";
import { OversightView } from "./views/Oversight";
import { ReportView } from "./views/Report";
import { ResultsView } from "./views/Results";

type Tab = "report" | "incidents" | "approvals" | "results" | "oversight";

export default function App() {
  const live = useLive();
  const { data: state, error } = useData<LabState>("/api/state", live.version);
  const { data: devices } = useData<Device[]>(state ? "/api/devices" : null, live.version);
  const [tab, setTab] = useState<Tab>("report");
  const [runId, setRunId] = useState<string | null>(null);
  const [incident, setIncident] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  useEffect(() => {
    if (state?.latest_run && (!runId || !state.runs.some((r) => r.id === runId))) setRunId(state.latest_run);
  }, [state, runId]);

  useEffect(() => {
    const ev = live.last;
    if (ev?.kind === "job_failed") setToast(`${ev.job} failed: ${ev.error}`);
    if (ev?.kind === "lab_reset") {
      setRunId(null);
      setIncident(null);
    }
  }, [live.last]);

  const open = (id: string) => {
    setIncident(id);
    setTab("incidents");
  };
  const act = (fn: () => Promise<unknown>) => fn().catch((e) => setToast(String(e)));

  if (!state) {
    return (
      <div className="boot">
        <h1>LabPilot</h1>
        <Empty>{error ? "Starting the lab…" : "Connecting…"}</Empty>
      </div>
    );
  }

  const tabs: [Tab, string][] = [
    ["report", "Morning report"],
    ["incidents", "Incidents"],
    ["approvals", `Approvals${state.pending_approvals ? ` (${state.pending_approvals})` : ""}`],
    ["results", "Results"],
    ["oversight", "Oversight"],
  ];

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo" aria-hidden>◧</span> LabPilot
          <span className="chip">{state.mode === "sim" ? "simulated lab" : "HTTP fleet"}</span>
          <span className="chip">planner: {state.planner}{state.model ? ` · ${state.model}` : ""}</span>
        </div>
        <div className="top-actions">
          {state.busy && <span className="busy"><span className="spinner" aria-hidden /> {state.busy}…</span>}
          <select className="input" value={runId ?? ""} onChange={(e) => setRunId(e.target.value)} aria-label="Run">
            {state.runs.map((r) => (
              <option key={r.id} value={r.id}>{r.label} ({r.id})</option>
            ))}
          </select>
          <button className="btn" disabled={!!state.busy} onClick={() => act(() => postJSON("/api/runs", { label: "manual nightly" }))}>
            Run nightly
          </button>
          {state.mode === "sim" && (
            <button className="btn" disabled={!!state.busy} onClick={() => act(() => postJSON("/api/demo/reset"))}>
              Reset demo
            </button>
          )}
          <span className={`live ${live.connected ? "on" : ""}`} title={live.connected ? "live" : "reconnecting"}>
            {live.connected ? "● live" : "○ offline"}
          </span>
        </div>
      </header>

      <div className="layout">
        <aside className="sidebar">
          <h2>Fleet</h2>
          <ul className="fleet">
            {devices?.map((d) => (
              <li key={d.device_id}>
                <span className="mono">{d.device_id}</span>
                <span className={`build-role ${d.role === "candidate" ? "cand" : ""}`}>{d.fw?.replace("fw-", "")}</span>
                <DeviceStatus d={d} />
              </li>
            ))}
          </ul>
          <dl className="builds small">
            <dt>Known good</dt>
            <dd className="mono">{state.base_build}</dd>
            <dt>Candidate</dt>
            <dd className="mono">{state.candidate_build}</dd>
          </dl>
        </aside>

        <main className="main">
          <nav className="tabs" role="tablist">
            {tabs.map(([key, label]) => (
              <button key={key} role="tab" aria-selected={tab === key} className={tab === key ? "tab active" : "tab"}
                onClick={() => setTab(key)}>
                {label}
              </button>
            ))}
          </nav>
          {toast && (
            <div className="toast" onClick={() => setToast(null)}>
              {toast} <span className="muted">(click to dismiss)</span>
            </div>
          )}
          {tab === "report" && <ReportView runId={runId} version={live.version} onOpen={open} />}
          {tab === "incidents" && <IncidentsView runId={runId} version={live.version} selected={incident} onSelect={setIncident} />}
          {tab === "approvals" && <ApprovalsView version={live.version} onOpen={open} onDecided={live.bump} />}
          {tab === "results" && <ResultsView runId={runId} version={live.version} />}
          {tab === "oversight" && <OversightView version={live.version} />}
        </main>
      </div>
    </div>
  );
}

function DeviceStatus({ d }: { d: Device }) {
  let tone = "good", icon = "✓", label = "Up";
  if (d.circuit === "open") [tone, icon, label] = ["critical", "✕", "Fenced"];
  else if (d.locked_by) [tone, icon, label] = ["warning", "◆", "Locked"];
  else if (d.powered === false) [tone, icon, label] = ["critical", "✕", "Off"];
  else if (d.booting) [tone, icon, label] = ["warning", "…", "Booting"];
  return (
    <span className={`status status-${tone} small`} title={d.note ?? `boots: ${d.boot_count}`}>
      <span className="status-icon" aria-hidden>{icon}</span>
      {label}
    </span>
  );
}
