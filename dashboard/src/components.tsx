import type { ReactNode } from "react";
import type { Category, Device } from "./types";

export type Tone = "good" | "warning" | "serious" | "critical" | "neutral" | "info";

export const CATEGORY_LABEL: Record<Category, string> = {
  infra_fault: "Infra fault",
  flaky_test: "Flaky test",
  config_fault: "Config fault",
  firmware_regression: "Firmware regression",
  product_bug: "Product bug",
  inconclusive: "Inconclusive",
};

const ICON: Record<Tone, string> = { good: "✓", warning: "‖", serious: "!", critical: "✕", neutral: "…", info: "◆" };

export function Logo({ size = 26 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 26 26" fill="none" aria-hidden>
      <rect x="1.5" y="1.5" width="23" height="23" rx="7" stroke="var(--accent)" strokeWidth="1.5" />
      <path d="M5.5 14h4l2-5 3 9 2-4h4" stroke="var(--accent)" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}

/** Category identity: a glowing swatch in the category's fixed colour, with the name in text ink. */
export function CategoryTag({ category }: { category: Category | null | undefined }) {
  if (!category) {
    return (
      <span className="tag muted">
        <span className="swatch swatch-open" aria-hidden />
        Investigating
      </span>
    );
  }
  return (
    <span className="tag">
      <span className={`swatch cat-${category}`} aria-hidden />
      {CATEGORY_LABEL[category] ?? category}
    </span>
  );
}

/** A state always ships as icon + label, never colour alone. */
export function Badge({ tone, icon, children }: { tone: Tone; icon?: string; children: ReactNode }) {
  return (
    <span className={`badge tone-${tone}`}>
      <span aria-hidden>{icon ?? ICON[tone]}</span>
      {children}
    </span>
  );
}

const STATUS: Record<string, [Tone, string]> = {
  resolved: ["good", "Resolved"],
  needs_review: ["serious", "Needs review"],
  awaiting_approval: ["warning", "Awaiting approval"],
  investigating: ["neutral", "Investigating"],
  approved: ["good", "Approved"],
  rejected: ["critical", "Rejected"],
  pending: ["warning", "Pending"],
};

export function StatusBadge({ status }: { status: string }) {
  const [tone, label] = STATUS[status] ?? ["neutral", status.replace(/_/g, " ")];
  return <Badge tone={tone}>{label}</Badge>;
}

export function TierBadge({ tier }: { tier: number }) {
  const text = ["Tier 0 · read-only", "Tier 1 · auto", "Tier 2 · approval", "Tier 3 · approval, external"][tier];
  return <span className={`tier tier-${tier}`}>{text ?? `Tier ${tier}`}</span>;
}

/** Evidence id, e.g. E3: the verdict and the approval queue cite these. */
export function Ev({ id }: { id: string }) {
  return <span className="ev">{id}</span>;
}

export function Chip({ children, mono }: { children: ReactNode; mono?: boolean }) {
  return <span className={mono ? "chip mono" : "chip"}>{children}</span>;
}

export function Card({ title, actions, className, children }: {
  title?: ReactNode;
  actions?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <section className={className ? `card ${className}` : "card"}>
      {(title || actions) && (
        <header className="card-head">
          {typeof title === "string" ? <h2>{title}</h2> : title}
          {actions && <div className="card-actions">{actions}</div>}
        </header>
      )}
      {children}
    </section>
  );
}

export function PageHead({ title, sub, right }: { title: ReactNode; sub?: ReactNode; right?: ReactNode }) {
  return (
    <div className="page-head">
      <div>
        <h1>{title}</h1>
        {sub && <p>{sub}</p>}
      </div>
      {right}
    </div>
  );
}

export function Tile({ label, value, hint, tone }: { label: string; value: ReactNode; hint?: ReactNode; tone?: Tone }) {
  return (
    <div className="tile">
      <span className="tile-label">{label}</span>
      <span className={tone ? `tile-value tone-${tone} tone-text` : "tile-value"}>{value}</span>
      {hint && <span className="tile-hint">{hint}</span>}
    </div>
  );
}

/** One row of a vertical timeline: time, a glowing dot in the row's tone, then the content. */
export function Tl({ ts, tone, children }: { ts: number | null; tone: Tone; children: ReactNode }) {
  return (
    <li className="tl">
      <span className="tl-time">{clock(ts)}</span>
      <span className="tl-rail">
        <span className={`tl-dot tone-${tone}`} aria-hidden />
        <span className="tl-line" />
      </span>
      <div className="tl-body">{children}</div>
    </li>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="empty">{children}</p>;
}

export function Args({ args }: { args: Record<string, unknown> }) {
  return (
    <dl className="args">
      {Object.entries(args).map(([k, v]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>{typeof v === "string" ? v : JSON.stringify(v)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Device health in one word, shared by the sidebar and the Fleet grid. */
export function deviceState(d: Device): [Tone, string] {
  if (d.circuit === "open") return ["critical", "Fenced"];
  if (d.locked_by) return ["info", "Locked"];
  if (d.powered === false) return ["critical", "Off"];
  if (d.booting) return ["warning", "Booting"];
  if (d.reset_reason === "panic") return ["serious", "Rebooted"];
  if (d.reset_reason === "power-cycle") return ["good", "Recovered"];
  return ["good", "Up"];
}

export function DeviceState({ d }: { d: Device }) {
  const [tone, label] = deviceState(d);
  return (
    <span className={`dev-state tone-${tone} tone-text`} title={d.note ?? `boots: ${d.boot_count ?? "?"}`}>
      <span aria-hidden>{ICON[tone]}</span> {label}
    </span>
  );
}

export const shortBuild = (b: string | null | undefined) => (b ?? "").replace(/^fw-/, "");

export function ago(ts: number | null | undefined): string {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
}

export function clock(ts: number | null | undefined): string {
  if (!ts) return "";
  return new Date(ts * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", hour12: false });
}

export function duration(seconds: number | null | undefined): string {
  if (seconds == null) return "–";
  const h = Math.floor(seconds / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (h) return `${h} h ${String(m).padStart(2, "0")} m`;
  if (m) return `${m} m`;
  return `${Math.round(seconds)} s`;
}
