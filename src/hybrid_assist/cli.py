"""Command line interface: `hybrid-assist <command>` (or `python -m hybrid_assist`)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from hybrid_assist import __author__, __url__, __version__
from hybrid_assist.benchmark import TASKS, run_benchmark
from hybrid_assist.registry.capabilities import CAPABILITIES
from hybrid_assist.contracts import STRATEGIES, TASK_TYPES, ContractError, DelegateRequest
from hybrid_assist.core.orchestrator import Orchestrator
from hybrid_assist.render import render_json, render_response
from hybrid_assist.security.policy import POLICY_RELATIVE, POLICY_TEMPLATE, find_workspace_root, load_policy
from hybrid_assist.settings import Settings, config_dir


def _request(ns: argparse.Namespace) -> DelegateRequest:
    args = {
        "task": ns.task,
        "task_type": ns.type,
        "strategy": ns.strategy,
        "files": ns.file or [],
        "context": ns.context or "",
        "models": ns.model or [],
        "language": ns.language or "",
        "allow_hosted": not ns.local_only,
        "max_models": ns.max_models,
        "workspace": str(Path.cwd()),
        "write_to": getattr(ns, "write_to", None) or "",
    }
    if ns.context_file:
        args["context"] += Path(ns.context_file).read_text(encoding="utf-8", errors="replace")
    if not sys.stdin.isatty() and ns.stdin:
        args["context"] += sys.stdin.read()
    if ns.classification:
        args["classification"] = ns.classification
    return DelegateRequest.from_args(args)


def cmd_status(ns, orc: Orchestrator) -> int:
    data = orc.status(str(Path.cwd()))
    if ns.json:
        print(render_json(data))
        return 0
    s = data["settings"]
    print(f"hybrid-assist {__version__} by {__author__} ({__url__})")
    for name, p in data["providers"].items():
        state = "OK " if p.get("ok") else "ERR"
        extra = p.get("version") or p.get("error") or p.get("note") or ""
        print(f"  [{state}] {name:<12} {p['location']:<6} {extra}")
    if not data["models"]:
        print("  no models discovered" + (f": {data['discovery_errors']}" if data["discovery_errors"] else ""))
    for m in data["models"]:
        flags = ("loaded " if m["loaded"] else "") + ("" if m["enabled"] else "disabled ")
        ver = ", ".join(f"{k} {v}" for k, v in m["verified"].items()) or "not benchmarked"
        print(f"  - {m['id']:<36} {flags}caps={','.join(m['capabilities'])} verified: {ver}")
    print(f"  hosted inference: {'enabled' if s['hosted_enabled'] else 'disabled'}")
    for h in s["hosted_providers"]:
        found = data["hosted_models"].get(h["name"], {})
        print(f"    tier {h['tier']} {h['name']}: {h['api_type']} {h['base_url'] or '(no url)'} model={h['model']} key={h['api_key']} "
              f"ready={h['ready']} models={found.get('enabled', 0)}")
    print("  escalation order: " + " -> ".join(s["escalation_order"]))
    w = data["workspace"]
    print(f"  workspace: {w['root']}")
    print(f"    policy: {w['policy_file'] or 'none (defaults: internal, hosted blocked)'}; classification={w['classification']}")
    for e in w["policy_errors"] + s["warnings"] + data["warnings"]:
        print(f"  WARNING: {e}")
    ok = any(p.get("ok") for p in data["providers"].values())
    return 0 if ok else 1


def cmd_models(ns, orc: Orchestrator) -> int:
    reg = orc.registry
    reg.refresh(force=True, refetch_hosted=ns.refresh, clear_unusable=ns.refresh)
    if ns.json:
        print(render_json([e.public_view() for e in reg.entries()]))
        return 0
    print("escalation order: " + " -> ".join(orc.settings.escalation_order()))
    for layer in reg.layered_view(ns.capability or "", include_disabled=ns.all, limit=0 if ns.all else 12):
        print(f"\n{layer['layer']}: {layer['provider']} ({layer['count']} models)")
        for line in layer["models"]:
            print(f"  {line}")
        if layer.get("more"):
            print(f"  ... {layer['more']}")
    for name, err in reg.errors.items():
        print(f"\n{name}: discovery failed: {err}")
    for name, note in reg.notes.items():
        print(f"\n{name}: {note}")
    return 0


def cmd_route(ns, orc: Orchestrator) -> int:
    print(render_json(orc.route(_request(ns))))
    return 0


def cmd_delegate(ns, orc: Orchestrator) -> int:
    if ns.write_to:
        # A person typing --write-to has chosen it; a workspace policy can still forbid it.
        orc.settings.write_new_files = True
    resp = orc.delegate(_request(ns), "cli")
    print(render_json(resp.to_dict()) if ns.json else render_response(resp))
    return 0 if resp.status in ("completed", "partial") else 2


def cmd_benchmark(ns, orc: Orchestrator) -> int:
    if (ns.hosted or ns.hosted_only) and not orc.settings.configured_hosted:
        print("no hosted provider is configured for this terminal. Plugin options (and the API key) reach only the\n"
              "MCP server inside Claude Code, so either ask Claude to run hybrid_benchmark with include_hosted,\n"
              "or set HYBRID_ASSIST_HOSTED_ENABLED, _BASE_URL and _API_KEY in this shell.")
        if ns.hosted_only:
            return 1

    def progress(r):
        print(f"{r['model']:<34} {r['task']:<18} {'PASS' if r['passed'] else 'fail':<4} {r['seconds']:>6}s {r['error']}", flush=True)

    result = run_benchmark(orc, ns.model or None, ns.task or None, progress,
                           include_hosted=ns.hosted or ns.hosted_only, max_hosted_per_provider=ns.max_hosted,
                           include_local=not ns.hosted_only)
    for model_id, why in result["skipped"].items():
        print(f"{model_id}: {why}")
    print(f"\nevidence stored in {result['stored_in']}")
    return 0


def cmd_policy(ns, orc: Orchestrator) -> int:
    cwd = Path.cwd().resolve()
    root = find_workspace_root(cwd, use_env=False) if not ns.here else cwd
    path = root / POLICY_RELATIVE
    if ns.action == "init":
        if root != cwd and not ns.git_root:
            # A policy at the git root covers every project below it, which is rarely
            # what someone running this inside one project means.
            print(f"this folder is inside the git repository {root}.\n"
                  f"  --here      create {cwd / POLICY_RELATIVE} (this folder only)\n"
                  f"  --git-root  create {path} (applies to everything under {root})")
            return 1
        if path.exists():
            print(f"policy already exists: {path}")
            return 1
        path.parent.mkdir(parents=True, exist_ok=True)
        text = POLICY_TEMPLATE
        if ns.classification:
            text = text.replace('classification = "internal"', f'classification = "{ns.classification}"', 1)
        path.write_text(text, encoding="utf-8")
        print(f"created {path}")
        return 0
    policy = load_policy(root, orc.settings.default_classification)
    print(render_json({
        "root": str(root),
        "file": str(policy.source) if policy.source else None,
        "classification": policy.classification,
        "allow_hosted_internal": policy.allow_hosted_internal,
        "hosted_providers": policy.hosted_providers,
        "deny_paths": policy.deny_paths,
        "restricted_paths": policy.restricted_paths,
        "redact_secrets": policy.redact_secrets,
        "errors": policy.errors,
    }))
    return 0


def cmd_traces(ns, orc: Orchestrator) -> int:
    for rec in orc.tracer.tail(ns.n):
        attempts = " | ".join(f"{a['model']}:{a['status']}:{a['duration_ms'] / 1000:.1f}s" for a in rec.get("attempts", []))
        print(f"{rec.get('ts')} {rec.get('trace_id')} {rec.get('tool'):<16} {rec.get('task_type'):<15} {rec.get('status'):<13} {attempts}")
    return 0


def cmd_config(ns, orc: Orchestrator) -> int:
    path = config_dir() / "config.toml"
    print(f"config file: {path} ({'exists' if path.exists() else 'missing'})")
    print(render_json(orc.settings.public_view()))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="hybrid-assist", description="Local-first model delegation for Claude Code.")
    p.add_argument("--version", action="version", version=f"hybrid-assist {__version__} by {__author__} ({__url__})")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("status", help="provider health, models, workspace policy")
    s.add_argument("--json", action="store_true")
    mo = sub.add_parser("models", help="model catalog grouped by layer (local, hosted tier 1, tier 2)")
    mo.add_argument("--capability", choices=CAPABILITIES, help="only models with this capability")
    mo.add_argument("--refresh", action="store_true", help="re-fetch hosted model lists")
    mo.add_argument("--all", action="store_true", help="include disabled models")
    mo.add_argument("--json", action="store_true", help="full records")
    sub.add_parser("config", help="effective settings (no secrets)")

    for name, helptext in (("delegate", "run a task"), ("route", "show the routing decision without calling a model")):
        d = sub.add_parser(name, help=helptext)
        d.add_argument("task")
        d.add_argument("-t", "--type", default="general", choices=TASK_TYPES)
        d.add_argument("-s", "--strategy", default="auto", choices=STRATEGIES)
        d.add_argument("-f", "--file", action="append", help="file path (repeatable)")
        d.add_argument("-c", "--context")
        d.add_argument("--context-file")
        d.add_argument("--stdin", action="store_true", help="append piped stdin to the context")
        d.add_argument("-m", "--model", action="append")
        d.add_argument("-l", "--language")
        d.add_argument("--classification", choices=("public", "internal", "restricted"))
        d.add_argument("--local-only", action="store_true")
        d.add_argument("--max-models", type=int, default=2)
        d.add_argument("--json", action="store_true")
        d.add_argument("--write-to", metavar="PATH",
                       help="code/test/doc tasks: save a result that passes every check to this NEW file (never overwrites)")

    b = sub.add_parser("benchmark", help=f"run the {len(TASKS)}-task benchmark (local models; hosted with --hosted)")
    b.add_argument("-m", "--model", action="append", help="model id (repeatable); hosted ids allowed")
    b.add_argument("--task", action="append", choices=[t.id for t in TASKS])
    b.add_argument("--hosted", action="store_true", help="also benchmark the top hosted models of each provider")
    b.add_argument("--max-hosted", type=int, default=3, help="hosted models per provider with --hosted (default 3)")
    b.add_argument("--hosted-only", action="store_true", help="skip local models")

    pol = sub.add_parser("policy", help="show or create the workspace policy")
    pol.add_argument("action", choices=("show", "init"), nargs="?", default="show")
    pol.add_argument("--classification", choices=("public", "internal", "restricted"))
    pol.add_argument("--here", action="store_true", help="use the current directory as the workspace root")
    pol.add_argument("--git-root", action="store_true", help="init: create the policy at the enclosing git root")

    t = sub.add_parser("traces", help="recent execution traces")
    t.add_argument("-n", type=int, default=20)

    sub.add_parser("mcp", help="run the MCP stdio server (used by Claude Code)")
    return p


COMMANDS = {
    "status": cmd_status,
    "models": cmd_models,
    "config": cmd_config,
    "delegate": cmd_delegate,
    "route": cmd_route,
    "benchmark": cmd_benchmark,
    "policy": cmd_policy,
    "traces": cmd_traces,
}


def main(argv: Optional[List[str]] = None) -> int:
    ns = build_parser().parse_args(argv)
    if ns.cmd == "mcp":
        from hybrid_assist.mcp_server.server import main as mcp_main

        return mcp_main()
    settings = Settings.load()
    orc = Orchestrator(settings)
    try:
        return COMMANDS[ns.cmd](ns, orc)
    except ContractError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
