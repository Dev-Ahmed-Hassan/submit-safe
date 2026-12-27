"""3-Tier Controlled Autonomy Verdict Engine.

Shared by CLI, Web UI, Packager, and Readiness Report so all surfaces enforce
the exact same Hard-Block vs. Auto-Fixable vs. Advisory policy:
  - Tier 1 (Auto-Fixable): junk exclusion, README.md / requirements.txt drafts, zip naming.
  - Tier 2 (Must Fix Manually — Hard Blockers): unfixable missing deliverables, active secrets,
    hardcoded local paths, unrepairable sandbox failures, archive size exceeded.
  - Tier 3 (Advisory & Manual Self-Check): .git-history warnings, manual rubric checklist items.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from submitsafe.core.schemas import (
    AuditFinding,
    AuditReport,
    CheckCategory,
    GroundedRule,
    ProposedEdit,
    RubricSpec,
    SandboxRunResult,
    Severity,
)


class SubmissionVerdict(BaseModel):
    status: Literal["READY", "NEEDS_APPROVAL", "BLOCKED"]
    headline: str
    must_fix_manually: list[AuditFinding] = Field(default_factory=list)
    auto_fixable_edits: list[ProposedEdit] = Field(default_factory=list)
    advisory_warnings: list[AuditFinding] = Field(default_factory=list)
    manual_rubric_checklist: list[GroundedRule] = Field(default_factory=list)
    passed_checks: list[AuditFinding] = Field(default_factory=list)

    @property
    def is_blocked(self) -> bool:
        return len(self.must_fix_manually) > 0


def compute_verdict(
    rubric: RubricSpec | None,
    audit: AuditReport | None,
    sandbox_results: list[SandboxRunResult] | None = None,
    approved_edit_ids: set[str] | None = None,
) -> SubmissionVerdict:
    must_fix: list[AuditFinding] = []
    warnings: list[AuditFinding] = []
    passed: list[AuditFinding] = []
    edits: list[ProposedEdit] = list(audit.proposed_edits) if audit else []

    # When approved_edit_ids is supplied (at packaging time), only count edits the student
    # actually approved; otherwise unchecking a required file's auto-draft would bypass Hard Block.
    drafted_paths = {
        e.relative_path.lower()
        for e in edits
        if e.action in ("create", "update")
        and e.content is not None
        and (approved_edit_ids is None or e.edit_id in approved_edit_ids)
    }

    if audit:
        for f in audit.findings:
            if f.passed:
                passed.append(f)
                continue

            # If a missing file (like README.md or requirements.txt) has a staged auto-draft,
            # it belongs to Tier 1 (Auto-Fixable), NOT Tier 2 (Must Fix Manually).
            if (
                f.check_name in ("required_files", "documentation", "dependency_manifest")
                and f.file_path
                and f.file_path.lower() in drafted_paths
            ):
                continue

            # Junk files are Tier 1 (auto-excluded via ProposedEdit), not manual blockers
            if f.check_name == "junk_files":
                continue

            if f.severity == Severity.ERROR:
                must_fix.append(f)
            else:
                warnings.append(f)

    # Check final Docker Sandbox result (unrepairable crash or timeout is a Tier 2 Hard Blocker)
    sb_list = sandbox_results or []
    if sb_list:
        final_sb = sb_list[-1]
        if final_sb.status in ("failed", "timeout", "error"):
            must_fix.append(
                AuditFinding(
                    finding_id="sandbox-final-blocker",
                    check_name="sandbox_tester",
                    category=CheckCategory.SANDBOX,
                    severity=Severity.ERROR,
                    message=(
                        f"Clean-room Docker test {final_sb.status.upper()}: "
                        f"{final_sb.diagnosis or final_sb.command_executed}"
                    ),
                    suggestion="Fix the runtime/syntax error in your code and re-run SubmitSafe.",
                    passed=False,
                )
            )

    manual_rules = [
        r for r in (rubric.grounded_rules if rubric else []) if r.verification_type == "manual"
    ]

    if must_fix:
        status: Literal["READY", "NEEDS_APPROVAL", "BLOCKED"] = "BLOCKED"
        headline = (
            f"BLOCKED — {len(must_fix)} issue(s) you must fix manually before submitting."
        )
    elif edits:
        status = "NEEDS_APPROVAL"
        headline = (
            f"ALMOST READY — {len(edits)} auto-fix(es) ready for your approval."
        )
    else:
        status = "READY"
        headline = "READY TO SUBMIT — All automated compliance checks passed."

    return SubmissionVerdict(
        status=status,
        headline=headline,
        must_fix_manually=must_fix,
        auto_fixable_edits=edits,
        advisory_warnings=warnings,
        manual_rubric_checklist=manual_rules,
        passed_checks=passed,
    )
