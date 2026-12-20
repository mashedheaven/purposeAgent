import { useState } from "react";
import { useData } from "../api";
import { Card, Empty, PageHead, Tile } from "../components";
import type { Incident, RunDetail } from "../types";

interface Tip {
  x: number;
  y: number;
  title: string;
  body: string;
  pass: boolean;
}

/** Tests × devices, first-run results before reruns. PASS/FAIL is status, so each cell carries an icon too. */
export function ResultsView({ runId, version, onOpen }: { runId: string | null; version: number; onOpen: (id: string) => void }) {
  const { data } = useData<RunDetail>(runId ? `/api/runs/${runId}` : null, version);
  const { data: incidents } = useData<Incident[]>(runId ? `/api/incidents?run_id=${runId}` : null, version);
  const [tip, setTip] = useState<Tip | null>(null);
  if (!runId) return <Card><Empty>No nightly run yet.</Empty></Card>;
  if (!data) return <Card><Empty>Loading…</Empty></Card>;

  const builds: Record<string, string> = data.run.meta?.builds ?? {};
  const candidate = data.run.meta?.candidate_build;
  const isCand = (d: string) => builds[d] === candidate;
  let baseFails = 0, candFails = 0;
  for (const row of Object.values(data.matrix))
    for (const [d, c] of Object.entries(row)) if (c.status === "FAIL") isCand(d) ? candFails++ : baseFails++;
  const total = data.tests.length * data.devices.length;
  const proposed = new Set(
    (incidents ?? []).filter((i) => i.verdict?.category === "flaky_test" && i.status === "awaiting_approval").map((i) => i.cluster.test),
  );
  const incidentFor = (test: string, device: string) =>
    incidents?.find((i) => i.cluster.failures.some((f) => f.test === test && f.device_id === device));
  const short = (d: string) => d.match(/(\d+)$/)?.[1] ?? d;

  return (
    <>
      <PageHead title={`Results: ${data.run.label}`} sub={`First-run results before reruns · ${data.tests.length} tests × ${data.devices.length} devices`}
        right={<span className="small">{baseFails + candFails} failed of {total}</span>} />
      <Card>
        <div className="matrix-wrap" onMouseLeave={() => setTip(null)}>
          <table className="matrix">
            <thead>
              <tr>
                <th scope="col" className="test-col">Test</th>
                {data.devices.map((d) => (
                  <th key={d} scope="col" title={`${d} · ${builds[d]}`}>
                    <div className="mono">{short(d)}</div>
                    <div className={`role ${isCand(d) ? "cand" : ""}`}>{isCand(d) ? "cand" : "base"}</div>
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {data.tests.map((t) => (
                <tr key={t}>
                  <th scope="row">
                    {t}
                    {data.quarantined.includes(t) && <span className="q">quarantined</span>}
                    {!data.quarantined.includes(t) && proposed.has(t) && <span className="q">quarantine proposed</span>}
                  </th>
                  {data.devices.map((d) => {
                    const c = data.matrix[t]?.[d];
                    if (!c) return <td key={d} />;
                    const pass = c.status === "PASS";
                    const inc = pass ? undefined : incidentFor(t, d);
                    return (
                      <td key={d}>
                        <span
                          className={`cell ${pass ? "pass" : "fail"}`}
                          role={inc ? "button" : undefined}
                          tabIndex={inc ? 0 : undefined}
                          aria-label={`${t} on ${d}: ${c.status}`}
                          style={inc ? { cursor: "pointer" } : undefined}
                          onClick={inc ? () => onOpen(inc.id) : undefined}
                          onKeyDown={inc ? (e) => e.key === "Enter" && onOpen(inc.id) : undefined}
                          onMouseMove={(e) => setTip({ x: e.clientX, y: e.clientY, title: `${t} · ${d} (${c.build})`, body: pass ? "PASS" : c.message, pass })}
                        >
                          <span aria-hidden>{pass ? "✓" : "✕"}</span>
                        </span>
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="small">
          <span className="good-ink">✓</span> pass · <span className="tone-critical tone-text">✕</span> fail · “cand” columns run{" "}
          {candidate} · hover a cell for the message, click a failure to open its incident
        </p>
        {tip && (
          <div className="tooltip" style={{ left: tip.x + 314 > window.innerWidth ? tip.x - 314 : tip.x + 14, top: tip.y + 14 }}>
            <span className="strong" style={{ fontSize: 12 }}>{tip.title}</span>
            <span className={tip.pass ? "mono good-ink" : "msg"}>{tip.body.split("\n")[0]}</span>
          </div>
        )}
      </Card>
      <div className="tiles three">
        <Tile label="Base build failures" value={baseFails} hint={data.run.meta?.base_build} tone={baseFails ? "critical" : "good"} />
        <Tile label="Candidate failures" value={candFails} hint={candidate} tone={candFails ? "critical" : "good"} />
        <Tile label="Quarantined" value={data.quarantined.length}
          hint={proposed.size ? `${proposed.size} proposal waiting` : "no proposals waiting"} tone={proposed.size ? "warning" : undefined} />
      </div>
    </>
  );
}
