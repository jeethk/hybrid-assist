"""Capability vocabulary, task mapping and starting hypotheses.

Three kinds of evidence are kept apart:
  advertised  - what the provider reports (Ollama /api/show: completion, tools, ...).
                Protocol features only, never proof of quality.
  configured  - hypotheses below, overridden by [models."<name>"] in config.toml.
  verified    - pass rates from `hybrid-assist benchmark`, stored in the state dir.
"""

from __future__ import annotations

import fnmatch
import re
from typing import Dict, List, Tuple

CAPABILITIES = ("coding", "review", "reasoning", "writing", "logs", "extraction", "summarization", "general")

TASK_TO_CAPABILITY: Dict[str, str] = {
    "code_generation": "coding",
    "test_generation": "coding",
    "refactoring": "coding",
    "code_review": "review",
    "debugging": "reasoning",
    "planning": "reasoning",
    "documentation": "writing",
    "log_analysis": "logs",
    "summarization": "summarization",
    "extraction": "extraction",
    "general": "general",
}

# (name glob, capabilities, priority 0-100). First match wins. These are
# hypotheses for the current machine and must be confirmed by benchmarks.
DEFAULT_HYPOTHESES: List[Tuple[str, Tuple[str, ...], int]] = [
    ("qwen*coder*", ("coding", "review", "general"), 60),
    ("qwen*", ("coding", "review", "reasoning", "general"), 60),
    ("mimo*", ("reasoning", "writing", "review", "summarization", "general"), 55),
    ("granite*", ("logs", "extraction", "summarization", "general"), 55),
    ("deepseek*", ("coding", "reasoning", "general"), 50),
    ("llama*", ("writing", "summarization", "general"), 45),
    ("gemma*", ("writing", "summarization", "general"), 45),
    ("mistral*", ("writing", "summarization", "general"), 45),
    ("phi*", ("reasoning", "general"), 40),
    ("*embed*", (), 0),  # embedding models cannot chat
]
UNKNOWN_MODEL = (("general",), 30)
HOSTED_DEFAULT = (("coding", "review", "reasoning", "writing", "logs", "extraction", "summarization", "general"), 50)


# Hosted models are usually larger than local ones, so they default to every
# capability (HOSTED_DEFAULT); only a few name patterns narrow that down.
HOSTED_HYPOTHESES: List[Tuple[str, Tuple[str, ...], int]] = [
    ("*embed*", (), 0),
    ("*guard*", (), 0),  # safety classifiers, not assistants
    ("*coder*", ("coding", "review", "reasoning", "general"), 55),
    ("*codestral*", ("coding", "review", "general"), 55),
    ("*devstral*", ("coding", "review", "reasoning", "general"), 55),
    ("*:free", HOSTED_DEFAULT[0], 45),
]


# "qwen3-0.6b", "llama-3.2-1b", "qwen3.5-0.8b", "impish-llama-4b": tiny models that a
# gateway may list but that are weaker than the local ones.
TINY_MODEL = re.compile(r"(?<![\d.a])(0\.\d+|[1-4](\.\d+)?)b(?![a-z])")


def hosted_hypothesis_for(model: str) -> Tuple[Tuple[str, ...], int]:
    lowered = model.lower()
    for pattern, caps, priority in HOSTED_HYPOTHESES:
        if fnmatch.fnmatch(lowered, pattern):
            if not caps:
                return caps, priority  # embeddings, safety classifiers: never chat
            if TINY_MODEL.search(lowered):  # size beats name: a 3B "coder" is still a 3B model
                return caps, 20
            return caps, priority
    if TINY_MODEL.search(lowered):
        return ("writing", "summarization", "extraction", "general"), 20
    return HOSTED_DEFAULT


def hypothesis_for(model: str) -> Tuple[Tuple[str, ...], int]:
    lowered = model.lower()
    for pattern, caps, priority in DEFAULT_HYPOTHESES:
        if fnmatch.fnmatch(lowered, pattern):
            return caps, priority
    return UNKNOWN_MODEL
