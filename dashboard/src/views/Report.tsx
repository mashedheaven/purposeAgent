import type { ReactNode } from "react";
import { postJSON, useData } from "../api";
import { Badge, Card, CategoryTag, Empty, PageHead, StatusBadge, Tile, Tl, type Tone } from "../components";
import type { Device, LabState, Report, RunDetail, TimelineEntry } from "../types";

interface Props {
  state: LabState;
  devices: Device[];
  runId: string | null;
  version: number;
  onOpen: (incidentId: string) => void;
  onApprovals: () => void;
  onError: (msg: string) => void;
}

export function ReportView({ state, devices, runId, version, onOpen, onApprovals, onError }: Props) {
  const { data: report } = useData<Report>(runId ? `/api/report/${runId}` : null, version);
  const { data: run } = useData<RunDetail>(runId ? `/api/runs/${runId}` : null, version);
  const { data: timeline } = useData<TimelineEntry[]>(runId ? `/api/runs/${runId}/timeline` : null, version);

  if (!runId) return <Card><Empty>No nightly run yet. Start one with Run nightly.</Empty></Card>;
  if (!report || !run) return <Card><Empty>Loading…</Empty></Card>;

  const meta = run.run.meta ?? {};
  const devCount = (meta.devices as string[] | undefined)?.length ?? devices.length;
  const canaries = Object.values((meta.builds ?? {}) as Record<string, string>).filter((b) => b === meta.candidate_build).length;
  const day = new Date(run.run.created_at * 1000).toLocaleDateString([], { weekday: "long", day: "numeric", month: "long" });
  const sub = `${run.run.label} · ${day} · ${devCount} devices${canaries ? `, ${canaries} canaries on ${meta.candidate_build}` : ""}`;

  if (run.run.status === "running") return <RunInProgress run={run} devices={devices} sub={sub} />;

  const cells = Object.values(run.matrix).flatMap((row) => Object.values(row));
  const failed = cells.filter((c) => c.status === "FAIL").length;
  const auto = (timeline ?? []).filter((e) => e.kind === "evidence" && e.tier === 1).length;
  const waiting = report.items.filter((i) => i.status === "awaiting_approval").length;
  const pending = state.pending_approvals;

  if (report.items.length === 0) {
    const triage = () => postJSON(`/api/runs/${runId}/triage`).catch((e) => onError(String(e)));
    return (
      <>
        <PageHead title="Morning report" sub={sub} />
        <Card className="untriaged">
          <svg width="48" height="48" viewBox="0 0 48 48" fill="none" aria-hidden>
            <rect x="6" y="6" width="36" height="36" rx="11" stroke="rgba(98,224,255,0.5)" strokeWidth="1.5" strokeDasharray="4 4" />
            <path d="M16 26h5l3-7 4 12 3-5h1" stroke="var(--accent)" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
          <h2 style={{ fontSize: 18 }}>{failed ? "Not triaged yet" : "Nothing failed"}</h2>
          <p>
            {failed
              ? "Triage groups this run’s failures into incidents and investigates each one."
              : `All ${cells.length} results passed, so there is nothing to triage.`}
          </p>
          {failed > 0 && (
            <button className="btn primary" disabled={!!state.busy} onClick={triage}>
              {state.busy === "triage" ? "Triaging…" : "Triage this run"}
            </button>
          )}
          <span className="small">{failed} of {cells.length} results failed</span>
        </Card>
      </>
    );
  }

  return (
    <>
      <PageHead
        title={`${greeting()}, here is ${isRecent(run.run.created_at) ? "last night" : "this run"}`}
        sub={sub}
        right={pending > 0 && (
          <button className="btn primary" onClick={onApprovals}>Review {pending} approval{pending === 1 ? "" : "s"}</button>
        )}
      />
      <div className="tiles">
        <Tile label="Failures" value={failed} hint={`of ${cells.length} tests on ${devCount} devices`} tone={failed ? "critical" : "good"} />
        <Tile label="Incidents" value={report.items.length} hint="after clustering" />
        <Tile label="Handled on its own" value={auto} hint="tier-1 steps: reruns, power-cycles" tone={auto ? "good" : undefined} />
        <Tile label="Waiting for you" value={waiting} hint={waiting ? "paused for your approval" : "nothing paused"} tone={waiting ? "warning" : undefined} />
      </div>
      <div className="flow">
        <Card className="grow" title="Morning report" actions={<span className="small">{report.items.length} incidents</span>}>
          <p className="headline">{report.headline}</p>
          <ol className="report">
            {report.items.map((it, i) => (
              <li key={it.incident_id}>
                <button className="report-item" onClick={() => onOpen(it.incident_id)}>
                  <span className="num">{String(i + 1).padStart(2, "0")}</span>
                  <div>
                    <div className="row wide">
                      <CategoryTag category={it.category} />
                      <StatusBadge status={it.status} />
                      {it.grounded === true && <span className="small">grounded in evidence ✓</span>}
                      {it.grounded === false && <span className="small tone-serious tone-text">not grounded in evidence</span>}
                    </div>
                    <p>{it.summary}</p>
                    <span className="report-meta">{it.scope} · {it.actions}</span>
                  </div>
                </button>
              </li>
            ))}
          </ol>
        </Card>
        <Card className="side" title="Overnight">
          {timeline ? <Overnight entries={timeline} failed={failed} total={cells.length} /> : <Empty>Loading…</Empty>}
        </Card>
      </div>
    </>
  );
}

