import { useData } from "../api";
import { Badge, Card, CategoryTag, Chip, clock, Empty, Ev, PageHead, StatusBadge, TierBadge } from "../components";
import type { Approval, Incident, LabEvent, Oversight } from "../types";
import { SEVERITY_TONE } from "./Oversight";

interface Detail {
  incident: Incident;
  events: LabEvent[];
  approvals: Approval[];
}

const EVIDENCE_MARK = "\n\n---\nEvidence (attached by LabPilot):\n";

export function IssueView({ issueId, version, onBack, onOpen, onBisect }: {
  issueId: string;
  version: number;
  onBack: () => void;
  onOpen: (incidentId: string) => void;
  onBisect: (incidentId: string) => void;
}) {
  const { data: oversight } = useData<Oversight>("/api/oversight", version);
  const issue = oversight?.issues.find((i) => i.id === issueId);
  const { data: detail } = useData<Detail>(issue?.incident_id ? `/api/incidents/${issue.incident_id}` : null, version);

  const back = <button className="btn" onClick={onBack}>Back to Oversight</button>;
  if (!oversight) return <Card><Empty>Loading…</Empty></Card>;
  if (!issue) {
    return (
      <>
        <PageHead title={issueId} right={back} />
        <Card><Empty>This issue is not in the lab tracker any more.</Empty></Card>
      </>
    );
  }

  // create_issue appends the cited evidence as "- [E1] summary" lines after a fixed marker.
  const [summary, tail = ""] = issue.body.split(EVIDENCE_MARK);
  const evidence = tail.split("\n").map((l) => l.match(/^- \[(E\d+)\] (.*)$/)).filter((m): m is RegExpMatchArray => !!m);
  const approval = detail?.approvals.filter((a) => a.action === "create_issue" && a.status === "approved").at(-1);
  const inc = detail?.incident;
  const hasBisect = detail?.events.some((e) => e.kind === "evidence" && e.payload.tool === "bisect_firmware" && e.payload.ok);
  const builds = [...new Set(inc?.cluster.failures.map((f) => f.build_id) ?? [])];
  const log = detail?.events
    .flatMap((e) => (e.kind === "evidence" ? Object.entries((e.payload.untrusted ?? {}) as Record<string, string>) : []))
    .find(([src]) => src.startsWith("serial:"));

  return (
    <>
      <PageHead title={issue.id} right={back}
        sub={`Filed ${clock(issue.created_at)} by LabPilot${approval ? " after your approval" : ""} · tracker: lab`} />
      <div className="flow">
        <article className="card grow" style={{ gap: 18 }}>
          <h2 className="issue-title">{issue.title}</h2>
          <div className="row">
            <Badge tone={SEVERITY_TONE[issue.severity] ?? "neutral"} icon="!">Severity {issue.severity}</Badge>
            {issue.labels.map((l) => <Chip key={l}>{l}</Chip>)}
            <StatusBadge status={issue.status} />
          </div>
          <div className="section">
            <h3>Summary</h3>
            <p style={{ whiteSpace: "pre-wrap" }}>{summary}</p>
          </div>
          {evidence.length > 0 && (
            <div className="section" style={{ gap: 8 }}>
              <h3>Evidence</h3>
              <ul className="evidence-list">
                {evidence.map(([, id, text]) => <li key={id}><Ev id={id} /><span>{text}</span></li>)}
              </ul>
            </div>
          )}
          {inc && (
            <div className="section">
              <h3>Affected</h3>
              <div className="row">
                {inc.cluster.devices.map((d) => <Chip key={d} mono>{d}</Chip>)}
                {builds.map((b) => <Chip key={b} mono>{b}</Chip>)}
              </div>
            </div>
          )}
          {log && (
            <div className="section">
              <h3>Device log from the investigation ({log[0].slice(7)}, untrusted text)</h3>
              <pre className="console">{log[1]}</pre>
            </div>
          )}
        </article>
        <aside className="side stack" style={{ minWidth: 0 }}>
          <Card title="Approval record">
            {approval ? (
              <div className="facts">
                <span>Action</span><span className="mono">create_issue</span>
                <span>Tier</span><span><TierBadge tier={approval.tier} /></span>
                <span>Decision</span><span><StatusBadge status={approval.status} /></span>
                <span>By</span><span>{approval.decided_by}, {clock(approval.decided_at)}</span>
                {approval.comment && <><span>Comment</span><span>“{approval.comment}”</span></>}
                <span>Token</span><span className="mono muted">single-use · {approval.consumed_at ? "spent" : "not used yet"}</span>
              </div>
            ) : <Empty>No approval record found for this issue.</Empty>}
          </Card>
          <Card title="Linked">
            {issue.incident_id && (
              <button className="link row" onClick={() => onOpen(issue.incident_id!)}>
                {issue.incident_id} {inc?.verdict && <CategoryTag category={inc.verdict.category} />}
              </button>
            )}
            {hasBisect && issue.incident_id && (
              <button className="link" onClick={() => onBisect(issue.incident_id!)}>Firmware bisect</button>
            )}
            {issue.test && <span className="small">Test: {issue.test}</span>}
          </Card>
        </aside>
      </div>
    </>
  );
}
