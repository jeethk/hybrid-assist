"""Workspace data policy: who decides the data classification, and what it allows.

Classification sources, combined by taking the STRICTEST:
  1. Workspace policy file  <root>/.hybrid-assist/policy.toml  (classification = ...)
     Without a policy file the global default applies (`internal`).
  2. The request's `classification` field, set by Claude. It can only make the
     result stricter; Claude cannot loosen the workspace policy.
  3. Paths: any file matching `restricted_paths` makes the request restricted.

Hosted inference is allowed only when hosted inference is enabled globally, a
hosted provider is fully configured, and:
  public     -> allowed
  internal   -> allowed only if the workspace policy sets allow_hosted_internal = true
  restricted -> never
"""

from __future__ import annotations

import fnmatch
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import List, Optional, Sequence

LEVELS = {"public": 0, "internal": 1, "restricted": 2}
POLICY_RELATIVE = Path(".hybrid-assist") / "policy.toml"

# Files never read by the server. Paths are matched relative to the workspace root
# against both the full relative path and the file name.
DEFAULT_DENY_PATHS = [
    ".env",
    ".env.*",
    "*.env",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.jks",
    "*.keystore",
    "*.kdbx",
    "id_rsa*",
    "id_ecdsa*",
    "id_ed25519*",
    ".netrc",
    ".npmrc",
    ".pypirc",
    ".git-credentials",
    "*credentials*",
    "*secret*",
    ".git/*",
    ".ssh/*",
    ".aws/*",
    ".gnupg/*",
    ".hybrid-assist/*",
    "*.tfstate",
    "*.tfstate.*",
]


@dataclass
class WorkspacePolicy:
    root: Path
    source: Optional[Path] = None
    classification: str = "internal"
    allow_hosted_internal: bool = False
    hosted_providers: Optional[List[str]] = None  # allowlist of names; None = all configured
    deny_paths: List[str] = field(default_factory=lambda: list(DEFAULT_DENY_PATHS))
    restricted_paths: List[str] = field(default_factory=list)
    redact_secrets: bool = True
    block_on_private_key: bool = True
    max_context_chars: Optional[int] = None
    allow_new_files: Optional[bool] = None  # None = follow the plugin option; false forbids writes here
    errors: List[str] = field(default_factory=list)

    def path_matches(self, rel: str, patterns: Sequence[str]) -> bool:
        posix = PurePosixPath(rel.replace(os.sep, "/"))
        name = posix.name
        text = str(posix)
        parts = posix.parts
        for pattern in patterns:
            pat = pattern.strip().removeprefix("./")
            if not pat:
                continue
            if fnmatch.fnmatch(text, pat) or fnmatch.fnmatch(name, pat):
                return True
            # "dir/*" also matches anything below dir, at any depth.
            if pat.endswith("/*"):
                prefix = pat[:-2]
                if text.startswith(prefix + "/") or any(fnmatch.fnmatch(p, prefix) for p in parts[:-1]):
                    return True
        return False

    def is_denied(self, rel: str) -> bool:
        return self.path_matches(rel, self.deny_paths)

    def is_restricted_path(self, rel: str) -> bool:
        return self.path_matches(rel, self.restricted_paths)


@dataclass
class PolicyDecision:
    classification: str
    hosted_allowed: bool
    allowed_hosted_providers: List[str]
    notes: List[str] = field(default_factory=list)


def find_workspace_root(start: Optional[Path] = None, use_env: bool = True) -> Path:
    env_root = os.environ.get("CLAUDE_PROJECT_DIR") if use_env else None
    base = start if start is not None and not env_root else (Path(env_root) if env_root else Path.cwd())
    base = base.resolve()
    for candidate in (base, *base.parents):
        if (candidate / POLICY_RELATIVE).is_file():
            return candidate
    for candidate in (base, *base.parents):
        if (candidate / ".git").exists():
            return candidate
    return base


