"""Non-destructive staging, POSIX-normalized .zip builder, and Readiness Report generator."""

from __future__ import annotations

import fnmatch
import re
import shutil
import zipfile
from pathlib import Path

from submitsafe.core.schemas import (
    AuditReport,
    PackageOutput,
    ProposedEdit,
    RubricSpec,
    RunTrace,
    SandboxRunResult,
)


def _matches_path_or_dir(rel_posix: str, target_paths: set[str]) -> bool:
    for p in target_paths:
        if rel_posix == p or rel_posix.startswith(p + "/"):
            return True
    return False


def _is_forbidden(rel_posix: str, patterns: list[str]) -> bool:
    parts = Path(rel_posix).parts
    for pat in patterns:
        if fnmatch.fnmatch(rel_posix, pat):
            return True
        if any(fnmatch.fnmatch(part, pat) for part in parts):
            return True
    return False


def _resolve_zip_filename(
    rubric: RubricSpec,
    project_dir: Path,
    student_id: str,
    student_name: str = "",
) -> str:
    clean_name = re.sub(r"[^A-Za-z0-9._-]+", "_", student_name.strip()).strip("_")
    parts = [p for p in student_name.strip().split() if p]
    last_name = re.sub(r"[^A-Za-z0-9._-]+", "", parts[-1]) if parts else clean_name

    if rubric.archive_name_pattern:
        name = rubric.archive_name_pattern.strip()
        if "{student_id}" in name and student_id:
            name = name.replace("{student_id}", student_id.strip())
        if "{last_name}" in name and last_name:
            name = name.replace("{last_name}", last_name)
        if "{student_name}" in name and clean_name:
            name = name.replace("{student_name}", clean_name)
        # Only use pattern directly if no unresolved placeholders or regex metacharacters remain
        if not any(ch in name for ch in "^$[]()*+?\\|{}"):
            if not name.lower().endswith(".zip"):
                name += ".zip"
            return name

    safe_proj = re.sub(r"[^A-Za-z0-9._-]+", "_", project_dir.name).strip("_") or "submission"
    if student_id:
        safe_id = re.sub(r"[^A-Za-z0-9._-]+", "_", student_id).strip("_")
        return f"{safe_id}_{safe_proj}.zip"
    return f"{safe_proj}_compliant.zip"


