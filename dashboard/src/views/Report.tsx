import { postJSON, useData } from "../api";
import { Card, CategoryTag, Empty, StatusBadge } from "../components";
import type { Report } from "../types";

export function ReportView({ runId, version, onOpen }: { runId: string | null; version: number; onOpen: (id: string) => void }) {
  const { data } = useData<Report>(runId ? `/api/report/${runId}` : null, version);
  if (!runId) return <Empty>No nightly run yet.</Empty>;
  if (!data) return <Empty>Loading…</Empty>;
  return (
    <Card
      title="Morning report"
      actions={
        data.items.length === 0 ? (
          <button className="btn primary" onClick={() => postJSON(`/api/runs/${runId}/triage`)}>
            Triage this run
          </button>
        ) : null
      }
    >
      <p className="headline">{data.headline}</p>
      {data.items.length === 0 && (
        <Empty>Not triaged yet. Triage clusters the failures into incidents and investigates each one.</Empty>
      )}
      <ol className="report">
        {data.items.map((it) => (
          <li key={it.incident_id} onClick={() => onOpen(it.incident_id)} className="report-item">
            <div className="report-top">
              <CategoryTag category={it.category} />
              <StatusBadge status={it.status} />
              {it.grounded === false && <span className="muted small">not grounded in evidence</span>}
            </div>
            <p className="report-summary">{it.summary}</p>
            <p className="muted small">
              {it.scope} · {it.actions}
            </p>
          </li>
        ))}
      </ol>
    </Card>
  );
}
