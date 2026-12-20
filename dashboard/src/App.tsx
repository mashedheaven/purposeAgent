import { useEffect, useState } from "react";
import { postJSON, useData, useLive } from "./api";
import { DeviceState, Logo, shortBuild } from "./components";
import type { Device, LabState } from "./types";
import { ApprovalsView } from "./views/Approvals";
import { BisectView } from "./views/Bisect";
import { BootView } from "./views/Boot";
import { FleetView } from "./views/Fleet";
import { IncidentsView } from "./views/Incidents";
import { IssueView } from "./views/Issue";
import { OversightView } from "./views/Oversight";
import { ReportView } from "./views/Report";
import { ResultsView } from "./views/Results";

type Tab = "report" | "incidents" | "approvals" | "results" | "oversight";
/** Detail pages live under a tab, so the tab bar still says where you are. */
type Page = Tab | "bisect" | "fleet" | "issue";
const PARENT: Record<Page, Tab | null> = {
  report: "report", incidents: "incidents", approvals: "approvals", results: "results", oversight: "oversight",
  bisect: "incidents", issue: "oversight", fleet: null,
};

export default function App() {
  const live = useLive();
  const { data: state, error } = useData<LabState>("/api/state", live.version);
  const { data: devices } = useData<Device[]>(state ? "/api/devices" : null, live.version);
  const [page, setPage] = useState<Page>("report");
  const [runId, setRunId] = useState<string | null>(null);
  const [incident, setIncident] = useState<string | null>(null);
  const [device, setDevice] = useState<string | null>(null);
  const [issue, setIssue] = useState<string | null>(null);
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
      setIssue(null);
    }
  }, [live.last]);

  useEffect(() => window.scrollTo({ top: 0 }), [page]);

  const go = {
    incident: (id: string) => {
      setIncident(id);
      setPage("incidents");
    },
    bisect: (id: string) => {
      setIncident(id);
      setPage("bisect");
    },
    device: (id: string) => {
      setDevice(id);
      setPage("fleet");
    },
    issue: (id: string) => {
      setIssue(id);
      setPage("issue");
    },
    tab: (t: Tab) => setPage(t),
  };
  const act = (fn: () => Promise<unknown>) => fn().catch((e) => setToast(String(e)));

  if (!state) return <BootView live={live.connected} version={live.version} unreachable={!!error} />;

  const tabs: [Tab, string][] = [
    ["report", "Morning report"],
    ["incidents", "Incidents"],
    ["approvals", "Approvals"],
    ["results", "Results"],
    ["oversight", "Oversight"],
  ];
  const runs = state.runs;
  const candidates = devices?.filter((d) => d.role === "candidate").map((d) => d.device_id) ?? [];

  return (
    <div className="app">
      <header className="topbar">
        <div className="top-left">
          <button className="brand" onClick={() => go.tab("report")}>
            <Logo /> LabPilot
          </button>
          <span className="chip">{state.mode === "sim" ? "simulated lab" : "HTTP fleet"}</span>
          <span className="chip mono">planner: {state.planner}{state.model ? ` · ${state.model}` : ""}</span>
        </div>
        <div className="top-actions">
          {state.busy && <span className="busy"><span className="spinner" aria-hidden /> {state.busy}…</span>}
          <label className="field inline">
            Run
            <select className="input" value={runId ?? ""} onChange={(e) => setRunId(e.target.value)}>
              {runs.map((r) => (
                <option key={r.id} value={r.id}>{r.label} · {r.id}</option>
              ))}
            </select>
          </label>
          <button className="btn" disabled={!!state.busy} onClick={() => act(() => postJSON("/api/runs", { label: "manual nightly" }))}>
            Run nightly
          </button>
          {state.mode === "sim" && (
            <button className="btn" disabled={!!state.busy} onClick={() => act(() => postJSON("/api/demo/reset"))}>
              Reset demo
            </button>
          )}
          <span className={`live ${live.connected ? "on" : ""}`}>{live.connected ? "Live" : "Reconnecting"}</span>
        </div>
      </header>

      <div className="layout">
        <aside className="sidebar">
          <section className="glass fleet-box">
            <div className="fleet-head">
              <h2>Fleet</h2>
              <span className="small">{devices?.length ?? "…"} devices</span>
            </div>
            {devices?.map((d) => (
              <button key={d.device_id} className={`fleet-item ${page === "fleet" && device === d.device_id ? "active" : ""}`}
                onClick={() => go.device(d.device_id)}>
                <span className="mono">{d.device_id}</span>
                <DeviceState d={d} />
                <span className={`fw ${d.role === "candidate" ? "cand" : ""}`}>
                  fw {shortBuild(d.fw) || "?"}{d.role === "candidate" ? " · candidate" : ""}
                </span>
              </button>
            ))}
          </section>
          <dl className="glass builds">
            <dt>Known good</dt>
            <dd className="good-ink">{state.base_build ?? "–"}</dd>
            <dt>Candidate</dt>
            <dd className="cand">{state.candidate_build ?? "–"}</dd>
            {candidates.length > 0 && (
              <>
                <dt>Canaries</dt>
                <dd>{candidates.join(" · ")}</dd>
              </>
            )}
          </dl>
        </aside>

        <main className="main">
          <nav className="glass tabs" aria-label="Sections">
            {tabs.map(([key, label]) => (
              <button key={key} className={PARENT[page] === key ? "tab active" : "tab"}
                aria-current={PARENT[page] === key ? "page" : undefined} onClick={() => go.tab(key)}>
                {label}
                {key === "approvals" && state.pending_approvals > 0 && <span className="count">{state.pending_approvals}</span>}
              </button>
            ))}
          </nav>
          {toast && (
            <div className="toast" role="alert" onClick={() => setToast(null)}>
              {toast} <span className="muted">(click to dismiss)</span>
            </div>
          )}
          {page === "report" && (
            <ReportView state={state} devices={devices ?? []} runId={runId} version={live.version}
              onOpen={go.incident} onApprovals={() => go.tab("approvals")} onError={setToast} />
          )}
          {page === "incidents" && (
            <IncidentsView runId={runId} runLabel={runs.find((r) => r.id === runId)?.label} version={live.version}
              selected={incident} onSelect={setIncident} onBisect={go.bisect} />
          )}
          {page === "bisect" && incident && (
            <BisectView incidentId={incident} version={live.version} onBack={() => go.incident(incident)}
              onIssue={go.issue} />
          )}
          {page === "approvals" && <ApprovalsView version={live.version} onOpen={go.incident} onDecided={live.bump} />}
          {page === "results" && <ResultsView runId={runId} version={live.version} onOpen={go.incident} />}
          {page === "fleet" && (
            <FleetView devices={devices ?? []} selected={device ?? devices?.[0]?.device_id ?? null}
              version={live.version} onSelect={setDevice} onOpen={go.incident} />
          )}
          {page === "oversight" && <OversightView version={live.version} onIssue={go.issue} />}
          {page === "issue" && issue && (
            <IssueView issueId={issue} version={live.version} onBack={() => go.tab("oversight")}
              onOpen={go.incident} onBisect={go.bisect} />
          )}
        </main>
      </div>
    </div>
  );
}
