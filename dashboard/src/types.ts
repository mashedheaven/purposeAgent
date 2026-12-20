export type Category =
  | "infra_fault"
  | "flaky_test"
  | "config_fault"
  | "firmware_regression"
  | "product_bug"
  | "inconclusive";

export interface LabState {
  mode: string;
  planner: string;
  model: string | null;
  busy: string | null;
  base_build: string | null;
  candidate_build: string | null;
  latest_run: string | null;
  runs: { id: string; label: string; created_at: number }[];
  pending_approvals: number;
}

export interface Device {
  device_id: string;
  fw: string | null;
  role: "base" | "candidate" | "other";
  powered: boolean | null;
  booting: boolean | null;
  uptime_s: number | null;
  boot_count: number | null;
  circuit: string;
  locked_by: string | null;
  note: string | null;
  failed_recoveries: number;
  reset_reason: string | null;
}

/** Lab-plane reads come back as data or as an error, never both. */
export type LabRead<T> = T | { error: string };

export interface DeviceDetail extends Device {
  memory: LabRead<{ free_heap: number; min_free_heap: number; samples: { uptime_s: number; free: number }[] }>;
  serial: LabRead<{ lines: string[]; seconds_since_last_line: number | null }>;
  incidents: { id: string; run_id: string; status: string; category: Category | null }[];
}

export interface Ping {
  device_id: string;
  transmitted?: number;
  received?: number;
  loss_pct?: number;
  rtt_ms_avg?: number | null;
  error?: string;
}

export interface Commit {
  sha: string;
  index: number;
  message: string;
  author: string;
}

export interface TimelineEntry {
  ts: number;
  kind: string;
  incident_id: string | null;
  devices?: number;
  tool?: string;
  action?: string;
  tier?: number;
  status?: string;
  by?: string;
  summary?: string;
  source?: string;
  category?: Category | null;
}

export interface BisectStep {
  build: string;
  sha: string;
  fails: boolean;
  runs: boolean[];
  endpoint?: boolean;
}

export interface Issue {
  id: string;
  title: string;
  body: string;
  labels: string[];
  severity: string;
  test: string | null;
  incident_id: string | null;
  evidence: string[];
  created_at: number;
  status: string;
}

export interface Failure {
  result_id: number;
  device_id: string;
  build_id: string;
  test: string;
  message: string;
  kind: string;
}

export interface Cluster {
  id: string;
  run_id: string;
  key: string;
  scope: "device" | "test";
  device_id: string | null;
  test: string | null;
  signature: string;
  failure_kind: string;
  devices: string[];
  tests: string[];
  failures: Failure[];
}

export interface Verdict {
  category: Category;
  sub_cause: string;
  confidence: number;
  summary: string;
  evidence_ids: string[];
}

export interface Grounding {
  grounded: boolean;
  support: string[];
  contradictions: string[];
  missing: string[];
  reason: string;
}

export interface Incident {
  id: string;
  run_id: string;
  status: string;
  planner: string;
  cluster: Cluster;
  verdict: Verdict | null;
  grounding: Grounding | null;
  summary: string | null;
  stats: Record<string, unknown> | null;
  created_at: number;
}

export interface LabEvent {
  id: number;
  incident_id: string | null;
  run_id: string | null;
  ts: number;
  kind: string;
  payload: Record<string, any>;
}

export interface Approval {
  id: string;
  incident_id: string;
  run_id: string;
  action: string;
  args: Record<string, unknown>;
  tier: number;
  rationale: string;
  evidence: string[];
  evidence_summaries: { id: string; summary: string }[];
  status: string;
  requested_at: number;
  decided_at: number | null;
  decided_by: string | null;
  comment: string | null;
  consumed_at?: number | null;
}

export interface Report {
  run_id: string;
  headline: string;
  items: {
    incident_id: string;
    status: string;
    category: Category | null;
    label: string;
    scope: string;
    summary: string;
    actions: string;
    grounded: boolean | null;
  }[];
}

export interface RunDetail {
  run: { id: string; label: string; status: string; created_at: number; meta: Record<string, any> };
  devices: string[];
  tests: string[];
  matrix: Record<string, Record<string, { status: string; message: string; build: string }>>;
  quarantined: string[];
}

export interface Oversight {
  decided: number;
  approved: number;
  rejected: number;
  override_rate: number | null;
  median_seconds_to_decision: number | null;
  decided_within_10s: number | null;
  security_events: { incident_id: string; ts: number; kind: string; [k: string]: any }[];
  issues: Issue[];
  quarantine: { test: string; reason: string; incident_id: string; created_at: number }[];
}
