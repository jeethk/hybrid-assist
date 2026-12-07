"""Ollama adapter: discovery via /api/tags, /api/ps and /api/show; inference via /api/chat."""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, List, Optional

from hybrid_assist.providers.base import (
    BAD_REQUEST,
    ChatResult,
    DiscoveredModel,
    ProviderError,
    elapsed_ms,
    http_json,
)


class OllamaProvider:
    location = "local"

    def __init__(self, base_url: str, keep_alive: str = "10m", name: str = "ollama", max_output_tokens: int = 4096):
        self.name = name
        # Bounds runaway generation (a model repeating itself until the timeout).
        self.max_output_tokens = max_output_tokens
        self.base_url = base_url.rstrip("/")
        self.keep_alive = keep_alive
        self._show_cache: Dict[str, Dict[str, Any]] = {}
        # Models preloaded for this session stay in memory until the session ends
        # (unload), instead of the normal idle timeout.
        self.pinned: Dict[str, str] = {}
        # One local generation at a time: a 12 GB GPU cannot hold several 6-7 GB
        # models, so "independent" runs are serialised rather than parallel.
        self._lock = threading.Lock()

    # ------------------------------------------------------------- discovery
    def discover(self) -> List[DiscoveredModel]:
        tags = http_json("GET", f"{self.base_url}/api/tags", 5.0)
        loaded: set = set()
        try:
            ps = http_json("GET", f"{self.base_url}/api/ps", 5.0)
            loaded = {m.get("name") or m.get("model") for m in ps.get("models", []) if isinstance(m, dict)}
        except ProviderError:
            pass
        out: List[DiscoveredModel] = []
        for item in tags.get("models", []) or []:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("model")
            if not name:
                continue
            details = item.get("details") or {}
            show = self._show(name)
            ctx = 0
            for key, value in (show.get("model_info") or {}).items():
                if key.endswith(".context_length") and isinstance(value, int):
                    ctx = value
            out.append(
                DiscoveredModel(
                    model=name,
                    size_bytes=int(item.get("size") or 0),
                    loaded=name in loaded,
                    context_length=ctx,
                    advertised=[str(c) for c in show.get("capabilities") or []],
                    family=str(details.get("family") or ""),
                    quantization=str(details.get("quantization_level") or ""),
                )
            )
        return out

    def _show(self, name: str) -> Dict[str, Any]:
        if name not in self._show_cache:
            try:
                self._show_cache[name] = http_json("POST", f"{self.base_url}/api/show", 10.0, {"model": name})
            except ProviderError:
                return {}
        return self._show_cache[name]

    def health(self, timeout: float = 5.0) -> Dict[str, Any]:
        start = time.monotonic()
        try:
            version = http_json("GET", f"{self.base_url}/api/version", timeout).get("version", "?")
            return {"ok": True, "version": version, "latency_ms": elapsed_ms(start)}
        except ProviderError as exc:
            return {"ok": False, "error": str(exc), "kind": exc.kind}

    # ------------------------------------------------------------- residency
    def load(self, model: str, num_ctx: int, timeout: float = 240.0, keep_alive: str = "15m") -> int:
        """Load a model into memory without generating anything (empty prompt).

        num_ctx must match what requests will ask for: Ollama reloads a model
        whose context size changes, which would throw the preload away.
        Returns the load time in ms.
        """
        payload = {"model": model, "prompt": "", "keep_alive": keep_alive, "options": {"num_ctx": int(num_ctx)}}
        with self._lock:
            data = http_json("POST", f"{self.base_url}/api/generate", timeout, payload)
        self.pinned[model] = keep_alive
        return int((data.get("load_duration") or 0) / 1_000_000)

    def is_loaded(self, model: str) -> bool:
        ps = http_json("GET", f"{self.base_url}/api/ps", 5.0)
        return any((m.get("name") or m.get("model")) == model for m in ps.get("models", []) if isinstance(m, dict))

    def unload(self, model: str, timeout: float = 10.0) -> None:
        """Free the model's memory now (keep_alive 0)."""
        self.pinned.pop(model, None)
        http_json("POST", f"{self.base_url}/api/generate", timeout, {"model": model, "keep_alive": 0})

    # ------------------------------------------------------------- inference
    def chat(
        self,
        model: str,
        system: str,
        user: str,
        schema: Dict[str, Any],
        timeout: float,
        num_ctx: Optional[int] = None,
    ) -> ChatResult:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "stream": False,
            "think": False,
            "format": schema,
            "keep_alive": self.pinned.get(model, self.keep_alive),
            "options": {"temperature": 0.2, "num_predict": self.max_output_tokens},
        }
        if num_ctx:
            payload["options"]["num_ctx"] = int(num_ctx)
        start = time.monotonic()
        with self._lock:
            try:
                data = http_json("POST", f"{self.base_url}/api/chat", timeout, payload)
            except ProviderError as exc:
                # Older models reject the `think` flag; retry once without it.
                if exc.kind == BAD_REQUEST and "think" in str(exc).lower():
                    payload.pop("think", None)
                    remaining = timeout - (time.monotonic() - start)
                    data = http_json("POST", f"{self.base_url}/api/chat", max(1.0, remaining), payload)
                elif exc.status == 404:
                    raise ProviderError(f"model {model!r} not found in Ollama", "permanent", 404) from None
                else:
                    raise
        if data.get("error"):
            raise ProviderError(str(data["error"])[:300], "permanent")
        message = data.get("message") or {}
        text = str(message.get("content") or "") if isinstance(message, dict) else ""
        return ChatResult(
            text=text,
            duration_ms=elapsed_ms(start),
            load_ms=int((data.get("load_duration") or 0) / 1_000_000),
            prompt_tokens=data.get("prompt_eval_count"),
            output_tokens=data.get("eval_count"),
        )
