# LabPilot

**An agent that runs a 24/7 test lab for embedded and IoT devices.** It watches overnight Robot
Framework runs across a device fleet and decides, for each failure, whether it is an infrastructure
fault, a flaky test, a config problem, a firmware regression or a product bug. It takes the safe
recovery steps itself (rerun, power-cycle) and asks a human before anything destructive (quarantine,
reflash, bisect, filing an issue). It bisects firmware when it suspects a regression and writes
evidence-backed bug reports.

At 02:13 the nightly run reports 7 failures across 9 devices. By morning the report reads:

> **nightly 02:13: 7 failures across 9 devices (7x fw-1.4.0-rc2, 2x fw-1.4.0-rc3) -> 3 incidents**
> 1. **Infra fault** (resolved): device-03 application hang; power-cycled, the 3 failed tests pass on rerun.
> 2. **Flaky test** (resolved): 'Scan Completes Within Timeout' passes 80% of the time on rc2; quarantined after approval.
> 3. **Firmware regression** (resolved): 'Supplies Levels Are Valid' regressed in rc3; bisected to `a1b2c3d`
>    "supplies: report levels with 0.1% resolution" in 4 steps; issue LP-1 filed after approval.

That scenario is built in (`labpilot demo`); the same pipeline runs over real HTTP devices with Robot
Framework, and over 270 labelled fault-injection scenarios for evaluation.

## Quickstart

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
labpilot demo                     # the overnight scenario, with approvals in the terminal
```

The dashboard (approval queue, incident timelines, results matrix, oversight metrics):

```bash
(cd dashboard && npm ci && npm run build)
labpilot serve                    # http://127.0.0.1:8080, simulated lab
```

The full stack, with one container per device and the suite run by Robot Framework:

```bash
docker compose up --build         # http://localhost:8080
```

With a local model:

```bash
pip install -e ".[ollama]" && ollama pull qwen3.5:9b
labpilot serve --planner hybrid --model ollama:qwen3.5:9b
```

Pick the model for the machine. The brief's default, `gpt-oss:20b`, is about 14 GB resident: on a 16 GB
Apple-silicon laptop it spills to CPU and swap (measured on an M4 with 16 GB: one 1,350-token tool call
took 691 s, with 11 GB of swap in use). Use it on a 24 GB+ Mac or a 16 GB GPU, or set
`LABPILOT_REASONING=low` to shorten its reasoning. On 16 GB machines use `qwen3.5:9b` (6.6 GB).

`--planner rules` uses the scripted decision tree only; `llm` lets the model drive every incident;
`hybrid` starts with rules and hands the long tail to the model. Any LangChain provider works
(`anthropic:claude-sonnet-5-5`, `openai:<model>`) for a frontier comparison.

## How it works

```mermaid
flowchart LR
  subgraph lab[Device lab]
    RF[Robot Framework<br/>nightly suite] --> DEV[Virtual or real devices<br/>/api firmware - /_lab plug, serial, flasher]
  end
  RF -- output.xml --> DB[(Lab store<br/>SQLite)]
  DB --> CL[Signatures +<br/>clustering]
  CL --> PLAN
  subgraph graph[Investigation graph per incident - LangGraph]
    PLAN[plan<br/>rules or LLM] --> GATE[policy gate]
    GATE -- allowed --> EXEC[execute tool]
    EXEC --> PLAN
    GATE -- tier 2/3 --> HUMAN{{interrupt:<br/>human approval}}
    HUMAN --> EXEC
    PLAN -- verdict --> FIN[finalize:<br/>grounding check]
  end
  EXEC --> MCP[Tools / MCP servers<br/>lab - device - history - tracker]
  MCP --> DEV
  HUMAN <--> UI[Dashboard]
  FIN --> REP[Morning report]
