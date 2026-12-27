"""Workspace Auditor Agent: deterministic checks + Gitleaks + batched LLM reasoning."""

from __future__ import annotations

from pathlib import Path
import subprocess

from pydantic import BaseModel, Field

from submitsafe.core.agents.checks import DEFAULT_AUDIT_CHECKS
from submitsafe.core.interfaces import (
    AuditCheckProtocol,
    FileInspectorProtocol,
    LLMClientProtocol,
    MemoryStoreProtocol,
    SecretScannerProtocol,
)
from submitsafe.core.schemas import (
    AuditFinding,
    AuditReport,
    CheckCategory,
    ProposedEdit,
    RubricSpec,
    SecretMatch,
    Severity,
)


class SecretFilterDecision(BaseModel):
    match_id: str
    is_false_positive: bool
    reason: str


class AuditorLLMResponse(BaseModel):
    secret_decisions: list[SecretFilterDecision] = Field(default_factory=list)
    drafted_readme: str | None = None
    refined_requirements: str | None = None


AUDITOR_SYSTEM_PROMPT = """You are the Workspace Auditor Agent inside SubmitSafe.
You receive:
1. Potential secret matches from Gitleaks (with surrounding code snippets). Decide for each match whether it is a TRUE secret or an obvious FALSE POSITIVE (e.g., dummy placeholder like "YOUR_API_KEY", "test_12345", example docs). When unsure, mark `is_false_positive = false` to stay safe.
2. Optionally, a request to draft a clean, accurate `README.md` tailored to the student's actual files and entry point (include student name/ID if provided).
3. Optionally, a list of detected Python imports to map into valid PyPI package names for `requirements.txt` (e.g., `cv2` -> `opencv-python`, `PIL` -> `Pillow`, `sklearn` -> `scikit-learn`, `yaml` -> `PyYAML`, `bs4` -> `beautifulsoup4`).
"""


