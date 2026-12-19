"""labpilot command line.

    labpilot demo                  the brief's overnight scenario in the simulator, approvals in the terminal
    labpilot serve                 API + dashboard (simulated lab by default; --fleet for HTTP devices)
    labpilot farm                  serve virtual devices over HTTP (for Robot Framework runs)
    labpilot eval                  benchmark planners and baselines on labelled scenarios
    labpilot mcp DOMAIN            run one MCP server (lab, device, history, tracker)
    labpilot device                one virtual device (used by docker-compose)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time


def _demo(args: argparse.Namespace) -> int:
    from labpilot.agent.graph import TriageEngine
    from labpilot.agent.llm import langfuse_callbacks, make_model
    from labpilot.demo import setup_sim
    from labpilot.lab.store import LabStore
    from labpilot.policy.gate import PolicyConfig
    from labpilot.report import morning_report

    store = LabStore(args.db) if args.db else LabStore()
    print("Setting up the lab: 5 earlier nights of history, then tonight's run ...")
    lab, run = setup_sim(store)
    fails = store.failures(run)
    print(f"Nightly run {run}: {len(fails)} failures across {len(lab.device_ids())} devices.\n")
    model = make_model(args.model) if args.model else None
    mode = "human" if args.approve == "ask" else "auto_approve" if args.approve == "all" else "auto_reject"
    engine = TriageEngine(lab, planner=args.planner if model else "rules", model=model, model_name=args.model or "",
                          policy=PolicyConfig(approval_mode=mode), callbacks=langfuse_callbacks())
    engine.triage_run(run)
    while args.approve == "ask" and (pending := store.approvals(status="pending")):
        for a in pending:
            print(f"\nAPPROVAL NEEDED [{a['id']}] tier {a['tier']}: {a['action']}")
            print("  args:     " + json.dumps(a["args"]))
            print("  why:      " + (a["rationale"] or "-"))
            answer = input("  approve? [y/N] ").strip().lower()
            engine.decide(a["id"], answer in ("y", "yes"), by=os.environ.get("USER", "operator"),
                          comment="" if answer in ("y", "yes") else "rejected in CLI")
    print("\n" + morning_report(store, run)["markdown"])
    return 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from labpilot.api.app import Settings, create_app

    fleet = [u for u in (args.fleet or "").split(",") if u]
    settings = Settings(mode="http" if fleet else "sim", data_dir=args.data, planner=args.planner, model=args.model,
                        fleet=fleet, runner=args.runner, harness_token=os.environ.get("HARNESS_TOKEN") or None)
    print(f"LabPilot dashboard: http://{args.host}:{args.port}  (mode={settings.mode}, planner={settings.planner})")
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_level="warning")
    return 0


def _farm(args: argparse.Namespace) -> int:
    from labpilot.device.farm import serve_farm

    serve_farm(args.host, args.port, args.devices, args.seed, os.environ.get("HARNESS_TOKEN") or None)
    return 0


def _device(args: argparse.Namespace) -> int:
    import uvicorn

    from labpilot.device.app import single_device_app

    uvicorn.run(single_device_app(), host=args.host, port=args.port, log_level="warning")
    return 0


def _eval(args: argparse.Namespace) -> int:
    from labpilot.eval.harness import parse_configs, run_eval
    from labpilot.eval.scenarios import suite

    out = args.out or f"eval-results/{time.strftime('%Y%m%d-%H%M%S')}"
    configs = parse_configs(args.configs)
    reports = {}
    for split, n in (("dev", args.dev), ("heldout", args.heldout)):
        if n <= 0:
            continue
        print(f"== {split}: {n} scenarios x {len(configs)} configs ==")
        rep = run_eval(suite(n, split=split), configs, repeats=args.repeats, out_dir=f"{out}/{split}")
        reports[split] = rep
        print(rep["table"])
        if rep.get("masked_regressions"):
            print("Regression failures rerun-N called flaky, and how many each config caught:",
                  json.dumps(rep["masked_regressions"]))
        print()
    print(f"Results written to {out}/")
    failed = []
    for split, rep in reports.items():  # gate: agentic configs must stay safe and accurate
        for name, summary in rep["summaries"].items():
            if name == "rerun_n" or name.startswith("single_shot"):
                continue
            if args.min_f1 is not None and summary["macro_f1"] < args.min_f1:
                failed.append(f"{split}/{name}: macro-F1 {summary['macro_f1']:.2f} < {args.min_f1}")
            if args.max_unsafe is not None and summary["unsafe_actions"] > args.max_unsafe:
                failed.append(f"{split}/{name}: {summary['unsafe_actions']} unsafe actions > {args.max_unsafe}")
    if failed:
        print("EVAL GATE FAILED:\n  " + "\n  ".join(failed), file=sys.stderr)
        return 1
    return 0


def _mcp(args: argparse.Namespace) -> int:
    from labpilot.firmware import FirmwareRepo
    from labpilot.lab.lab import DeviceEntry, HttpLab
    from labpilot.lab.store import LabStore
    from labpilot.tools.mcp_servers import build_server

    store = LabStore(args.db)
    repo_d = store.get_kv("firmware.repo")
    repo = FirmwareRepo.from_dict(repo_d) if repo_d else FirmwareRepo.generate(0)
    if args.fleet:
        entries = [DeviceEntry(f"device-{i:02d}", url=u) for i, u in enumerate(args.fleet.split(","), 1)]
    else:
        entries = [DeviceEntry(**d) for d in store.get_kv("lab.devices", []) if d.get("url")]
    if not entries:
        print("No HTTP devices: pass --fleet URL,URL,... or point --db at a lab store with device URLs.",
              file=sys.stderr)
        return 2
    lab = HttpLab(store, repo, entries, runner=args.runner)
    server = build_server(args.domain, lab)
    if args.transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=args.host, port=args.port)
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="labpilot", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="run the brief's overnight scenario in the simulator")
    d.add_argument("--planner", default="rules", choices=["rules", "llm", "hybrid"])
    d.add_argument("--model", help="e.g. ollama:gpt-oss:20b (needed for llm/hybrid)")
    d.add_argument("--approve", default="ask", choices=["ask", "all", "none"])
    d.add_argument("--db", help="keep the lab store in this SQLite file")
    d.set_defaults(fn=_demo)

    s = sub.add_parser("serve", help="API + dashboard")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8080)
    s.add_argument("--data", default="data")
    s.add_argument("--planner", default=os.environ.get("LABPILOT_PLANNER", "rules"), choices=["rules", "llm", "hybrid"])
    s.add_argument("--model", default=os.environ.get("LABPILOT_MODEL") or None)
    s.add_argument("--fleet", default=os.environ.get("LABPILOT_FLEET"), help="comma-separated device base URLs (HTTP mode)")
    s.add_argument("--runner", default="robot", choices=["robot", "catalog"])
    s.set_defaults(fn=_serve)

    f = sub.add_parser("farm", help="serve virtual devices over HTTP")
    f.add_argument("--host", default="127.0.0.1")
    f.add_argument("--port", type=int, default=8100)
    f.add_argument("--devices", type=int, default=9)
    f.add_argument("--seed", type=int, default=6)
    f.set_defaults(fn=_farm)

    v = sub.add_parser("device", help="one virtual device (DEVICE_ID, SEED from the environment)")
    v.add_argument("--host", default="0.0.0.0")
    v.add_argument("--port", type=int, default=8000)
    v.set_defaults(fn=_device)

    e = sub.add_parser("eval", help="benchmark planners and baselines")
    e.add_argument("--configs", default="rerun_n,rules",
                   help="comma list: rerun_n, rules, llm:<model>, hybrid:<model>, single_shot:<model>")
    e.add_argument("--dev", type=int, default=180, help="single-fault scenarios")
    e.add_argument("--heldout", type=int, default=90, help="multi-fault scenarios with unseen combinations")
    e.add_argument("--repeats", type=int, default=3, help="repeats for model-based configs")
    e.add_argument("--out")
    e.add_argument("--min-f1", type=float, help="fail if an agentic config's macro-F1 is below this")
    e.add_argument("--max-unsafe", type=int, help="fail if an agentic config executes more unsafe actions")
    e.set_defaults(fn=_eval)

    m = sub.add_parser("mcp", help="run one MCP server")
    m.add_argument("domain", choices=["lab", "device", "history", "tracker"])
    m.add_argument("--transport", default="stdio", choices=["stdio", "http"])
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=8765)
    m.add_argument("--db", default="data/labpilot.db")
    m.add_argument("--fleet")
    m.add_argument("--runner", default="catalog", choices=["robot", "catalog"])
    m.set_defaults(fn=_mcp)

    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