/** Milestones only: one line per thing a person would want to know happened while they slept. */
function Overnight({ entries, failed, total }: { entries: TimelineEntry[]; failed: number; total: number }) {
  const rows: [number | null, Tone, ReactNode][] = [];
  const opened = entries.filter((e) => e.kind === "incident_opened");
  for (const e of entries) {
    switch (e.kind) {
      case "run_started":
        rows.push([e.ts, "info", `Nightly started on ${e.devices} devices`]);
        rows.push([opened[0]?.ts ?? null, failed ? "critical" : "good", `Run finished: ${failed} of ${total} tests failed`]);
        break;
      case "incident_opened":
        if (e === opened[0]) rows.push([e.ts, "info", `Clustered into ${opened.length} incident${opened.length === 1 ? "" : "s"}`]);
        break;
      case "evidence":
        rows.push([e.ts, "good", <><span className="mono">{e.tool}</span> ({e.tier === 1 ? "tier 1, automatic" : `tier ${e.tier}, after approval`})</>]);
        break;
      case "approval_requested":
        rows.push([e.ts, "warning", <>Asked you to approve <span className="mono">{e.action}</span></>]);
        break;
      case "approval_decided":
        rows.push([e.ts, e.status === "approved" ? "good" : "critical", `${e.status === "approved" ? "Approved" : "Rejected"} by ${e.by}`]);
        break;
      case "security":
        rows.push([e.ts, "critical", <Badge tone="critical" icon="!">Security event in {e.incident_id}</Badge>]);
        break;
      case "verdict":
        rows.push([e.ts, e.status === "resolved" ? "good" : "serious", <span className="row">Verdict <CategoryTag category={e.category} /></span>]);
        break;
    }
  }
  return (
    <ol className="timeline">
      {rows.map(([ts, tone, body], i) => (
        <Tl key={i} ts={ts} tone={tone}><span className="small">{body}</span></Tl>
      ))}
    </ol>
  );
}

/** A run only writes its results once every device has finished, so per-device counts are not known yet. */
function RunInProgress({ run, devices, sub }: { run: RunDetail; devices: Device[]; sub: string }) {
  const ids: string[] = (run.run.meta?.devices as string[] | undefined) ?? devices.map((d) => d.device_id);
  const tests = (run.run.meta?.tests as string[] | undefined)?.length ?? 0;
  return (
    <>
      <PageHead title="Morning report" sub={sub} />
      <Card title="Run in progress" actions={<Badge tone="info">{tests} tests × {ids.length} devices</Badge>}>
        <div className="progress indeterminate"><span /></div>
        <div className="dev-progress">
          {ids.map((d) => (
            <div key={d}>
              <span className="mono">{d}</span>
              <div className="progress indeterminate"><span /></div>
              <span className="small">running</span>
            </div>
          ))}
        </div>
      </Card>
      <Card className="untriaged">
        <h2 style={{ fontSize: 18 }}>Not triaged yet</h2>
        <p>Triage groups this run’s failures into incidents and investigates each one. It can start once every device has finished.</p>
        <button className="btn primary" disabled>Triage this run</button>
      </Card>
    </>
  );
}

function greeting(): string {
  const h = new Date().getHours();
  return h < 12 ? "Good morning" : h < 18 ? "Good afternoon" : "Good evening";
}

const isRecent = (ts: number) => Date.now() / 1000 - ts < 18 * 3600;
