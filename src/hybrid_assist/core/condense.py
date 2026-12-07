"""Condense a large log before it is sent to a model.

Most of a log is the same few line shapes repeated with different ids, timings and timestamps.
Lines are grouped by shape (timestamps, numbers and hex ids masked). Rare shapes are kept
whole; a frequent shape keeps its first, middle and last line with a count and line range.
Lines keep their original numbers ("  1706| ..."), so evidence can be located in the real file.
Deterministic, no model call. Measured on a 4,000-line, 300 KB service log: about 2% of the size.
"""

from __future__ import annotations

import re
from typing import Dict, List, Tuple

TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?")
UUID = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX = re.compile(r"\b(?:0x)?[0-9a-fA-F]*\d[0-9a-fA-F]*[a-fA-F][0-9a-fA-F]*\b|\b[0-9a-fA-F]{12,}\b")
NUMBER = re.compile(r"\d+(?:\.\d+)?")
LOG_START = re.compile(r"^\s*(?:\[?\d{4}-\d{2}-\d{2}|\[?\d{2}:\d{2}:\d{2}|\w{3} +\d{1,2} \d{2}:\d{2}|(?:TRACE|DEBUG|INFO|WARN|WARNING|ERROR|FATAL|CRITICAL)\b)")

RARE = 3  # a shape seen this often or less is kept whole
SAMPLES = 3  # lines kept for a frequent shape: first, middle, last


def shape(line: str) -> str:
    s = TIMESTAMP.sub("<ts>", line)
    s = UUID.sub("<id>", s)
    s = HEX.sub("<hex>", s)
    s = NUMBER.sub("#", s)
    return " ".join(s.split())


def looks_like_log(text: str, sample: int = 200) -> bool:
    lines = [l for l in text.splitlines()[:sample] if l.strip()]
    return len(lines) >= 20 and sum(bool(LOG_START.match(l)) for l in lines) >= 0.6 * len(lines)


def condense(text: str) -> Tuple[str, int, int]:
    """Return (condensed text, lines kept, total lines)."""
    lines = text.splitlines()
    groups: Dict[str, List[int]] = {}
    for i, line in enumerate(lines):
        if line.strip():
            groups.setdefault(shape(line), []).append(i)
    keep: Dict[int, str] = {}
    for idx in groups.values():
        if len(idx) <= RARE:
            for i in idx:
                keep[i] = ""
            continue
        picks = sorted({idx[0], idx[len(idx) // 2], idx[-1]})[:SAMPLES]
        note = f"   [this line shape occurs {len(idx)} times, lines {idx[0] + 1}-{idx[-1] + 1}]"
        for i in picks:
            keep[i] = ""
        keep[idx[0]] = note
    out: List[str] = [
        f"[condensed log: {len(keep)} of {len(lines)} lines kept. Rare line shapes are complete; each frequent shape "
        "shows its first, middle and last line with a count and line range. Numbers are the original line numbers.]"
    ]
    prev = -1
    for i in sorted(keep):
        if prev >= 0 and i > prev + 1:
            out.append(f"      ... {i - prev - 1} lines ...")
        out.append(f"{i + 1:>6}| {lines[i]}{keep[i]}")
        prev = i
    return "\n".join(out), len(keep), len(lines)
