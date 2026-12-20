import { useState } from "react";
import { getJSON, useData } from "../api";
import { Badge, Card, CategoryTag, DeviceState, deviceState, duration, Empty, PageHead, shortBuild, Tile } from "../components";
import type { Device, DeviceDetail, Ping } from "../types";

const RECOVERY_LIMIT = 2; // power_cycle fences a device after two failed recoveries in a row

export function FleetView({ devices, selected, version, onSelect, onOpen }: {
  devices: Device[];
  selected: string | null;
  version: number;
  onSelect: (id: string) => void;
  onOpen: (incidentId: string) => void;
}) {
  const [refresh, setRefresh] = useState(0);
  const builds = new Map<string, number>();
  devices.forEach((d) => builds.set(d.fw ?? "?", (builds.get(d.fw ?? "?") ?? 0) + 1));
  const canaries = devices.filter((d) => d.role === "candidate").length;
  return (
    <>
      <PageHead title="Fleet"
        sub={`${devices.length} devices · ${[...builds].map(([b, n]) => `${n} on ${b}`).join(", ")}${canaries ? ` · ${canaries} canaries` : ""}`}
        right={<button className="btn" onClick={() => setRefresh((n) => n + 1)}>Refresh</button>} />
      <Card>
        <div className="fleet-grid">
          {devices.map((d) => (
            <button key={d.device_id} className={`dev-card ${d.device_id === selected ? "active" : ""}`} onClick={() => onSelect(d.device_id)}>
              <div><span className="mono">{d.device_id}</span><DeviceState d={d} /></div>
              <span className={`fw ${d.role === "candidate" ? "cand" : ""}`}>fw {shortBuild(d.fw) || "?"}</span>
              <span className="small" style={{ fontSize: 11 }}>{d.powered === false ? "powered off" : `up ${duration(d.uptime_s)}`}</span>
            </button>
          ))}
        </div>
      </Card>
      {selected ? <DevicePanel id={selected} version={version + refresh} onOpen={onOpen} /> : <Card><Empty>No devices.</Empty></Card>}
    </>
  );
}

function DevicePanel({ id, version, onOpen }: { id: string; version: number; onOpen: (incidentId: string) => void }) {
  const { data: d } = useData<DeviceDetail>(`/api/devices/${id}`, version);
  const [ping, setPing] = useState<Ping | null>(null);
  const [pinging, setPinging] = useState(false);
  if (!d || d.device_id !== id) return <Card><Empty>Loading {id}…</Empty></Card>;

  const doPing = () => {
    setPinging(true);
    getJSON<Ping>(`/api/devices/${id}/ping`)
      .then(setPing, (e) => setPing({ device_id: id, error: String(e) }))
      .finally(() => setPinging(false));
  };
  const [tone, label] = deviceState(d);
  const mem = "error" in d.memory ? null : d.memory;
  const serial = "error" in d.serial ? null : d.serial;
  const open = d.circuit === "open";
  return (
    <div className="flow">
      <Card className="grow" title={
        <span className="row wide"><span className="dev-name">{d.device_id}</span><Badge tone={tone}>{label}</Badge></span>
      } actions={<button className="btn" disabled={pinging} onClick={doPing}>{pinging ? "Pinging…" : "Ping"}</button>}>
        {ping && ping.device_id === id && (
          <p className="small">
            {ping.error ? `Ping failed: ${ping.error}`
              : `Ping: ${ping.received}/${ping.transmitted} replies, ${ping.loss_pct}% loss${ping.rtt_ms_avg != null ? `, avg ${ping.rtt_ms_avg} ms` : ""}`}
          </p>
        )}
        <div className="tiles">
          <Tile label="Uptime" value={d.powered === false ? "Off" : duration(d.uptime_s)} hint={d.reset_reason ? `last boot: ${d.reset_reason}` : undefined} />
          <Tile label="Boots" value={d.boot_count ?? "–"} hint="since the lab started" />
          <Tile label="Free heap" value={mem ? kb(mem.free_heap) : "–"} hint={mem ? `lowest ${kb(mem.min_free_heap)}` : "debug probe not answering"}
            tone={mem ? "good" : undefined} />
          <Tile label="Circuit" value={open ? "Open" : "Closed"} tone={open ? "critical" : "good"}
            hint={`${d.failed_recoveries} of ${RECOVERY_LIMIT} recoveries used`} />
        </div>
        {mem && mem.samples.length > 1 && <HeapSpark samples={mem.samples} floor={mem.min_free_heap} />}
        <div className="section">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <span className="small">Serial console, last lines</span>
            <span className="small">untrusted device output, shown as text</span>
          </div>
          {serial ? (
            <pre className="console">{serial.lines.length ? serial.lines.join("\n") : "(no output)"}</pre>
          ) : (
            <Empty>Serial console unavailable: {"error" in d.serial ? d.serial.error : ""}</Empty>
          )}
        </div>
      </Card>
      <Card className="side" title="Lab hardware">
        <div className="facts">
          <span>Smart plug</span><span><Badge tone={d.powered === false ? "critical" : "good"}>{d.powered === false ? "Off" : "On"}</Badge></span>
          <span>Firmware</span><span className={`mono ${d.role === "candidate" ? "cand" : ""}`}>{d.fw ?? "?"}</span>
          <span>Role</span><span>{d.role === "candidate" ? "canary" : d.role}</span>
          <span>Lock</span><span>{d.locked_by ?? "none"}</span>
          {d.note && <><span>Note</span><span>{d.note}</span></>}
        </div>
        <p className="small">If recovery fails twice in a row, LabPilot fences this device and leaves it for a person.</p>
        {d.incidents.map((i) => (
          <button key={i.id} className="link row" onClick={() => onOpen(i.id)}>
            {i.id} <CategoryTag category={i.category} />
          </button>
        ))}
      </Card>
    </div>
  );
}

const kb = (bytes: number) => `${Math.round(bytes / 1024)} KB`;

function HeapSpark({ samples, floor }: { samples: { uptime_s: number; free: number }[]; floor: number }) {
  const W = 590, H = 80, pad = 6;
  const xs = samples.map((s) => s.uptime_s);
  const ys = samples.map((s) => s.free).concat(floor);
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)];
  const [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const sx = (x: number) => ((x - x0) / Math.max(1, x1 - x0)) * W;
  const sy = (y: number) => H - pad - ((y - y0) / Math.max(1, y1 - y0)) * (H - 2 * pad);
  const pts = samples.map((s) => `${sx(s.uptime_s).toFixed(1)},${sy(s.free).toFixed(1)}`).join(" ");
  return (
    <div className="section">
      <div className="row" style={{ justifyContent: "space-between" }}>
        <span className="small">Free heap, last {samples.length} samples</span>
        <span className="small">dashed line: lowest seen</span>
      </div>
      <svg className="spark" viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img"
        aria-label={`Free heap from ${kb(samples[0].free)} to ${kb(samples[samples.length - 1].free)}`}>
        <line x1="0" y1={sy(floor)} x2={W} y2={sy(floor)} stroke="rgba(255,184,77,0.5)" strokeDasharray="4 4" vectorEffect="non-scaling-stroke" />
        <polyline points={pts} fill="none" stroke="var(--accent)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
      </svg>
      <div className="axis">
        <span>uptime {duration(x0)}</span>
        <span>uptime {duration(x1)}</span>
      </div>
    </div>
  );
}
