"""Per-model circuit breaker: stop calling a model that keeps failing."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Dict


@dataclass
class _State:
    failures: int = 0
    opened_at: float = 0.0
    permanent_error: str = ""


class CircuitBreaker:
    def __init__(self, threshold: int = 3, cooldown_seconds: float = 120.0, clock: Callable[[], float] = time.monotonic):
        self.threshold = threshold
        self.cooldown = cooldown_seconds
        self.clock = clock
        self._states: Dict[str, _State] = {}

    def _get(self, key: str) -> _State:
        return self._states.setdefault(key, _State())

    def is_open(self, key: str) -> bool:
        state = self._states.get(key)
        if not state:
            return False
        if state.permanent_error:
            # Permanent errors (bad key, unknown model) stay open for the cooldown too,
            # so an invalid credential is not retried on every request.
            if self.clock() - state.opened_at < self.cooldown:
                return True
            state.permanent_error = ""
            state.failures = 0
            return False
        if state.failures >= self.threshold:
            if self.clock() - state.opened_at < self.cooldown:
                return True
            state.failures = self.threshold - 1  # half-open: one more failure re-opens
        return False

    def record_success(self, key: str) -> None:
        self._states[key] = _State()

    def record_failure(self, key: str, permanent: bool = False, reason: str = "") -> None:
        state = self._get(key)
        state.failures += 1
        if permanent:
            state.permanent_error = reason or "permanent error"
            state.opened_at = self.clock()
        elif state.failures >= self.threshold:
            state.opened_at = self.clock()

    def snapshot(self) -> Dict[str, Dict[str, object]]:
        return {
            key: {
                "open": self.is_open(key),
                "failures": st.failures,
                "permanent_error": st.permanent_error,
            }
            for key, st in self._states.items()
        }
