"""Versioned request/response contracts (contract version 2.0).

Plain dataclasses with explicit validation keep the runtime dependency-free.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from hybrid_assist import CONTRACT_VERSION


TASK_TYPES = (
    "code_generation",
    "code_review",
    "debugging",
    "test_generation",
    "refactoring",
    "planning",
    "documentation",
    "log_analysis",
    "summarization",
    "extraction",
    "general",
)
STRATEGIES = ("auto", "direct", "sequential", "independent", "local_only")
PROPOSAL_KINDS = ("code", "diff", "plan", "commands", "text", "json")
SEVERITIES = ("info", "low", "medium", "high", "critical")
OUTPUT_STATUSES = ("completed", "cannot_complete")

# JSON schema every model is asked to fill. Ollama enforces it with `format`;
# hosted providers get it in the prompt and the validator checks it.
OUTPUT_JSON_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": list(OUTPUT_STATUSES)},
        "summary": {"type": "string"},
        "proposal": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": list(PROPOSAL_KINDS)},
                "language": {"type": "string"},
                "content": {"type": "string"},
            },
            "required": ["kind", "language", "content"],
        },
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "detail": {"type": "string"},
                    "severity": {"type": "string", "enum": list(SEVERITIES)},
                    "evidence": {"type": "string"},
                },
                "required": ["title", "detail", "severity"],
            },
        },
        "unresolved": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "number"},
    },
    "required": ["status", "summary", "proposal", "findings", "unresolved", "confidence"],
}


class ContractError(ValueError):
    """Invalid tool arguments."""


def _as_str(args: Dict[str, Any], key: str, default: str = "", required: bool = False) -> str:
    value = args.get(key, default)
    if value is None:
        value = default
    if not isinstance(value, str):
        raise ContractError(f"'{key}' must be a string")
    if required and not value.strip():
        raise ContractError(f"'{key}' is required")
    return value


@dataclass
class FileSpec:
    path: str
    start_line: Optional[int] = None
    end_line: Optional[int] = None
    content: Optional[str] = None  # supplied inline by Claude instead of read from disk

    @classmethod
    def parse(cls, item: Any) -> "FileSpec":
        if isinstance(item, str):
            if not item.strip():
                raise ContractError("file path must not be empty")
            return cls(path=item.strip())
        if not isinstance(item, dict):
            raise ContractError("each entry in 'files' must be a path string or an object")
        path = item.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ContractError("file entry needs a non-empty 'path'")
        start, end = item.get("start_line"), item.get("end_line")
        for name, val in (("start_line", start), ("end_line", end)):
            if val is not None and (not isinstance(val, int) or isinstance(val, bool) or val < 1):
                raise ContractError(f"'{name}' must be a positive integer")
        if start and end and end < start:
            raise ContractError("'end_line' must be >= 'start_line'")
        content = item.get("content")
        if content is not None and not isinstance(content, str):
            raise ContractError("'content' must be a string")
        return cls(path=path.strip(), start_line=start, end_line=end, content=content)


@dataclass
class DelegateRequest:
    task: str
    task_type: str = "general"
    strategy: str = "auto"
    context: str = ""
    files: List[FileSpec] = field(default_factory=list)
    classification: Optional[str] = None
    models: List[str] = field(default_factory=list)
    allow_hosted: bool = True
    language: str = ""
    max_models: int = 2
    draft: str = ""  # material to review (hybrid_review)
    details: bool = False
    workspace: str = ""  # Claude's project directory; anchors file paths and the policy lookup
    write_to: str = ""  # write the validated proposal to this NEW file (opt-in; see core/writer.py)

    @classmethod
    def from_args(cls, args: Dict[str, Any]) -> "DelegateRequest":
        if not isinstance(args, dict):
            raise ContractError("arguments must be an object")
        task = _as_str(args, "task", required=True)
        task_type = _as_str(args, "task_type", "general") or "general"
        if task_type not in TASK_TYPES:
            raise ContractError(f"'task_type' must be one of {', '.join(TASK_TYPES)}")
        strategy = _as_str(args, "strategy", "auto") or "auto"
        if strategy == "parallel":
            strategy = "independent"
        if strategy not in STRATEGIES:
            raise ContractError(f"'strategy' must be one of {', '.join(STRATEGIES)}")
        classification = args.get("classification")
        if classification is not None:
            if classification not in ("public", "internal", "restricted"):
                raise ContractError("'classification' must be public, internal or restricted")
        files_raw = args.get("files") or []
        if not isinstance(files_raw, list):
            raise ContractError("'files' must be a list")
        models = args.get("models") or []
        if not isinstance(models, list) or not all(isinstance(m, str) for m in models):
            raise ContractError("'models' must be a list of model ids")
        allow_hosted = args.get("allow_hosted", True)
        if not isinstance(allow_hosted, bool):
            raise ContractError("'allow_hosted' must be a boolean")
        max_models = args.get("max_models", 2)
        if not isinstance(max_models, int) or isinstance(max_models, bool) or not 1 <= max_models <= 4:
            raise ContractError("'max_models' must be an integer from 1 to 4")
        details = args.get("details", False)
        return cls(
            task=task.strip(),
            task_type=task_type,
            strategy=strategy,
            context=_as_str(args, "context"),
            files=[FileSpec.parse(f) for f in files_raw],
            classification=classification,
            models=[m.strip() for m in models if m.strip()],
            allow_hosted=allow_hosted,
            language=_as_str(args, "language"),
            max_models=max_models,
            draft=_as_str(args, "draft"),
            details=bool(details),
            workspace=_as_str(args, "workspace"),
            write_to=_as_str(args, "write_to"),
        )


@dataclass
class Proposal:
    kind: str
    language: str
    content: str


@dataclass
class Finding:
    title: str
    detail: str
    severity: str = "info"
    evidence: str = ""
    verified_at: str = ""  # "path:line" where Hybrid Assist found the evidence verbatim; set by the server


@dataclass
class ModelOutput:
    status: str
    summary: str
    proposal: Proposal
    findings: List[Finding]
    unresolved: List[str]
    confidence: float

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "tuple[Optional[ModelOutput], List[str]]":
        """Build from parsed JSON. Returns (output, schema_errors)."""
        errors: List[str] = []
        if not isinstance(data, dict):
            return None, ["output is not a JSON object"]

        status = data.get("status", "completed")
        if status not in OUTPUT_STATUSES:
            errors.append(f"status {status!r} is not one of {OUTPUT_STATUSES}")
            status = "completed"

        summary = data.get("summary")
        if not isinstance(summary, str):
            errors.append("summary missing or not a string")
            summary = ""

        prop = data.get("proposal")
        if not isinstance(prop, dict):
            errors.append("proposal missing or not an object")
            prop = {}
        kind = prop.get("kind", "text")
        if kind not in PROPOSAL_KINDS:
            errors.append(f"proposal.kind {kind!r} is not one of {PROPOSAL_KINDS}")
            kind = "text"
        content = prop.get("content", "")
        if not isinstance(content, str):
            # Some models return structured content for json/plan proposals.
            import json as _json

            content = _json.dumps(content, indent=2) if content is not None else ""
        language = prop.get("language", "")
        language = language if isinstance(language, str) else ""

        findings: List[Finding] = []
        raw_findings = data.get("findings", [])
        if not isinstance(raw_findings, list):
            errors.append("findings is not a list")
            raw_findings = []
        for item in raw_findings:
            if not isinstance(item, dict):
                continue
            sev = item.get("severity", "info")
            findings.append(
                Finding(
                    title=str(item.get("title", "")).strip(),
                    detail=str(item.get("detail", "")).strip(),
                    severity=sev if sev in SEVERITIES else "info",
                    evidence=str(item.get("evidence", "") or "").strip(),
                )
            )

        unresolved = data.get("unresolved", [])
        if not isinstance(unresolved, list):
            unresolved = [str(unresolved)]
        unresolved = [str(u) for u in unresolved if str(u).strip()]

        confidence = data.get("confidence", 0.5)
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            errors.append("confidence is not a number")
            confidence = 0.5
        confidence = min(1.0, max(0.0, confidence))

        return (
            cls(
                status=status,
                summary=summary.strip(),
                proposal=Proposal(kind=kind, language=language.strip(), content=content),
                findings=findings,
                unresolved=unresolved,
                confidence=confidence,
            ),
            errors,
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ValidationResult:
    passed: bool
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    checks: List[str] = field(default_factory=list)


@dataclass
class Attempt:
    model_id: str
    location: str  # local | hosted
    role: str  # primary | escalation | reviewer | independent
    status: str  # ok | rejected | failed | skipped
    duration_ms: int = 0
    load_ms: int = 0
    error: str = ""
    error_kind: str = ""
    validation: Optional[ValidationResult] = None
    output: Optional[ModelOutput] = None
    redactions: Dict[str, int] = field(default_factory=dict)
    prompt_tokens: Optional[int] = None  # tokens the delegated model read (as its provider reports)
    output_tokens: Optional[int] = None  # tokens it wrote

    def trace_view(self) -> Dict[str, Any]:
        return {
            "model": self.model_id,
            "location": self.location,
            "role": self.role,
            "status": self.status,
            "duration_ms": self.duration_ms,
            "load_ms": self.load_ms,
            "prompt_tokens": self.prompt_tokens,
            "output_tokens": self.output_tokens,
            "error_kind": self.error_kind,
            "validation_passed": self.validation.passed if self.validation else None,
            "validation_errors": len(self.validation.errors) if self.validation else 0,
            "redactions": dict(self.redactions),
        }


@dataclass
class DelegateResponse:
    status: str  # completed | partial | failed | no_delegation
    trace_id: str
    task_type: str
    strategy: str
    classification: str
    hosted_allowed: bool
    selected_models: List[str] = field(default_factory=list)
    escalated: bool = False
    escalation_reason: str = ""
    result: Optional[ModelOutput] = None
    result_model: str = ""
    results: Dict[str, ModelOutput] = field(default_factory=dict)
    comparison: Optional[Dict[str, Any]] = None
    attempts: List[Attempt] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    policy_notes: List[str] = field(default_factory=list)
    checks: List[str] = field(default_factory=list)  # gate checks the returned result passed
    material_chars: int = 0  # material the models were sent
    material_complete: bool = True  # False when it was cut to fit
    material_total_chars: int = 0  # before cutting
    evidence_quoted: int = 0  # findings whose evidence quotes the material
    evidence_located: int = 0  # ... of which found verbatim in a file (Finding.verified_at)
    condensed: List[str] = field(default_factory=list)  # logs condensed before sending: "path: kept k of n lines"
    parts: int = 0  # >0 when the material was summarised in this many parts (local model, too big for one call)
    written: str = ""  # workspace-relative path of the new file the proposal was written to
    total_ms: int = 0
    contract_version: str = CONTRACT_VERSION
    execution_mode: str = "proposal_only"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)
