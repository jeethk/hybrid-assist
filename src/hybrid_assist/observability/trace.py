"""Execution traces as JSON lines. No prompts, context, outputs or secrets are recorded."""

from __future__ import annotations

import json
import os
import secrets
import time
from pathlib import Path
from typing import Any, Dict, List

MAX_BYTES = 5 * 1024 * 1024


def new_trace_id() -> str:
    return secrets.token_hex(6)


class Tracer:
    def __init__(self, state_dir: Path, enabled: bool = True):
        self.enabled = enabled
        self.path = state_dir / "traces.jsonl"

    def write(self, record: Dict[str, Any]) -> None:
        if not self.enabled:
            return
        record = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **record}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                os.replace(self.path, self.path.with_suffix(".jsonl.1"))
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, separators=(",", ":")) + "\n")
        except OSError:
            pass  # tracing must never break delegation

    def tail(self, n: int = 20) -> List[Dict[str, Any]]:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()[-n:]
        except OSError:
            return []
        out = []
        for line in lines:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out