def _read_snippet(
    project_dir: Path,
    rel_path: str,
    line_no: int,
    location_type: str = "working_tree",
    commit_sha: str | None = None,
    raw_secret: str = "",
    redacted_secret: str = "***",
    radius: int = 3,
) -> str:
    if location_type == "git_history" and commit_sha:
        try:
            res = subprocess.run(
                ["git", "show", f"{commit_sha}:{rel_path}"],
                cwd=project_dir,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if res.returncode != 0:
                return f"(could not read historical file from commit {commit_sha[:8]})"
            lines = res.stdout.splitlines()
        except (OSError, subprocess.TimeoutExpired):
            return f"(could not read historical file from commit {commit_sha[:8]})"
    else:
        target = project_dir / rel_path
        if not target.is_file():
            return "(file not present in working tree)"
        try:
            lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            return "(unreadable)"

    start = max(0, line_no - 1 - radius)
    end = min(len(lines), line_no + radius)
    formatted = "\n".join(f"{i + 1}: {lines[i]}" for i in range(start, end))

    # Security: NEVER transmit raw plaintext secrets to an external LLM API.
    if raw_secret:
        mask = f"<REDACTED:{redacted_secret},len={len(raw_secret)}>"
        formatted = formatted.replace(raw_secret, mask)
    return formatted


class WorkspaceAuditorAgent:
    """Runs composable checks, Gitleaks, batched LLM false-positive filtering & drafting."""

    def __init__(
        self,
        file_inspector: FileInspectorProtocol,
        secret_scanner: SecretScannerProtocol,
        llm: LLMClientProtocol,
        memory: MemoryStoreProtocol,
        checks: list[AuditCheckProtocol] | None = None,
    ) -> None:
        self.file_inspector = file_inspector
        self.secret_scanner = secret_scanner
        self.llm = llm
        self.memory = memory
        self.checks = list(checks) if checks is not None else list(DEFAULT_AUDIT_CHECKS)

    def run(
        self,
        project_dir: Path,
        rubric: RubricSpec,
        rubric_path: Path | None = None,
    ) -> AuditReport:
        profile = self.memory.get_profile()
        extra_ignores = self.memory.get_ignore_patterns()
        forbidden = list(set(rubric.forbidden_patterns + extra_ignores))

        snapshot = self.file_inspector.inspect(project_dir, forbidden_patterns=forbidden)

        # Exclude a dropped-in rubric PDF from student project files unless required
        if rubric_path:
            try:
                rel_rubric = rubric_path.expanduser().resolve().relative_to(
                    project_dir.expanduser().resolve()
                ).as_posix()
                req_lower = {r.replace("\\", "/").lstrip("./").lower() for r in rubric.required_files}
                if rel_rubric.lower() not in req_lower:
                    snapshot.files = [f for f in snapshot.files if f != rel_rubric]
            except (ValueError, OSError):
                pass

        findings: list[AuditFinding] = []
        proposed_edits: list[ProposedEdit] = []

        # 1. Run all registered composable deterministic checks
        for check in self.checks:
            c_findings, c_edits = check.run(project_dir, snapshot, rubric, profile)
            findings.extend(c_findings)
            proposed_edits.extend(c_edits)

        # 2. Run first-class Gitleaks secret scanner
        secrets = self.secret_scanner.scan(project_dir)

        # 3. Single batched LLM call ONLY if there is judgment/drafting work to do
        has_readme = any(Path(f).name.lower() == "readme.md" for f in snapshot.files)
        needs_readme = not has_readme
        req_edit = next(
            (e for e in proposed_edits if e.edit_id == "edit-create-requirements"), None
        )
        needs_llm = bool(secrets) or needs_readme or (req_edit is not None)

        if needs_llm:
            llm_resp = self._run_batched_llm(
                project_dir=project_dir,
                rubric=rubric,
                profile_name=profile.student_name,
                profile_id=profile.student_id,
                snapshot_files=snapshot.files,
                entry_points=snapshot.detected_entry_points,
                imports=snapshot.detected_python_imports,
                secrets=secrets,
                needs_readme=needs_readme,
                needs_requirements=req_edit is not None,
            )

            decision_map = {d.match_id: d for d in llm_resp.secret_decisions}
            for s in secrets:
                dec = decision_map.get(s.match_id)
                if dec:
                    s.is_false_positive = dec.is_false_positive
                    s.filter_reason = dec.reason

            if needs_readme and llm_resp.drafted_readme:
                proposed_edits.append(
                    ProposedEdit(
                        edit_id="edit-create-readme",
                        action="create",
                        relative_path="README.md",
                        reason="Drafted tailored README.md with run instructions.",
                        content=llm_resp.drafted_readme.strip() + "\n",
                    )
                )

            if req_edit is not None and llm_resp.refined_requirements:
                req_edit.content = llm_resp.refined_requirements.strip() + "\n"

        # 4. Translate verified secrets into AuditFindings
        for s in secrets:
            if s.is_false_positive:
                findings.append(
                    AuditFinding(
                        finding_id=f"sec-{s.match_id}",
                        check_name="secret_scanner",
                        category=CheckCategory.SECRET,
                        severity=Severity.INFO,
                        message=f"Filtered false-positive secret in `{s.file_path}:{s.line_number}` ({s.filter_reason}).",
                        file_path=s.file_path,
                        line_number=s.line_number,
                        passed=True,
                    )
                )
            elif s.location_type == "working_tree":
                findings.append(
                    AuditFinding(
                        finding_id=f"sec-{s.match_id}",
                        check_name="secret_scanner",
                        category=CheckCategory.SECRET,
                        severity=Severity.ERROR,
                        message=f"Hardcoded secret ({s.rule_id}: `{s.redacted_secret}`) in working tree.",
                        file_path=s.file_path,
                        line_number=s.line_number,
                        suggestion="Remove the secret and load it from an environment variable instead.",
                        passed=False,
                    )
                )
            else:
                findings.append(
                    AuditFinding(
                        finding_id=f"sec-{s.match_id}",
                        check_name="secret_scanner",
                        category=CheckCategory.SECRET,
                        severity=Severity.WARNING,
                        message=(
                            f"Secret ({s.rule_id}: `{s.redacted_secret}`) found in Git history "
                            f"(commit {s.commit_sha[:8] if s.commit_sha else 'unknown'}). "
                            "`.git` will be excluded from the submission zip."
                        ),
                        file_path=s.file_path,
                        line_number=s.line_number,
                        passed=False,
                    )
                )

        # 5. Active Memory: annotate recurring mistakes across OTHER past projects & record
        course = rubric.course_name or profile.default_course
        proj_key = str(project_dir.expanduser().resolve())
        past_counts = {
            (m["category"], m["message"]): m["occurrences"]
            for m in self.memory.get_past_mistakes(limit=50, exclude_project_path=proj_key)
        }
        for f in findings:
            if not f.passed and f.severity in (Severity.ERROR, Severity.WARNING):
                prev = past_counts.get((f.category.value, f.check_name), 0)
                if prev >= 2:
                    f.message = f"{f.message} (Recurring mistake — seen in {prev} previous assignments)"
                self.memory.record_mistake(
                    f.category.value, f.check_name, course=course, project_path=proj_key
                )

        return AuditReport(
            snapshot=snapshot,
            findings=findings,
            secrets=secrets,
            proposed_edits=proposed_edits,
        )

    def apply_sandbox_feedback(
        self,
        audit: AuditReport,
        diagnosis: str,
        suggested_packages: list[str],
    ) -> AuditReport:
        """Agent-to-agent repair hook: updates in-memory requirements.txt from Sandbox feedback."""
        clean_pkgs = [p.strip() for p in suggested_packages if p.strip()]
        if not clean_pkgs:
            return audit

        existing_edit = next(
            (e for e in audit.proposed_edits if e.relative_path == "requirements.txt"),
            None,
        )
        if existing_edit and existing_edit.content is not None:
            current_lines = [
                ln.strip() for ln in existing_edit.content.splitlines() if ln.strip()
            ]
            merged = list(dict.fromkeys(current_lines + clean_pkgs))
            existing_edit.content = "\n".join(merged) + "\n"
            existing_edit.reason = (
                f"Updated with sandbox-diagnosed package(s): {', '.join(clean_pkgs)}."
            )
        else:
            audit.proposed_edits.append(
                ProposedEdit(
                    edit_id="edit-repair-requirements",
                    action="create",
                    relative_path="requirements.txt",
                    reason=f"Added missing package(s) diagnosed in Docker sandbox: {', '.join(clean_pkgs)}.",
                    content="\n".join(clean_pkgs) + "\n",
                )
            )

        audit.findings.append(
            AuditFinding(
                finding_id=f"repair-deps-{len(audit.findings) + 1}",
                check_name="sandbox_repair",
                category=CheckCategory.DEPENDENCY,
                severity=Severity.INFO,
                message=f"Auditor updated in-memory requirements.txt from Sandbox diagnosis: {diagnosis}",
                file_path="requirements.txt",
                passed=True,
            )
        )
        return audit

    def _run_batched_llm(
        self,
        project_dir: Path,
        rubric: RubricSpec,
        profile_name: str,
        profile_id: str,
        snapshot_files: list[str],
        entry_points: list[str],
        imports: list[str],
        secrets: list[SecretMatch],
        needs_readme: bool,
        needs_requirements: bool,
    ) -> AuditorLLMResponse:
        parts: list[str] = [
            f"Assignment: {rubric.assignment_title}",
            f"Student: {profile_name or 'N/A'} ({profile_id or 'N/A'})",
            f"Project Files: {', '.join(snapshot_files[:50])}",
            f"Detected Entry Points: {', '.join(entry_points) or 'None'}",
        ]

        if secrets:
            parts.append("\n--- GITLEAKS SECRET MATCHES TO EVALUATE ---")
            for s in secrets:
                snippet = _read_snippet(
                    project_dir,
                    s.file_path,
                    s.line_number,
                    location_type=s.location_type,
                    commit_sha=s.commit_sha,
                    raw_secret=s.secret_fingerprint,
                    redacted_secret=s.redacted_secret,
                )
                parts.append(
                    f"match_id={s.match_id} | rule={s.rule_id} | loc={s.location_type} "
                    f"| file={s.file_path}:{s.line_number} | redacted={s.redacted_secret}\n"
                    f"Snippet:\n{snippet}\n"
                )

        if needs_readme:
            parts.append(
                "\n--- TASK: DRAFT README.md ---\n"
                "Draft a concise, professional README.md explaining what the project does, "
                "dependencies, and how to run it."
            )

        if needs_requirements:
            parts.append(
                "\n--- TASK: REFINE requirements.txt ---\n"
                f"Map these detected Python import names to exact PyPI package names (one per line): {', '.join(imports)}"
            )

        return self.llm.generate_structured(
            system_prompt=AUDITOR_SYSTEM_PROMPT,
            user_prompt="\n".join(parts),
            response_model=AuditorLLMResponse,
        )