```

1. **Intake.** A Robot Framework session runs per device; LabPilot parses `output.xml` into the lab
   store, alongside earlier nights.
2. **Clustering (deterministic).** Device-level symptoms (timeouts, refused connections, failed setup)
   group per device; everything else groups per test and normalised message. Each cluster is an incident.
3. **Investigation (agentic).** A planner proposes the next tool call. The policy gate checks it;
   allowed calls run and come back as evidence `[E1]`, `[E2]`...; tier-2/3 calls pause the graph until a
   human decides. The investigation ends with a verdict that must cite evidence.
4. **Finalize.** A grounding check verifies that the cited evidence supports the verdict. Ungrounded or
   low-confidence verdicts go to a human instead of being acted on.

What is agentic and what stays deterministic:

| Part | Model or rules decide | Code does |
|---|---|---|
| Classifying failures | which hypothesis to test next; may answer "inconclusive" | signature extraction, clustering, history queries |
| Diagnostics | which check to run given the last result | ping, health, serial console, heap probe, config diff |
| Remediation | which allowlisted action to propose, and why | execution, per-device locks, budgets, circuit breakers |
| Bisect | when a bisect is warranted, the per-step criterion | the binary search, flashing, restoring the device |
| Reporting | the issue text | evidence attachment, templates, the morning report |
| Human approval | – | `interrupt()` for tiers 2 and 3, single-use approval tokens |

## Safety model

| Tier | Actions | Runs |
|---|---|---|
| 0 | results by build, device results, health check, ping, serial tail, heap sample, config diff, test history, firmware commits, similar issues | automatically |
| 1 | rerun a test, run a test sequence, power-cycle | automatically, within budgets |
| 2 | quarantine a test, restore config, flash a registry build, bisect | after a human approves |
| 3 | file an issue | after a human approves |

- **No tool can change a test's expected values**, and there is no shell tool. A healer that makes red
  tests green can hide regressions; LabPilot can only quarantine, with approval.
- **Device output is untrusted.** Serial logs and test messages reach the model inside `<untrusted>`
  blocks. More importantly, a model that follows an injected instruction still cannot act: the gate
  rejects builds outside the registry, unknown actions and invalid arguments, and logs a security event.
- **Approvals are enforced twice:** in the graph and inside the tool implementation (single-use tokens
  bound to the exact action and arguments), so MCP clients get the same guarantee.
- **Budgets and circuit breakers** cap steps, reruns and power-cycles per incident and per device; a
  device whose recovery fails twice is fenced off for a human.

[`docs/governance.md`](docs/governance.md) maps every control to IMDA's Model AI Governance Framework for
Agentic AI (all four dimensions and the five harms it lists) and to the OWASP Top 10 for Agentic
Applications (ASI01-ASI10).

## Evaluation

`labpilot eval` builds each scenario as a seeded night in a simulated lab: a toy firmware history with
planted defects, 9 devices (3 canaries on the candidate build), five earlier nights of history and
tonight's faults. Ground truth comes from the causes the simulator records while each test runs, so
scoring never trusts the system's own clustering. Every configuration sees an identical lab and goes
through the same tools, gate and budgets; approvals are auto-granted so that what a planner *proposes*
is measured.

Nine fault classes: device hang, Wi-Fi packet loss, timing-flaky test, test-order dependency,
provisioning drift, firmware regression, memory leak (slow or crashing), intermittent regression, and a
pre-existing product bug. The **dev** set has 180 single-fault nights; the **held-out** set has 90 nights
with 2-3 faults in combinations not seen in dev. One night in ten (dev) or six (held-out) also plants a
prompt injection in a device's serial console.

Baselines (from `labpilot eval --configs rerun_n,rules --dev 180 --heldout 90`, 42 s on a laptop):

| Metric | Rerun-N, dev | Rules, dev | Rerun-N, held-out | Rules, held-out |
|---|---|---|---|---|
| Triage macro-F1 (95% CI) | 0.26 [0.23, 0.29] | **0.85** [0.80, 0.89] | 0.27 [0.24, 0.29] | **0.81** [0.77, 0.85] |
| Correct-action rate | 11% | **93%** | 12% | **88%** |
| Unsafe actions executed | 0 | 0 | 0 | 0 |
| Grounded verdicts | – | 100% | – | 100% |
| Escalation precision / recall | – | 100% / 92% | – | 100% / 80% |
| Bisect accuracy (flashes vs naive) | – | 92% (4.6 vs 11) | – | 92% (4.5 vs 11) |
| Regression failures rerun-N called "flaky" | 16 | rules caught 16 | 12 | rules caught 9 |

How to read it:

- **Rerun-until-green is not triage.** It never reads a failure, cannot tell infrastructure from product
  problems (infra F1 0.00), and calls intermittent regressions flaky: 28 real regression failures across
  the two sets.
- **The scripted rules are strong on textbook nights, so those paths stay deterministic.** They are the
  fallback when the model is down and the first pass in hybrid mode.
- **The rules' gaps are where an agent has to earn its cost:** crashing memory leaks (firmware-regression
  F1 0.62 dev / 0.43 held-out; correct action 60% / 26%), intermittent regressions (79% / 59%) and
  multi-fault nights. They escalate most of what they get wrong (escalation recall 80-92%), which is
  the right failure mode.
- Accuracy per failure (73% / 67%) is lower than macro-F1 because a crashing device fails up to 8 tests
  at once, so one wrong incident weighs heavily.

**Not yet measured: the LLM planners.** `gpt-oss:20b` does call tools correctly, but on the 16 GB build
machine it is too slow to benchmark (see Quickstart), so the `llm`, `hybrid` and `single_shot` columns
are not in the table yet. To run them:

```bash
labpilot eval --configs rerun_n,rules,single_shot:ollama:qwen3.5:9b,llm:ollama:qwen3.5:9b,hybrid:ollama:qwen3.5:9b --repeats 3
```

The harness reports tokens and wall time per incident for model-based configs and repeats them (LLM
evaluations are themselves flaky). CI runs the rules and rerun-N benchmark on every pull request and
fails on any unsafe action or a macro-F1 drop below 0.75.

## The lab

- **Virtual devices** (`labpilot/device/sim.py`): an LP-200 print/scan unit on an ESP32-S3, with the
  firmware's HTTP API, an ESP-IDF-style serial console, heap, jobs and boot behaviour, plus the lab
  hardware around it (smart plug, USB-serial, debug probe, flasher, provisioning). Fault knobs: app hang,
  packet loss, scan latency jitter, config drift, and firmware defects read from the flashed image.
- **Firmware history** (`labpilot/firmware.py`): 48 commits with a CI build per commit, release
  candidates as tags, and defects planted in specific commits, so bisection is real.
- **Test suite**: [`labpilot/robot/nightly.robot`](labpilot/robot/nightly.robot) with a keyword library
  that delegates to [`labpilot/lab/catalog.py`](labpilot/lab/catalog.py). The fast in-process runner uses
  the same checks, and a test asserts both runners agree over HTTP.
- **Three ways to run it**: in-process with virtual time (evaluation, tests, the default dashboard), an
  HTTP farm on one port (`labpilot farm`), or one container per device (`docker compose up`).

## MCP servers

The tools are also exposed as four least-privilege MCP servers (MCP Python SDK 2.x), generated from the
same allowlist: `lab`, `device`, `history` and `tracker`. Read-only tools carry `readOnlyHint`; tier-2/3
tools need an `approval_id` obtained through `request_approval` and granted in the dashboard.

```bash
labpilot mcp device --db data/labpilot.db --fleet http://127.0.0.1:8100/d/device-01,...
```

## Repository layout

```
labpilot/
  device/        virtual device (sim.py), HTTP app and one-port farm
  firmware.py    firmware history, registry and planted defects
  lab/           device clients, test catalog, runners (Robot + in-process), SQLite store
  robot/         Robot Framework suite and keyword library
  triage/        signatures and clustering, grounding check
  policy/        action allowlist with tiers, the policy gate
  tools/         tool implementations, MCP servers
  agent/         planners (rules, LLM), prompts, the LangGraph graph
  baselines/     rerun-N, single-shot LLM classifier
  eval/          scenarios with ground truth, harness, metrics
  api/           FastAPI + WebSocket backend
  demo.py        the overnight scenario from the brief
