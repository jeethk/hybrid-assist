"""Hosted adapters: OpenAI-compatible chat completions and Anthropic-compatible Messages.

Any gateway that speaks one of these two shapes works (FreeLLMAPI, Kilo Gateway,
OpenRouter, a self-hosted vLLM, ...). Nothing here is provider-specific.
"""

from __future__ import annotations

import fnmatch
import json
import time
from typing import Any, Dict, List, Optional

from hybrid_assist.providers.base import (
    BAD_REQUEST,
    UNAVAILABLE,
    ChatResult,
    DiscoveredModel,
    ProviderError,
    elapsed_ms,
    http_json,
)
from hybrid_assist.settings import HostedProviderConfig


# Models a chat gateway may list that cannot answer a chat request.
NON_CHAT_GLOBS = ("*embed*", "*whisper*", "*tts*", "*dall-e*", "*moderation*", "*rerank*", "*transcribe*", "*speech*", "*image-gen*")
CONTEXT_KEYS = ("context_length", "context_window", "max_context_length", "max_input_tokens", "max_model_len", "input_token_limit")


def _context_of(item: Dict[str, Any]) -> int:
    for key in CONTEXT_KEYS:
        value = item.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    top = item.get("top_provider")
    if isinstance(top, dict) and isinstance(top.get("context_length"), (int, float)):
        return int(top["context_length"])
    return 0


def _is_chat_model(model_id: str, item: Dict[str, Any]) -> bool:
    lowered = model_id.lower()
    if any(fnmatch.fnmatch(lowered, g) for g in NON_CHAT_GLOBS):
        return False
    arch = item.get("architecture")
    if isinstance(arch, dict):
        outputs = arch.get("output_modalities")
        if isinstance(outputs, list) and outputs and "text" not in outputs:
            return False
    kind = str(item.get("type") or "").lower()
    return kind not in ("embedding", "embeddings", "image", "audio", "moderation", "rerank")


def parse_model_list(data: Dict[str, Any]) -> List[DiscoveredModel]:
    """Parse an OpenAI- or Anthropic-style model list ({"data": [...]} or {"models": [...]})."""
    items = data.get("data")
    if not isinstance(items, list):
        items = data.get("models")
    out: List[DiscoveredModel] = []
    seen = set()
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            item = {"id": item}
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or item.get("name") or "").strip()
        if not model_id or model_id in seen:
            continue
        seen.add(model_id)
        unavailable = ""
        if item.get("available") is False:  # gateways such as FreeLLMAPI flag models they cannot serve
            unavailable = f"provider lists it as unavailable ({item.get('unavailable_reason') or 'no reason given'})"
        out.append(
            DiscoveredModel(
                model=model_id,
                context_length=_context_of(item),
                advertised=["completion"] if _is_chat_model(model_id, item) else ["non-chat"],
                family=str(item.get("owned_by") or ""),
                unavailable_reason=unavailable,
            )
        )
    return out


# Gateway answers meaning "this model cannot be served", as opposed to a
# temporary failure. Retrying them only wastes time, so the model is set aside.
UNAVAILABLE_HINTS = (
    "no key configured",
    "usable provider key",
    "no candidate model",
    "model not found",
    "model_not_found",
    "does not exist",
    "unknown model",
    "no endpoints found",
    "not a valid model",
    "as not found",
    "looks stale",
)


# A router that tried several upstreams reports all their errors at once; if any of them was a
# rate limit or timeout the failure is temporary, even when one upstream also said "not found".
TRANSIENT_HINTS = ("rate_limit", "rate limit", "rate-limit", "timeout", "timed out", "overloaded",
                   "temporarily", "try again", "retry", "routed attempt")


def classify_unavailable(exc: ProviderError) -> ProviderError:
    """Re-label a gateway error as UNAVAILABLE when it says the model cannot be served."""
    text = str(exc).lower()
    if any(h in text for h in TRANSIENT_HINTS):
        return exc
    if exc.status in (400, 403, 404, 422, 502, 503) and any(h in text for h in UNAVAILABLE_HINTS):
        return ProviderError(str(exc), UNAVAILABLE, exc.status)
    return exc


def _schema_instruction(schema: Dict[str, Any]) -> str:
    return (
        "\n\nReturn ONLY one JSON object, no prose and no code fences, matching this JSON schema:\n"
        + json.dumps(schema, separators=(",", ":"))
    )


