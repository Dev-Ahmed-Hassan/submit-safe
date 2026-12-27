"""Composable deterministic audit checks registered into the Workspace Auditor.

Each check implements AuditCheckProtocol independently so checks can be added,
removed, or customized without modifying the Auditor or Coordinator.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path

from submitsafe.core.schemas import (
    AuditFinding,
    CheckCategory,
    ProposedEdit,
    RubricSpec,
    Severity,
    StudentProfile,
    WorkspaceSnapshot,
)


class RequiredFilesCheck:
    name = "required_files"

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]:
        findings: list[AuditFinding] = []
        existing = {f.lower(): f for f in snapshot.files}

        for idx, req in enumerate(rubric.required_files, start=1):
            req_norm = req.replace("\\", "/").lstrip("./")
            if any(tok in req_norm for tok in ("{student_name}", "{student_id}", "*")):
                pattern = req_norm
                if "{student_name}" in pattern:
                    name_glob = (
                        profile.student_name.replace(" ", "*")
                        if profile.student_name.strip()
                        else "*"
                    )
                    pattern = pattern.replace("{student_name}", f"*{name_glob}*")
                if "{student_id}" in pattern:
                    id_glob = profile.student_id.strip() or "*"
                    pattern = pattern.replace("{student_id}", id_glob)
                found = any(
                    fnmatch.fnmatch(f.lower(), pattern.lower())
                    or fnmatch.fnmatch(Path(f).name.lower(), pattern.lower())
                    for f in snapshot.files
                )
            else:
                found = req_norm.lower() in existing or any(
                    f.lower().endswith("/" + req_norm.lower()) for f in snapshot.files
                )
            if found:
                findings.append(
                    AuditFinding(
                        finding_id=f"req-{idx}",
                        check_name=self.name,
                        category=CheckCategory.STRUCTURE,
                        severity=Severity.INFO,
                        message=f"Required file present: {req_norm}",
                        file_path=req_norm,
                        passed=True,
                    )
                )
            else:
                findings.append(
                    AuditFinding(
                        finding_id=f"req-{idx}",
                        check_name=self.name,
                        category=CheckCategory.STRUCTURE,
                        severity=Severity.ERROR,
                        message=f"Missing required file: {req_norm}",
                        file_path=req_norm,
                        suggestion=f"Add `{req_norm}` before submitting.",
                        passed=False,
                    )
                )

        existing_dirs = {d.lower() for d in snapshot.directories}
        for idx, req_dir in enumerate(rubric.required_directories, start=1):
            dir_norm = req_dir.replace("\\", "/").strip("/")
            found_dir = dir_norm.lower() in existing_dirs or any(
                d.lower().endswith("/" + dir_norm.lower()) for d in snapshot.directories
            )
            if found_dir:
                findings.append(
                    AuditFinding(
                        finding_id=f"reqdir-{idx}",
                        check_name=self.name,
                        category=CheckCategory.STRUCTURE,
                        severity=Severity.INFO,
                        message=f"Required directory present: {dir_norm}",
                        file_path=dir_norm,
                        passed=True,
                    )
                )
            else:
                findings.append(
                    AuditFinding(
                        finding_id=f"reqdir-{idx}",
                        check_name=self.name,
                        category=CheckCategory.STRUCTURE,
                        severity=Severity.ERROR,
                        message=f"Missing required directory: {dir_norm}",
                        file_path=dir_norm,
                        suggestion=f"Create required folder `{dir_norm}` before submitting.",
                        passed=False,
                    )
                )
        return findings, []


class JunkFilesCheck:
    name = "junk_files"

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]:
        if not snapshot.junk_paths:
            return [
                AuditFinding(
                    finding_id="junk-ok",
                    check_name=self.name,
                    category=CheckCategory.JUNK,
                    severity=Severity.INFO,
                    message="No junk or temporary build artifacts found.",
                    passed=True,
                )
            ], []

        findings: list[AuditFinding] = []
        edits: list[ProposedEdit] = []
        for idx, jp in enumerate(snapshot.junk_paths, start=1):
            findings.append(
                AuditFinding(
                    finding_id=f"junk-{idx}",
                    check_name=self.name,
                    category=CheckCategory.JUNK,
                    severity=Severity.WARNING,
                    message=f"Junk/ignored path detected: {jp}",
                    file_path=jp,
                    suggestion="Exclude from final submission zip.",
                    passed=False,
                )
            )
            edits.append(
                ProposedEdit(
                    edit_id=f"edit-exclude-junk-{idx}",
                    action="exclude",
                    relative_path=jp,
                    reason="Exclude temporary/build artifact from staged submission.",
                )
            )
        return findings, edits


class HardcodedPathsCheck:
    name = "hardcoded_paths"

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]:
        if not snapshot.hardcoded_paths:
            return [
                AuditFinding(
                    finding_id="path-ok",
                    check_name=self.name,
                    category=CheckCategory.PATH,
                    severity=Severity.INFO,
                    message="No OS-specific hardcoded local paths detected.",
                    passed=True,
                )
            ], []

        findings: list[AuditFinding] = []
        for idx, item in enumerate(snapshot.hardcoded_paths, start=1):
            findings.append(
                AuditFinding(
                    finding_id=f"path-{idx}",
                    check_name=self.name,
                    category=CheckCategory.PATH,
                    severity=Severity.ERROR,
                    message=(
                        f"Hardcoded local path `{item['matched_path']}` found at "
                        f"`{item['file_path']}:{item['line_number']}`."
                    ),
                    file_path=item["file_path"],
                    line_number=item["line_number"],
                    suggestion="Replace with a relative path (e.g., `./data.csv`) or Path(__file__).parent.",
                    passed=False,
                )
            )
        return findings, []


class ArchiveSizeCheck:
    name = "archive_size"

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]:
        if not rubric.max_archive_size_mb:
            return [], []

        size_mb = snapshot.total_size_bytes / (1024 * 1024)
        size_label = (
            f"{snapshot.total_size_bytes / 1024:.1f} KB"
            if size_mb < 1.0
            else f"{size_mb:.2f} MB"
        )
        if size_mb <= rubric.max_archive_size_mb:
            return [
                AuditFinding(
                    finding_id="size-ok",
                    check_name=self.name,
                    category=CheckCategory.SIZE,
                    severity=Severity.INFO,
                    message=f"Project size ({size_label}) is within limit ({rubric.max_archive_size_mb} MB).",
                    passed=True,
                )
            ], []

        return [
            AuditFinding(
                finding_id="size-exceeded",
                check_name=self.name,
                category=CheckCategory.SIZE,
                severity=Severity.ERROR,
                message=f"Uncompressed project size ({size_label}) exceeds rubric limit ({rubric.max_archive_size_mb} MB).",
                suggestion="Remove large datasets or media files before packaging.",
                passed=False,
            )
        ], []


class StudentIdentifierCheck:
    name = "student_identifier"

    TEXT_EXTS = {
        ".md",
        ".txt",
        ".py",
        ".cpp",
        ".cc",
        ".c",
        ".h",
        ".hpp",
        ".cs",
        ".java",
        ".js",
        ".ts",
        ".go",
        ".rs",
        ".tex",
    }

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]:
        if not rubric.require_student_identifier:
            return [], []

        needles = [
            n.strip().lower()
            for n in (profile.student_id, profile.student_name)
            if n and n.strip()
        ]
        if not needles:
            return [], []

        label = profile.student_id or profile.student_name
        found_in: str | None = None

        for rel in snapshot.files:
            ext = Path(rel).suffix.lower()
            if ext in self.TEXT_EXTS:
                try:
                    content = (project_dir / rel).read_text(encoding="utf-8", errors="ignore").lower()
                except OSError:
                    continue
                if any(nd in content for nd in needles):
                    found_in = rel
                    break
            elif ext == ".pdf" and Path(rel).name.lower() != "rubric.pdf":
                try:
                    import pymupdf  # type: ignore[import-untyped]

                    with pymupdf.open(project_dir / rel) as doc:
                        head_text = "\n".join(
                            doc[i].get_text("text") for i in range(min(2, len(doc)))
                        ).lower()
                    if any(nd in head_text for nd in needles):
                        found_in = rel
                        break
                except Exception:
                    continue

        if found_in:
            return [
                AuditFinding(
                    finding_id="id-ok",
                    check_name=self.name,
                    category=CheckCategory.IDENTIFIER,
                    severity=Severity.INFO,
                    message=f"Student identifier (`{label}`) found in `{found_in}`.",
                    file_path=found_in,
                    passed=True,
                )
            ], []

        return [
            AuditFinding(
                finding_id="id-missing",
                check_name=self.name,
                category=CheckCategory.IDENTIFIER,
                severity=Severity.WARNING,
                message=f"Rubric requires student identifier (`{label}`), but it was not found in README, reports, or source files.",
                suggestion="Include your name and roll number in README.md, report title page, or top source header.",
                passed=False,
            )
        ], []


class DependencyManifestCheck:
    name = "dependency_manifest"

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]:
        if rubric.primary_language != "python":
            return [], []

        has_manifest = any(
            Path(f).name.lower() in {"requirements.txt", "pyproject.toml"}
            for f in snapshot.files
        )
        if has_manifest:
            return [
                AuditFinding(
                    finding_id="deps-ok",
                    check_name=self.name,
                    category=CheckCategory.DEPENDENCY,
                    severity=Severity.INFO,
                    message="Python dependency manifest found.",
                    passed=True,
                )
            ], []

        if not snapshot.detected_python_imports:
            return [
                AuditFinding(
                    finding_id="deps-stdlib-only",
                    check_name=self.name,
                    category=CheckCategory.DEPENDENCY,
                    severity=Severity.INFO,
                    message="No third-party Python imports detected; requirements.txt not strictly required.",
                    passed=True,
                )
            ], []

        draft_content = "\n".join(snapshot.detected_python_imports) + "\n"
        return [
            AuditFinding(
                finding_id="deps-missing",
                check_name=self.name,
                category=CheckCategory.DEPENDENCY,
                severity=Severity.WARNING,
                message=(
                    "Missing `requirements.txt` despite third-party imports: "
                    + ", ".join(snapshot.detected_python_imports)
                ),
                file_path="requirements.txt",
                suggestion="Approve the drafted `requirements.txt` to ensure clean-room execution.",
                passed=False,
            )
        ], [
            ProposedEdit(
                edit_id="edit-create-requirements",
                action="create",
                relative_path="requirements.txt",
                reason="Drafted from detected third-party Python imports.",
                content=draft_content,
            )
        ]


class DocumentationCheck:
    name = "documentation"

    def run(
        self,
        project_dir: Path,
        snapshot: WorkspaceSnapshot,
        rubric: RubricSpec,
        profile: StudentProfile,
    ) -> tuple[list[AuditFinding], list[ProposedEdit]]:
        has_readme = any(Path(f).name.lower() == "readme.md" for f in snapshot.files)
        if has_readme:
            return [
                AuditFinding(
                    finding_id="readme-ok",
                    check_name=self.name,
                    category=CheckCategory.DOCUMENTATION,
                    severity=Severity.INFO,
                    message="README.md is present.",
                    file_path="README.md",
                    passed=True,
                )
            ], []

        # Avoid emitting a duplicate finding when RequiredFilesCheck already flagged README.md
        readme_already_required = any(
            Path(r).name.lower() == "readme.md" for r in rubric.required_files
        )
        if readme_already_required:
            return [], []

        return [
            AuditFinding(
                finding_id="readme-missing",
                check_name=self.name,
                category=CheckCategory.DOCUMENTATION,
                severity=Severity.WARNING,
                message="README.md is missing.",
                file_path="README.md",
                suggestion="Approve the drafted README.md with setup and run instructions.",
                passed=False,
            )
        ], []


DEFAULT_AUDIT_CHECKS = [
    RequiredFilesCheck(),
    JunkFilesCheck(),
    HardcodedPathsCheck(),
    ArchiveSizeCheck(),
    StudentIdentifierCheck(),
    DependencyManifestCheck(),
    DocumentationCheck(),
]
