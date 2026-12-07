"""Context minimisation: build the context text from Claude's excerpts and named files.

The server reads only files Claude names, only inside the workspace root,
never files on the deny list, and never more than the configured size.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Dict, List, Optional

from hybrid_assist.contracts import DelegateRequest, FileSpec
from hybrid_assist.core.condense import condense, looks_like_log
from hybrid_assist.security.policy import WorkspacePolicy

EXT_LANG = {
    ".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "tsx", ".jsx": "jsx",
    ".go": "go", ".rs": "rust", ".java": "java", ".kt": "kotlin", ".rb": "ruby", ".php": "php",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".cs": "csharp", ".sh": "bash", ".yaml": "yaml",
    ".yml": "yaml", ".json": "json", ".toml": "toml", ".md": "markdown", ".sql": "sql",
    ".tf": "hcl", ".html": "html", ".css": "css", ".log": "text",
}


@dataclass
class ContextBundle:
    text: str
    reader: Optional[Callable[[str], Optional[str]]] = None
    files_used: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    restricted_reasons: List[str] = field(default_factory=list)
    full_text: str = ""  # before truncation; `text` is what the models are sent
    source_chars: int = 0  # size of the material as read, before condensing
    condensed: List[str] = field(default_factory=list)  # "path: kept k of n lines"
    truncation_warning: str = ""


def limit_text(bundle: ContextBundle, limit: int) -> None:
    """Cut the context to `limit` chars (from the full text), keeping one truncation warning."""
    full = bundle.full_text or bundle.text
    if bundle.truncation_warning in bundle.warnings:
        bundle.warnings.remove(bundle.truncation_warning)
    bundle.truncation_warning = ""
    if len(full) > limit:
        bundle.truncation_warning = (
            f"context is {len(full)} chars; truncated to {limit}. Pass smaller excerpts (start_line/end_line) for better results."
        )
        bundle.warnings.append(bundle.truncation_warning)
        bundle.text = full[:limit] + "\n[context truncated]"
    else:
        bundle.text = full


def _relative(root: Path, raw: str, base: Path) -> "tuple[Path | None, str]":
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    try:
        resolved = candidate.resolve()
        rel = resolved.relative_to(root.resolve())
    except (OSError, ValueError):
        return None, raw
    return resolved, rel.as_posix()


def _read(spec: FileSpec, root: Path, base: Path, policy: WorkspacePolicy, max_bytes: int, bundle: ContextBundle, condense_over: int = 0) -> str | None:
    if spec.content is not None:
        # Supplied inline by Claude. Path rules still decide the classification.
        rel = spec.path
        if policy.is_denied(rel):
            bundle.restricted_reasons.append(f"inline content for deny-listed path '{rel}' makes the request restricted")
        elif policy.is_restricted_path(rel):
            bundle.restricted_reasons.append(f"'{rel}' matches restricted_paths")
        text = spec.content
    else:
        resolved, rel = _relative(root, spec.path, base)
        if resolved is None:
            bundle.warnings.append(f"skipped '{spec.path}': outside the workspace root {root}")
            return None
        if policy.is_denied(rel):
            bundle.warnings.append(f"skipped '{rel}': on the deny list (secrets/credentials); not read")
            return None
        if not resolved.is_file():
            bundle.warnings.append(f"skipped '{rel}': not a file")
            return None
        if policy.is_restricted_path(rel):
            bundle.restricted_reasons.append(f"'{rel}' matches restricted_paths")
        try:
            with resolved.open("rb") as fh:
                raw = fh.read(max_bytes + 1)
        except OSError as exc:
            bundle.warnings.append(f"skipped '{rel}': {exc.strerror or exc}")
            return None
        if b"\x00" in raw[:8192]:
            bundle.warnings.append(f"skipped '{rel}': binary file")
            return None
        if len(raw) > max_bytes:
            bundle.warnings.append(f"'{rel}' is larger than {max_bytes} bytes; only the start was read")
            raw = raw[:max_bytes]
        text = raw.decode("utf-8", "replace")

    lines = text.splitlines()
    label = rel
    if not (spec.start_line or spec.end_line):
        bundle.source_chars += len(text)
    if condense_over and not (spec.start_line or spec.end_line) and len(text) > condense_over and looks_like_log(text):
        body, kept, total = condense(text)
        bundle.condensed.append(f"{rel}: kept {kept} of {total} lines")
        bundle.files_used.append(rel)
        return f"### File: {rel} (condensed)\n```text\n{body}\n```"
    if spec.start_line or spec.end_line:
        start = (spec.start_line or 1) - 1
        end = spec.end_line or len(lines)
        lines = lines[start:end]
        label = f"{rel} (lines {start + 1}-{min(end, start + len(lines))})"
        numbered = [f"{start + i + 1:>5}| {line}" for i, line in enumerate(lines)]
        body = "\n".join(numbered)
    else:
        body = "\n".join(lines)
    lang = EXT_LANG.get(Path(rel).suffix.lower(), "")
    bundle.files_used.append(rel)
    return f"### File: {label}\n```{lang}\n{body}\n```"


def assemble(req: DelegateRequest, policy: WorkspacePolicy, max_chars: int, max_file_bytes: int, condense_over: int = 0) -> ContextBundle:
    """Relative paths resolve against the caller's directory (`workspace`), falling back to the root."""
    bundle = ContextBundle(text="")
    base = Path(req.workspace).expanduser() if req.workspace and Path(req.workspace).expanduser().is_dir() else policy.root
    parts: List[str] = []
    if req.context.strip():
        parts.append(req.context.strip())
    seen = set()
    for spec in req.files:
        key = (spec.path, spec.start_line, spec.end_line, spec.content is not None)
        if key in seen:
            continue
        seen.add(key)
        block = _read(spec, policy.root, base, policy, max_file_bytes, bundle, condense_over)
        if block:
            parts.append(block)
    bundle.full_text = "\n\n".join(parts)
    limit_text(bundle, policy.max_context_chars or max_chars)
    bundle.reader = make_reader(req, policy, base, max_file_bytes)
    return bundle


def make_reader(req: DelegateRequest, policy: WorkspacePolicy, base: Path, max_bytes: int) -> Callable[[str], Optional[str]]:
    """Read-only file access for validators, under the same rules as context loading."""
    inline: Dict[str, str] = {}
    for spec in req.files:
        if spec.content is not None:
            inline[spec.path] = spec.content
            inline[Path(spec.path).name] = inline.get(Path(spec.path).name, spec.content)

    def read(path: str) -> Optional[str]:
        if path in inline:
            return inline[path]
        for anchor in (base, policy.root):
            resolved, rel = _relative(policy.root, path, anchor)
            if resolved is None or policy.is_denied(rel) or not resolved.is_file():
                continue
            try:
                with resolved.open("rb") as fh:
                    raw = fh.read(max_bytes + 1)
            except OSError:
                continue
            if len(raw) > max_bytes or b"\x00" in raw[:8192]:
                return None
            return raw.decode("utf-8", "replace")
        return None

    return read
