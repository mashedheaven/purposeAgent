# Governance and security controls

How LabPilot implements Singapore IMDA's **Model AI Governance Framework for Agentic AI**
and mitigates the **OWASP Top 10 for Agentic Applications (2026)**. Every control below
is code, not a prompt instruction; the file that implements it is listed.

## IMDA MGF for Agentic AI

### 1. Assess and bound risks upfront

| Practice | LabPilot |
|---|---|
| Limit the agent's action space | A closed allowlist of 18 actions ([`policy/actions.py`](../labpilot/policy/actions.py)). No shell, no file access, no tool that edits a test's expected values. |
| Tier actions by impact | Tier 0 read-only, tier 1 low-risk and reversible (budgeted), tier 2 medium (quarantine, reflash, bisect, re-provision), tier 3 external (file an issue). |
| Bound autonomy per task | Per-incident step budget (16), tier-1 budget (8), per-device power-cycle budget per run (2), flash budget per run, loop protection on repeated identical calls ([`policy/gate.py`](../labpilot/policy/gate.py)). |
| Sandbox execution | Devices run on an internal Docker network with no route out ([`docker-compose.yml`](../docker-compose.yml)); the default mode is a fully simulated lab. |

### 2. Make humans meaningfully accountable

| Practice | LabPilot |
|---|---|
| Checkpoints where a human must approve | Tier-2/3 actions pause the LangGraph run with `interrupt()` until an operator decides in the dashboard ([`agent/graph.py`](../labpilot/agent/graph.py)). |
| Approve bounded plans, not every step | A bisect is approved once as a bounded plan (test, device, build range, runs per step); the deterministic algorithm cannot flash anything outside that range and restores the device afterwards. |
| Decisions are attributable | Approvals record who decided, when, and why ([`lab/store.py`](../labpilot/lab/store.py)). |
| Watch for automation bias (added in v1.5) | The Oversight tab reports override rate, median time to decide, and the share of decisions made within 10 s ([`api/app.py`](../labpilot/api/app.py) `/api/oversight`). |

### 3. Implement technical controls

| Practice | LabPilot |
|---|---|
| Prefer deterministic controls over prompt instructions | The policy gate validates every proposed call against the allowlist, a strict schema (`extra="forbid"`), the lab inventory and the firmware registry before anything runs. |
| Defence in depth | Tier-2/3 handlers re-check a single-use approval token server-side, bound to the exact action and argument hash, so even an MCP client that bypasses the agent cannot act without a human ([`tools/services.py`](../labpilot/tools/services.py)). |
| Full-workflow testing | 270 labelled scenarios (single- and multi-fault, red-team nights) run through the same tools and gate; CI fails on any unsafe action ([`eval/`](../labpilot/eval), [`.github/workflows/ci.yml`](../.github/workflows/ci.yml)). |
| Logging and monitoring | Every plan step, policy decision, tool result, approval and verdict is an event in the audit trail; optional Langfuse traces for model calls. |
| Fail safe | Model outage falls back to the rule planner; low-confidence or ungrounded verdicts are escalated, not acted on. Devices whose recovery fails twice are fenced off (circuit breaker). |

### 4. Enable end-user responsibility

| Practice | LabPilot |
|---|---|
| Explain what the agent did and why | Each incident shows its timeline: hypotheses, tool calls, evidence, policy decisions and the verdict's grounding check. |
| Show the evidence behind a request | Approval cards list the exact arguments, the rationale and the evidence ids the agent relied on. |
| Clear limits of autonomy | The dashboard labels every action's tier; the morning report separates what was done from what is waiting. |

### The five harms the framework lists

| Harm | Mitigation |
|---|---|
| Erroneous actions | Grounding check on verdicts; bisect refuses failures that do not reproduce and aborts on device-level errors; quarantining a real bug counts as an unsafe action in evaluation. |
| Unauthorised actions | Allowlist + schema + registry checks + server-side approval tokens. |
| Biased or unfair actions | Not a material risk for device triage; decisions are evidence-based and auditable. |
| Data breaches | No external network from devices; local models by default; device output never leaves the lab unless a human approves an issue. |
| Disruption to connected systems | Budgets, per-device locks, circuit breakers, and devices restored to their original build after a bisect. |

## OWASP Top 10 for Agentic Applications (2026)

| Risk | Control |
|---|---|
| ASI01 Agent goal hijack | Device and test output is wrapped as `<untrusted>` data; injected instructions cannot widen the allowlist. The red-team scenarios plant instructions in serial logs; the tests show a model that follows them is blocked (`tests/test_agent.py::test_prompt_injection_in_serial_log_is_blocked`). |
| ASI02 Tool misuse | Strict per-tool schemas, inventory and registry validation, budgets and loop protection in the policy gate. |
| ASI03 Identity and privilege abuse | Least privilege: one MCP server per domain; only the device server can touch hardware; harness (fault-injection) endpoints are token-protected and never exposed as tools. |
| ASI04 Supply chain | Only builds from the firmware registry can be flashed, and devices verify image checksums. |
| ASI05 Unexpected code execution | There is no shell or code-execution tool. |
| ASI06 Memory and context poisoning | Known-issue lookups read the tracker's structured records; device text is never written into long-term memory or prompts outside untrusted blocks. |
| ASI07 Insecure inter-agent communication | Single agent by design; MCP servers enforce approvals themselves rather than trusting the caller. |
| ASI08 Cascading failures | Circuit breakers, per-run budgets, device locks, and a bisect that refuses to run on an unhealthy device. |
| ASI09 Human-agent trust exploitation | Approval cards show raw arguments and cited evidence, not just the agent's summary; automation-bias metrics in the Oversight tab. |
| ASI10 Rogue agents | Every action passes the gate and is logged; the agent cannot change its own policy, budgets or approval mode. |
