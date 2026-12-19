import { useData } from "../api";
import { Args, Card, CategoryTag, Empty, StatusBadge, TierBadge } from "../components";
import type { Approval, Incident, LabEvent } from "../types";

interface Detail {
  incident: Incident;
  events: LabEvent[];
  approvals: Approval[];
}

export function IncidentsView({ runId, version, selected, onSelect }: {
  runId: string | null;
  version: number;
  selected: string | null;
  onSelect: (id: string) => void;
}) {
  const { data: incidents } = useData<Incident[]>(runId ? `/api/incidents?run_id=${runId}` : null, version);
  const current = selected ?? incidents?.[0]?.id ?? null;
  return (
    <div className="split">
      <Card title="Incidents">
        {!incidents?.length && <Empty>No incidents for this run.</Empty>}
        <ul className="inc-list">
          {incidents?.map((inc) => (
            <li key={inc.id} className={inc.id === current ? "active" : ""} onClick={() => onSelect(inc.id)}>
              <div className="report-top">
                <CategoryTag category={inc.verdict?.category} />
                <StatusBadge status={inc.status} />
              </div>
              <div className="small">
                {inc.cluster.scope === "device"
                  ? `${inc.cluster.failures.length} failures on ${inc.cluster.device_id}`
                  : `${inc.cluster.test} on ${inc.cluster.devices.length} device(s)`}
              </div>
              <div className="muted small mono">{inc.id}</div>
            </li>
          ))}
        </ul>
      </Card>
      {current ? <IncidentDetail id={current} version={version} /> : <div />}
    </div>
  );
}

function IncidentDetail({ id, version }: { id: string; version: number }) {
  const { data } = useData<Detail>(`/api/incidents/${id}`, version);
  if (!data) return <Card><Empty>Loading…</Empty></Card>;
  const { incident: inc, events } = data;
  const v = inc.verdict;
  const g = inc.grounding;
  const stats = (inc.stats ?? {}) as Record<string, any>;
  return (
    <Card title={<span className="mono">{inc.id}</span>} actions={<StatusBadge status={inc.status} />}>
      <div className="failures">
        <h3>Failures</h3>
        <table className="tbl">
          <tbody>
            {inc.cluster.failures.map((f) => (
              <tr key={f.result_id}>
                <td className="mono small">{f.device_id}</td>
                <td className="small">{f.test}</td>
                <td className="mono small muted">{f.message.split("\n")[0]}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {v && (
        <div className="verdict">
          <div className="report-top">
            <CategoryTag category={v.category} />
            {v.sub_cause && <span className="muted small">{v.sub_cause.replace(/_/g, " ")}</span>}
            <span className="muted small">confidence {(v.confidence * 100).toFixed(0)}%</span>
            <span className="muted small">planner: {String(stats.planner ?? inc.planner)}</span>
          </div>
          <p>{v.summary}</p>
          {g && (
            <p className={`grounding ${g.grounded ? "ok" : "bad"}`}>
              <span aria-hidden>{g.grounded ? "✓" : "✕"}</span> {g.grounded ? "Grounded" : "Not grounded"}: {g.reason}
            </p>
          )}
          <p className="muted small">
            {String(stats.tool_calls ?? 0)} tool calls · {String(stats.executed ?? 0)} executed · {String(stats.denied ?? 0)} denied ·{" "}
            {String(stats.rejected ?? 0)} rejected · {String(stats.lab_seconds ?? 0)} s of lab time
            {stats.usage?.total_tokens ? ` · ${stats.usage.total_tokens} tokens` : ""}
            {stats.fallback ? " · fell back to rules" : ""}
          </p>
        </div>
      )}
      <h3>Investigation</h3>
      <ol className="timeline">
        {events.map((e) => (
          <TimelineItem key={e.id} e={e} />
        ))}
      </ol>
    </Card>
  );
}

function TimelineItem({ e }: { e: LabEvent }) {
  const p = e.payload ?? {};
  switch (e.kind) {
    case "incident_opened":
      return <li className="tl tl-muted">Incident opened with {p.cluster?.failures?.length} failure(s)</li>;
    case "plan":
      if (!p.note && !(p.calls?.length)) return null;
      return (
        <li className="tl">
          <span className={`pill planner-${p.planner}`}>{p.planner}</span> {p.note}
        </li>
      );
    case "policy":
      if (p.decision === "allow") return null;
      return (
        <li className={`tl ${p.decision === "deny" ? "tl-bad" : "tl-warn"}`}>
          <span className="pill">{p.decision === "deny" ? "policy: denied" : "policy: needs approval"}</span>{" "}
          <span className="mono">{p.action}</span> {p.reason}
        </li>
      );
    case "evidence":
      return (
        <li className={`tl ${p.ok ? "" : "tl-bad"}`}>
          <span className="pill mono">{p.id}</span> <TierBadge tier={p.tier} /> <span className="mono">{p.tool}</span>
          <span className="muted small"> {Object.values(p.args ?? {}).filter((x) => x !== null && x !== "").join(", ")}</span>
          <div className="small">{p.summary}</div>
          {Object.entries(p.untrusted ?? {}).map(([src, text]) => (
            <details key={src}>
              <summary className="small muted">untrusted output from {src}</summary>
              <pre className="console">{String(text)}</pre>
            </details>
          ))}
        </li>
      );
    case "approval_requested":
      return (
        <li className="tl tl-warn">
          <span className="pill">approval requested</span> <span className="mono">{p.action}</span>
          <Args args={p.args ?? {}} />
        </li>
      );
    case "approval_decided":
      return (
        <li className="tl">
          <span className="pill">human decision</span> {p.status} by {p.by}
          {p.comment ? `: "${p.comment}"` : ""}
        </li>
      );
    case "security":
      return (
        <li className="tl tl-bad">
          <span className="pill">security</span>{" "}
          {p.kind === "suspected_injection"
            ? `possible prompt injection in ${p.source}`
            : `blocked ${p.action}: ${p.reason}`}
        </li>
      );
    case "fallback":
      return <li className="tl tl-warn">Model unavailable ({p.reason}); continuing with the rule planner</li>;
    case "handoff":
      return <li className="tl">Rules were not confident; handing over to the model</li>;
    case "budget":
      return <li className="tl tl-warn">{p.reason}</li>;
    case "verdict":
      return (
        <li className="tl tl-muted">
          Verdict: <CategoryTag category={p.verdict?.category} /> ({p.status})
        </li>
      );
    default:
      return null;
  }
}
