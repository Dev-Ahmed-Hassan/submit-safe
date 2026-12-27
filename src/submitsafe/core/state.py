"""Shared LangGraph workflow state for the SubmitSafe Coordinator."""

from __future__ import annotations

from typing import TypedDict

from submitsafe.core.schemas import (
    ApprovalDecision,
    AuditReport,
    PackageOutput,
    RubricSpec,
    RunTrace,
    SandboxRunResult,
)


class SubmitSafeState(TypedDict, total=False):
    run_id: str
    project_path: str
    rubric_path: str
    output_dir: str
    student_id: str
    student_name: str
    skip_sandbox: bool
    max_repair_retries: int
    eval_auto_approve: bool

    # Agent outputs
    rubric: RubricSpec
    rubric_cache_hit: bool
    audit: AuditReport
    sandbox_results: list[SandboxRunResult]
    repair_attempts: int
    approval: ApprovalDecision
    package_output: PackageOutput | None
    trace: RunTrace
    status_log: list[str]
