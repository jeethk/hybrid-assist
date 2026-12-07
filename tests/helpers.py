from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hybrid_assist.providers.base import ChatResult, DiscoveredModel, ProviderError  # noqa: E402
from hybrid_assist.settings import HostedProviderConfig, Settings  # noqa: E402


def output_json(**overrides: Any) -> str:
    data: Dict[str, Any] = {
        "status": "completed",
        "summary": "Looks fine overall.",
        "proposal": {"kind": "text", "language": "", "content": "Proposal text."},
        "findings": [],
        "unresolved": [],
        "confidence": 0.7,
    }
    data.update(overrides)
    return json.dumps(data)


class FakeProvider:
    def __init__(self, name: str, location: str, models: List[DiscoveredModel], script: Optional[Dict[str, List[Any]]] = None, tier: int = 1):
        self.name = name
        self.location = location
        self._models = models
        self.script = script or {}
        self.calls: List[Dict[str, Any]] = []
        if location == "hosted":
            self.config = HostedProviderConfig(name=name, api_type="openai", base_url="http://x", model=models[0].model, api_key="k", tier=tier)

    def discover(self):
        return list(self._models)

    def health(self, timeout: float = 5.0):
        return {"ok": True}

    def chat(self, model, system, user, schema, timeout, num_ctx=None):
        self.calls.append({"model": model, "system": system, "user": user, "num_ctx": num_ctx})
        queue = self.script.get(model) or [output_json()]
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return ChatResult(text=item, duration_ms=5)


def local_models(*names: str, loaded: str = "") -> List[DiscoveredModel]:
    return [DiscoveredModel(model=n, context_length=32768, advertised=["completion"], loaded=(n == loaded)) for n in names]


class TempWorkspace:
    """A temporary workspace root with optional policy and files."""

    def __init__(self, policy: Optional[str] = None, files: Optional[Dict[str, str]] = None):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        (self.root / ".git").mkdir()
        if policy is not None:
            (self.root / ".hybrid-assist").mkdir()
            (self.root / ".hybrid-assist" / "policy.toml").write_text(policy)
        for rel, content in (files or {}).items():
            p = self.root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content)

    def cleanup(self) -> None:
        self._tmp.cleanup()


def make_settings(state_dir: Path, **kw: Any) -> Settings:
    s = Settings(state_path=state_dir)
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def isolated_env() -> None:
    """Keep tests away from the real config and state directories."""
    tmp = tempfile.mkdtemp(prefix="ha-test-")
    os.environ["HYBRID_ASSIST_CONFIG_DIR"] = os.path.join(tmp, "config")
    os.environ["HYBRID_ASSIST_STATE_DIR"] = os.path.join(tmp, "state")
    os.environ.pop("CLAUDE_PROJECT_DIR", None)
