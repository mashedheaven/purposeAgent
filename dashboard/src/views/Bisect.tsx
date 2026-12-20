import { useData } from "../api";
import { Badge, Card, clock, Empty, PageHead, Tile, type Tone } from "../components";
import type { Approval, BisectStep, Commit, Incident, LabEvent, Oversight } from "../types";

interface Detail {
  incident: Incident;
  events: LabEvent[];
  approvals: Approval[];
}

interface BisectFacts {
  test: string;
  device: string;
  good_build: string;
  bad_build: string;
  first_bad_sha: string;
  first_bad_message: string;
  first_bad_author: string;
  steps: number;
  builds_flashed: number;
  candidates: number;
  ambiguous_steps: number;
  consistent: boolean;
}

/** The latest successful bisect of an incident, drawn as the commit range it walked. */
export function BisectView({ incidentId, version, onBack, onIssue }: {
  incidentId: string;
  version: number;
  onBack: () => void;
  onIssue: (id: string) => void;
}) {
  const { data } = useData<Detail>(`/api/incidents/${incidentId}`, version);
  const ev = data?.events.filter((e) => e.kind === "evidence" && e.payload.tool === "bisect_firmware" && e.payload.ok).at(-1);
  const facts = ev?.payload.facts as BisectFacts | undefined;
  const range = facts ? `/api/firmware/commits?good=${encodeURIComponent(facts.good_build)}&bad=${encodeURIComponent(facts.bad_build)}` : null;
  const { data: commits } = useData<Commit[]>(range, version);
  const { data: oversight } = useData<Oversight>(facts ? "/api/oversight" : null, version);

  const back = <button className="btn" onClick={onBack}>Back to incident</button>;
  if (!data) return <Card><Empty>Loading…</Empty></Card>;
  if (!ev || !facts) {
    return (
      <>
        <PageHead title="Bisect" sub={incidentId} right={back} />
        <Card><Empty>No firmware bisect has run for this incident.</Empty></Card>
      </>
    );
  }

  const steps: BisectStep[] = ev.payload.data?.steps ?? [];
  const runsPerStep = Number(ev.payload.args?.runs_per_step ?? 2);
  const list = commits ?? [];
  const pos = (sha: string) => list.findIndex((c) => c.sha === sha) + 1; // 1-based; 0 = not in range
  const culprit = pos(facts.first_bad_sha);
  const stepAt = new Map<number, number>();
  steps.filter((s) => !s.endpoint).forEach((s, i) => stepAt.set(pos(s.sha), i + 1));
  const approval = data.approvals.filter((a) => a.action === "bisect_firmware" && a.status === "approved").at(-1);
  const issue = oversight?.issues.filter((i) => i.incident_id === incidentId).at(-1);
  const short = (b: string) => b.replace(/^fw-/, "");

  // Replay the search so each step says what it narrowed the range to.
  let lo = 0, hi = list.length;
  const rows = steps.filter((s) => !s.endpoint).map((s, i) => {
    const p = pos(s.sha);
    if (s.fails) hi = p;
    else lo = p;
    const told = hi - lo === 1 ? `first bad commit: c${hi}` : hi - lo === 2 ? `first bad is c${lo + 1} or c${hi}`
      : s.fails ? `bad from c${p} or earlier` : `good half: c1–c${p}`;
    return { n: i + 1, s, p, told };
  });

  return (
    <>
      <PageHead title={`Bisect: ${facts.test}`} right={back}
        sub={`${incidentId} · on ${facts.device} · between ${facts.good_build} (good) and ${facts.bad_build} (bad)`} />
      <div className="tiles">
        <Tile label="Commits in range" value={facts.candidates} hint={`${short(facts.good_build)} → ${short(facts.bad_build)}`} />
        <Tile label="Flashes used" value={facts.builds_flashed} tone="good"
          hint={culprit ? `a linear walk needs ${culprit}` : `${facts.steps} bisect steps`} />
        <Tile label="Runs per step" value={runsPerStep}
          hint={facts.consistent ? "same result every time" : `${facts.ambiguous_steps} step(s) disagreed`}
          tone={facts.consistent ? undefined : "warning"} />
        <Tile label="Device after" value="Restored" hint={`${facts.device} back on its starting build`} tone="good" />
      </div>
      <Card title="Commit range" actions={
        <span className="legend">
          <span><span className="key pass" aria-hidden />passes</span>
          <span><span className="key fail" aria-hidden />fails</span>
          <span>brighter = flashed and tested</span>
        </span>
      }>
        {list.length === 0 ? <Empty>Loading the commit range…</Empty> : (
          <div className="scroll-x">
            <div className="range" style={{ gridTemplateColumns: `64px repeat(${list.length}, minmax(14px, 1fr)) 64px`, minWidth: list.length * 20 + 140 }}>
              <span className="end good-ink">{short(facts.good_build)}</span>
              {list.map((c, i) => {
                const p = i + 1;
                const step = stepAt.get(p);
                const kind = p === culprit ? "culprit" : culprit && p > culprit ? "fail" : "pass";
                return (
                  <div key={c.sha} className="commit" title={`c${p} ${c.sha} · ${c.message} (${c.author})`}>
                    <span className="step">{step ? `step ${step}` : p === list.length ? "check" : ""}</span>
                    <span className={`bar ${kind} ${step || p === list.length ? "tested" : ""}`} />
                    <span className="sha">{c.sha.slice(0, 4)}</span>
                  </div>
                );
              })}
              <span className="end cand" style={{ textAlign: "right" }}>{short(facts.bad_build)}</span>
            </div>
          </div>
        )}
      </Card>
      <div className="flow">
        <Card className="grow" title="Steps">
          <div className="scroll-x">
            <table className="tbl ruled">
              <thead>
                <tr><th>Step</th><th>Commit</th><th>Position</th><th>Result</th><th>What it tells us</th></tr>
              </thead>
              <tbody>
                {rows.map(({ n, s, p, told }) => (
                  <tr key={n}>
                    <td style={{ fontFamily: "var(--f-head)" }} className="muted">{n}</td>
                    <td className="mono">{s.sha.slice(0, 7)}</td>
                    <td className="small">{p ? `c${p} of ${list.length}` : "…"}</td>
                    <td><Badge tone={(s.fails ? "critical" : "good") as Tone}>{runsLabel(s)}</Badge></td>
                    <td style={{ fontSize: 13 }}>{told}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
        <Card className="side culprit" title="First bad commit" actions={<Badge tone="critical">Culprit</Badge>}>
          <span className="culprit-sha">{facts.first_bad_sha}</span>
          <p style={{ fontSize: 15 }}>{facts.first_bad_message}</p>
          <div className="facts">
            <span>Author</span><span>{facts.first_bad_author}</span>
            {culprit > 0 && <><span>Position</span><span className="mono">c{culprit} of {list.length}</span></>}
            {approval && <><span>Approved</span><span>by {approval.decided_by} at {clock(approval.decided_at)}</span></>}
          </div>
          {issue && <button className="btn primary" onClick={() => onIssue(issue.id)}>Open issue {issue.id}</button>}
        </Card>
      </div>
    </>
  );
}

function runsLabel(s: BisectStep): string {
  const fails = s.runs.filter(Boolean).length;
  if (fails === s.runs.length) return `Fail ×${fails}`;
  if (fails === 0) return `Pass ×${s.runs.length}`;
  return `${s.fails ? "Fail" : "Pass"} ${s.fails ? fails : s.runs.length - fails} of ${s.runs.length}`;
}
