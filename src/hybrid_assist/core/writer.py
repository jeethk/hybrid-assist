"""Write a validated proposal to a NEW file, so Claude reviews it instead of re-typing it.

Output tokens cost about five times input tokens, and a generated test file or module is
mostly output. Rules, all enforced here:
  - only new files: an existing path (file, directory or link) is never touched;
  - only inside the workspace root, never through a symlinked directory that leaves it;
  - never in .git, .hybrid-assist, deny-listed (secret) or restricted paths;
  - only code, text or json proposals from generation tasks that passed the quality gate;
  - at most MAX_WRITE_BYTES.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Tuple

from hybrid_assist.evaluation.validators import code_blocks
from hybrid_assist.security.policy import WorkspacePolicy

WRITABLE_TASKS = frozenset({"code_generation", "test_generation", "documentation"})
WRITABLE_KINDS = frozenset({"code", "text", "json"})
MAX_WRITE_BYTES = 200_000
PROTECTED_DIRS = frozenset({".git", ".hybrid-assist"})


def file_content(kind: str, content: str) -> str:
    """The file body: the first fenced block for code/json, else the text as given."""
    body = content
    if kind in ("code", "json"):
        body = code_blocks(content)[0][1]
    return body if body.endswith("\n") else body + "\n"


def resolve_new_path(policy: WorkspacePolicy, base: Path, raw: str) -> Tuple[Path | None, str, str]:
    """Return (absolute path, relative posix path, error)."""
    raw = (raw or "").strip()
    if not raw:
        return None, "", "no path given"
    root = policy.root.resolve()
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = base / candidate
    # Resolve the parent (it may be a symlink); the file itself must not exist yet.
    parent, name = candidate.parent, candidate.name
    if name in ("", ".", ".."):
        return None, "", f"'{raw}' is not a file name"
    existing = parent
    missing = []
    while not existing.exists() and existing != existing.parent:
        missing.append(existing.name)
        existing = existing.parent
    try:
        real_parent = existing.resolve(strict=True).joinpath(*reversed(missing))
        rel = real_parent.joinpath(name).relative_to(root)
    except (OSError, ValueError):
        return None, "", f"'{raw}' is outside the workspace root {root}"
    rel_posix = PurePosixPath(rel.as_posix())
    if any(p in PROTECTED_DIRS or p == ".." for p in rel_posix.parts):
        return None, "", f"'{rel_posix}' is inside a protected directory"
    if policy.is_denied(str(rel_posix)):
        return None, "", f"'{rel_posix}' is on the deny list (secrets/credentials)"
    if policy.is_restricted_path(str(rel_posix)):
        return None, "", f"'{rel_posix}' matches restricted_paths"
    target = root / rel
    if os.path.lexists(target):
        return None, "", f"'{rel_posix}' already exists; only new files are written"
    return target, str(rel_posix), ""


def write_new_file(policy: WorkspacePolicy, base: Path, raw: str, body: str) -> Tuple[str, str]:
    """Create the file. Returns (relative path written, error)."""
    data = body.encode("utf-8")
    if len(data) > MAX_WRITE_BYTES:
        return "", f"content is {len(data)} bytes, over the {MAX_WRITE_BYTES}-byte limit"
    target, rel, err = resolve_new_path(policy, base, raw)
    if err:
        return "", err
    root = policy.root.resolve()
    # Create missing directories one by one, refusing anything that appears as a link meanwhile.
    d = root
    for part in Path(rel).parent.parts:
        d = d / part
        if os.path.islink(d):
            return "", f"'{rel}': {part} is a symlink"
        if not d.exists():
            d.mkdir()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(target, flags, 0o644)
    except FileExistsError:
        return "", f"'{rel}' already exists; only new files are written"
    except OSError as exc:
        return "", f"could not create '{rel}': {exc.strerror or exc}"
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return rel, ""
