"""Compare independent model outputs: what they agree on and where they differ.

Agreement is reported as a signal, never as proof of correctness.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Set

from hybrid_assist.contracts import ModelOutput

WORD = re.compile(r"[a-z0-9_]{3,}")
STOP = {
    "the", "and", "for", "that", "this", "with", "from", "are", "not", "but", "you", "can",
    "should", "could", "would", "will", "has", "have", "use", "using", "when", "into", "which",
    "there", "their", "its", "may", "might", "also", "code", "function", "issue", "problem",
}


def _tokens(text: str) -> Set[str]:
    return {w for w in WORD.findall(text.lower()) if w not in STOP}


def _similar(a: Set[str], b: Set[str], threshold: float = 0.3) -> bool:
    if not a or not b:
        return False
    return len(a & b) / len(a | b) >= threshold


def compare(outputs: Dict[str, ModelOutput]) -> Dict[str, Any]:
    items = []  # (model, finding, tokens)
    for model, out in outputs.items():
        for f in out.findings:
            items.append((model, f, _tokens(f"{f.title} {f.title} {f.detail}")))

    clusters: List[Dict[str, Any]] = []
    for model, finding, toks in items:
        for cluster in clusters:
            if _similar(toks, cluster["tokens"]):
                cluster["models"].add(model)
                cluster["tokens"] |= toks
                cluster["severities"].add(finding.severity)
                break
        else:
            clusters.append(
                {"title": finding.title or finding.detail[:80], "models": {model}, "tokens": set(toks), "severities": {finding.severity}}
            )

    agreed = [
        {"title": c["title"], "models": sorted(c["models"]), "severities": sorted(c["severities"])}
        for c in clusters
        if len(c["models"]) > 1
    ]
    single = [
        {"title": c["title"], "model": next(iter(c["models"])), "severities": sorted(c["severities"])}
        for c in clusters
        if len(c["models"]) == 1
    ]
    kinds = {m: o.proposal.kind for m, o in outputs.items()}
    summary_sim = None
    if len(outputs) == 2:
        (a, oa), (b, ob) = outputs.items()
        ta, tb = _tokens(oa.summary + " " + oa.proposal.content[:2000]), _tokens(ob.summary + " " + ob.proposal.content[:2000])
        summary_sim = round(len(ta & tb) / len(ta | tb), 2) if ta and tb else None
    return {
        "models": list(outputs),
        "agreed_findings": agreed,
        "single_model_findings": single,
        "proposal_kinds": kinds,
        "proposal_overlap": summary_sim,
        "confidence": {m: o.confidence for m, o in outputs.items()},
        "note": "Agreement between models is a signal, not proof. Verify against the code.",
    }
