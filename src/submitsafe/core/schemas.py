"""Typed Pydantic data contracts shared across all SubmitSafe modules.

Every agent, tool, CLI command, and UI endpoint communicates strictly through
these models so any component can be swapped or extended independently.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class Severity(str, Enum):
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class CheckCategory(str, Enum):
    STRUCTURE = "structure"
    NAMING = "naming"
    JUNK = "junk"
    SIZE = "size"
    IDENTIFIER = "identifier"
    SECRET = "secret"
    PATH = "path"
    DEPENDENCY = "dependency"
    DOCUMENTATION = "documentation"
    SANDBOX = "sandbox"
    CONTENT = "content"


# ---------------------------------------------------------------------------
# PDF & Rubric Models
# ---------------------------------------------------------------------------


class PDFPage(BaseModel):
    page_number: int = Field(ge=1)
    text: str


class PDFDocument(BaseModel):
    file_path: str
    sha256: str
    page_count: int = Field(ge=0)
    pages: list[PDFPage] = Field(default_factory=list)

    @property
    def full_text(self) -> str:
        return "\n\n".join(f"--- Page {p.page_number} ---\n{p.text}" for p in self.pages)


class GroundedRule(BaseModel):
    """A single rubric requirement grounded in an exact PDF quote."""

    rule_id: str
    category: CheckCategory
    verification_type: Literal["automated", "manual"] = Field(
        default="automated",
        description=(
            "'automated' for file/naming/size/secret/ID/code checks SubmitSafe can verify; "
            "'manual' for report/content/screenshot checklist items the student must self-verify."
        ),
    )
    description: str
    source_quote: str = Field(
        description="Verbatim excerpt from the rubric PDF justifying this rule."
    )
    page: int = Field(ge=1, description="1-indexed page number in the rubric PDF.")


class RubricSpec(BaseModel):
    """Structured compliance specification extracted from a rubric PDF."""

    assignment_title: str = "Untitled Assignment"
    course_name: str | None = None
    required_files: list[str] = Field(default_factory=list)
    required_directories: list[str] = Field(
        default_factory=list,
        description="Required folder names or relative directory paths, e.g. 'DLInterfaces', 'DL/DB', 'UI'.",
    )
    archive_name_pattern: str | None = Field(
        default=None,
        description="Expected archive naming pattern, e.g. '{student_id}_Lab05.zip' or '{student_id}_{last_name}_A3.zip'.",
    )
    require_top_level_folder: bool = Field(
        default=False,
        description="True if the rubric explicitly requires all files inside the .zip to be nested inside a single top-level directory matching the archive stem.",
    )
    forbidden_patterns: list[str] = Field(
        default_factory=lambda: [
            "__pycache__",
            ".venv",
            "venv",
            "node_modules",
            ".git",
            ".DS_Store",
            "Thumbs.db",
            "*.pyc",
            "*.o",
            "*.exe",
        ]
    )
    max_archive_size_mb: float | None = Field(default=None, gt=0)
    require_student_identifier: bool = False
    primary_language: Literal[
        "python",
        "cpp",
        "c",
        "csharp",
        "java",
        "javascript",
        "typescript",
        "go",
        "rust",
        "other",
        "unknown",
    ] = "unknown"
    entry_point_hint: str | None = Field(
        default=None,
        description="Relative file path of the main entry-point file ONLY (e.g. 'src/main.py'), never a full command with flags.",
    )
    run_command_hint: str | None = Field(
        default=None,
        description="Full CLI run command if the rubric specifies exact flags for primary_language (e.g. 'python src/main.py --input data/sample.csv').",
    )
    test_command_hint: str | None = Field(
        default=None,
        description="Test command matching primary_language (e.g. 'pytest' for Python; null if only another track specifies one).",
    )
    grounded_rules: list[GroundedRule] = Field(default_factory=list)
    rubric_sha256: str | None = None


# ---------------------------------------------------------------------------
# Workspace Audit Models
# ---------------------------------------------------------------------------


class SecretMatch(BaseModel):
    """A potential hardcoded secret discovered by the SecretScanner."""

    match_id: str
    rule_id: str
    description: str
    file_path: str
    line_number: int = Field(ge=0, default=0)
    redacted_secret: str
    location_type: Literal["working_tree", "git_history"] = "working_tree"
    commit_sha: str | None = None
    is_false_positive: bool = False
    filter_reason: str | None = None
    secret_fingerprint: str = Field(
        default="",
        exclude=True,
        description="Internal raw secret value used ONLY locally to mask snippets before LLM calls; excluded from serialization.",
    )


class AuditFinding(BaseModel):
    """A single concrete compliance finding produced by an audit check."""

    finding_id: str
    check_name: str
    category: CheckCategory
    severity: Severity
    message: str
    file_path: str | None = None
    line_number: int | None = None
    suggestion: str | None = None
    passed: bool = False


class ProposedEdit(BaseModel):
    """A non-destructive edit drafted in memory, awaiting student approval."""

    edit_id: str
    action: Literal["create", "update", "exclude"]
    relative_path: str
    reason: str
    content: str | None = None
    approved: bool | None = None


class WorkspaceSnapshot(BaseModel):
    """Deterministic facts collected from the student's project directory."""

    root_path: str
    files: list[str] = Field(default_factory=list)
    directories: list[str] = Field(default_factory=list)
    total_size_bytes: int = 0
    has_git_repo: bool = False
    junk_paths: list[str] = Field(default_factory=list)
    hardcoded_paths: list[dict[str, Any]] = Field(default_factory=list)
    detected_python_imports: list[str] = Field(default_factory=list)
    detected_entry_points: list[str] = Field(default_factory=list)