def load_policy(root: Path, default_classification: str = "internal") -> WorkspacePolicy:
    policy = WorkspacePolicy(root=root, classification=default_classification)
    path = root / POLICY_RELATIVE
    if not path.is_file():
        return policy
    policy.source = path
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        # A broken policy fails closed: restricted, so nothing leaves the machine.
        policy.classification = "restricted"
        policy.errors.append(f"policy file unreadable, treating workspace as restricted: {exc}")
        return policy

    cls = str(data.get("classification", default_classification)).lower()
    if cls not in LEVELS:
        policy.errors.append(f"unknown classification {cls!r}; treating workspace as restricted")
        cls = "restricted"
    policy.classification = cls
    policy.allow_hosted_internal = data.get("allow_hosted_internal") is True
    if isinstance(data.get("allow_new_files"), bool):
        policy.allow_new_files = data["allow_new_files"]
    providers = data.get("hosted_providers")
    if isinstance(providers, list):
        policy.hosted_providers = [str(p) for p in providers]
    extra_deny = data.get("deny_paths")
    if isinstance(extra_deny, list):
        policy.deny_paths.extend(str(p) for p in extra_deny)
    restricted = data.get("restricted_paths")
    if isinstance(restricted, list):
        policy.restricted_paths = [str(p) for p in restricted]
    if data.get("redact_secrets") is False:
        policy.redact_secrets = False
    if data.get("block_on_private_key") is False:
        policy.block_on_private_key = False
    mcc = data.get("max_context_chars")
    if isinstance(mcc, int) and mcc > 0:
        policy.max_context_chars = mcc
    return policy


def stricter(a: str, b: str) -> str:
    return a if LEVELS[a] >= LEVELS[b] else b


def decide(
    policy: WorkspacePolicy,
    *,
    hosted_enabled: bool,
    configured_hosted: Sequence[str],
    requested_classification: Optional[str],
    restricted_reasons: Sequence[str],
    allow_hosted_request: bool,
) -> PolicyDecision:
    notes: List[str] = list(policy.errors)
    classification = policy.classification
    if policy.source is None:
        notes.append(f"no workspace policy file; classification defaults to '{classification}'")
    if requested_classification:
        new = stricter(classification, requested_classification)
        if new != classification:
            notes.append(f"request tightened classification to '{new}'")
        elif requested_classification != classification:
            notes.append(
                f"request asked for '{requested_classification}' but cannot loosen workspace '{classification}'"
            )
        classification = new
    if restricted_reasons:
        classification = "restricted"
        notes.extend(restricted_reasons)

    allowed = list(configured_hosted)
    if policy.hosted_providers is not None:
        allowed = [p for p in allowed if p in policy.hosted_providers]

    hosted = False
    if not hosted_enabled:
        notes.append("hosted inference is disabled in settings")
    elif not configured_hosted:
        notes.append("no hosted provider is fully configured")
    elif not allowed:
        notes.append("workspace policy allows none of the configured hosted providers")
    elif not allow_hosted_request:
        notes.append("request opted out of hosted inference")
    elif classification == "restricted":
        notes.append("restricted data is never sent to hosted providers")
    elif classification == "internal" and not policy.allow_hosted_internal:
        notes.append("internal data stays local (set allow_hosted_internal = true in the workspace policy to change)")
    else:
        hosted = True
    return PolicyDecision(
        classification=classification,
        hosted_allowed=hosted,
        allowed_hosted_providers=allowed if hosted else [],
        notes=notes,
    )


POLICY_TEMPLATE = """\
# Hybrid Assist workspace policy. Applies to this directory tree.
# Docs: see "Data policy" in the Hybrid Assist README.

# public     - may be sent to hosted providers (when hosted inference is enabled)
# internal   - stays local unless allow_hosted_internal = true
# restricted - never leaves this machine
classification = "internal"

# Allow internal-classified context to escalate to hosted providers.
allow_hosted_internal = false

# Optional allowlist of hosted provider names. Omit to allow all configured ones.
# hosted_providers = ["default"]

# Files the server will never read (added to the built-in list: .env, keys, credentials, ...).
deny_paths = []

# Files that may be read but make the whole request restricted (local only).
restricted_paths = []

# Redact detected secrets before any hosted request. Keep this on.
redact_secrets = true

# Block hosted requests that contain a private key block, even after redaction.
block_on_private_key = true
"""
