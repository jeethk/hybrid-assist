"""Settings loading.

Precedence for every key (first non-empty value wins):
  1. Claude Code plugin option   CLAUDE_PLUGIN_OPTION_<KEY>
  2. Process environment          HYBRID_ASSIST_<KEY>
  3. User config file             ~/.config/hybrid-assist/config.toml  ([general] table)
  4. Built-in default

API keys are never read from config files. They come from the plugin's
`sensitive` option (Claude Code keeps it in secure storage) or from an
environment variable. A config file that contains a key is reported as a
warning and the value is ignored.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


TRUE_VALUES = {"1", "true", "yes", "on"}
FALSE_VALUES = {"0", "false", "no", "off"}
API_TYPES = ("openai", "anthropic")
CLASSIFICATIONS = ("public", "internal", "restricted")


def config_dir() -> Path:
    base = os.environ.get("HYBRID_ASSIST_CONFIG_DIR")
    if base:
        return Path(base)
    xdg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(xdg) / "hybrid-assist"


def state_dir() -> Path:
    base = os.environ.get("HYBRID_ASSIST_STATE_DIR")
    if base:
        return Path(base)
    xdg = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(xdg) / "hybrid-assist"


def _clean(value: Optional[str]) -> str:
    """Normalise a raw value. Unexpanded `${...}` placeholders count as empty."""
    if value is None:
        return ""
    value = str(value).strip()
    if value.startswith("${") and value.endswith("}"):
        return ""
    return value


@dataclass(frozen=True)
class HostedProviderConfig:
    name: str
    api_type: str
    base_url: str
    model: str
    api_key: str = field(default="", repr=False)
    timeout_seconds: float = 120.0
    context_length: int = 128_000
    capabilities: tuple = ()
    tier: int = 1  # escalation order among hosted providers: 1 is tried before 2, and so on

    @property
    def configured(self) -> bool:
        # The model is optional: empty means "every chat model the provider lists".
        return bool(self.base_url and self.api_key and self.api_type in API_TYPES)

    @property
    def model_patterns(self) -> List[str]:
        """Model ids or globs from the model field, comma-separated. Empty = all."""
        return [m.strip() for m in self.model.split(",") if m.strip()]

    @property
    def pinned_models(self) -> bool:
        """True when the model field names exact ids only (no globs): no discovery needed."""
        pats = self.model_patterns
        return bool(pats) and not any(ch in p for p in pats for ch in "*?[")

    def missing(self) -> List[str]:
        out = []
        if not self.base_url:
            out.append("base_url")
        if not self.api_key:
            out.append("api_key")
        if self.api_type not in API_TYPES:
            out.append(f"api_type (got {self.api_type!r})")
        return out


@dataclass
class Settings:
    ollama_enabled: bool = True
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_num_ctx: int = 8192
    ollama_max_num_ctx: int = 16384
    ollama_keep_alive: str = "10m"
    ollama_preload: str = "auto"  # auto = best local model; off = none; or a model name
    local_timeout_seconds: float = 240.0
    hosted_enabled: bool = False
    hosted: List[HostedProviderConfig] = field(default_factory=list)
    default_classification: str = "internal"
    max_context_chars: int = 24_000  # what a local model is sent (it must fit the GPU's context window)
    hosted_max_context_chars: int = 300_000  # what a hosted model is sent: whole files fit (about 85k tokens)
    max_file_bytes: int = 1_000_000
    # Short-answer tasks (review, summary, log analysis, extraction) on less material than this are
    # not delegated: Claude reading the material itself costs less than delegating and checking.
    min_delegate_chars: int = 8_000
    # Opt-in: let hybrid_delegate write a validated draft to a NEW file (write_to), so Claude
    # reviews it instead of re-typing it. A workspace policy can still forbid it.
    write_new_files: bool = False
    # Logs over this many chars are condensed for log_analysis/debugging (0 = never): repeated
    # line shapes collapse to first/middle/last with counts; rare lines are kept whole.
    condense_logs_over: int = 20_000
    # A summary too big for a local model (and no hosted model allowed) is done in up to this many parts.
    max_chunks: int = 8
    overall_deadline_seconds: float = 420.0
    max_attempts: int = 2
    trace_enabled: bool = True
    catalog_ttl_seconds: float = 6 * 3600  # how long a hosted provider's model list is reused
    model_overrides: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    config_path: Optional[Path] = None
    state_path: Path = field(default_factory=state_dir)
    warnings: List[str] = field(default_factory=list)

    # ------------------------------------------------------------------ loading
    @classmethod
    def load(cls, env: Optional[Dict[str, str]] = None, config_file: Optional[Path] = None) -> "Settings":
        env = dict(os.environ) if env is None else env
        warnings: List[str] = []

        path = config_file if config_file is not None else config_dir() / "config.toml"
        file_data: Dict[str, Any] = {}
        if path.is_file():
            try:
                file_data = tomllib.loads(path.read_text(encoding="utf-8"))
            except (OSError, tomllib.TOMLDecodeError) as exc:
                warnings.append(f"config file {path} ignored: {exc}")
                file_data = {}
        general = file_data.get("general", {}) if isinstance(file_data.get("general"), dict) else {}

        def raw(key: str) -> str:
            for candidate in (
                env.get(f"CLAUDE_PLUGIN_OPTION_{key.upper()}"),
                env.get(f"HYBRID_ASSIST_{key.upper()}"),
            ):
                if _clean(candidate):
                    return _clean(candidate)
            if key in general and not key.endswith("api_key"):
                return _clean(str(general[key]))
            return ""

        def get_str(key: str, default: str) -> str:
            return raw(key) or default

        def get_bool(key: str, default: bool) -> bool:
            value = raw(key).lower()
            if value in TRUE_VALUES:
                return True
            if value in FALSE_VALUES:
                return False
            if value:
                warnings.append(f"{key}: expected true/false, got {value!r}; using {default}")
            return default

        def get_num(key: str, default: float, kind=float, minimum: float = 0) -> Any:
            value = raw(key)
            if not value:
                return default
            try:
                parsed = kind(value)
            except ValueError:
                warnings.append(f"{key}: expected a number, got {value!r}; using {default}")
                return default
            if parsed < minimum:
                warnings.append(f"{key}: must be >= {minimum}; using {default}")
                return default
            return parsed

        if any(str(k).endswith("api_key") for k in general):
            warnings.append(
                "config.toml contains an API key; it was ignored. Set the key in the plugin's "
                "options (secure storage) or in an environment variable."
            )

        s = cls(
            ollama_enabled=get_bool("ollama_enabled", True),
            ollama_base_url=get_str("ollama_base_url", cls.ollama_base_url).rstrip("/"),
            ollama_num_ctx=get_num("ollama_num_ctx", cls.ollama_num_ctx, int, 2048),
            ollama_max_num_ctx=get_num("ollama_max_num_ctx", cls.ollama_max_num_ctx, int, 2048),
            ollama_keep_alive=get_str("ollama_keep_alive", cls.ollama_keep_alive),
            ollama_preload=get_str("ollama_preload", cls.ollama_preload).strip(),
            local_timeout_seconds=get_num("local_timeout_seconds", cls.local_timeout_seconds, float, 5),
            hosted_enabled=get_bool("hosted_enabled", False),
            default_classification=get_str("default_classification", "internal").lower(),
            max_context_chars=get_num("max_context_chars", cls.max_context_chars, int, 1000),
            hosted_max_context_chars=get_num("hosted_max_context_chars", cls.hosted_max_context_chars, int, 1000),
            max_file_bytes=get_num("max_file_bytes", cls.max_file_bytes, int, 1000),
            min_delegate_chars=get_num("min_delegate_chars", cls.min_delegate_chars, int, 0),
            write_new_files=get_bool("write_new_files", False),
            condense_logs_over=get_num("condense_logs_over", cls.condense_logs_over, int, 0),
            max_chunks=get_num("max_chunks", cls.max_chunks, int, 0),
            overall_deadline_seconds=get_num("overall_deadline_seconds", cls.overall_deadline_seconds, float, 10),
            max_attempts=get_num("max_attempts", cls.max_attempts, int, 1),
            trace_enabled=get_bool("trace_enabled", True),
            catalog_ttl_seconds=get_num("catalog_ttl_seconds", cls.catalog_ttl_seconds, float, 0),
            config_path=path if path.is_file() else None,
            state_path=state_dir(),
        )
        if s.default_classification not in CLASSIFICATIONS:
            warnings.append(f"default_classification {s.default_classification!r} is invalid; using 'internal'")
            s.default_classification = "internal"
        if s.ollama_max_num_ctx < s.ollama_num_ctx:
            s.ollama_max_num_ctx = s.ollama_num_ctx

        # Hosted tiers 1 and 2: plugin options / environment (prefixes hosted_ and hosted2_).
        for tier, prefix, default_name in ((1, "hosted", "default"), (2, "hosted2", "tier2")):
            cfg = HostedProviderConfig(
                name=get_str(f"{prefix}_name", default_name),
                api_type=get_str(f"{prefix}_api_type", "openai").lower(),
                base_url=get_str(f"{prefix}_base_url", "").rstrip("/"),
                model=get_str(f"{prefix}_model", ""),
                api_key=raw(f"{prefix}_api_key"),
                timeout_seconds=get_num(f"{prefix}_timeout_seconds", 120.0, float, 5),
                context_length=get_num(f"{prefix}_context_length", 128_000, int, 2048),
                tier=tier,
            )
            if cfg.base_url or cfg.model or cfg.api_key:
                s.hosted.append(cfg)

        # Further hosted providers: [[hosted]] tables, tried after tiers 1 and 2 in file
        # order. Keys come from a named env var.
        for idx, item in enumerate(file_data.get("hosted", []) or []):
            if not isinstance(item, dict):
                continue
            if "api_key" in item:
                warnings.append(f"[[hosted]] #{idx + 1}: inline api_key ignored; use api_key_env")
            key_env = str(item.get("api_key_env") or "")
            caps = item.get("capabilities") or ()
            s.hosted.append(
                HostedProviderConfig(
                    name=str(item.get("name") or f"hosted{idx + 1}"),
                    api_type=str(item.get("api_type") or "openai").lower(),
                    base_url=_clean(str(item.get("base_url") or "")).rstrip("/"),
                    model=_clean(str(item.get("model") or "")),
                    api_key=_clean(env.get(key_env, "")) if key_env else "",
                    timeout_seconds=float(item.get("timeout_seconds") or 120.0),
                    context_length=int(item.get("context_length") or 128_000),
                    capabilities=tuple(str(c) for c in caps),
                    tier=len(s.hosted) + 1,  # numbered after the tiers configured above
                )
            )

        names = [h.name for h in s.hosted]
        if len(names) != len(set(names)):
            warnings.append("hosted provider names are not unique; later duplicates are ignored")
            seen, unique = set(), []
            for h in s.hosted:
                if h.name not in seen:
                    seen.add(h.name)
                    unique.append(h)
            s.hosted = unique

        models = file_data.get("models", {})
        if isinstance(models, dict):
            s.model_overrides = {str(k): v for k, v in models.items() if isinstance(v, dict)}

        s.warnings = warnings
        return s

    # ---------------------------------------------------------------- helpers
    @property
    def configured_hosted(self) -> List[HostedProviderConfig]:
        return [h for h in self.hosted if h.configured] if self.hosted_enabled else []

    def escalation_order(self) -> List[str]:
        """The layers a delegation walks through, as shown to Claude and the user."""
        order = ["local: ollama" if self.ollama_enabled else "local: off (hosted tiers go first)"]
        for h in self.configured_hosted:
            order.append(f"hosted tier {h.tier}: {h.name}" + (f" ({h.model})" if h.model else " (all listed models)"))
        order.append("Claude (handles the task itself when every layer above fails)")
        return order

    def public_view(self) -> Dict[str, Any]:
        """Settings safe to show to Claude or the user: no secrets."""
        return {
            "ollama_enabled": self.ollama_enabled,
            "ollama_base_url": self.ollama_base_url,
            "ollama_num_ctx": self.ollama_num_ctx,
            "ollama_max_num_ctx": self.ollama_max_num_ctx,
            "ollama_preload": self.ollama_preload or "off",
            "hosted_enabled": self.hosted_enabled,
            "hosted_providers": [
                {
                    "tier": h.tier,
                    "name": h.name,
                    "api_type": h.api_type,
                    "base_url": h.base_url,
                    "model": h.model or "(all listed models)",
                    "api_key": "set" if h.api_key else "missing",
                    "ready": h.configured,
                    "missing": h.missing(),
                }
                for h in self.hosted
            ],
            "escalation_order": self.escalation_order(),
            "default_classification": self.default_classification,
            "max_context_chars": self.max_context_chars,
            "hosted_max_context_chars": self.hosted_max_context_chars,
            "min_delegate_chars": self.min_delegate_chars,
            "write_new_files": self.write_new_files,
            "condense_logs_over": self.condense_logs_over,
            "overall_deadline_seconds": self.overall_deadline_seconds,
            "max_attempts": self.max_attempts,
            "catalog_ttl_seconds": self.catalog_ttl_seconds,
            "trace_enabled": self.trace_enabled,
            "config_file": str(self.config_path) if self.config_path else None,
            "state_dir": str(self.state_path),
            "warnings": list(self.warnings),
        }
