"""Protocol interfaces for all SubmitSafe components.

Every tool, store, LLM client, and audit check implements a small Protocol here.
This ensures any component can be swapped, extended, or mocked in tests without
modifying agents, the LangGraph coordinator, or the CLI/UI layers.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

from submitsafe.core.schemas import (
    AuditFinding,
    AuditReport,
    PackageOutput,
    PDFDocument,
    ProposedEdit,
    RubricSpec,
    RunTrace,
    SandboxRunResult,
    SecretMatch,
    StudentProfile,
    WorkspaceSnapshot,
)

TModel = TypeVar("TModel", bound=BaseModel)


@runtime_checkable
class PDFReaderProtocol(Protocol):
    def read(self, pdf_path: Path) -> PDFDocument: ...


@runtime_checkable
class FileInspectorProtocol(Protocol):
    def inspect(
        self, project_dir: Path, forbidden_patterns: list[str] | None = None
    ) -> WorkspaceSnapshot: ...


@runtime_checkable
class SecretScannerProtocol(Protocol):
    def scan(self, project_dir: Path) -> list[SecretMatch]: ...


@runtime_checkable
class SandboxRunnerProtocol(Protocol):
    def run(
        self,
        project_dir: Path,
        entry_point: str | None = None,
        test_command: str | None = None,
        extra_files: dict[str, str] | None = None,
        phase: str = "baseline",
        language: str = "python",
    ) -> SandboxRunResult: ...


@runtime_checkable
class ArchiveBuilderProtocol(Protocol):
    def build(
        self,
        project_dir: Path,
        output_dir: Path,
        rubric: RubricSpec,
        audit: AuditReport,
        sandbox_results: list[SandboxRunResult],
        approved_edits: list[ProposedEdit],
        trace: RunTrace,
        student_id: str = "",
        student_name: str = "",
    ) -> PackageOutput: ...


@runtime_checkable
class MemoryStoreProtocol(Protocol):
    def get_profile(self) -> StudentProfile: ...
    def save_profile(self, profile: StudentProfile) -> None: ...
    def get_cached_rubric(self, pdf_sha256: str) -> RubricSpec | None: ...
    def cache_rubric(self, pdf_sha256: str, spec: RubricSpec) -> None: ...
    def record_mistake(
        self, category: str, message: str, course: str = "", project_path: str = ""
    ) -> None: ...
    def get_past_mistakes(
        self, limit: int = 20, exclude_project_path: str = ""
    ) -> list[dict[str, Any]]: ...
    def get_ignore_patterns(self) -> list[str]: ...
    def add_ignore_pattern(self, pattern: str) -> None: ...
    def get_summary(self) -> dict[str, Any]: ...
    def clear_all(self) -> None: ...


@runtime_checkable
class LLMClientProtocol(Protocol):
    @property
    def model_name(self) -> str: ...

    @property
    def call_count(self) -> int: ...

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
    ) -> TModel: ...


@runtime_checkable
class AuditCheckProtocol(Protocol):
    """Composable unit check registered into the Workspace Auditor."""

    name: str

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]: ...
