import type { ReactNode } from "react";
import type { Category } from "./types";

export const CATEGORY_LABEL: Record<Category, string> = {
  infra_fault: "Infra fault",
  flaky_test: "Flaky test",
  config_fault: "Config fault",
  firmware_regression: "Firmware regression",
  product_bug: "Product bug",
  inconclusive: "Inconclusive",
};

/** Category identity: a swatch in the category's fixed slot colour, with the name in text ink. */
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

const STATUS: Record<string, { tone: string; icon: string; label: string }> = {
  resolved: { tone: "good", icon: "✓", label: "Resolved" },
  needs_review: { tone: "serious", icon: "!", label: "Needs review" },
  awaiting_approval: { tone: "warning", icon: "‖", label: "Awaiting approval" },
  investigating: { tone: "neutral", icon: "…", label: "Investigating" },
  approved: { tone: "good", icon: "✓", label: "Approved" },
  rejected: { tone: "critical", icon: "✕", label: "Rejected" },
  pending: { tone: "warning", icon: "‖", label: "Pending" },
};

/** Status always ships as icon + label, never colour alone. */
export function StatusBadge({ status }: { status: string }) {
  const s = STATUS[status] ?? { tone: "neutral", icon: "•", label: status };
  return (
    <span className={`status status-${s.tone}`}>
      <span className="status-icon" aria-hidden>
        {s.icon}
      </span>
      {s.label}
    </span>
  );
}

export function TierBadge({ tier }: { tier: number }) {
  const text = ["Tier 0 · read-only", "Tier 1 · auto", "Tier 2 · approval", "Tier 3 · approval, external"][tier];
  return <span className={`tier tier-${tier}`}>{text ?? `Tier ${tier}`}</span>;
}

export function Card({ title, actions, children }: { title?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <header className="card-head">
          <h2>{title}</h2>
          <div className="card-actions">{actions}</div>
        </header>
      )}
      {children}
    </section>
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

export function ago(ts: number | null | undefined): string {
  if (!ts) return "";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 60) return `${Math.round(s)} s ago`;
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  return `${Math.round(s / 3600)} h ago`;
}
