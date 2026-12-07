"""Model registry: discovered local models + configured hosted models, with evidence."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

from hybrid_assist.providers.base import DiscoveredModel, ProviderError
from hybrid_assist.registry.capabilities import CAPABILITIES, hosted_hypothesis_for, hypothesis_for
from hybrid_assist.settings import Settings


@dataclass
class ModelEntry:
    id: str  # "ollama/qwen3.5:9b" or "hosted:<name>/<model>"
    provider: str
    model: str
    location: str  # local | hosted
    available: bool = True
    loaded: bool = False
    enabled: bool = True
    priority: int = 30
    tier: int = 0  # 0 = local; hosted providers 1, 2, ... in escalation order
    size_bytes: int = 0
    context_length: int = 0
    advertised: List[str] = field(default_factory=list)
    configured: List[str] = field(default_factory=list)
    configured_source: str = "hypothesis"
    verified: Dict[str, Dict[str, Any]] = field(default_factory=dict)  # cap -> {passed,total,last_run}
    quantization: str = ""
    unusable_reason: str = ""  # hosted model the provider said it cannot serve

    def pass_rate(self, capability: str) -> Optional[float]:
        ev = self.verified.get(capability)
        if not ev or not ev.get("total"):
            return None
        return ev["passed"] / ev["total"]

    def public_view(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "location": self.location,
            "available": self.available,
            "enabled": self.enabled,
            "loaded_in_memory": self.loaded,
            "priority": self.priority,
            "tier": self.tier,
            "size_gb": round(self.size_bytes / 1e9, 1) if self.size_bytes else None,
            "context_length": self.context_length or None,
            "quantization": self.quantization or None,
            "advertised_features": self.advertised,
            "configured_capabilities": self.configured,
            "configured_source": self.configured_source,
            "verified": self.verified,
            "unusable_reason": self.unusable_reason or None,
        }


def benchmark_file(settings: Settings) -> Path:
    return settings.state_path / "benchmarks.json"


def load_benchmarks(settings: Settings) -> Dict[str, Dict[str, Dict[str, Any]]]:
    path = benchmark_file(settings)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def catalog_file(settings: Settings) -> Path:
    return settings.state_path / "catalog.json"


def _fingerprint(provider: Any) -> str:
    """Identifies what a cached hosted list was fetched for (never includes the key)."""
    cfg = getattr(provider, "config", None)
    if cfg is None:
        return ""
    return f"{cfg.api_type}|{cfg.base_url}|{cfg.model}"


class Registry:
    """Every model Hybrid Assist can use, local and hosted, with its evidence.

    Local models are discovered live (cheap: Ollama is on this machine).
    Hosted model lists come from each provider's /models endpoint and are
    cached in <state>/catalog.json for settings.catalog_ttl_seconds, so a
    gateway with many models is asked once per launch, not on every task.
    When a provider cannot be reached, its last cached list is used.
    """

    def __init__(self, settings: Settings, providers: Dict[str, Any], ttl_seconds: float = 30.0):
        self.settings = settings
        self.providers = providers  # name -> provider
        self.ttl = ttl_seconds
        self._entries: Dict[str, ModelEntry] = {}
        self._refreshed_at = 0.0
        self._lock = threading.RLock()
        self.errors: Dict[str, str] = {}
        self.notes: Dict[str, str] = {}

    # ------------------------------------------------------------- catalog
    def _load_catalog(self) -> Dict[str, Any]:
        try:
            data = json.loads(catalog_file(self.settings).read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_catalog(self, catalog: Dict[str, Any]) -> None:
        path = catalog_file(self.settings)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(catalog, indent=1), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass  # the cache is an optimisation; routing works without it

    def _hosted_models(self, pname: str, provider: Any, catalog: Dict[str, Any], refetch: bool) -> List[DiscoveredModel]:
        cached = catalog.get(pname) if isinstance(catalog.get(pname), dict) else None
        fp = _fingerprint(provider)
        fresh = (
            cached is not None
            and cached.get("fingerprint") == fp
            and time.time() - float(cached.get("fetched_at", 0)) < self.settings.catalog_ttl_seconds
        )
        if fresh and not refetch:
            return [DiscoveredModel(**m) for m in cached.get("models", [])]
        try:
            models = provider.discover()
        except ProviderError as exc:
            if cached is not None and cached.get("fingerprint") == fp and cached.get("models"):
                age_h = (time.time() - float(cached.get("fetched_at", 0))) / 3600
                self.notes[pname] = f"model list unavailable ({exc}); using cached list from {age_h:.1f} h ago"
                return [DiscoveredModel(**m) for m in cached["models"]]
            raise
        catalog[pname] = {
            "fingerprint": fp,
            "location": "hosted",
            "tier": getattr(getattr(provider, "config", None), "tier", 1),
            "fetched_at": time.time(),
            "fetched": time.strftime("%Y-%m-%d %H:%M:%S"),
            "models": [vars(m) for m in models],
        }
        return models

    def mark_unusable(self, entry_id: str, reason: str) -> None:
        """Set aside a hosted model the provider says it cannot serve (e.g. the gateway
        has no upstream key for it). Remembered in the catalog for catalog_ttl_seconds,
        so later sessions do not pay for the same failure."""
        with self._lock:
            entry = self._entries.get(entry_id)
            if entry is None or entry.location != "hosted":
                return
            entry.enabled = False
            entry.unusable_reason = reason[:200]
            catalog = self._load_catalog()
            prov = catalog.get(entry.provider)
            if isinstance(prov, dict):
                prov.setdefault("unusable", {})[entry.model] = {"reason": reason[:200], "at": time.time()}
                self._save_catalog(catalog)

    def _unusable(self, cached: Dict[str, Any]) -> Dict[str, str]:
        now = time.time()
        out = {}
        for model, info in (cached.get("unusable") or {}).items():
            if isinstance(info, dict) and now - float(info.get("at", 0)) < self.settings.catalog_ttl_seconds:
                out[model] = str(info.get("reason", ""))
        return out

    def catalog_age(self) -> Dict[str, str]:
        return {k: v.get("fetched", "?") for k, v in self._load_catalog().items() if isinstance(v, dict)}

    # ------------------------------------------------------------- refresh
    def refresh(self, force: bool = False, refetch_hosted: bool = False, clear_unusable: bool = False) -> None:
        """Rebuild the entry list. force skips the 30 s reuse window;
        refetch_hosted also asks hosted providers for a new model list;
        clear_unusable forgets models set aside as unservable (e.g. after adding keys)."""
        with self._lock:
            if not force and not refetch_hosted and self._entries and time.monotonic() - self._refreshed_at < self.ttl:
                return
            self._refresh(refetch_hosted, clear_unusable)

    def _refresh(self, refetch_hosted: bool, clear_unusable: bool = False) -> None:
        entries: Dict[str, ModelEntry] = {}
        self.errors = {}
        self.notes = {}
        evidence = load_benchmarks(self.settings)
        catalog = self._load_catalog()
        if clear_unusable:
            for prov in catalog.values():
                if isinstance(prov, dict):
                    prov.pop("unusable", None)
        previous_unusable = {
            name: dict(prov.get("unusable") or {}) for name, prov in catalog.items() if isinstance(prov, dict)
        }
        before = json.dumps(catalog, sort_keys=True)
        for pname, provider in self.providers.items():
            try:
                if provider.location == "local":
                    discovered = provider.discover()
                    names = [m.model for m in discovered]
                    prev = catalog.get(pname) if isinstance(catalog.get(pname), dict) else {}
                    if prev.get("models") != names:  # write only on change, not every 30 s
                        catalog[pname] = {
                            "location": "local",
                            "fetched_at": time.time(),
                            "fetched": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "models": names,
                        }
                else:
                    discovered = self._hosted_models(pname, provider, catalog, refetch_hosted)
                    if previous_unusable.get(pname) and isinstance(catalog.get(pname), dict):
                        catalog[pname].setdefault("unusable", previous_unusable[pname])
            except ProviderError as exc:
                self.errors[pname] = str(exc)
                continue
            for d in discovered:
                if provider.location == "local":
                    entry_id = f"{pname}/{d.model}"
                    caps, priority = hypothesis_for(d.model)
                    tier = 0
                else:
                    entry_id = f"hosted:{pname}/{d.model}"
                    cfg_caps = getattr(getattr(provider, "config", None), "capabilities", ())
                    caps, priority = (tuple(cfg_caps), 50) if cfg_caps else hosted_hypothesis_for(d.model)
                    tier = getattr(getattr(provider, "config", None), "tier", 1)
                entry = ModelEntry(
                    id=entry_id,
                    provider=pname,
                    model=d.model,
                    location=provider.location,
                    loaded=d.loaded,
                    priority=priority,
                    tier=tier,
                    size_bytes=d.size_bytes,
                    context_length=d.context_length,
                    advertised=list(d.advertised),
                    configured=list(caps),
                    quantization=d.quantization,
                )
                if d.advertised and "completion" not in d.advertised:
                    entry.enabled = False  # e.g. embedding-only models
                if not caps:
                    entry.enabled = False
                if provider.location == "hosted":
                    reason = d.unavailable_reason or self._unusable(catalog.get(pname) or {}).get(d.model)
                    if reason:
                        entry.enabled = False
                        entry.unusable_reason = reason
                self._apply_override(entry)
                entry.verified = dict(evidence.get(entry.id, {}))
                entries[entry.id] = entry
        self._entries = entries
        self._refreshed_at = time.monotonic()
        if json.dumps(catalog, sort_keys=True) != before:
            self._save_catalog(catalog)

    def _apply_override(self, entry: ModelEntry) -> None:
        overrides = self.settings.model_overrides
        override = overrides.get(entry.id) or overrides.get(entry.model)
        if not override:
            return
        caps = override.get("capabilities")
        if isinstance(caps, list):
            entry.configured = [c for c in caps if c in CAPABILITIES]
            entry.configured_source = "config"
        if isinstance(override.get("priority"), int):
            entry.priority = max(0, min(100, override["priority"]))
        if isinstance(override.get("enabled"), bool):
            entry.enabled = override["enabled"]

    def layered_view(self, capability: str = "", include_disabled: bool = False, limit: int = 12) -> List[Dict[str, Any]]:
        """Compact model list grouped by escalation layer, for Claude to read cheaply.

        One short line per model: id | capabilities | context | evidence. Each layer
        shows its `limit` best models (verified pass rate, then priority, then context);
        the rest are only counted. Filtered to one capability when given.
        """
        def rank(e: ModelEntry):
            rates = [v["passed"] / v["total"] for c, v in e.verified.items() if v.get("total") and (not capability or c == capability)]
            verified = sum(rates) / len(rates) if rates else -1.0
            return (e.tier, e.provider, -verified, -e.priority, -(e.context_length or 0), e.model)

        layers: Dict[tuple, Dict[str, Any]] = {}
        for e in sorted(self._entries.values(), key=rank):
            if not e.enabled and not include_disabled:
                continue
            if capability and capability not in e.configured and not e.verified.get(capability):
                continue
            key = (e.tier, e.provider)
            layer = layers.setdefault(
                key,
                {
                    "layer": "local" if e.tier == 0 else f"hosted tier {e.tier}",
                    "provider": e.provider,
                    "models": [],
                    "count": 0,
                },
            )
            layer["count"] += 1
            if limit and len(layer["models"]) >= limit:
                continue
            caps = "all" if set(CAPABILITIES) <= set(e.configured) else (",".join(e.configured) or "-")
            parts = [e.id, caps]
            if e.context_length:
                parts.append(f"ctx {e.context_length // 1000}k")
            if e.loaded:
                parts.append("loaded")
            if e.verified:
                parts.append("verified " + " ".join(f"{c} {v.get('passed')}/{v.get('total')}" for c, v in sorted(e.verified.items())))
            else:
                parts.append("not benchmarked")
            if not e.enabled:
                parts.append("disabled")
            layer["models"].append(" | ".join(parts))
        out = list(layers.values())
        for layer in out:
            hidden = layer["count"] - len(layer["models"])
            if hidden > 0:
                layer["more"] = f"+{hidden} more (filter with capability, or pass limit=0 for all)"
        return out

    def entries(self) -> List[ModelEntry]:
        return list(self._entries.values())

    def get(self, model_id: str) -> Optional[ModelEntry]:
        if model_id in self._entries:
            return self._entries[model_id]
        # Accept a bare model name ("qwen3.5:9b") or name without ":latest".
        for entry in self._entries.values():
            if model_id in (entry.model, entry.model.removesuffix(":latest")):
                return entry
        return None
