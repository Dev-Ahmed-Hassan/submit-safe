"""Packager and Reporter Agent: applies approved edits to staging copy and builds outputs."""

from __future__ import annotations

from pathlib import Path

from submitsafe.core.interfaces import ArchiveBuilderProtocol
from submitsafe.core.schemas import (
    ApprovalDecision,
    AuditReport,
    PackageOutput,
    RubricSpec,
    RunTrace,
    SandboxRunResult,
)
from submitsafe.core.verdict import compute_verdict


class PackagerReporterAgent:
    """Builds the final compliant .zip and Readiness Report strictly after student approval."""

    def __init__(self, archive_builder: ArchiveBuilderProtocol) -> None:
        self.archive_builder = archive_builder

    def run(
        self,
        project_dir: Path,
        output_dir: Path,
        rubric: RubricSpec,
        audit: AuditReport,
        sandbox_results: list[SandboxRunResult],
        decision: ApprovalDecision,
        trace: RunTrace,
        student_id: str = "",
        student_name: str = "",
    ) -> PackageOutput | None:
        if not decision.release_approved:
            return None

        approved_ids = set(decision.approved_edit_ids)
        verdict = compute_verdict(
            rubric, audit, sandbox_results, approved_edit_ids=approved_ids
        )
        # Hard-Block Policy: refuse to build a compliant zip when Tier 2 blockers remain
        # (including if the student unchecked a required file's auto-draft!)
        if verdict.is_blocked and not decision.force_draft_export:
            return None

        approved_edits = [e for e in audit.proposed_edits if e.edit_id in approved_ids]

        pkg = self.archive_builder.build(
            project_dir=project_dir,
            output_dir=output_dir,
            rubric=rubric,
            audit=audit,
            sandbox_results=sandbox_results,
            approved_edits=approved_edits,
            trace=trace,
            student_id=student_id,
            student_name=student_name,
        )

        # Prefix incomplete draft archives so they are never confused with compliant zips
        if verdict.is_blocked and decision.force_draft_export:
            old_zip = Path(pkg.zip_path)
            if not old_zip.name.startswith("DRAFT_INCOMPLETE_"):
                new_zip = old_zip.with_name(f"DRAFT_INCOMPLETE_{old_zip.name}")
                old_zip.rename(new_zip)
                pkg.zip_path = str(new_zip)

        return pkg
