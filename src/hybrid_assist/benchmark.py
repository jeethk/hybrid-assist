"""Small benchmark that turns capability hypotheses into verified evidence.

Checks are static (structure, keywords, compile). Model-generated code is
never executed. Results are stored in <state>/benchmarks.json and used by the
router (`verified` evidence outweighs the configured hypothesis).
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional

from hybrid_assist.contracts import DelegateRequest, ModelOutput
from hybrid_assist.providers.base import UNAVAILABLE
from hybrid_assist.evaluation.validators import check_python, code_blocks
from hybrid_assist.registry.capabilities import TASK_TO_CAPABILITY
from hybrid_assist.registry.registry import benchmark_file, load_benchmarks


def _text(out: ModelOutput) -> str:
    parts = [out.summary, out.proposal.content]
    for f in out.findings:
        parts += [f.title, f.detail, f.evidence]
    return "\n".join(parts).lower()


@dataclass
class BenchTask:
    id: str
    task_type: str
    task: str
    context: str
    check: Callable[[ModelOutput], bool]
    language: str = ""


def _check_slugify(out: ModelOutput) -> bool:
    c = out.proposal.content
    return out.proposal.kind in ("code", "diff") and "def slugify" in c and not check_python(c)


def _check_review(out: ModelOutput) -> bool:
    t = _text(out)
    return any(k in t for k in ("range(1", "index 0", "first element", "off-by-one", "off by one", "skips the first", "skip the first", "values[0]"))


def _check_debug(out: ModelOutput) -> bool:
    t = _text(out)
    return "user_id" in t and any(k in t for k in (".get(", "get(", "missing", "not present", "absent", "does not exist", "doesn't exist"))


def _check_logs(out: ModelOutput) -> bool:
    t = _text(out)
    return ("connection refused" in t or "database" in t or "db-primary" in t) and "5432" in t


def _check_extract(out: ModelOutput) -> bool:
    try:
        data = json.loads(code_blocks(out.proposal.content)[0][1])
    except (json.JSONDecodeError, IndexError):
        return False
    blob = json.dumps(data).lower()
    return "inv-2041" in blob and ("1250" in blob.replace(",", "") or "1 250" in blob) and "2026-03-14" in blob


def _check_plan(out: ModelOutput) -> bool:
    steps = [l for l in out.proposal.content.splitlines() if re.match(r"\s*(\d+[.)]|[-*])\s+\S", l)]
    return out.proposal.kind == "plan" and len(steps) >= 3 and "limit" in _text(out)


def _check_docs(out: ModelOutput) -> bool:
    t = out.proposal.content.lower()
    return "retry" in t and ("attempt" in t or "backoff" in t) and len(t) > 120


TASKS: List[BenchTask] = [
    BenchTask(
        "coding-slugify", "code_generation",
        "Write a Python function slugify(text: str) -> str that lowercases, replaces runs of non-alphanumeric characters with a single hyphen and strips leading/trailing hyphens.",
        "", _check_slugify, "python",
    ),
    BenchTask(
        "review-average", "code_review", "Review this function for bugs.",
        "```python\ndef average(values):\n    total = 0\n    for i in range(1, len(values)):\n        total += values[i]\n    return total / len(values)\n```",
        _check_review, "python",
    ),
    BenchTask(
        "debug-keyerror", "debugging", "Explain the root cause of this error and propose a fix.",
        "Traceback (most recent call last):\n  File \"app.py\", line 14, in handle\n    uid = payload['user_id']\nKeyError: 'user_id'\n\n"
        "```python\ndef handle(payload: dict):\n    uid = payload['user_id']\n    return load_user(uid)\n```\nSome clients send the payload without user_id.",
        _check_debug, "python",
    ),
    BenchTask(
        "logs-db", "log_analysis", "What is the most likely root cause in these logs?",
        "2026-03-01T10:00:01Z INFO api started\n2026-03-01T10:00:05Z ERROR db: connection refused (db-primary:5432)\n"
        "2026-03-01T10:00:06Z WARN retrying db connection (1/3)\n2026-03-01T10:00:11Z ERROR db: connection refused (db-primary:5432)\n"
        "2026-03-01T10:00:12Z WARN retrying db connection (2/3)\n2026-03-01T10:00:17Z ERROR db: connection refused (db-primary:5432)\n"
        "2026-03-01T10:00:18Z ERROR health check failed: dependency 'postgres' unavailable",
        _check_logs,
    ),
    BenchTask(
        "extract-invoice", "extraction",
        "Extract invoice_number, date (ISO 8601), total_amount (number) and currency as JSON.",
        "Invoice INV-2041 issued on 14 March 2026 by Acme GmbH. Total due: EUR 1,250.00.",
        _check_extract,
    ),
    BenchTask(
        "plan-ratelimit", "planning",
        "Plan how to add per-API-key rate limiting (100 requests/minute) to a Flask API with a Redis instance already available.",
        "", _check_plan,
    ),
    BenchTask(
        "docs-retry", "documentation",
        "Write a docstring-style explanation (markdown) of what this function does, its parameters and failure behaviour.",
        "```python\ndef fetch(url, attempts=3, backoff=0.5):\n    for i in range(attempts):\n        try:\n            return http_get(url)\n        except TimeoutError:\n            time.sleep(backoff * 2 ** i)\n    raise RuntimeError('gave up')\n```",
        _check_docs, "python",
    ),
]


HOSTED_PAUSE_SECONDS = 2.0  # between hosted calls: free tiers rate-limit aggressively


def model_family(name: str) -> str:
    """'codestral-2508' and 'codestral-latest' -> 'codestral'; 'qwen2.5-coder' -> 'qwen'."""
    return re.split(r"[-:._/\d]", name.lower(), maxsplit=1)[0] or name.lower()


HOSTED_CANDIDATES_FACTOR = 4  # try up to 4x the wanted number of hosted models per provider


def select_models(orchestrator, models: Optional[List[str]], include_hosted: bool, max_hosted_per_provider: int, include_local: bool = True):
    """Local models by default. Hosted models only when named, or with include_hosted:
    candidates per provider in preference order (highest priority, then the provider's
    own listing order, one model per family). run_benchmark stops a provider once
    max_hosted_per_provider of them have actually answered."""
    reg = orchestrator.registry
    enabled = [e for e in reg.entries() if e.enabled]
    if models:
        wanted = []
        for m in models:
            entry = reg.get(m)
            if entry and entry.enabled and entry not in wanted:
                wanted.append(entry)
        return wanted
    chosen = [e for e in enabled if e.location == "local"] if include_local else []
    if include_hosted:
        by_provider: Dict[str, list] = {}
        families: Dict[str, set] = {}
        cap = max_hosted_per_provider * HOSTED_CANDIDATES_FACTOR
        for e in sorted((e for e in enabled if e.location == "hosted"), key=lambda e: (e.tier, -e.priority)):
            fam = families.setdefault(e.provider, set())
            group = by_provider.setdefault(e.provider, [])
            if len(group) < cap and model_family(e.model) not in fam:
                fam.add(model_family(e.model))
                group.append(e)
        for group in by_provider.values():
            chosen += group
    return chosen


def run_benchmark(
    orchestrator,
    models: Optional[List[str]] = None,
    task_ids: Optional[List[str]] = None,
    progress=None,
    include_hosted: bool = False,
    max_hosted_per_provider: int = 3,
    pause=time.sleep,
    include_local: bool = True,
) -> Dict[str, object]:
    """Run each task on each selected model directly (no escalation).

    Tasks are synthetic and contain no user data, so hosted models may be
    benchmarked regardless of workspace policy, but only when hosted inference
    is enabled. A hosted model is set aside after the provider says it cannot
    serve it, or after 2 failed calls in a row (rate limit, outage); the next
    candidate takes its place. Infrastructure failures are not recorded as
    capability evidence.
    """
    orchestrator.registry.refresh(force=True)
    entries = select_models(orchestrator, models, include_hosted, max_hosted_per_provider, include_local)
    tasks = [t for t in TASKS if not task_ids or t.id in task_ids]
    store = load_benchmarks(orchestrator.settings)
    rows = []
    skipped: Dict[str, str] = {}
    answered: Dict[str, int] = {}  # hosted provider -> models that produced at least one answer
    for entry in entries:  # model-major order: one model load per model
        if entry.location == "hosted" and not models and answered.get(entry.provider, 0) >= max_hosted_per_provider:
            continue
        consecutive_failures = 0
        last_error = ""
        any_answer = False
        for task in tasks:
            if entry.location == "hosted":
                if consecutive_failures >= 2 or last_error.startswith(UNAVAILABLE):
                    skipped[entry.id] = f"set aside: {last_error[:200]}"
                    break
                pause(HOSTED_PAUSE_SECONDS)
            strategy = "local_only" if entry.location == "local" else "direct"
            req = DelegateRequest(task=task.task, task_type=task.task_type, context=task.context, language=task.language, models=[entry.id], strategy=strategy)
            prep = orchestrator.prepare(req)
            started = time.monotonic()
            timeout = orchestrator.settings.local_timeout_seconds if entry.location == "local" else 180.0
            a = orchestrator._attempt(entry, "benchmark", prep.system, prep.user, req, prep.policy, started + timeout + 10)
            if a.status == "skipped":
                skipped[entry.id] = f"not called: {a.error[:200]}"
                break
            if a.status == "failed":
                consecutive_failures += 1
                last_error = f"{a.error_kind}: {a.error}"
                if entry.location == "hosted":
                    continue  # an infrastructure failure says nothing about capability: not recorded
            else:
                consecutive_failures = 0
                any_answer = True
            passed = bool(a.status == "ok" and a.output is not None and task.check(a.output))
            cap = TASK_TO_CAPABILITY[task.task_type]
            ev = store.setdefault(entry.id, {}).setdefault(cap, {"passed": 0, "total": 0})
            ev["passed"] += int(passed)
            ev["total"] += 1
            ev["last_run"] = time.strftime("%Y-%m-%d")
            row = {"model": entry.id, "task": task.id, "capability": cap, "passed": passed, "status": a.status, "seconds": round(a.duration_ms / 1000, 1), "error": a.error[:120]}
            rows.append(row)
            if progress:
                progress(row)
        else:
            if entry.location == "hosted" and not any_answer and entry.id not in skipped:
                skipped[entry.id] = f"no task answered; last error: {last_error[:200]}"
        if entry.location == "hosted" and any_answer:
            answered[entry.provider] = answered.get(entry.provider, 0) + 1
    path = benchmark_file(orchestrator.settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(store, indent=2), encoding="utf-8")
    orchestrator.registry.refresh(force=True)
    return {"results": rows, "stored_in": str(path), "evidence": store, "skipped": skipped}