class StagingArchiveBuilder:
    """Implements ArchiveBuilderProtocol without ever modifying the source project."""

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
    ) -> PackageOutput:
        src_root = project_dir.expanduser().resolve()
        out_root = output_dir.expanduser().resolve()
        staging_dir = out_root / "staging"

        if staging_dir.exists():
            shutil.rmtree(staging_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        staging_dir.mkdir(parents=True, exist_ok=True)

        forbidden = list(set(rubric.forbidden_patterns + [".git"]))
        approved_excludes: set[str] = set()
        rejected_excludes: set[str] = set()
        applied_edits: list[str] = []

        # Auto-exclude the input rubric PDF if the student dropped it inside project_dir
        # (unless the rubric itself explicitly requires submitting that filename).
        if trace.rubric_path:
            try:
                rubric_rel = Path(trace.rubric_path).resolve().relative_to(src_root).as_posix()
                req_lower = {r.replace("\\", "/").lstrip("./").lower() for r in rubric.required_files}
                if rubric_rel.lower() not in req_lower:
                    approved_excludes.add(rubric_rel)
            except (ValueError, OSError):
                pass

        approved_edit_ids = {e.edit_id for e in approved_edits}
        for edit in approved_edits:
            if edit.action == "exclude":
                approved_excludes.add(edit.relative_path.replace("\\", "/").strip("/"))

        # Track any exclude edits from the audit that the student explicitly UNCHECKED / rejected
        # so we honor their choice and keep those files instead of silently stripping them anyway.
        for edit in audit.proposed_edits:
            if edit.action == "exclude" and edit.edit_id not in approved_edit_ids:
                rejected_excludes.add(edit.relative_path.replace("\\", "/").strip("/"))

        included_files: list[str] = []
        excluded_files: list[str] = []

        # 1. Copy files from original project into staging copy, honoring student's exclude choices
        for path in sorted(src_root.rglob("*")):
            rel_posix = path.relative_to(src_root).as_posix()
            if path.is_dir():
                continue
            if _matches_path_or_dir(rel_posix, approved_excludes):
                excluded_files.append(rel_posix)
                continue
            if not _matches_path_or_dir(rel_posix, rejected_excludes) and _is_forbidden(
                rel_posix, forbidden
            ):
                excluded_files.append(rel_posix)
                continue
            dest = staging_dir / rel_posix
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            included_files.append(rel_posix)

        # 2. Apply approved create / update edits strictly inside staging_dir
        for edit in approved_edits:
            rel_posix = edit.relative_path.replace("\\", "/")
            if edit.action in ("create", "update") and edit.content is not None:
                target = (staging_dir / rel_posix).resolve()
                if staging_dir.resolve() not in target.parents and target != staging_dir.resolve():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(edit.content, encoding="utf-8")
                if rel_posix not in included_files:
                    included_files.append(rel_posix)
                applied_edits.append(f"{edit.action}: {rel_posix}")
            elif edit.action == "exclude":
                applied_edits.append(f"exclude: {rel_posix}")

        included_files.sort()
        excluded_files.sort()

        # 3. Build POSIX-normalized .zip archive (with optional top-level stem folder)
        zip_filename = _resolve_zip_filename(rubric, src_root, student_id, student_name)
        zip_stem = zip_filename[:-4] if zip_filename.lower().endswith(".zip") else zip_filename
        zip_path = out_root / zip_filename
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel_posix in included_files:
                arcname = (
                    f"{zip_stem}/{rel_posix}"
                    if (rubric.require_top_level_folder and not rel_posix.startswith(f"{zip_stem}/"))
                    else rel_posix
                )
                zf.write(staging_dir / rel_posix, arcname=arcname)

        zip_size = zip_path.stat().st_size

        # 4. Write Readiness Report (Markdown) & structured RunTrace (JSON)
        report_path = out_root / "READINESS_REPORT.md"
        report_md = self._render_report(
            rubric=rubric,
            audit=audit,
            sandbox_results=sandbox_results,
            applied_edits=applied_edits,
            zip_path=zip_path,
            zip_size=zip_size,
            included_files=included_files,
            excluded_files=excluded_files,
        )
        report_path.write_text(report_md, encoding="utf-8")

        trace_path = out_root / "run_trace.json"
        trace_path.write_text(trace.model_dump_json(indent=2), encoding="utf-8")

        return PackageOutput(
            staging_dir=str(staging_dir),
            zip_path=str(zip_path),
            zip_size_bytes=zip_size,
            report_markdown_path=str(report_path),
            trace_json_path=str(trace_path),
            included_files=included_files,
            excluded_files=excluded_files,
            applied_edits=applied_edits,
        )

    @staticmethod
    def _render_report(
        rubric: RubricSpec,
        audit: AuditReport,
        sandbox_results: list[SandboxRunResult],
        applied_edits: list[str],
        zip_path: Path,
        zip_size: int,
        included_files: list[str],
        excluded_files: list[str],
    ) -> str:
        size_mb = zip_size / (1024 * 1024)
        size_limit = f"{rubric.max_archive_size_mb} MB" if rubric.max_archive_size_mb else "None"
        size_status = (
            "EXCEEDS LIMIT"
            if (rubric.max_archive_size_mb and size_mb > rubric.max_archive_size_mb)
            else "OK"
        )

        lines: list[str] = [
            f"# SubmitSafe Readiness Report — {rubric.assignment_title}",
            "",
            f"- **Archive:** `{zip_path.name}` ({size_mb:.2f} MB / Limit: {size_limit} — **{size_status}**)",
            f"- **Files Included:** {len(included_files)} | **Excluded:** {len(excluded_files)}",
            f"- **Blocking Errors Remaining:** {len(audit.blocking_errors)}",
            "",
            "## 1. Extracted Rubric Rules (Grounded in PDF)",
            "",
        ]
        if rubric.grounded_rules:
            for r in rubric.grounded_rules:
                lines.append(
                    f"- **[{r.category.value}]** {r.description} *(p.{r.page}: \"{r.source_quote}\")*"
                )
        else:
            lines.append("- No explicit grounded rules extracted.")

        lines.extend(["", "## 2. Workspace Audit Findings", ""])
        for f in audit.findings:
            icon = "PASS" if f.passed else f.severity.value.upper()
            loc = f" (`{f.file_path}`)" if f.file_path else ""
            lines.append(f"- **[{icon}]** {f.check_name}{loc}: {f.message}")

        lines.extend(["", "## 3. Secret Scan Summary", ""])
        if not audit.secrets:
            lines.append("- No secrets detected.")
        else:
            for s in audit.secrets:
                status = "FALSE POSITIVE (filtered)" if s.is_false_positive else s.location_type.upper()
                lines.append(
                    f"- **[{status}]** `{s.file_path}:{s.line_number}` — {s.rule_id} (`{s.redacted_secret}`)"
                )

        lines.extend(["", "## 4. Clean-Room Docker Sandbox", ""])
        if not sandbox_results:
            lines.append("- Sandbox testing was skipped.")
        else:
            for sr in sandbox_results:
                lines.append(
                    f"- **{sr.phase.title()} Run:** `{sr.status.upper()}` "
                    f"(exit={sr.exit_code}, {sr.duration_sec}s, cmd=`{sr.command_executed}`)"
                )
                if sr.diagnosis:
                    lines.append(f"  - Diagnosis: {sr.diagnosis}")

        lines.extend(["", "## 5. Student-Approved Edits Applied to Staging Copy", ""])
        if applied_edits:
            for ae in applied_edits:
                lines.append(f"- `{ae}`")
        else:
            lines.append("- No edits were applied.")

        manual_rules = [r for r in rubric.grounded_rules if r.verification_type == "manual"]
        if manual_rules:
            lines.extend(["", "## 6. Manual Pre-Upload Self-Checklist (From Rubric)", ""])
            for mr in manual_rules:
                lines.append(f"- [ ] {mr.description} *(p.{mr.page}: \"{mr.source_quote}\")*")

        lines.append("")
        return "\n".join(lines)
