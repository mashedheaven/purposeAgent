import { useData } from "../api";
import { Badge, Card, Chip, clock, Empty, PageHead, Tile } from "../components";
import type { Approval, Oversight } from "../types";

const pct = (v: number | null) => (v === null ? "–" : `${Math.round(v * 100)}%`);

export const SEVERITY_TONE: Record<string, "critical" | "serious" | "warning" | "neutral"> = {
  critical: "critical", high: "serious", medium: "warning", low: "neutral",
};

export function OversightView({ version, onIssue }: { version: number; onIssue: (id: string) => void }) {
  const { data } = useData<Oversight>("/api/oversight", version);
  const { data: approvals } = useData<Approval[]>("/api/approvals", version);
  if (!data) return <Card><Empty>Loading…</Empty></Card>;
  const median = data.median_seconds_to_decision;
  const fast = data.decided_within_10s;
  const nights = perNight(approvals ?? []);
  const peak = Math.max(1, ...nights.map(([, a, r]) => a + r));
  return (
    <>
      <PageHead title="Oversight" sub="How people use the approval gate, and what the gate stopped" />
      <Card>
        <p className="small" style={{ fontSize: 13, maxWidth: 760 }}>
          Approvals that are always granted, and granted fast, mean the gate is not doing its job. These numbers watch
          for that automation bias, as IMDA’s agentic-AI framework asks.
        </p>
        <div className="tiles">
          <Tile label="Decisions" value={data.decided} hint={`${data.approved} approved, ${data.rejected} rejected`} />
          <Tile label="Override rate" value={pct(data.override_rate)} hint="agent proposals you rejected" tone="info" />
          <Tile label="Median time to decide" hint="from request to decision"
            value={median === null ? "–" : median < 90 ? `${median.toFixed(0)} s` : `${(median / 60).toFixed(1)} min`} />
          <Tile label="Decided within 10 s" value={pct(fast)} hint="possible rubber-stamping"
            tone={fast === null ? undefined : fast > 0.5 ? "warning" : "good"} />
        </div>
        {nights.length > 0 && (
          <div className="section" style={{ gap: 8 }}>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <span className="small">Decisions per night</span>
              <span className="legend">
                <span><span className="key ok" aria-hidden /> approved</span>
                <span><span className="key no" aria-hidden /> rejected</span>
              </span>
            </div>
            <div className="bars" role="img" aria-label={`Decisions per night: ${nights.map(([d, a, r]) => `${d} ${a} approved ${r} rejected`).join(", ")}`}>
              {nights.map(([day, a, r]) => (
                <div key={day}>
                  <div className="bar-stack">
                    <span className="ok" style={{ height: (a / peak) * 92 }} />
                    <span className="no" style={{ height: (r / peak) * 92 }} />
                  </div>
                  <span className="mono muted" style={{ fontSize: 10 }}>{day}</span>
                </div>
              ))}
            </div>
          </div>
        )}
      </Card>
      <Card title={`Security events (${data.security_events.length})`}>
        {data.security_events.length === 0 && <Empty>No blocked actions or suspected injections.</Empty>}
        <div className="scroll-x">
          <table className="tbl ruled">
            <tbody>
              {data.security_events.map((s, i) => (
                <tr key={i}>
                  <td><Badge tone="critical" icon="!">{s.kind.replace(/_/g, " ")}</Badge></td>
                  <td style={{ fontSize: 13 }}>{s.kind === "suspected_injection" ? `in ${s.source}` : `${s.action}: ${s.reason}`}</td>
                  <td className="mono muted">{s.incident_id}</td>
                  <td className="mono muted">{clock(s.ts)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
      <div className="flow">
        <Card className="half" title={`Issues filed (${data.issues.length})`}>
          {data.issues.length === 0 && <Empty>None.</Empty>}
          {data.issues.map((i) => (
            <button key={i.id} className="issue-link" onClick={() => onIssue(i.id)}>
              <span className="row">
                <span className="mono" style={{ color: "var(--accent)" }}>{i.id}</span>
                <Badge tone={SEVERITY_TONE[i.severity] ?? "neutral"} icon="!">{cap(i.severity)}</Badge>
              </span>
              <span>{i.title}</span>
            </button>
          ))}
        </Card>
        <Card className="half" title={`Quarantined tests (${data.quarantine.length})`}>
          {data.quarantine.length === 0 && <Empty>None.</Empty>}
          {data.quarantine.map((q) => (
            <div key={q.test} className="issue-link" style={{ cursor: "default" }}>
              <span className="strong">{q.test}</span>
              <span className="small">
                {q.reason} · {new Date(q.created_at * 1000).toLocaleDateString([], { day: "numeric", month: "short" })} · {q.incident_id}
              </span>
            </div>
          ))}
        </Card>
      </div>
      <div className="row">
        <Chip>IMDA Model AI Governance Framework for Agentic AI</Chip>
        <Chip>OWASP Agentic Top 10 · ASI01–ASI10</Chip>
        <Chip mono>docs/governance.md</Chip>
      </div>
    </>
  );
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1);

/** Human decisions grouped by local day, oldest first, last seven days with any decisions. */
function perNight(approvals: Approval[]): [string, number, number][] {
  const days = new Map<string, [number, number, number]>();
  for (const a of approvals) {
    if (!a.decided_at || a.decided_by === "auto-policy" || (a.status !== "approved" && a.status !== "rejected")) continue;
    const d = new Date(a.decided_at * 1000);
    const key = d.toLocaleDateString([], { day: "numeric", month: "short" });
    const cur = days.get(key) ?? [d.getTime(), 0, 0];
    if (a.status === "approved") cur[1]++;
    else cur[2]++;
    days.set(key, cur);
  }
  return [...days.entries()].sort((x, y) => x[1][0] - y[1][0]).slice(-7).map(([k, [, a, r]]) => [k, a, r]);
}
