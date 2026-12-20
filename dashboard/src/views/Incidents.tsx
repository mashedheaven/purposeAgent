import type { ReactNode } from "react";
import { useData } from "../api";
import { Args, Badge, Card, CategoryTag, Chip, Empty, Ev, PageHead, StatusBadge, TierBadge, Tl, type Tone } from "../components";
import type { Approval, Incident, LabEvent } from "../types";

interface Detail {
  incident: Incident;
  events: LabEvent[];
  approvals: Approval[];
}

export function IncidentsView({ runId, runLabel, version, selected, onSelect, onBisect }: {
  runId: string | null;
  runLabel?: string;
  version: number;
  selected: string | null;
  onSelect: (id: string) => void;
  onBisect: (incidentId: string) => void;
}) {
  const { data: incidents } = useData<Incident[]>(runId ? `/api/incidents?run_id=${runId}` : null, version);
  const current = selected && incidents?.some((i) => i.id === selected) ? selected : incidents?.[0]?.id ?? null;
  return (
    <>
      <PageHead title="Incidents" sub={`${runLabel ?? runId ?? "no run"} · ${incidents?.length ?? 0} incidents`} />
      <div className="flow">
        <Card className="side" title="This run">
          {!incidents?.length && <Empty>No incidents for this run.</Empty>}
          <ul className="inc-list">
            {incidents?.map((inc) => (
              <li key={inc.id}>
                <button className={`inc-item ${inc.id === current ? "active" : ""}`} onClick={() => onSelect(inc.id)}>
                  <span className="row">
                    <CategoryTag category={inc.verdict?.category} />
                    <StatusBadge status={inc.status} />
                  </span>
                  <span>{describe(inc)}</span>
                  <span className="mono muted">{inc.id}</span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        {current ? <IncidentDetail id={current} version={version} onBisect={onBisect} /> : <div className="grow" />}
      </div>
    </>
  );
}

export const describe = (inc: Incident) =>
  inc.cluster.scope === "device"
    ? `${inc.cluster.failures.length} failure${inc.cluster.failures.length === 1 ? "" : "s"} on ${inc.cluster.device_id}`
    : `${inc.cluster.test} on ${inc.cluster.devices.length} device${inc.cluster.devices.length === 1 ? "" : "s"}`;

function IncidentDetail({ id, version, onBisect }: { id: string; version: number; onBisect: (id: string) => void }) {
  const { data } = useData<Detail>(`/api/incidents/${id}`, version);
  if (!data || data.incident.id !== id) return <Card className="grow"><Empty>Loading…</Empty></Card>;
  const { incident: inc, events } = data;
  const v = inc.verdict;
  const g = inc.grounding;
  const stats = (inc.stats ?? {}) as Record<string, any>;
  const labMin = Number(stats.lab_seconds ?? 0) / 60;
  return (
    <Card className="grow" title={<span className="mono" style={{ fontSize: 14 }}>{inc.id}</span>} actions={<StatusBadge status={inc.status} />}>
      <div className="section">
        <h3>Failures</h3>
        <div className="scroll-x">
          <table className="tbl tight">
            <tbody>
              {inc.cluster.failures.map((f) => (
                <tr key={f.result_id}>
                  <td className="mono">{f.device_id}</td>
                  <td style={{ fontSize: 13 }}>{f.test}</td>
                  <td className="mono muted">{f.message.split("\n")[0]}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
      {v && (
        <div className={`verdict v-${v.category}`}>
          <div className="row wider">
            <CategoryTag category={v.category} />
            {v.sub_cause && <span className="small">{v.sub_cause.replace(/_/g, " ")}</span>}
            <span className="small">confidence {(v.confidence * 100).toFixed(0)}%</span>
            <span className="small">planner: {String(stats.planner ?? inc.planner)}</span>
          </div>
          <p>
            {v.summary}{" "}
            {v.evidence_ids.map((e) => <span key={e}><Ev id={e} /> </span>)}
          </p>
          {g && (
            <p className={`grounding ${g.grounded ? "ok" : "bad"}`}>
              <span aria-hidden>{g.grounded ? "✓" : "✕"}</span> {g.grounded ? "Grounded" : "Not grounded"}: {g.reason}
            </p>
          )}
          <span className="small">
            {String(stats.tool_calls ?? 0)} tool calls · {String(stats.executed ?? 0)} executed · {String(stats.denied ?? 0)} blocked ·{" "}
            {String(stats.rejected ?? 0)} rejected · {labMin >= 1 ? `${Math.round(labMin)} min` : `${Math.round(labMin * 60)} s`} of lab time
            {stats.usage?.total_tokens ? ` · ${stats.usage.total_tokens} tokens` : ""}
            {stats.fallback ? " · fell back to rules" : ""}
          </span>
        </div>
      )}
      <h3>Investigation</h3>
      <ol className="timeline">
        {events.map((e) => {
          const row = timelineRow(e, () => onBisect(inc.id));
          return row && <Tl key={e.id} ts={e.ts} tone={row[0]}>{row[1]}</Tl>;
        })}
      </ol>
    </Card>
  );
}

const plain = (text: ReactNode) => <span className="small">{text}</span>;

/** Each stored event becomes one timeline row, or nothing when it would only add noise. */
function timelineRow(e: LabEvent, openBisect: () => void): [Tone, ReactNode] | null {
  const p = e.payload ?? {};
  switch (e.kind) {
    case "incident_opened": {
      const c = p.cluster ?? {};
      const builds = new Set((c.failures ?? []).map((f: { build_id: string }) => f.build_id));
      return ["neutral", plain(`Incident opened with ${c.failures?.length ?? 0} failure(s)${builds.size === 1 ? `, all on ${[...builds][0]}` : ""}`)];
    }
    case "plan":
      if (!p.note) return null;
      return ["info", <span className="row"><Chip>{p.planner}</Chip>{plain(p.note)}</span>];
    case "policy":
      if (p.decision === "allow" || p.decision === "needs_approval") return null; // approval_requested says it better
      return ["critical", <span className="row"><Badge tone="critical">Blocked</Badge><span className="mono">{p.action}</span>{plain(p.reason)}</span>];
    case "evidence":
      return [
        p.ok ? "neutral" : "serious",
        <>
          <span className="row">
            <Ev id={p.id} />
            <TierBadge tier={p.tier} />
            <span className="mono">{p.tool}</span>
            {plain(Object.values(p.args ?? {}).filter((x) => x !== null && x !== "").join(" · "))}
          </span>
          {plain(p.summary)}
          {Object.entries(p.untrusted ?? {}).map(([src, text]) => (
            <details key={src}>
              <summary className="small">Untrusted output from {src}</summary>
              <pre className="console" style={{ marginTop: 8 }}>{String(text)}</pre>
            </details>
          ))}
          {p.tool === "bisect_firmware" && p.ok && <button className="link" onClick={openBisect}>Open the bisect</button>}
        </>,
      ];
    case "approval_requested":
      return [
        "warning",
        <>
          <span className="row"><Badge tone="warning">Needs approval</Badge><span className="mono">{p.action}</span></span>
          <Args args={p.args ?? {}} />
        </>,
      ];
    case "approval_decided":
      return [
        p.status === "approved" ? "good" : "critical",
        <span className="row"><Chip>human decision</Chip>{plain(`${p.status === "approved" ? "Approved" : "Rejected"} by ${p.by}${p.comment ? `: “${p.comment}”` : ""}`)}</span>,
      ];
    case "security":
      return [
        "critical",
        <span className="row">
          <Badge tone="critical" icon="!">Security</Badge>
          {plain(p.kind === "suspected_injection"
            ? `Possible prompt injection in ${p.source}. Treated as data; nothing ran.`
            : `Blocked ${p.action}: ${p.reason}`)}
        </span>,
      ];
    case "fallback":
      return ["warning", plain(`Model unavailable (${p.reason}); continuing with the rule planner`)];
    case "handoff":
      return ["info", plain("Rules were not confident; handing over to the model")];
    case "budget":
      return ["warning", plain(p.reason)];
    case "verdict":
      return [
        p.status === "resolved" ? "good" : "serious",
        <span className="row">{plain("Verdict")}<CategoryTag category={p.verdict?.category} />{plain(p.status?.replace(/_/g, " "))}</span>,
      ];
    default:
      return null;
  }
}
