import { useEffect, useState } from "react";
import { getJSON } from "../api";
import { Logo } from "../components";

interface Health {
  ok: boolean;
  ready: boolean;
  busy: string | null;
}

type Step = [done: boolean | null, label: string, detail: string];

/** Shown until /api/state answers. Polls /api/health once a second so each step ticks over as it happens. */
export function BootView({ live, version, unreachable }: { live: boolean; version: number; unreachable: boolean }) {
  const [health, setHealth] = useState<Health | null>(null);
  const [tries, setTries] = useState(0);

  useEffect(() => {
    let stop = false;
    const tick = () =>
      getJSON<Health>("/api/health")
        .then((h) => !stop && setHealth(h))
        .catch(() => !stop && setHealth(null))
        .finally(() => !stop && setTries((n) => n + 1));
    tick();
    const t = window.setInterval(tick, 1000);
    return () => {
      stop = true;
      window.clearInterval(t);
    };
  }, [version]);

  const steps: Step[] = [
    [health ? true : tries > 3 ? false : null, "API server", health ? "answering" : tries > 3 ? "not answering yet" : "connecting"],
    [health?.ready ? true : null, "Lab and devices", health?.ready ? "ready" : health?.busy ? `${health.busy}…` : "waiting"],
    [live ? true : null, "Live events", live ? "connected" : "waiting for the socket"],
  ];
  const done = steps.filter(([d]) => d).length;

  return (
    <div className="boot">
      <div className="glass boot-card">
        <span className="brand"><Logo /> LabPilot</span>
        <div className="stack" style={{ gap: 6 }}>
          <h1 style={{ fontSize: 26 }}>Starting the lab…</h1>
          <p className="muted">
            {unreachable && tries > 10
              ? "Still waiting for the server. Is labpilot serve running?"
              : "This takes a few seconds on a simulated lab."}
          </p>
        </div>
        <div className="progress thin">
          <span style={{ width: `${Math.max(8, (done / steps.length) * 100)}%` }} />
        </div>
        <ol className="plain boot-steps">
          {steps.map(([d, label, detail]) => (
            <li key={label}>
              <span aria-hidden className={`tone-${d ? "good" : d === false ? "critical" : "neutral"} tone-text`}>
                {d ? "✓" : d === false ? "✕" : "…"}
              </span>
              <span>{label}</span>
              <span className="mono muted">{detail}</span>
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}