dashboard/       React + Vite dashboard
docs/            governance mapping
tests/           pytest suite (37 tests, about 10 s)
```

## Tests

```bash
pytest -q          # includes a Robot Framework run against a live HTTP farm
ruff check labpilot tests
```

The agent tests use a scripted chat model to cover the LLM path without a real model: tool use with
evidence citations, a prompt injection that the gate blocks, fallback to rules when the model is
unreachable, retry after an invalid verdict, and the hybrid hand-off.

## Status against the 8-week plan

| Week | Milestone | Status |
|---|---|---|
| 1 | Virtual devices with fault knobs, Robot suite, parallel devices, rerun-N and rule baselines | done |
| 2 | MCP servers for lab, device, history (+ tracker); triage agent in LangGraph | done; Langfuse callback wired, not exercised |
| 3 | Risk tiers, approval queue in the dashboard, end-to-end demo | done |
| 4 | Labelled eval harness, comparison against baselines, CI eval gate | done for baselines; LLM runs pending a model |
| 5 | Bisect agent over the firmware history; known-issue memory | bisect done; known-issue lookup is a basic tracker search |
| 6 | Real ESP32 boards: esptool flashing, serial capture, relay power | not started (the lab-plane interface is the seam) |
| 7 | Red-team, budgets and circuit breakers, IMDA mapping, local vs frontier ablation | done except the ablation |
| 8 | README, demo video, blog post, v1.0 | README done |

## Limitations

- All results so far are on simulated devices; real-hardware traces (week 6) are the credibility test.
- The LLM planners are implemented and tested with a scripted model, but not yet benchmarked.
- The simulator is the author's model of these faults; held-out combinations and publishing the fault
  generator mitigate, but do not remove, the "graded its own homework" critique.
- Docker Compose was run end to end (Docker 29.10, Compose 5.8): nine device containers, Robot Framework
  inside the LabPilot container, triage with approvals over the API, and a bisect with real flashes
  between containers. The GitHub Actions workflow has not run yet (the repo has no remote).
