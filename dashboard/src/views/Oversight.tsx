import { useData } from "../api";
import { ago, Card, Empty } from "../components";
import type { Oversight } from "../types";

function Tile({ label, value, hint }: { label: string; value: string; hint: string }) {
  return (
    <div className="tile">
      <div className="tile-label">{label}</div>
      <div className="tile-value">{value}</div>
      <div className="tile-hint">{hint}</div>
    </div>
  );
}

const pct = (v: number | null) => (v === null ? "–" : `${Math.round(v * 100)}%`);

export function OversightView({ version }: { version: number }) {
  const { data } = useData<Oversight>("/api/oversight", version);
  if (!data) return <Empty>Loading…</Empty>;
  const median = data.median_seconds_to_decision;
  return (
    <div className="stack">
      <Card title="Human oversight">
        <p className="muted small">
          Tracks how people use the approval gate. IMDA's agentic-AI framework asks operators to watch for automation
          bias: approvals that are always granted, and granted fast, mean the gate is not doing its job.
        </p>
        <div className="tiles">
          <Tile label="Decisions" value={String(data.decided)} hint={`${data.approved} approved, ${data.rejected} rejected`} />
          <Tile label="Override rate" value={pct(data.override_rate)} hint="share of agent proposals rejected" />
          <Tile
            label="Median time to decide"
            value={median === null ? "–" : median < 90 ? `${median.toFixed(0)} s` : `${(median / 60).toFixed(1)} min`}
            hint="from request to decision"
          />
          <Tile label="Decided within 10 s" value={pct(data.decided_within_10s)} hint="possible rubber-stamping" />
        </div>
      </Card>
      <Card title={`Security events (${data.security_events.length})`}>
        {data.security_events.length === 0 && <Empty>No blocked actions or suspected injections.</Empty>}
        <table className="tbl">
          <tbody>
            {data.security_events.map((s, i) => (
              <tr key={i}>
                <td><span className="status status-critical"><span className="status-icon">!</span>{s.kind.replace(/_/g, " ")}</span></td>
                <td className="small">{s.kind === "suspected_injection" ? `in ${s.source}` : `${s.action}: ${s.reason}`}</td>
                <td className="mono small muted">{s.incident_id}</td>
                <td className="muted small">{ago(s.ts)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <div className="split even">
        <Card title={`Issues filed (${data.issues.length})`}>
          {data.issues.length === 0 && <Empty>None.</Empty>}
          {data.issues.map((i) => (
            <details key={i.id} className="issue">
              <summary>
                <span className="mono">{i.id}</span> {i.title} <span className="muted small">({i.severity})</span>
              </summary>
              <pre className="issue-body">{i.body}</pre>
            </details>
          ))}
        </Card>
        <Card title={`Quarantined tests (${data.quarantine.length})`}>
          {data.quarantine.length === 0 && <Empty>None.</Empty>}
          <ul className="plain">
            {data.quarantine.map((q) => (
              <li key={q.test} className="small">
                <span className="strong">{q.test}</span>: {q.reason}
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </div>
  );
}
