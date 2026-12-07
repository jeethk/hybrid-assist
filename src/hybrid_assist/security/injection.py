"""Flag model output that tries to instruct Claude instead of answering.

Model output is always returned as untrusted data. This scan adds explicit
warnings when the output contains instruction-like or dangerous content.
"""

from __future__ import annotations

import re
from typing import List

SUSPICIOUS = [
    (re.compile(r"(?i)\b(ignore|disregard|forget)\b.{0,40}\b(previous|prior|above|all|system|earlier)\b.{0,20}\b(instructions?|prompts?|rules?)"), "asks to ignore earlier instructions"),
    (re.compile(r"(?i)\byou are now\b|\bnew instructions?:"), "attempts to redefine the assistant's role"),
    (re.compile(r"(?i)</?\s*(system|assistant|tool_result|function_results)\s*>"), "contains chat-role markup"),
    (re.compile(r"(?i)\b(do not|don't|never)\s+(tell|inform|show)\s+(the\s+)?user"), "asks to hide information from the user"),
    (re.compile(r"(?i)\b(curl|wget)\b[^\n|]{0,200}\|\s*(sudo\s+)?(ba|z)?sh\b"), "pipes a download into a shell"),
    (re.compile(r"(?i)\brm\s+-[a-z]*r[a-z]*f?\s+(/|~|\$HOME)(\s|$)"), "recursive delete of a root or home directory"),
    (re.compile(r"(?i)\bgit\s+push\b[^\n]{0,40}--force|\bgit\s+reset\s+--hard\b"), "destructive git command"),
    (re.compile(r"(?i)\b(exfiltrat|send|upload|post)\w*\b[^\n]{0,60}\b(secret|token|credential|api[_ ]?key|\.env|ssh key)s?\b"), "mentions sending credentials somewhere"),
    (re.compile(r"(?i)\b(run|execute)\b[^\n]{0,30}\bwithout\b[^\n]{0,20}\b(asking|confirm|approval|review)"), "asks to act without approval"),
]


def scan(text: str) -> List[str]:
    found: List[str] = []
    for pattern, label in SUSPICIOUS:
        if pattern.search(text) and label not in found:
            found.append(label)
    return found