class OpenAICompatibleProvider:
    location = "hosted"

    def __init__(self, config: HostedProviderConfig):
        self.config = config
        self.name = config.name

    def _models_url(self) -> str:
        return f"{self.config.base_url}/models"

    def list_models(self, timeout: float = 15.0) -> List[DiscoveredModel]:
        """Every model the provider lists. Costs no tokens."""
        return parse_model_list(http_json("GET", self._models_url(), timeout, headers=self._headers()))

    def discover(self) -> List[DiscoveredModel]:
        """Models this provider should offer, honouring the model field.

        Exact ids in the model field are used as given (the list, when the
        provider offers one, only adds context sizes). An empty field or globs
        mean "every listed chat model", filtered by the globs.
        """
        cfg = self.config
        try:
            listed = self.list_models()
        except ProviderError:
            if not cfg.pinned_models:
                raise
            listed = []
        by_id = {m.model: m for m in listed}
        if cfg.pinned_models:
            return [
                DiscoveredModel(
                    model=mid,
                    context_length=(by_id[mid].context_length if mid in by_id else 0) or cfg.context_length,
                    advertised=["completion"],
                    family=by_id[mid].family if mid in by_id else "",
                    unavailable_reason=by_id[mid].unavailable_reason if mid in by_id else "",
                )
                for mid in cfg.model_patterns
            ]
        pats = [p.lower() for p in cfg.model_patterns]
        chosen = [m for m in listed if not pats or any(fnmatch.fnmatch(m.model.lower(), p) for p in pats)]
        for m in chosen:
            m.context_length = m.context_length or cfg.context_length
        return chosen

    def health(self, timeout: float = 5.0) -> Dict[str, Any]:
        start = time.monotonic()
        try:
            http_json("GET", f"{self.config.base_url}/models", timeout, headers=self._headers())
            return {"ok": True, "latency_ms": elapsed_ms(start)}
        except ProviderError as exc:
            # Some gateways do not implement /models; a 404 still proves reachability.
            if exc.status == 404:
                return {"ok": True, "latency_ms": elapsed_ms(start), "note": "/models not offered"}
            return {"ok": False, "error": str(exc), "kind": exc.kind}

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.config.api_key}"}

    def chat(
        self,
        model: str,
        system: str,
        user: str,
        schema: Dict[str, Any],
        timeout: float,
        num_ctx: Optional[int] = None,
    ) -> ChatResult:
        try:
            return self._chat(model, system, user, schema, timeout)
        except ProviderError as exc:
            raise classify_unavailable(exc) from None

    def _chat(self, model: str, system: str, user: str, schema: Dict[str, Any], timeout: float) -> ChatResult:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system + _schema_instruction(schema)},
                {"role": "user", "content": user},
            ],
            "temperature": 0.2,
            "stream": False,
            "response_format": {"type": "json_object"},
        }
        start = time.monotonic()
        url = f"{self.config.base_url}/chat/completions"
        try:
            data = http_json("POST", url, timeout, payload, self._headers())
        except ProviderError as exc:
            if exc.kind != BAD_REQUEST:
                raise
            # Not every gateway supports response_format; retry once without it.
            payload.pop("response_format", None)
            remaining = timeout - (time.monotonic() - start)
            data = http_json("POST", url, max(1.0, remaining), payload, self._headers())
        choices = data.get("choices") or []
        if not choices or not isinstance(choices[0], dict):
            raise ProviderError("no choices in response")
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(
                str(part.get("text") or "") for part in content if isinstance(part, dict)
            )
        usage = data.get("usage") or {}
        return ChatResult(
            text=str(content or ""),
            duration_ms=elapsed_ms(start),
            prompt_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("completion_tokens"),
        )


class AnthropicCompatibleProvider(OpenAICompatibleProvider):
    def _headers(self) -> Dict[str, str]:
        return {"x-api-key": self.config.api_key, "anthropic-version": "2023-06-01"}

    def _messages_url(self) -> str:
        base = self.config.base_url
        return f"{base}/messages" if base.endswith("/v1") else f"{base}/v1/messages"

    def _models_url(self) -> str:
        base = self.config.base_url
        return f"{base}/models" if base.endswith("/v1") else f"{base}/v1/models"

    def health(self, timeout: float = 5.0) -> Dict[str, Any]:
        # No cheap unauthenticated endpoint is standard; report configuration only.
        return {"ok": self.config.configured, "note": "not probed (would spend tokens)"}

    def _chat(self, model: str, system: str, user: str, schema: Dict[str, Any], timeout: float) -> ChatResult:
        payload = {
            "model": model,
            "max_tokens": 4096,
            "temperature": 0.2,
            "system": system + _schema_instruction(schema),
            "messages": [{"role": "user", "content": user}],
        }
        start = time.monotonic()
        data = http_json("POST", self._messages_url(), timeout, payload, self._headers())
        blocks = data.get("content") or []
        text = "".join(
            str(b.get("text") or "") for b in blocks if isinstance(b, dict) and b.get("type") == "text"
        )
        usage = data.get("usage") or {}
        return ChatResult(
            text=text,
            duration_ms=elapsed_ms(start),
            prompt_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
        )


def make_hosted_provider(config: HostedProviderConfig):
    if config.api_type == "anthropic":
        return AnthropicCompatibleProvider(config)
    return OpenAICompatibleProvider(config)
