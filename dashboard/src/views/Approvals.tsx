import { useState } from "react";
import { postJSON, useData } from "../api";
import { ago, Args, Card, clock, Empty, Ev, PageHead, StatusBadge, TierBadge } from "../components";
import type { Approval } from "../types";

/** What a decision sets off, in the operator's terms. Unknown actions fall back to a generic line. */
const CONSEQUENCE: Record<string, string> = {
  quarantine_test: "the test leaves the verdicts until someone fixes it; it still runs and reports, and the quarantine shows on Oversight.",
  bisect_firmware: "the device is locked and reflashed step by step through the commit range, then restored to the build it started on.",
  flash_build: "the device is reflashed with exactly this build.",
  restore_config: "the device's configuration is reset to its lab profile.",
  create_issue: "the issue is filed in the tracker with the cited evidence attached.",
};

export function ApprovalsView({ version, onOpen, onDecided }: {
  version: number;
  onOpen: (incidentId: string) => void;
  onDecided: () => void;
}) {
  const { data } = useData<Approval[]>("/api/approvals", version);
  const pending = data?.filter((a) => a.status === "pending") ?? [];
  const decided = (data?.filter((a) => a.status !== "pending") ?? []).reverse();
  const oldest = pending.reduce<number | null>((m, a) => (m === null || a.requested_at < m ? a.requested_at : m), null);
  return (
    <>
      <PageHead title="Approvals" sub="Tier-2 and tier-3 actions wait here until you decide. Nothing runs without you." />
      <Card className={pending.length ? "waiting" : undefined} title={`Waiting for you (${pending.length})`}
        actions={oldest && <span className="small">oldest: {ago(oldest)}</span>}>
        {pending.length === 0 && <Empty>Nothing to approve. Tier-2 and tier-3 actions appear here before they run.</Empty>}
        {pending.map((a) => (
          <ApprovalCard key={a.id} a={a} onOpen={onOpen} onDecided={onDecided} />
        ))}
      </Card>
      <Card title="Decided">
        {decided.length === 0 && <Empty>No decisions yet.</Empty>}
        <div className="scroll-x">
          <table className="tbl ruled">
            <tbody>
              {decided.map((a) => (
                <tr key={a.id}>
                  <td><StatusBadge status={a.status} /></td>
                  <td className="mono">{a.action}</td>
                  <td className="small">{summarise(a.args)}</td>
                  <td style={{ fontSize: 13 }}>{a.decided_by}{a.comment ? `: “${a.comment}”` : ""}</td>
                  <td className="mono muted">{clock(a.decided_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  );
}

const summarise = (args: Record<string, unknown>) =>
  Object.values(args).filter((v) => typeof v === "string" && v.length < 60).slice(0, 2).join(" · ");

function ApprovalCard({ a, onOpen, onDecided }: { a: Approval; onOpen: (id: string) => void; onDecided: () => void }) {
  const [comment, setComment] = useState("");
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const decide = async (approved: boolean) => {
    setSending(true);
    setFailed(null);
    try {
      await postJSON(`/api/approvals/${a.id}/decision`, { approved, comment, by: "operator" });
      onDecided();
    } catch (e) {
      setFailed(String(e));
    } finally {
      setSending(false);
    }
  };
  const verb = a.action.split("_")[0];
  return (
    <article className="approval">
      <div className="row wide">
        <TierBadge tier={a.tier} />
        <span className="action">{a.action}</span>
        <button className="link" onClick={() => onOpen(a.incident_id)}>{a.incident_id}</button>
        <span className="small">requested at {clock(a.requested_at)}</span>
      </div>
      <Args args={a.args} />
      {a.rationale && <p><span className="muted">Why: </span>{a.rationale}</p>}
      {a.evidence_summaries.length > 0 && (
        <ul className="evidence-list">
          {a.evidence_summaries.map((e) => (
            <li key={e.id}><Ev id={e.id} /><span>{e.summary}</span></li>
          ))}
        </ul>
      )}
      <div className="if-approve">
        <b>If you approve:</b> a single-use token is issued for exactly these arguments, and{" "}
        {CONSEQUENCE[a.action] ?? "the action runs once with them."} If you reject, the agent is told and the incident
        carries on without it.
      </div>
      {failed && <p className="small tone-critical tone-text">{failed}</p>}
      <div className="approval-actions">
        <label className="field">
          Comment (optional)
          <input className="input" placeholder="Why you decided" value={comment} onChange={(e) => setComment(e.target.value)} />
        </label>
        <button className="btn" disabled={sending} onClick={() => decide(false)}>Reject</button>
        <button className="btn primary" disabled={sending} onClick={() => decide(true)}>Approve {verb}</button>
      </div>
    </article>
  );
}
