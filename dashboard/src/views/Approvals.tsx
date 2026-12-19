import { useState } from "react";
import { ago, Args, Card, Empty, StatusBadge, TierBadge } from "../components";
import { postJSON, useData } from "../api";
import type { Approval } from "../types";

export function ApprovalsView({ version, onOpen, onDecided }: {
  version: number;
  onOpen: (incidentId: string) => void;
  onDecided: () => void;
}) {
  const { data } = useData<Approval[]>("/api/approvals", version);
  const pending = data?.filter((a) => a.status === "pending") ?? [];
  const decided = (data?.filter((a) => a.status !== "pending") ?? []).reverse();
  return (
    <div className="stack">
      <Card title={`Waiting for you (${pending.length})`}>
        {pending.length === 0 && <Empty>Nothing to approve. Tier-2 and tier-3 actions appear here before they run.</Empty>}
        {pending.map((a) => (
          <ApprovalCard key={a.id} a={a} onOpen={onOpen} onDecided={onDecided} />
        ))}
      </Card>
      <Card title="Decided">
        {decided.length === 0 && <Empty>No decisions yet.</Empty>}
        <table className="tbl">
          <tbody>
            {decided.map((a) => (
              <tr key={a.id}>
                <td><StatusBadge status={a.status} /></td>
                <td className="mono small">{a.action}</td>
                <td className="small">{a.decided_by}{a.comment ? `: "${a.comment}"` : ""}</td>
                <td className="muted small">{ago(a.decided_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  );
}

function ApprovalCard({ a, onOpen, onDecided }: { a: Approval; onOpen: (id: string) => void; onDecided: () => void }) {
  const [comment, setComment] = useState("");
  const [sending, setSending] = useState(false);
  const decide = async (approved: boolean) => {
    setSending(true);
    try {
      await postJSON(`/api/approvals/${a.id}/decision`, { approved, comment, by: "operator" });
      onDecided();
    } finally {
      setSending(false);
    }
  };
  return (
    <article className="approval">
      <div className="report-top">
        <TierBadge tier={a.tier} />
        <span className="mono strong">{a.action}</span>
        <button className="link small" onClick={() => onOpen(a.incident_id)}>
          {a.incident_id}
        </button>
        <span className="muted small">{ago(a.requested_at)}</span>
      </div>
      <Args args={a.args} />
      {a.rationale && <p className="small"><span className="muted">Why: </span>{a.rationale}</p>}
      {a.evidence_summaries.length > 0 && (
        <ul className="evidence-list">
          {a.evidence_summaries.map((e) => (
            <li key={e.id} className="small">
              <span className="pill mono">{e.id}</span> {e.summary}
            </li>
          ))}
        </ul>
      )}
      <div className="approval-actions">
        <input
          className="input"
          placeholder="Comment (optional)"
          value={comment}
          onChange={(e) => setComment(e.target.value)}
        />
        <button className="btn" disabled={sending} onClick={() => decide(false)}>Reject</button>
        <button className="btn primary" disabled={sending} onClick={() => decide(true)}>Approve</button>
      </div>
    </article>
  );
}
