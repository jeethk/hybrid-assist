"""Quality gate for model output. Concrete, checkable rules only.

Gate checks (any error fails the gate and can trigger escalation):
  - output parses as JSON and matches the output schema
  - status is not `cannot_complete` (the model's own structured signal)
  - summary is present; proposal content is present where the task needs it
  - python code compiles (`compile()`, nothing is executed)
  - json proposals parse
  - unified diffs are well formed and every hunk's context/removed lines
    exist in the target file in order (checked in memory; nothing is applied)
  - generated tests contain at least one test
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple

from hybrid_assist.contracts import ModelOutput, ValidationResult

FENCE = re.compile(r"```[ \t]*([A-Za-z0-9_+\-.]*)[^\n]*\n(.*?)```", re.S)
DIFF_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@", re.M)
FINDINGS_ONLY_TASKS = {"code_review", "log_analysis", "debugging", "summarization"}


def extract_json(text: str) -> Optional[Dict[str, Any]]:
    """Parse a JSON object from model text: plain, fenced, or embedded in prose."""
    text = text.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else None
    except json.JSONDecodeError:
        pass
    for match in FENCE.finditer(text):
        try:
            data = json.loads(match.group(2))
            if isinstance(data, dict):
                return data
        except json.JSONDecodeError:
            continue
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    try:
                        data = json.loads(text[start : i + 1])
                        if isinstance(data, dict):
                            return data
                    except json.JSONDecodeError:
                        pass
                    break
        start = text.find("{", start + 1)
    return None


def parse_output(text: str) -> Tuple[Optional[ModelOutput], List[str]]:
    data = extract_json(text)
    if data is None:
        return None, ["output is not a JSON object"]
    return ModelOutput.from_dict(data)


def code_blocks(content: str) -> List[Tuple[str, str]]:
    blocks = [(m.group(1).lower(), m.group(2)) for m in FENCE.finditer(content)]
    return blocks or [("", content)]


def _is_python(language: str, request_language: str) -> bool:
    lang = (language or request_language or "").lower()
    return lang in ("python", "py", "python3")


def check_python(content: str) -> List[str]:
    errors = []
    for lang, code in code_blocks(content):
        if lang and lang not in ("python", "py", "python3"):
            continue
        try:
            compile(code, "<proposal>", "exec", dont_inherit=True)
        except SyntaxError as exc:
            errors.append(f"python does not compile: line {exc.lineno}: {exc.msg}")
        except ValueError as exc:  # e.g. null bytes
            errors.append(f"python does not compile: {exc}")
    return errors


def extract_diff(content: str) -> str:
    for lang, code in code_blocks(content):
        if re.search(r"^--- ", code, re.M) and re.search(r"^\+\+\+ ", code, re.M):
            return code if code.endswith("\n") else code + "\n"
    return content if content.endswith("\n") else content + "\n"


DIFF_FILE = re.compile(r"^--- (?P<old>[^\t\n]+).*\n\+\+\+ (?P<new>[^\t\n]+)", re.M)
HUNK_HEAD = re.compile(r"^@@ -(\d+)(?:,\d+)? \+\d+(?:,\d+)? @@")


def _strip_prefix(path: str) -> str:
    path = path.strip()
    return path[2:] if path[:2] in ("a/", "b/") else path


def parse_diff(diff: str) -> List[Dict[str, Any]]:
    """Split a unified diff into files and hunks (old-side lines only matter here)."""
    files: List[Dict[str, Any]] = []
    current: Optional[Dict[str, Any]] = None
    hunk: Optional[List[str]] = None
    lines = diff.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            current = {
                "old": _strip_prefix(line[4:].split("\t")[0]),
                "new": _strip_prefix(lines[i + 1][4:].split("\t")[0]),
                "hunks": [],
            }
            files.append(current)
            hunk = None
            i += 2
            continue
        m = HUNK_HEAD.match(line)
        if m and current is not None:
            hunk = []
            current["hunks"].append({"start": int(m.group(1)), "lines": hunk})
        elif hunk is not None and (line[:1] in (" ", "-", "+") or line == ""):
            hunk.append(line)
        elif hunk is not None and line.startswith("\\"):
            pass  # "\ No newline at end of file"
        i += 1
    return files


def _find(haystack: List[str], needle: List[str]) -> bool:
    if not needle:
        return True
    n = len(needle)
    first = needle[0]
    for idx in range(len(haystack) - n + 1):
        if haystack[idx] == first and haystack[idx : idx + n] == needle:
            return True
    return False


def check_diff(content: str, reader: Optional[Callable[[str], Optional[str]]] = None) -> Tuple[List[str], List[str], List[str]]:
    """Structure check, then (when the file is readable) check each hunk's
    context and removed lines appear in the file in order. Nothing is applied."""
    errors: List[str] = []
    warnings: List[str] = []
    checks: List[str] = []
    diff = extract_diff(content)
    files = parse_diff(diff)
    if not files:
        return ["diff has no ---/+++ file headers"], warnings, checks
    if not any(f["hunks"] for f in files):
        return ["diff has no @@ hunk headers"], warnings, checks
    checks.append("diff structure")
    verified = 0
    for f in files:
        if f["old"] == "/dev/null":
            continue  # new file
        text = None
        if reader is not None:
            text = reader(f["old"])
            if text is None and f["new"] != "/dev/null":
                text = reader(f["new"])
        if text is None:
            warnings.append(f"diff for '{f['old']}' not checked against the file (not available)")
            continue
        file_lines = [l.rstrip() for l in text.splitlines()]
        for n, h in enumerate(f["hunks"], 1):
            old = [(l[1:] if l else "").rstrip() for l in h["lines"] if l[:1] in (" ", "-") or l == ""]
            while old and old[-1] == "" and h["lines"] and h["lines"][-1] == "":
                old.pop()  # trailing blank line from fence stripping
            if not _find(file_lines, old):
                errors.append(
                    f"diff hunk {n} for '{f['old']}' does not match the file: its context/removed lines are not in the file in that order"
                )
        verified += 1
    if verified and not errors:
        checks.append("diff matches files")
    return errors, warnings, checks


LINE_PREFIX = re.compile(r"^\s*(?:line\s*)?\d+\s*[|:]\s?", re.I | re.M)
QUOTE_SPLIT = re.compile(r"\.\.\.|\u2026|\s\|\s|\n|; |\" and \"")
MIN_QUOTE = 12


def _norm(text: str) -> str:
    text = LINE_PREFIX.sub("", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def check_evidence(findings, source: str) -> Tuple[int, int, List[str]]:
    """Count findings whose evidence quotes the material.

    Evidence counts as found when at least one fragment of it (split at ellipses or line breaks,
    stripped of line numbers and quotes) of MIN_QUOTE+ chars occurs in the source. Findings whose
    evidence has no such fragment (e.g. "see line 40") are not counted either way.
    """
    hay = _norm(source)
    found, quoted, missing = 0, 0, []
    for f in findings:
        frags = [_norm(x).strip(" \"'`.,") for x in QUOTE_SPLIT.split(f.evidence or "")]
        frags = [x for x in frags if len(x) >= MIN_QUOTE]
        if not frags:
            continue
        quoted += 1
        if any(x in hay for x in frags):
            found += 1
        else:
            missing.append(f.title or f.detail[:60])
    return found, quoted, missing


def locate_evidence(findings, files: Dict[str, str]) -> Tuple[int, int]:
    """Set `verified_at` ("path:line") on each finding whose evidence occurs verbatim in a file.

    Returns (located, quoted). Matching ignores case, whitespace runs and line-number prefixes,
    like check_evidence, and needs a fragment of MIN_QUOTE+ chars inside one line.
    """
    index = {path: [_norm(line) for line in text.splitlines()] for path, text in files.items()}
    located = quoted = 0
    for f in findings:
        frags = [_norm(x).strip(" \"'`.,") for x in QUOTE_SPLIT.split(f.evidence or "")]
        frags = [x for x in frags if len(x) >= MIN_QUOTE]
        if not frags:
            continue
        quoted += 1
        hit = ""
        for frag in sorted(frags, key=len, reverse=True):
            for path, lines in index.items():
                n = next((i for i, line in enumerate(lines, 1) if frag in line), 0)
                if n:
                    hit = f"{path}:{n}"
                    break
            if hit:
                break
        f.verified_at = hit
        located += bool(hit)
    return located, quoted


def validate(
    output: Optional[ModelOutput],
    schema_errors: List[str],
    task_type: str,
    request_language: str = "",
    reader: Optional[Callable[[str], Optional[str]]] = None,
    source: str = "",
) -> ValidationResult:
    if output is None:
        return ValidationResult(passed=False, errors=schema_errors or ["no output"])
    errors: List[str] = list(schema_errors)
    warnings: List[str] = []
    checks: List[str] = ["json schema"]

    if output.status == "cannot_complete":
        errors.append("model reported cannot_complete")
    if not output.summary:
        errors.append("summary is empty")

    prop = output.proposal
    content = prop.content.strip()
    if not content and task_type not in FINDINGS_ONLY_TASKS:
        errors.append("proposal content is empty")
    if not content and task_type in FINDINGS_ONLY_TASKS and not output.findings:
        errors.append("no findings and no proposal content")

    if content and prop.kind == "diff" and not (re.search(r"^--- ", content, re.M) and re.search(r"^\+\+\+ ", content, re.M)):
        # Mislabelled: code presented as a diff. Judge it as code instead of discarding the answer.
        prop.kind = "code"
        warnings.append("proposal was labelled diff but has no diff headers; treated as code")
    if content:
        if prop.kind == "code" and _is_python(prop.language, request_language):
            errs = check_python(content)
            errors.extend(errs)
            if not errs:
                checks.append("python compiles")
        elif prop.kind == "json":
            try:
                json.loads(code_blocks(content)[0][1])
                checks.append("json parses")
            except json.JSONDecodeError as exc:
                errors.append(f"json proposal does not parse: {exc.msg}")
        elif prop.kind == "diff":
            e, w, c = check_diff(content, reader)
            errors.extend(e)
            warnings.extend(w)
            checks.extend(c)
        elif prop.kind == "commands":
            warnings.append("proposal contains commands: review each one before running it")
        elif prop.kind == "plan" and len([l for l in content.splitlines() if l.strip()]) < 2:
            warnings.append("plan has fewer than two lines")

    if task_type == "test_generation" and content:
        if _is_python(prop.language, request_language) and not re.search(r"\bdef test_|\bclass Test", content):
            errors.append("no test functions found (expected def test_* or class Test*)")

    if source and output.findings:
        found, quoted, missing = check_evidence(output.findings, source)
        if quoted:
            checks.append(f"evidence quotes found in the material: {found}/{quoted}")
        if missing:
            warnings.append("evidence not found in the material for: " + "; ".join(missing[:5]))

    for f in output.findings:
        if not f.title and not f.detail:
            warnings.append("a finding has no title or detail")
            break

    return ValidationResult(passed=not errors, errors=errors, warnings=warnings, checks=checks)
