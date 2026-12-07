"""Secret detection and redaction applied before any hosted request.

Detection is pattern-based and cannot catch every secret. It is one control
alongside the workspace policy and context minimisation, not a guarantee.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, List, Pattern, Tuple

PRIVATE_KEY = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)", re.S
)

# (name, pattern, group to redact; 0 = whole match)
PATTERNS: List[Tuple[str, Pattern[str], int]] = [
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), 0),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{50,})\b"), 0),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{20,}"), 0),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}"), 0),
    ("slack_token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), 0),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b"), 0),
    ("stripe_key", re.compile(r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}\b"), 0),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), 0),
    ("bearer_token", re.compile(r"(?i)\b(?:bearer|token)\s+([A-Za-z0-9._\-~+/]{20,}=*)"), 1),
    ("url_credentials", re.compile(r"(?i)\b[a-z][a-z0-9+.\-]*://[^\s:/@]+:([^\s@/]+)@"), 1),
    (
        "secret_assignment",
        re.compile(
            r"(?i)\b[A-Za-z0-9_.\-]*(?:password|passwd|pwd|secret|token|api[_\-]?key|access[_\-]?key|"
            r"private[_\-]?key|client[_\-]?secret)[A-Za-z0-9_.\-]*\s*[:=]\s*[\"']?([^\s\"'#,;]{6,})"
        ),
        1,
    ),
]


_CODE_VALUE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+")
_LITERALS = {"none", "null", "true", "false", "undefined", "required", "optional", "string"}


def _looks_like_code(value: str) -> bool:
    """`password = request.form[...]` or `token = settings.TOKEN` is code, not a secret."""
    return (
        any(ch in value for ch in "()[]{}$<>")
        or bool(_CODE_VALUE.fullmatch(value))
        or value.lower() in _LITERALS
    )


@dataclass
class RedactionResult:
    text: str
    counts: Dict[str, int] = field(default_factory=dict)
    private_key_found: bool = False

    @property
    def total(self) -> int:
        return sum(self.counts.values())


def redact(text: str) -> RedactionResult:
    counts: Dict[str, int] = {}

    def bump(name: str, n: int = 1) -> None:
        if n:
            counts[name] = counts.get(name, 0) + n

    private_found = bool(PRIVATE_KEY.search(text))
    text, n = PRIVATE_KEY.subn("[REDACTED:private_key]", text)
    bump("private_key", n)

    for name, pattern, group in PATTERNS:
        def repl(match: "re.Match[str]", name=name, group=group) -> str:
            value = match.group(group)
            if not value or value.startswith("[REDACTED"):
                return match.group(0)
            if name == "secret_assignment" and _looks_like_code(value):
                return match.group(0)
            bump(name)
            if group == 0:
                return f"[REDACTED:{name}]"
            start, end = match.span(group)
            m_start = match.start(0)
            whole = match.group(0)
            return whole[: start - m_start] + f"[REDACTED:{name}]" + whole[end - m_start :]

        text = pattern.sub(repl, text)
    return RedactionResult(text=text, counts=counts, private_key_found=private_found)
