import { useState } from "react";
import { useData } from "../api";
import { Card, Empty } from "../components";
import type { RunDetail } from "../types";

interface Tip {
  x: number;
  y: number;
  title: string;
  body: string;
}

/** Tests x devices. PASS/FAIL is status, so each cell carries an icon as well as a colour. */
export function ResultsView({ runId, version }: { runId: string | null; version: number }) {
  const { data } = useData<RunDetail>(runId ? `/api/runs/${runId}` : null, version);
  const [tip, setTip] = useState<Tip | null>(null);
  if (!runId) return <Empty>No nightly run yet.</Empty>;
  if (!data) return <Empty>Loading…</Empty>;
  const builds: Record<string, string> = data.run.meta?.builds ?? {};
  const candidate = data.run.meta?.candidate_build;
  const fails = Object.values(data.matrix).reduce(
    (n, row) => n + Object.values(row).filter((c) => c.status === "FAIL").length, 0);
  return (
    <Card title={`Results: ${data.run.label}`} actions={<span className="muted small">{fails} failed of {data.tests.length * data.devices.length}</span>}>
      <div className="matrix-wrap" onMouseLeave={() => setTip(null)}>
        <table className="matrix">
          <thead>
            <tr>
              <th className="test-col">Test</th>
              {data.devices.map((d) => (
                <th key={d} className="dev-col">
                  <div className="mono">{d.replace("device-", "")}</div>
                  <div className={`build-role ${builds[d] === candidate ? "cand" : ""}`}>
                    {builds[d] === candidate ? "cand" : "base"}
                  </div>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {data.tests.map((t) => (
              <tr key={t}>
                <th className="test-col">
                  {t}
                  {data.quarantined.includes(t) && <span className="pill small q">quarantined</span>}
                </th>
                {data.devices.map((d) => {
                  const c = data.matrix[t]?.[d];
                  if (!c) return <td key={d} />;
                  const pass = c.status === "PASS";
                  return (
                    <td
                      key={d}
                      className={`cell ${pass ? "pass" : "fail"}`}
                      aria-label={`${t} on ${d}: ${c.status}`}
                      onMouseMove={(e) =>
                        setTip({ x: e.clientX, y: e.clientY, title: `${t} · ${d} (${c.build})`, body: pass ? "PASS" : c.message })}
                    >
                      <span aria-hidden>{pass ? "✓" : "✕"}</span>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted small legend">
        <span className="cell-key pass">✓</span> pass <span className="cell-key fail">✕</span> fail · “cand” columns run
        the candidate build ({candidate}); hover a cell for the failure message.
      </p>
      {tip && (
        <div className="tooltip" style={{ left: tip.x + 334 > window.innerWidth ? tip.x - 334 : tip.x + 14, top: tip.y + 14 }}>
          <div className="strong small">{tip.title}</div>
          <div className="mono small">{tip.body}</div>
        </div>
      )}
    </Card>
  );
}
