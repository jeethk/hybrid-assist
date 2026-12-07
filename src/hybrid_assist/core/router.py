"""Deterministic routing: no LLM call is made to decide where a task goes.

Inputs: task type -> capability, model availability/health, capability evidence,
context size, data-policy decision and the requested strategy.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from hybrid_assist.contracts import DelegateRequest
from hybrid_assist.providers.breaker import CircuitBreaker
from hybrid_assist.registry.capabilities import TASK_TO_CAPABILITY
from hybrid_assist.registry.registry import ModelEntry, Registry
from hybrid_assist.security.policy import PolicyDecision

OUTPUT_TOKEN_RESERVE = 2500
CHARS_PER_TOKEN = 3.5


@dataclass
class RoutePlan:
    strategy: str  # direct | sequential | independent | none
    capability: str
    primary: Optional[ModelEntry] = None
    escalation: List[ModelEntry] = field(default_factory=list)
    reviewer: Optional[ModelEntry] = None
    independent: List[ModelEntry] = field(default_factory=list)
    scores: Dict[str, int] = field(default_factory=dict)
    reasons: List[str] = field(default_factory=list)
    no_delegation_reason: str = ""

    def view(self) -> Dict[str, object]:
        return {
            "strategy": self.strategy,
            "capability": self.capability,
            "primary": self.primary.id if self.primary else None,
            "escalation_chain": [e.id for e in self.escalation],
            "reviewer": self.reviewer.id if self.reviewer else None,
            "independent_models": [e.id for e in self.independent],
            "scores": self.scores,
            "reasons": self.reasons,
            "no_delegation_reason": self.no_delegation_reason or None,
        }


def needed_tokens(prompt_chars: int) -> int:
    return int(prompt_chars / CHARS_PER_TOKEN) + OUTPUT_TOKEN_RESERVE


def score(entry: ModelEntry, capability: str, tokens: int, local_ctx_cap: int, hosted_ctx_default: int = 0) -> Optional[int]:
    """Higher is better. None means the model cannot take this task."""
    if not entry.enabled or not entry.available:
        return None
    if entry.location == "local":
        usable_ctx = min(entry.context_length or local_ctx_cap, local_ctx_cap)
    else:  # a hosted model whose list gave no context length is assumed to take hosted_max_context_chars
        usable_ctx = entry.context_length or hosted_ctx_default or local_ctx_cap
    if tokens > usable_ctx:
        return None
    s = entry.priority
    if capability in entry.configured:
        s += 30
    elif "general" in entry.configured:
        s += 5
    else:
        s -= 40
    rate = entry.pass_rate(capability)
    if rate is not None:
        s += int(round(40 * rate)) - 20  # verified evidence outweighs the hypothesis
    if entry.loaded:
        s += 8  # already in VRAM: no model swap
    return s


class Router:
    def __init__(self, registry: Registry, breaker: CircuitBreaker, local_ctx_cap: int, hosted_ctx_default: int = 0):
        self.registry = registry
        self.breaker = breaker
        self.local_ctx_cap = local_ctx_cap
        self.hosted_ctx_default = hosted_ctx_default

    def plan(self, req: DelegateRequest, decision: PolicyDecision, prompt_chars: int) -> RoutePlan:
        capability = TASK_TO_CAPABILITY.get(req.task_type, "general")
        plan = RoutePlan(strategy="direct", capability=capability)
        tokens = needed_tokens(prompt_chars)
        allow_hosted = decision.hosted_allowed and req.strategy != "local_only"

        locals_: List[ModelEntry] = []
        hosted: List[ModelEntry] = []

        if req.models:
            pool = []
            for name in req.models:
                entry = self.registry.get(name)
                if entry is None:
                    plan.reasons.append(f"requested model '{name}' is not available")
                    continue
                pool.append(entry)
            explicit = True
        else:
            pool = self.registry.entries()
            explicit = False

        for entry in pool:
            if self.breaker.is_open(entry.id):
                plan.reasons.append(f"{entry.id} skipped: circuit open after repeated failures")
                continue
            if entry.location == "hosted":
                if not allow_hosted:
                    if explicit:
                        plan.reasons.append(f"{entry.id} skipped: hosted inference not allowed for this request")
                    continue
                if entry.provider not in decision.allowed_hosted_providers:
                    continue
            s = score(entry, capability, tokens, self.local_ctx_cap, self.hosted_ctx_default)
            if s is None:
                if explicit or entry.enabled:
                    plan.reasons.append(f"{entry.id} skipped: disabled or context too small (~{tokens} tokens needed)")
                continue
            if explicit:
                s = 1000 - len(plan.scores)  # keep the caller's order
            plan.scores[entry.id] = s
            (hosted if entry.location == "hosted" else locals_).append(entry)

        locals_.sort(key=lambda e: plan.scores[e.id], reverse=True)
        # Hosted models go strictly by tier (tier 1 before tier 2), best score first in a tier.
        hosted.sort(key=lambda e: (e.tier, -plan.scores[e.id]))
        # A gateway may list dozens of models: the best of each tier comes first,
        # then the runners-up (used only if attempts remain, e.g. after a skip).
        tier_heads: List[ModelEntry] = []
        for e in hosted:
            if all(h.tier != e.tier for h in tier_heads):
                tier_heads.append(e)
        hosted = tier_heads + [e for e in hosted if e not in tier_heads]

        if not locals_ and not hosted:
            plan.strategy = "none"
            plan.no_delegation_reason = (
                "no suitable model is available for this request"
                + ("" if decision.hosted_allowed else " and hosted inference is not allowed")
                + "; handle the task directly."
            )
            return plan

        ordered = locals_ + hosted  # local first, always
        strategy = req.strategy
        if strategy == "independent":
            chosen = ordered[: req.max_models] if req.max_models > 1 else ordered[:2]
            if len(chosen) < 2:
                plan.reasons.append("independent strategy needs two models; only one is available, running direct")
                strategy = "direct"
            else:
                plan.strategy = "independent"
                plan.independent = chosen
                if sum(1 for e in chosen if e.location == "local") > 1:
                    plan.reasons.append("local models run one after another (one model in VRAM at a time)")
                return plan

        plan.primary = ordered[0]
        if plan.primary.location == "hosted":
            plan.reasons.append("no suitable local model; starting with a hosted model")
        # Escalation: local -> hosted tier 1 -> hosted tier 2 when policy allows hosted,
        # then any other local model; with no hosted model, the next local model.
        plan.escalation = [e for e in hosted if e is not plan.primary]
        plan.escalation += [e for e in ordered[1:] if e not in plan.escalation]

        if strategy == "sequential":
            plan.strategy = "sequential"
            others = [e for e in ordered if e.model != plan.primary.model]
            # A stronger hosted reviewer if allowed, else a different local model.
            reviewer = (hosted[0] if hosted and hosted[0] is not plan.primary else None) or (others[0] if others else None)
            if reviewer is None:
                plan.reasons.append("sequential strategy needs a second model; running direct")
                plan.strategy = "direct"
            else:
                plan.reviewer = reviewer
        else:
            plan.strategy = "direct"
        plan.reasons.append(f"primary {plan.primary.id} chosen for capability '{capability}'")
        return plan
