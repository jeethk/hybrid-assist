"""Execution manager: runs direct, sequential and independent strategies with
bounded attempts, deadlines, retries, circuit breaking, policy enforcement,
validation and tracing.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from hybrid_assist.contracts import Attempt, DelegateRequest, DelegateResponse, ModelOutput, OUTPUT_JSON_SCHEMA
from hybrid_assist.core.context import ContextBundle, assemble, limit_text
from hybrid_assist.core.prompts import build_system, build_user
from hybrid_assist.core.router import RoutePlan, Router, needed_tokens
from hybrid_assist.core.writer import WRITABLE_KINDS, WRITABLE_TASKS, file_content, write_new_file
from hybrid_assist.evaluation.comparison import compare
from hybrid_assist.evaluation.validators import _norm, check_evidence, locate_evidence, parse_output, validate
from hybrid_assist.observability.trace import Tracer, new_trace_id
from hybrid_assist.providers.base import PERMANENT, TIMEOUT, TRANSIENT, UNAVAILABLE, ProviderError
from hybrid_assist.providers.breaker import CircuitBreaker
from hybrid_assist.providers.hosted import make_hosted_provider
from hybrid_assist.providers.ollama import OllamaProvider
from hybrid_assist.registry.registry import ModelEntry, Registry
from hybrid_assist.security import injection
from hybrid_assist.security.policy import PolicyDecision, WorkspacePolicy, decide, find_workspace_root, load_policy
from hybrid_assist.security.redaction import PRIVATE_KEY, redact
from hybrid_assist.settings import Settings

MIN_ATTEMPT_SECONDS = 5.0
# The preloaded model is held on a lease the running server renews. If the server
# goes away without a clean exit (crash, kill), Ollama frees the memory when the
# lease runs out, so a disabled plugin never keeps a model loaded.
PRELOAD_LEASE = "15m"
PRELOAD_RENEW_SECONDS = 600
STARTED_AT = time.time()
PACKAGE_DIR = Path(__file__).resolve().parents[1]


def server_info() -> Dict[str, Any]:
    """Version and start time, and whether the code on disk changed since this process
    started (Claude Code's /reload-plugins does not restart a running MCP server)."""
    from hybrid_assist import __version__

    newest = 0.0
    for path in PACKAGE_DIR.rglob("*.py"):
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            pass
    info: Dict[str, Any] = {
        "version": __version__,
        "started": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(STARTED_AT)),
        "code_changed_since_start": newest > STARTED_AT + 1,
    }
    if info["code_changed_since_start"]:
        info["action"] = "plugin code changed after this server started: run /mcp -> hybrid-assist -> Reconnect"
    return info


def claude_routing_warning(settings: Settings, env: Optional[Dict[str, str]] = None) -> str:
    """Claude Code passes its environment to MCP servers. ANTHROPIC_BASE_URL there means
    Claude itself is answered by a gateway, not by the user's Claude subscription."""
    env = os.environ if env is None else env
    base = (env.get("ANTHROPIC_BASE_URL") or "").rstrip("/")
    if not base:
        return ""
    hosted = [h.name for h in settings.hosted if h.base_url and h.base_url.rstrip("/").removesuffix("/v1") == base.removesuffix("/v1")]
    who = f" (the same gateway as hosted provider {', '.join(hosted)})" if hosted else ""
    return (
        f"Claude Code itself is configured with ANTHROPIC_BASE_URL={base}{who}: the orchestrating model is then "
        "whatever that endpoint serves, not your Claude subscription. Remove it from Claude Code's settings.json "
        "'env' block unless that is intended."
    )


def build_providers(settings: Settings) -> Dict[str, Any]:
    providers: Dict[str, Any] = {}
    if settings.ollama_enabled:
        providers["ollama"] = OllamaProvider(settings.ollama_base_url, settings.ollama_keep_alive)
    for cfg in settings.configured_hosted:
        if cfg.name in providers:
            continue
        providers[cfg.name] = make_hosted_provider(cfg)
    return providers


# Summaries too big for a local model, with no hosted model allowed, are done in parts that fit.
CHUNK_TASKS = frozenset({"summarization"})
MAX_CHUNK_FINDINGS = 15