class AuditReport(BaseModel):
    """Aggregated result of Workspace Auditor checks."""

    snapshot: WorkspaceSnapshot
    findings: list[AuditFinding] = Field(default_factory=list)
    secrets: list[SecretMatch] = Field(default_factory=list)
    proposed_edits: list[ProposedEdit] = Field(default_factory=list)

    @property
    def blocking_errors(self) -> list[AuditFinding]:
        return [f for f in self.findings if not f.passed and f.severity == Severity.ERROR]

    @property
    def active_secrets(self) -> list[SecretMatch]:
        return [
            s
            for s in self.secrets
            if s.location_type == "working_tree" and not s.is_false_positive
        ]


# ---------------------------------------------------------------------------
# Sandbox Execution Models
# ---------------------------------------------------------------------------


class SandboxRunResult(BaseModel):
    """Result of an isolated Docker clean-room build and test run."""

    phase: Literal["baseline", "repaired"] = "baseline"
    status: Literal["passed", "failed", "timeout", "skipped", "error"]
    exit_code: int | None = None
    install_log: str = ""
    run_log: str = ""
    duration_sec: float = 0.0
    command_executed: str = ""
    diagnosis: str | None = None
    suggested_packages: list[str] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Approval, Packaging & Telemetry Models
# ---------------------------------------------------------------------------


class ApprovalDecision(BaseModel):
    """Student's explicit decision at the Approval Gate."""

    approved_edit_ids: list[str] = Field(default_factory=list)
    rejected_edit_ids: list[str] = Field(default_factory=list)
    release_approved: bool = True
    force_draft_export: bool = False


class PackageOutput(BaseModel):
    """Final non-destructive staging output."""

    staging_dir: str
    zip_path: str
    zip_size_bytes: int
    report_markdown_path: str
    trace_json_path: str
    included_files: list[str] = Field(default_factory=list)
    excluded_files: list[str] = Field(default_factory=list)
    applied_edits: list[str] = Field(default_factory=list)


class RunTrace(BaseModel):
    """Structured telemetry logged for reproducibility and paper evaluation."""

    run_id: str
    started_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    completed_at: str | None = None
    project_path: str
    rubric_path: str
    llm_model: str
    llm_calls: int = 0
    rubric_cache_hit: bool = False
    repair_attempts: int = 0
    raw_secrets_found: int = 0
    false_positive_secrets_filtered: int = 0
    total_findings: int = 0
    blocking_errors: int = 0
    baseline_sandbox_status: str = "not_run"
    final_sandbox_status: str = "not_run"
    proposed_edits_count: int = 0
    approved_edits_count: int = 0
    duration_sec: float = 0.0


# ---------------------------------------------------------------------------
# Doctor & Memory Models
# ---------------------------------------------------------------------------


class DoctorCheckResult(BaseModel):
    name: str
    status: Literal["ok", "warning", "error"]
    detail: str
    fix_hint: str | None = None


class DoctorReport(BaseModel):
    os_name: str
    python_version: str
    checks: list[DoctorCheckResult] = Field(default_factory=list)

    @property
    def is_ready(self) -> bool:
        return all(c.status != "error" for c in self.checks)


class StudentProfile(BaseModel):
    student_name: str = ""
    student_id: str = ""
    default_course: str = ""
