"""Common provider contract. Routing never sees provider-specific fields."""

from __future__ import annotations

import json
import socket
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol

from hybrid_assist import __version__

USER_AGENT = f"hybrid-assist/{__version__}"

# Error kinds drive retry and circuit-breaker behaviour.
TRANSIENT = "transient"  # connection refused, 5xx, 429: retry once, counts toward the breaker
TIMEOUT = "timeout"  # deadline hit: no retry inside the same deadline
PERMANENT = "permanent"  # 4xx such as bad key, unknown model: never retry
BAD_REQUEST = "bad_request"  # 400/422: caller may retry with a simpler payload
UNAVAILABLE = "unavailable"  # this model cannot be served (gateway has no upstream key, unknown model)


class ProviderError(Exception):
    def __init__(self, message: str, kind: str = TRANSIENT, status: Optional[int] = None):
        super().__init__(message)
        self.kind = kind
        self.status = status


@dataclass
class ChatResult:
    text: str
    duration_ms: int
    load_ms: int = 0
    prompt_tokens: Optional[int] = None
    output_tokens: Optional[int] = None


@dataclass
class DiscoveredModel:
    model: str
    size_bytes: int = 0
    loaded: bool = False
    context_length: int = 0
    advertised: List[str] = field(default_factory=list)
    family: str = ""
    quantization: str = ""
    unavailable_reason: str = ""  # the provider's own "cannot serve this" flag (e.g. FreeLLMAPI no_key)


class Provider(Protocol):
    name: str
    location: str  # "local" | "hosted"

    def chat(
        self,
        model: str,
        system: str,
        user: str,
        schema: Dict[str, Any],
        timeout: float,
        num_ctx: Optional[int] = None,
    ) -> ChatResult: ...

    def discover(self) -> List[DiscoveredModel]: ...

    def health(self, timeout: float = 5.0) -> Dict[str, Any]: ...


def http_json(
    method: str,
    url: str,
    timeout: float,
    payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """JSON over HTTP with errors mapped to ProviderError kinds.

    Error messages never include request headers, so API keys cannot leak
    into logs or tool results.
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req_headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=max(1.0, timeout)) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(400).decode("utf-8", "replace").strip()
        except Exception:
            pass
        finally:
            exc.close()
        code = exc.code
        if code in (400, 422):
            kind = BAD_REQUEST
        elif code in (408, 429) or code >= 500:
            kind = TRANSIENT
        else:
            kind = PERMANENT
        raise ProviderError(f"HTTP {code}" + (f": {detail[:300]}" if detail else ""), kind, code) from None
    except (socket.timeout, TimeoutError):
        raise ProviderError(f"timed out after {timeout:.0f}s", TIMEOUT) from None
    except urllib.error.URLError as exc:
        reason = exc.reason
        if isinstance(reason, (socket.timeout, TimeoutError)):
            raise ProviderError(f"timed out after {timeout:.0f}s", TIMEOUT) from None
        raise ProviderError(f"unreachable: {reason}", TRANSIENT) from None
    except (ConnectionError, OSError) as exc:
        raise ProviderError(f"connection error: {exc}", TRANSIENT) from None
    try:
        parsed = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise ProviderError("response was not JSON", TRANSIENT) from None
    if not isinstance(parsed, dict):
        raise ProviderError("unexpected JSON response shape", TRANSIENT)
    return parsed


def elapsed_ms(start: float) -> int:
    return int((time.monotonic() - start) * 1000)