# Tasks for which a large log is condensed before it is sent (see core/condense.py).
CONDENSE_TASKS = frozenset({"log_analysis", "debugging"})

# Tasks whose answer is short (findings, a summary) rather than long generated output.
SHORT_ANSWER_TASKS = frozenset({"code_review", "debugging", "log_analysis", "summarization", "extraction"})


@dataclass
class Prepared:
    policy: WorkspacePolicy
    decision: PolicyDecision
    context: ContextBundle
    plan: RoutePlan
    system: str
    user: str


class Orchestrator:
    def __init__(
        self,
        settings: Settings,
        providers: Optional[Dict[str, Any]] = None,
        breaker: Optional[CircuitBreaker] = None,
        tracer: Optional[Tracer] = None,
        workspace_root: Optional[Path] = None,
        sleep=time.sleep,
    ):
        self.settings = settings
        self.providers = providers if providers is not None else build_providers(settings)
        self.registry = Registry(settings, self.providers)
        self.breaker = breaker or CircuitBreaker()
        self.tracer = tracer or Tracer(settings.state_path, settings.trace_enabled)
        self.workspace_root = workspace_root
        self.router = Router(
            self.registry, self.breaker, settings.ollama_max_num_ctx, needed_tokens(settings.hosted_max_context_chars)
        )
        self._sleep = sleep
        self.preload_state: Dict[str, Any] = {"status": "off" if self._preload_off() else "pending"}

    # ---------------------------------------------------------------- preload
    def _preload_off(self) -> bool:
        return (
            not self.settings.ollama_enabled
            or self.settings.ollama_preload.lower() in ("", "off", "none", "false", "0", "no")
        )

    def preload_choice(self) -> Optional[ModelEntry]:
        """The local model to keep warm: the configured one, or for 'auto' the best
        local chat model (benchmark pass rate across all tasks, then priority)."""
        local = [e for e in self.registry.entries() if e.location == "local" and e.enabled]
        wanted = self.settings.ollama_preload
        if wanted.lower() != "auto":
            entry = self.registry.get(wanted)
            return entry if entry is not None and entry.location == "local" else None

        def rank(e: ModelEntry):
            passed = sum(int(v.get("passed", 0)) for v in e.verified.values())
            total = sum(int(v.get("total", 0)) for v in e.verified.values())
            return (passed / total if total else -1.0, e.priority, e.loaded)

        return max(local, key=rank) if local else None

    def preload(self) -> Dict[str, Any]:
        """Load the chosen local model now, so the first delegation does not wait for it.
        It stays in memory for the session (released by release())."""
        if self._preload_off():
            self.preload_state = {"status": "off"}
            return self.preload_state
        provider = self.providers.get("ollama")
        entry = self.preload_choice()
        if provider is None or entry is None or not hasattr(provider, "load"):
            reason = "Ollama not reachable" if provider is None or "ollama" in self.registry.errors else f"no local model matches {self.settings.ollama_preload!r}"
            self.preload_state = {"status": "skipped", "reason": reason}
            return self.preload_state
        self.preload_state = {"status": "loading", "model": entry.id}
        start = time.monotonic()
        try:
            load_ms = provider.load(entry.model, self.settings.ollama_num_ctx, timeout=self.settings.local_timeout_seconds, keep_alive=PRELOAD_LEASE)
        except ProviderError as exc:
            self.preload_state = {"status": "failed", "model": entry.id, "reason": str(exc)[:200]}
            return self.preload_state
        entry.loaded = True
        self.preload_state = {
            "status": "loaded",
            "model": entry.id,
            "num_ctx": self.settings.ollama_num_ctx,
            "load_seconds": round(load_ms / 1000 or time.monotonic() - start, 1),
            "held_until": "this Claude Code session ends (15-minute lease, renewed while the plugin runs)",
        }
        return self.preload_state

    def renew_preload(self) -> None:
        """Extend the lease, but only while the model is still loaded: if another model
        replaced it (one model fits in VRAM), do not force a swap back."""
        if self.preload_state.get("status") != "loaded":
            return
        provider = self.providers.get("ollama")
        model = self.preload_state["model"].split("/", 1)[1]
        try:
            if provider.is_loaded(model):
                provider.load(model, self.settings.ollama_num_ctx, timeout=30.0, keep_alive=PRELOAD_LEASE)
            else:
                provider.pinned.pop(model, None)
                self.preload_state = {**self.preload_state, "status": "evicted", "reason": "another model needed the GPU; it reloads on next use"}
        except ProviderError:
            pass

    def release(self) -> None:
        """Free the preloaded model's memory when the session ends."""
        provider = self.providers.get("ollama")
        for model in list(getattr(provider, "pinned", {}) or {}):
            try:
                provider.unload(model)
            except ProviderError:
                pass
        if self.preload_state.get("status") == "loaded":
            self.preload_state = {**self.preload_state, "status": "released"}

    # --------------------------------------------------------------- planning
    def root(self, req: Optional[DelegateRequest] = None) -> Path:
        if req is not None and req.workspace:
            start = Path(req.workspace).expanduser()
            if start.is_dir():
                return find_workspace_root(start, use_env=False)
        return self.workspace_root or find_workspace_root()

    def prepare(self, req: DelegateRequest) -> Prepared:
        policy = load_policy(self.root(req), self.settings.default_classification)
        # Read up to the hosted limit; cut to the local limit below unless a hosted model may take it.
        big = max(self.settings.hosted_max_context_chars, self.settings.max_context_chars)
        condense_over = self.settings.condense_logs_over if req.task_type in CONDENSE_TASKS else 0
        context = assemble(req, policy, big, self.settings.max_file_bytes, condense_over)
        hosted_names = [n for n, p in self.providers.items() if getattr(p, "location", "") == "hosted"]
        decision = decide(
            policy,
            hosted_enabled=self.settings.hosted_enabled,
            configured_hosted=hosted_names,
            requested_classification=req.classification,
            restricted_reasons=context.restricted_reasons,
            allow_hosted_request=req.allow_hosted,
        )
        self.registry.refresh()
        hosted_possible = decision.hosted_allowed and req.strategy != "local_only" and any(
            e.location == "hosted" for e in self.registry.entries()
        )
        local_limit = policy.max_context_chars or self.settings.max_context_chars
        if not hosted_possible:
            limit_text(context, local_limit)
        system = build_system(req.task_type)
        user = build_user(req, context.text)
        plan = self.router.plan(req, decision, len(system) + len(user))
        if plan.strategy == "none" and len(context.text) > local_limit:
            # No hosted model could take the whole material: fall back to a local model on the cut version.
            limit_text(context, local_limit)
            user = build_user(req, context.text)
            plan = self.router.plan(req, decision, len(system) + len(user))
        elif hosted_possible and len(context.text) > local_limit:
            plan.reasons.append(
                f"material is {len(context.text)} chars, more than local models take ({local_limit}); "
                "sent whole to hosted models"
            )
        for pname, err in self.registry.errors.items():
            plan.reasons.append(f"provider '{pname}' unavailable: {err}")
        return Prepared(policy, decision, context, plan, system, user)

    def route(self, req: DelegateRequest) -> Dict[str, Any]:
        p = self.prepare(req)
        return {
            "workspace_root": str(p.policy.root),
            "policy_file": str(p.policy.source) if p.policy.source else None,
            "classification": p.decision.classification,
            "hosted_allowed": p.decision.hosted_allowed,
            "policy_notes": p.decision.notes,
            "context_chars": len(p.context.text),
            "files_used": p.context.files_used,
            "context_warnings": p.context.warnings,
            "plan": p.plan.view(),
        }

    # -------------------------------------------------------------- execution
    def _num_ctx(self, entry: ModelEntry, chars: int) -> int:
        need = int(chars / 3.5) + 2500
        ctx = max(self.settings.ollama_num_ctx, math.ceil(need / 2048) * 2048)
        ctx = min(ctx, self.settings.ollama_max_num_ctx)
        if entry.context_length:
            ctx = min(ctx, entry.context_length)
        return ctx

    def _attempt(
        self,
        entry: ModelEntry,
        role: str,
        system: str,
        user: str,
        req: DelegateRequest,
        policy: WorkspacePolicy,
        deadline: float,
        reader=None,
    ) -> Attempt:
        attempt = Attempt(model_id=entry.id, location=entry.location, role=role, status="skipped")
        remaining = deadline - time.monotonic()
        if remaining < MIN_ATTEMPT_SECONDS:
            attempt.error = "overall deadline reached"
            attempt.error_kind = TIMEOUT
            return attempt
        if self.breaker.is_open(entry.id):
            attempt.error = "circuit open after repeated failures"
            return attempt

        send_user = user
        if entry.location == "hosted":
            if policy.block_on_private_key and PRIVATE_KEY.search(user):
                attempt.error = "blocked: context contains a private key; hosted request not sent"
                attempt.error_kind = "policy"
                return attempt
            if policy.redact_secrets:
                result = redact(user)
                send_user = result.text
                attempt.redactions = result.counts

        provider = self.providers[entry.provider]
        base_timeout = (
            self.settings.local_timeout_seconds
            if entry.location == "local"
            else getattr(getattr(provider, "config", None), "timeout_seconds", 120.0)
        )
        num_ctx = self._num_ctx(entry, len(system) + len(send_user)) if entry.location == "local" else None

        start = time.monotonic()
        tries = 0
        while True:
            tries += 1
            timeout = min(base_timeout, deadline - time.monotonic())
            try:
                res = provider.chat(entry.model, system, send_user, OUTPUT_JSON_SCHEMA, timeout, num_ctx)
                break
            except ProviderError as exc:
                left = deadline - time.monotonic()
                if exc.kind == TRANSIENT and tries < 2 and left > MIN_ATTEMPT_SECONDS * 3:
                    self._sleep(1.0)
                    continue
                self.breaker.record_failure(entry.id, permanent=exc.kind in (PERMANENT, UNAVAILABLE), reason=str(exc))
                if exc.kind == UNAVAILABLE and entry.location == "hosted":
                    self.registry.mark_unusable(entry.id, str(exc))
                attempt.status = "failed"
                attempt.error = str(exc)[:300]
                attempt.error_kind = exc.kind
                attempt.duration_ms = int((time.monotonic() - start) * 1000)
                return attempt
        self.breaker.record_success(entry.id)
        attempt.duration_ms = int((time.monotonic() - start) * 1000)
        attempt.load_ms = res.load_ms
        attempt.prompt_tokens = res.prompt_tokens
        attempt.output_tokens = res.output_tokens
        output, schema_errors = parse_output(res.text)
        attempt.output = output
        attempt.validation = validate(output, schema_errors, req.task_type, req.language, reader, source=send_user)
        attempt.status = "ok" if attempt.validation.passed else "rejected"
        if not attempt.validation.passed:
            attempt.error = "; ".join(attempt.validation.errors)[:300]
            attempt.error_kind = "validation"
        return attempt

    def _run_chain(
        self,
        chain: List[ModelEntry],
        prep: Prepared,
        req: DelegateRequest,
        resp: DelegateResponse,
        deadline: float,
    ) -> Optional[Attempt]:
        """Try models in order until one passes the gate.

        Bounded by max_attempts, raised when needed so that every hosted tier in the
        chain gets one attempt after the first model (local -> tier 1 -> tier 2).
        """
        first_tier = chain[0].tier if chain else 0
        hosted_tiers = {e.tier for e in chain[1:] if e.location == "hosted" and e.tier != first_tier}
        budget = max(self.settings.max_attempts, 1 + len(hosted_tiers))
        # A gateway that cannot serve a listed model answers within a second; such a
        # model is set aside and the next one in the same tier is tried for free, a few times.
        free_unavailable = 5
        for i, entry in enumerate(chain):
            if budget <= 0:
                break
            role = "primary" if i == 0 else "escalation"
            a = self._attempt(entry, role, prep.system, prep.user, req, prep.policy, deadline, prep.context.reader)
            resp.attempts.append(a)
            if a.status == "skipped":
                continue
            if a.status == "failed" and a.error_kind == UNAVAILABLE and free_unavailable > 0:
                free_unavailable -= 1
                continue
            budget -= 1
            if a.status == "ok":
                if role == "escalation":
                    resp.escalated = True
                    first = next((x for x in resp.attempts if x.status != "skipped" and x is not a), None)
                    if first:
                        resp.escalation_reason = f"{first.model_id} {first.status}: {first.error or first.error_kind}"
                return a
        return None

    def too_small(self, req: DelegateRequest, prep: Prepared) -> str:
        """Why a delegation would not pay off, or "".

        A short answer about little material: Claude reads the material in one call anyway to check
        the proposal, so delegating adds a tool call and a model call and saves nothing (measured
        7 Dec 2026: a 1 KB diff review cost more Claude tokens and twice the time when delegated).
        """
        limit = self.settings.min_delegate_chars
        if limit <= 0 or req.models or req.strategy not in ("auto", "direct"):
            return ""
        if req.task_type not in SHORT_ANSWER_TASKS:
            return ""
        # Judge by what Claude would otherwise read: the material before condensing.
        size = max(len(prep.context.text), prep.context.source_chars) + len(req.draft)
        if size >= limit:
            return ""
        return (
            f"material is only {size} chars (under min_delegate_chars={limit}) and the answer is short: "
            "reading it yourself costs fewer tokens than delegating and checking. Handle the task directly. "
            "(Ask for a second opinion with strategy=independent or explicit models to override.)"
        )

    @staticmethod
    def _best_rejected(attempts: List[Attempt]) -> Optional[Attempt]:
        rejected = [a for a in attempts if a.status == "rejected" and a.output is not None]
        return min(rejected, key=lambda a: len(a.validation.errors)) if rejected else None

    def delegate(self, req: DelegateRequest, tool: str = "hybrid_delegate") -> DelegateResponse:
        start = time.monotonic()
        deadline = start + self.settings.overall_deadline_seconds
        trace_id = new_trace_id()
        prep = self.prepare(req)
        plan = prep.plan
        resp = DelegateResponse(
            status="failed",
            trace_id=trace_id,
            task_type=req.task_type,
            strategy=plan.strategy,
            classification=prep.decision.classification,
            hosted_allowed=prep.decision.hosted_allowed,
            warnings=list(prep.context.warnings),
            policy_notes=list(prep.decision.notes),
            material_chars=len(prep.context.text) + len(req.draft),
            material_complete=not prep.context.truncation_warning,
            material_total_chars=len(prep.context.full_text or prep.context.text) + len(req.draft),
            condensed=list(prep.context.condensed),
        )

        small = self.too_small(req, prep)
        if small:
            resp.status = "no_delegation"
            resp.warnings.append(small)
        elif plan.strategy == "none":
            resp.status = "no_delegation"
            resp.warnings.append(plan.no_delegation_reason)
            resp.warnings.extend(plan.reasons)
        elif plan.strategy == "independent":
            self._run_independent(plan, prep, req, resp, deadline)
        elif self._chunkable(req, prep):
            self._run_chunked(req, prep, resp, deadline)
        else:
            win = self._run_chain([plan.primary, *plan.escalation], prep, req, resp, deadline)
            if win is not None:
                resp.status, resp.result, resp.result_model = "completed", win.output, win.model_id
                resp.checks = list(win.validation.checks)
                resp.warnings.extend(win.validation.warnings)
                if plan.strategy == "sequential":
                    self._run_reviewer(plan, prep, req, resp, win, deadline)
            else:
                best = self._best_rejected(resp.attempts)
                if best is not None:
                    resp.status, resp.result, resp.result_model = "partial", best.output, best.model_id
                    resp.warnings.append(
                        f"no model passed validation; returning the closest result from {best.model_id} "
                        f"({'; '.join(best.validation.errors)})"
                    )
                else:
                    resp.warnings.append("all model attempts failed; handle the task directly")

        if req.write_to:
            self._write(req, prep, resp)
        self._finish(resp, prep, tool, start)
        return resp

    # ------------------------------------------------------------ chunked summaries
    def _chunkable(self, req: DelegateRequest, prep: Prepared) -> bool:
        return (
            req.task_type in CHUNK_TASKS
            and prep.plan.strategy == "direct"
            and prep.plan.primary is not None
            and prep.plan.primary.location == "local"
            and bool(prep.context.truncation_warning)
            and self.settings.max_chunks > 1
        )

    @staticmethod
    def _split(text: str, size: int) -> List[str]:
        parts, cur, n = [], [], 0
        for line in text.splitlines(keepends=True):
            if n + len(line) > size and cur:
                parts.append("".join(cur))
                cur, n = [], 0
            cur.append(line[:size])
            n += len(line[:size])
        if cur:
            parts.append("".join(cur))
        return parts

    def _first_ok(self, chain: List[ModelEntry], system: str, user: str, req: DelegateRequest, prep: Prepared,
                  resp: DelegateResponse, deadline: float, role: str) -> Optional[Attempt]:
        for entry in chain[:2]:
            a = self._attempt(entry, role, system, user, req, prep.policy, deadline, prep.context.reader)
            resp.attempts.append(a)
            if a.status == "ok":
                return a
        return None

    def _run_chunked(self, req: DelegateRequest, prep: Prepared, resp: DelegateResponse, deadline: float) -> None:
        """Summarise each part that fits the local model, then combine the part summaries."""
        local_limit = prep.policy.max_context_chars or self.settings.max_context_chars
        parts = self._split(prep.context.full_text, local_limit)
        if len(parts) > self.settings.max_chunks:
            resp.warnings.append(f"material needs {len(parts)} parts; only the first {self.settings.max_chunks} were read (max_chunks)")
            parts = parts[: self.settings.max_chunks]
        else:
            resp.material_complete = True
            resp.warnings = [w for w in resp.warnings if w != prep.context.truncation_warning]
        chain = [prep.plan.primary, *prep.plan.escalation]
        system = build_system(req.task_type)
        notes, findings = [], []
        for i, text in enumerate(parts, 1):
            part_req = DelegateRequest(
                task=(f"{req.task}\n\nThis is part {i} of {len(parts)} of the material. Summarise only this part, and list each "
                      "key decision, number, target and risk in it as a finding with one verbatim line as evidence."),
                task_type=req.task_type, workspace=req.workspace,
            )
            a = self._first_ok(chain, system, build_user(part_req, text), req, prep, resp, deadline, f"part {i}/{len(parts)}")
            if a is None:
                resp.warnings.append(f"part {i} of {len(parts)} could not be summarised; the result leaves it out")
                resp.material_complete = False
                continue
            notes.append(f"## Part {i} of {len(parts)}\n{a.output.summary}\n{a.output.proposal.content}".strip())
            findings.extend(a.output.findings)
        if not notes:
            resp.warnings.append("no part could be summarised; handle the task directly")
            return
        combine_req = DelegateRequest(
            task=f"{req.task}\n\nThe material was summarised in {len(notes)} parts below. Combine them into one summary.",
            task_type=req.task_type, workspace=req.workspace,
        )
        final = self._first_ok(chain, system, build_user(combine_req, "\n\n".join(notes)), req, prep, resp, deadline, "combine")
        out = final.output if final else None
        if out is None:
            return
        # Findings whose evidence is a real line of the document come first (the parts quote the
        # document; the combine step only saw notes), then the rest; each quoted line once.
        text = prep.context.full_text
        candidates = [*findings, *out.findings]
        verified = [f for f in candidates if check_evidence([f], text)[0]]
        merged, seen = [], set()
        for f in [*verified, *(f for f in candidates if f not in verified)]:
            key = _norm(f.evidence) or _norm(f.title)
            if key in seen:
                continue
            seen.add(key)
            merged.append(f)
        out.findings = merged[:MAX_CHUNK_FINDINGS]
        resp.status, resp.result, resp.result_model = "completed", out, final.model_id
        found, quoted, _ = check_evidence(out.findings, prep.context.full_text)
        resp.checks = [c for c in final.validation.checks if not c.startswith("evidence quotes")]
        if quoted:
            resp.checks.append(f"evidence quotes found in the material: {found}/{quoted}")
        resp.parts = len(parts)
        resp.material_chars = len(prep.context.full_text)

    def write_allowed(self, policy: WorkspacePolicy) -> str:
        """"" when writing new files is allowed here, else why not."""
        if policy.allow_new_files is False:
            return "the workspace policy sets allow_new_files = false"
        if not self.settings.write_new_files and policy.allow_new_files is not True:
            return "writing files is off (plugin option '④ Files · Write new files', or allow_new_files = true in the workspace policy)"
        return ""

    def _write(self, req: DelegateRequest, prep: Prepared, resp: DelegateResponse) -> None:
        def skip(why: str) -> None:
            resp.warnings.append(f"write_to '{req.write_to}' not written: {why}. Write the file yourself if you accept the proposal.")

        why = self.write_allowed(prep.policy)
        if why:
            return skip(why)
        if req.task_type not in WRITABLE_TASKS:
            return skip(f"only {', '.join(sorted(WRITABLE_TASKS))} results are written")
        if resp.status != "completed" or resp.result is None:
            return skip(f"status is {resp.status}; only results that passed every check are written")
        prop = resp.result.proposal
        if prop.kind not in WRITABLE_KINDS or not prop.content.strip():
            return skip(f"the proposal is a {prop.kind}, not file content")
        base = Path(req.workspace).expanduser() if req.workspace and Path(req.workspace).expanduser().is_dir() else prep.policy.root
        rel, err = write_new_file(prep.policy, base, req.write_to, file_content(prop.kind, prop.content))
        if err:
            return skip(err)
        resp.written = rel

    def _run_reviewer(self, plan: RoutePlan, prep: Prepared, req: DelegateRequest, resp: DelegateResponse, draft: Attempt, deadline: float) -> None:
        reviewer = plan.reviewer
        if reviewer is None or reviewer.id == draft.model_id:
            others = [e for e in [*plan.escalation] if e.id != draft.model_id]
            reviewer = others[0] if others else None
        if reviewer is None:
            resp.warnings.append("no second model available for review; returning the draft")
            return
        system = build_system(req.task_type, role="reviewer")
        user = build_user(req, prep.context.text, previous=draft.output)
        a = self._attempt(reviewer, "reviewer", system, user, req, prep.policy, deadline, prep.context.reader)
        resp.attempts.append(a)
        resp.results = {draft.model_id: draft.output}
        if a.status == "ok":
            resp.results[a.model_id] = a.output
            resp.result, resp.result_model = a.output, a.model_id
        else:
            resp.warnings.append(f"reviewer {a.model_id} {a.status}: {a.error}; returning the unreviewed draft")

    def _run_independent(self, plan: RoutePlan, prep: Prepared, req: DelegateRequest, resp: DelegateResponse, deadline: float) -> None:
        valid: Dict[str, ModelOutput] = {}
        for entry in plan.independent:
            a = self._attempt(entry, "independent", prep.system, prep.user, req, prep.policy, deadline, prep.context.reader)
            resp.attempts.append(a)
            if a.status == "ok":
                valid[a.model_id] = a.output
            else:
                resp.warnings.append(f"{a.model_id} {a.status}: {a.error or a.error_kind}")
        if not valid:
            best = self._best_rejected(resp.attempts)
            if best:
                resp.status, resp.result, resp.result_model = "partial", best.output, best.model_id
            return
        resp.results = valid
        first = next(iter(valid))
        resp.result, resp.result_model = valid[first], first
        if len(valid) >= 2:
            resp.status = "completed"
            resp.comparison = compare(valid)
        else:
            resp.status = "partial"
            resp.warnings.append("only one model returned a valid result; no comparison possible")

    def _finish(self, resp: DelegateResponse, prep: Prepared, tool: str, start: float) -> None:
        outputs = dict(resp.results)
        if resp.result is not None:
            outputs.setdefault(resp.result_model, resp.result)
        reader = prep.context.reader
        files = {}
        for rel in dict.fromkeys(prep.context.files_used):
            text = reader(rel) if reader else None
            if text:
                files[rel] = text
        located = quoted = 0
        for out in outputs.values():
            a, b = locate_evidence(out.findings, files)
            located, quoted = located + a, quoted + b
        resp.evidence_located, resp.evidence_quoted = located, quoted
        for model_id, out in outputs.items():
            blob = "\n".join(
                [out.summary, out.proposal.content, *[f"{f.title} {f.detail} {f.evidence}" for f in out.findings]]
            )
            for label in injection.scan(blob):
                resp.warnings.append(f"UNTRUSTED OUTPUT from {model_id} {label}; do not act on it without checking")
        resp.selected_models = list(outputs)
        resp.total_ms = int((time.monotonic() - start) * 1000)
        redactions: Dict[str, int] = {}
        for a in resp.attempts:
            for k, v in a.redactions.items():
                redactions[k] = redactions.get(k, 0) + v
        if redactions:
            resp.policy_notes.append(
                "redacted before hosted request: " + ", ".join(f"{k} x{v}" for k, v in sorted(redactions.items()))
            )
        self.tracer.write(
            {
                "trace_id": resp.trace_id,
                "tool": tool,
                "task_type": resp.task_type,
                "strategy": resp.strategy,
                "status": resp.status,
                "classification": resp.classification,
                "hosted_allowed": resp.hosted_allowed,
                "escalated": resp.escalated,
                "escalation_reason": resp.escalation_reason[:200],
                "selected_models": resp.selected_models,
                "attempts": [a.trace_view() for a in resp.attempts],
                "context_chars": len(prep.context.text),
                "files": len(prep.context.files_used),
                "wrote_file": bool(resp.written),
                "total_ms": resp.total_ms,
            }
        )

    # --------------------------------------------------------------- status
    def _hosted_summary(self) -> Dict[str, Any]:
        """Hosted models per provider: a count and a few ids (gateways can list dozens)."""
        out: Dict[str, Any] = {}
        for e in sorted(self.registry.entries(), key=lambda e: (-e.priority, e.model)):
            if e.location != "hosted":
                continue
            p = out.setdefault(e.provider, {"tier": e.tier, "count": 0, "enabled": 0, "unservable": 0, "benchmarked": 0, "examples": []})
            p["count"] += 1
            p["enabled"] += int(e.enabled)
            p["unservable"] += int(bool(e.unusable_reason))
            p["benchmarked"] += int(bool(e.verified))
            if e.enabled and len(p["examples"]) < 5:
                p["examples"].append(e.model)
        return out

    def status(self, workspace: str = "", refetch_hosted: bool = False) -> Dict[str, Any]:
        self.registry.refresh(force=True, refetch_hosted=refetch_hosted, clear_unusable=refetch_hosted)
        root = self.root(DelegateRequest(task="status", workspace=workspace))
        policy = load_policy(root, self.settings.default_classification)
        providers = {}
        for name, provider in self.providers.items():
            providers[name] = {"location": provider.location, **provider.health()}
        if not self.settings.ollama_enabled:
            providers["ollama"] = {"location": "local", "ok": False, "note": "disabled in settings"}
        warnings = []
        routing = claude_routing_warning(self.settings)
        if routing:
            warnings.append(routing)
        server = server_info()
        if server.get("action"):
            warnings.append(server["action"])
        return {
            "server": server,
            "warnings": warnings,
            "settings": self.settings.public_view(),
            "preload": self.preload_state,
            "providers": providers,
            "models": [
                {
                    "id": e.id,
                    "enabled": e.enabled,
                    "loaded": e.loaded,
                    "capabilities": e.configured,
                    "verified": {k: f"{v.get('passed')}/{v.get('total')}" for k, v in e.verified.items()},
                }
                for e in self.registry.entries()
                if e.location == "local"
            ],
            "hosted_models": self._hosted_summary(),
            "catalog_updated": self.registry.catalog_age(),
            "discovery_errors": self.registry.errors,
            "discovery_notes": self.registry.notes,
            "workspace": {
                "root": str(root),
                "policy_file": str(policy.source) if policy.source else None,
                "classification": policy.classification,
                "allow_hosted_internal": policy.allow_hosted_internal,
                "policy_errors": policy.errors,
            },
            "circuit_breakers": self.breaker.snapshot(),
        }
