"""MCP tool definitions and handlers (contract version 2.0)."""

from __future__ import annotations

from typing import Any, Callable, Dict, List

from hybrid_assist.benchmark import TASKS, run_benchmark
from hybrid_assist.contracts import STRATEGIES, TASK_TYPES, ContractError, DelegateRequest
from hybrid_assist.core.orchestrator import Orchestrator
from hybrid_assist.registry.capabilities import CAPABILITIES
from hybrid_assist.render import render_json, render_response

FILES_SCHEMA = {
    "type": "array",
    "description": (
        "Files for the delegated model to read, inside the workspace. Prefer this over pasting content: "
        "it costs you no output tokens. A path string, or {path, start_line, end_line} for an excerpt, "
        "or {path, content} to pass text you already have. Secret files (.env, keys, credentials) are never read."
    ),
    "items": {
        "anyOf": [
            {"type": "string"},
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer", "minimum": 1},
                    "end_line": {"type": "integer", "minimum": 1},
                    "content": {"type": "string"},
                },
                "required": ["path"],
            },
        ]
    },
}

COMMON = {
    "context": {"type": "string", "description": "Relevant excerpts: error output, logs, constraints. Keep it minimal."},
    "files": FILES_SCHEMA,
    "workspace": {"type": "string", "description": "Absolute path of the current project directory. Anchors relative file paths and the workspace policy."},
    "language": {"type": "string", "description": "Programming language, e.g. python."},
    "classification": {
        "type": "string",
        "enum": ["public", "internal", "restricted"],
        "description": "Optional. Can only make the workspace classification stricter. Use 'restricted' for anything sensitive so it never leaves the machine.",
    },
    "models": {"type": "array", "items": {"type": "string"}, "description": "Optional explicit model ids from hybrid_capabilities, tried in this order. Omit to let the router choose (recommended: it costs you no tokens)."},
    "allow_hosted": {"type": "boolean", "description": "Set false to keep this request local even if policy would allow hosted escalation.", "default": True},
}

TASK_TYPE = {"type": "string", "enum": list(TASK_TYPES), "description": "Drives model selection and output checks."}

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True}


def _schema(props: Dict[str, Any], required: List[str]) -> Dict[str, Any]:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "hybrid_delegate",
        "description": (
            "Delegate a self-contained engineering task to a local model (Ollama), with automatic escalation to a hosted "
            "model only when workspace policy allows. Returns a validated PROPOSAL (code, diff, plan, findings) that you "
            "must verify before using; the delegated model cannot change files or run commands. Pays off for large "
            "material (long logs, big documents: pass them by path and do not read them yourself first) and long output "
            "(tests, boilerplate). Reviews, summaries and log analysis of under ~8 KB are declined as not worth it. "
            "Evidence quotes come back with the file:line where the plugin found them verbatim; trust those and check only "
            "findings marked NOT found, instead of searching or re-reading the material."
        ),
        "inputSchema": _schema(
            {
                "task": {"type": "string", "description": "What to do, stated completely: the delegated model sees nothing else."},
                "task_type": TASK_TYPE,
                "strategy": {
                    "type": "string",
                    "enum": list(STRATEGIES),
                    "description": "auto/direct: best model, escalate on failure. sequential: draft then a second model reviews. independent: 2+ models answer separately and are compared. local_only: never hosted.",
                    "default": "auto",
                },
                "max_models": {"type": "integer", "minimum": 1, "maximum": 4, "default": 2},
                "write_to": {
                    "type": "string",
                    "description": (
                        "Optional, for code_generation/test_generation/documentation: a NEW file path in the workspace. "
                        "If the proposal passes every check, the plugin creates the file so you review it instead of "
                        "re-typing it (saves your output tokens). Never overwrites; only when file writing is enabled."
                    ),
                },
                **COMMON,
            },
            ["task"],
        ),
        "annotations": {"title": "Delegate task to local/hosted model", **READ_ONLY, "readOnlyHint": False},  # write_to can create a new file
    },
    {
        "name": "hybrid_review",
        "description": (
            "Independent review of code, a diff or a proposal by another model. Returns findings with severity and evidence. "
            "Set independent=true for two models and a comparison of where they agree. A plain review of under ~8 KB is "
            "declined (cheaper to review it yourself) unless independent=true."
        ),
        "inputSchema": _schema(
            {
                "material": {"type": "string", "description": "The code, diff or text to review."},
                "goal": {"type": "string", "description": "What the material is supposed to do, or what to look for."},
                "independent": {"type": "boolean", "default": False},
                **COMMON,
            },
            ["material"],
        ),
        "annotations": {"title": "Independent review", **READ_ONLY},
    },
    {
        "name": "hybrid_code_plan",
        "description": "Implementation plan for a multi-file change: numbered steps naming files and how to verify each, plus risks. Pass the relevant files by path.",
        "inputSchema": _schema({"task": {"type": "string"}, **COMMON}, ["task"]),
        "annotations": {"title": "Implementation plan", **READ_ONLY},
    },
    {
        "name": "hybrid_compare",
        "description": "Run the same task on two or more models independently and compare: agreed findings, single-model findings, overlap. Agreement is a signal, not proof.",
        "inputSchema": _schema(
            {"task": {"type": "string"}, "task_type": TASK_TYPE, "max_models": {"type": "integer", "minimum": 2, "maximum": 4, "default": 2}, **COMMON},
            ["task"],
        ),
        "annotations": {"title": "Compare models", **READ_ONLY},
    },
    {
        "name": "hybrid_route",
        "description": "Explain where a task would go (strategy, model, escalation chain, data classification, hosted allowed or not) without calling any model.",
        "inputSchema": _schema(
            {"task": {"type": "string"}, "task_type": TASK_TYPE, "strategy": {"type": "string", "enum": list(STRATEGIES)}, "max_models": {"type": "integer", "minimum": 1, "maximum": 4}, **COMMON},
            ["task"],
        ),
        "annotations": {"title": "Explain routing", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "hybrid_capabilities",
        "description": (
            "Catalog of every usable model grouped by escalation layer (local, hosted tier 1, hosted tier 2): one line per model "
            "with capabilities, context size and benchmark-verified pass rates. The router already picks from this catalog, so "
            "only call it when a task needs a specific model (e.g. a long-context model for a huge log), then pass its id in `models`. "
            "Filter with `capability` to keep the answer short."
        ),
        "inputSchema": _schema(
            {
                "capability": {"type": "string", "enum": list(CAPABILITIES), "description": "Only models with this capability."},
                "refresh": {"type": "boolean", "default": False, "description": "Ask hosted providers for a fresh model list and retry models set aside as unservable (e.g. after adding keys in the gateway)."},
                "detail": {"type": "boolean", "default": False, "description": "Full per-model records instead of one line each (long)."},
                "limit": {"type": "integer", "minimum": 0, "maximum": 500, "default": 12, "description": "Models shown per layer, best first; 0 = all."},
            },
            [],
        ),
        "annotations": {"title": "Model capabilities", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "hybrid_status",
        "description": "Health of Ollama and hosted providers, escalation order, settings (no secrets), model counts, workspace policy and circuit breakers. Use when delegation fails.",
        "inputSchema": _schema(
            {"workspace": COMMON["workspace"], "refresh": {"type": "boolean", "default": False, "description": "Re-fetch hosted model lists."}},
            [],
        ),
        "annotations": {"title": "Status", "readOnlyHint": True, "openWorldHint": False},
    },
    {
        "name": "hybrid_benchmark",
        "description": (
            f"Run the built-in benchmark ({len(TASKS)} short synthetic tasks, no user data) to record verified capability evidence. "
            "Local models by default; hosted models only with include_hosted or explicit hosted ids, paced to respect free-tier "
            "rate limits. Slow (minutes). Only run when the user asks."
        ),
        "inputSchema": _schema(
            {
                "models": {"type": "array", "items": {"type": "string"}, "description": "Model ids; default all local models."},
                "tasks": {"type": "array", "items": {"type": "string", "enum": [t.id for t in TASKS]}},
                "include_hosted": {"type": "boolean", "default": False, "description": "Also benchmark the top hosted models of each tier."},
                "include_local": {"type": "boolean", "default": True, "description": "Set false to benchmark hosted models only."},
                "max_hosted_per_provider": {"type": "integer", "minimum": 1, "maximum": 20, "default": 3},
            },
            [],
        ),
        "annotations": {"title": "Benchmark models", "readOnlyHint": False, "destructiveHint": False, "openWorldHint": True},
    },
    {
        "name": "hybrid_draft",
        "description": "Deprecated alias of hybrid_delegate kept for 0.2 compatibility. Use hybrid_delegate.",
        "inputSchema": _schema({"task": {"type": "string"}, "context": {"type": "string"}}, ["task"]),
        "annotations": {"title": "Draft (deprecated)", **READ_ONLY},
    },
]


class ToolHandler:
    def __init__(self, orchestrator: Orchestrator):
        self.orc = orchestrator
        self.handlers: Dict[str, Callable[[Dict[str, Any]], str]] = {
            "hybrid_delegate": self.delegate,
            "hybrid_review": self.review,
            "hybrid_code_plan": self.code_plan,
            "hybrid_compare": self.compare,
            "hybrid_route": self.route,
            "hybrid_capabilities": self.capabilities,
            "hybrid_status": self.status,
            "hybrid_benchmark": self.benchmark,
            "hybrid_draft": self.draft,
        }

    def call(self, name: str, args: Dict[str, Any]) -> str:
        if name not in self.handlers:
            raise ContractError(f"unknown tool {name!r}")
        return self.handlers[name](args or {})

    def _respond(self, req: DelegateRequest, tool: str) -> str:
        resp = self.orc.delegate(req, tool)
        if req.details:
            return render_json(resp.to_dict())
        return render_response(resp)

    def delegate(self, args: Dict[str, Any]) -> str:
        return self._respond(DelegateRequest.from_args(args), "hybrid_delegate")

    def draft(self, args: Dict[str, Any]) -> str:
        return self._respond(DelegateRequest.from_args(args), "hybrid_draft")

    def review(self, args: Dict[str, Any]) -> str:
        args = dict(args)
        material = args.pop("material", None)
        if not isinstance(material, str) or not material.strip():
            raise ContractError("'material' is required")
        goal = args.pop("goal", "") or ""
        independent = args.pop("independent", False) is True
        args["task"] = "Review the material for defects." + (f" Goal: {goal}" if goal else "")
        args["task_type"] = "code_review"
        args["draft"] = material
        args["strategy"] = "independent" if independent else "auto"
        return self._respond(DelegateRequest.from_args(args), "hybrid_review")

    def code_plan(self, args: Dict[str, Any]) -> str:
        args = {**args, "task_type": "planning"}
        return self._respond(DelegateRequest.from_args(args), "hybrid_code_plan")

    def compare(self, args: Dict[str, Any]) -> str:
        args = {**args, "strategy": "independent"}
        args.setdefault("max_models", 2)
        return self._respond(DelegateRequest.from_args(args), "hybrid_compare")

    def route(self, args: Dict[str, Any]) -> str:
        return render_json(self.orc.route(DelegateRequest.from_args(args)))

    def capabilities(self, args: Dict[str, Any]) -> str:
        reg = self.orc.registry
        again = args.get("refresh") is True
        reg.refresh(force=True, refetch_hosted=again, clear_unusable=again)
        capability = args.get("capability") or ""
        if capability and capability not in CAPABILITIES:
            raise ContractError(f"unknown capability {capability!r}")
        if args.get("detail") is True:
            models = [e.public_view() for e in reg.entries() if not capability or capability in e.configured]
            return render_json({"models": models, "discovery_errors": reg.errors, "discovery_notes": reg.notes})
        return render_json(
            {
                "escalation_order": self.orc.settings.escalation_order(),
                "layers": reg.layered_view(capability, limit=args.get("limit", 12) if isinstance(args.get("limit", 12), int) else 12),
                "catalog_updated": reg.catalog_age(),
                "discovery_errors": reg.errors,
                "discovery_notes": reg.notes,
                "line_format": "id | capabilities | context | evidence",
                "note": "capabilities are name-based guesses until 'verified' by hybrid_benchmark; omit `models` to let the router choose",
            }
        )

    def status(self, args: Dict[str, Any]) -> str:
        ws = args.get("workspace", "")
        return render_json(self.orc.status(ws if isinstance(ws, str) else "", refetch_hosted=args.get("refresh") is True))

    def benchmark(self, args: Dict[str, Any]) -> str:
        models = args.get("models") or None
        tasks = args.get("tasks") or None
        max_hosted = args.get("max_hosted_per_provider", 3)
        result = run_benchmark(
            self.orc, models, tasks,
            include_hosted=args.get("include_hosted") is True,
            include_local=args.get("include_local") is not False,
            max_hosted_per_provider=max_hosted if isinstance(max_hosted, int) and max_hosted > 0 else 3,
        )
        rows = result["results"]
        lines = [f"{r['model']:<32} {r['task']:<18} {'PASS' if r['passed'] else 'fail'} {r['seconds']}s {r['error']}" for r in rows]
        lines += [f"{model_id:<32} SKIPPED {why}" for model_id, why in result["skipped"].items()]
        if not rows and not result["skipped"]:
            lines.append("no models selected")
        return "\n".join(lines + [f"evidence stored in {result['stored_in']}"])
