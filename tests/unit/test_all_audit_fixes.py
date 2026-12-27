"""Unit tests verifying all critical audit fixes and enhancements."""

from __future__ import annotations

import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypeVar

import pymupdf
from pydantic import BaseModel

from submitsafe.core.agents.auditor import WorkspaceAuditorAgent
from submitsafe.core.agents.checks import StudentIdentifierCheck
from submitsafe.core.agents.packager import PackagerReporterAgent
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import (
    ApprovalDecision,
    AuditFinding,
    AuditReport,
    CheckCategory,
    ProposedEdit,
    RubricSpec,
    RunTrace,
    SecretMatch,
    Severity,
    StudentProfile,
)
from submitsafe.core.tools.archive_builder import StagingArchiveBuilder
from submitsafe.core.tools.docker_runner import DockerSandboxRunner
from submitsafe.core.tools.file_inspector import LocalFileInspector

TModel = TypeVar("TModel", bound=BaseModel)


class _NoSecretScanner:
    def scan(self, project_dir: Path) -> list[SecretMatch]:
        return []


class _PromptCaptureLLM:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    @property
    def model_name(self) -> str:
        return "test/capture"

    @property
    def call_count(self) -> int:
        return len(self.prompts)

    def generate_structured(
        self, system_prompt: str, user_prompt: str, response_model: type[TModel]
    ) -> TModel:
        self.prompts.append(user_prompt)
        return response_model.model_validate(
            {"secret_decisions": [], "drafted_readme": "# Clean README\n"}
        )


class TestCriticalAuditFixes(unittest.TestCase):
    def test_zip_last_name_placeholder_and_top_level_stem_folder(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "A3"
            out = Path(tmp) / "out"
            (proj / "src").mkdir(parents=True)
            (proj / "src" / "main.py").write_text("print('ok')\n", encoding="utf-8")

            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(
                assignment_title="Assignment 03",
                archive_name_pattern="{student_id}_{last_name}_A3.zip",
                require_top_level_folder=True,
            )
            trace = RunTrace(run_id="t1", project_path=str(proj), rubric_path="r.pdf", llm_model="m")
            pkg = StagingArchiveBuilder().build(
                project_dir=proj,
                output_dir=out,
                rubric=rubric,
                audit=AuditReport(snapshot=snap),
                sandbox_results=[],
                approved_edits=[],
                trace=trace,
                student_id="2024-CS-64",
                student_name="Ahmed Hassan",
            )

            zip_path = Path(pkg.zip_path)
            self.assertEqual(zip_path.name, "2024-CS-64_Hassan_A3.zip")
            with zipfile.ZipFile(zip_path, "r") as zf:
                self.assertIn("2024-CS-64_Hassan_A3/src/main.py", zf.namelist())

    def test_unchecking_required_file_draft_retriggers_hard_block(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Lab"
            out = Path(tmp) / "out"
            proj.mkdir()
            (proj / "main.py").write_text("print(1)\n", encoding="utf-8")
            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(required_files=["main.py", "README.md"])
            audit = AuditReport(
                snapshot=snap,
                findings=[
                    AuditFinding(
                        finding_id="req-2",
                        check_name="required_files",
                        category=CheckCategory.STRUCTURE,
                        severity=Severity.ERROR,
                        message="Missing required file: README.md",
                        file_path="README.md",
                        passed=False,
                    )
                ],
                proposed_edits=[
                    ProposedEdit(
                        edit_id="edit-create-readme",
                        action="create",
                        relative_path="README.md",
                        reason="Drafted README",
                        content="# Lab\n",
                    )
                ],
            )
            trace = RunTrace(run_id="t2", project_path=str(proj), rubric_path="r.pdf", llm_model="m")
            packager = PackagerReporterAgent(StagingArchiveBuilder())

            # Student unchecks edit-create-readme -> must Hard Block!
            unapproved = ApprovalDecision(
                approved_edit_ids=[],
                rejected_edit_ids=["edit-create-readme"],
                release_approved=True,
            )
            self.assertIsNone(packager.run(proj, out, rubric, audit, [], unapproved, trace))

            # Student approves edit-create-readme -> succeeds!
            approved = ApprovalDecision(
                approved_edit_ids=["edit-create-readme"],
                release_approved=True,
            )
            pkg = packager.run(proj, out, rubric, audit, [], approved, trace)
            self.assertIsNotNone(pkg)

    def test_dropped_in_rubric_pdf_excluded_from_auditor_readme_prompt(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Lab"
            proj.mkdir()
            (proj / "main.py").write_text("print(1)\n", encoding="utf-8")
            rubric_pdf = proj / "rubric.pdf"
            rubric_pdf.write_bytes(b"%PDF")

            llm = _PromptCaptureLLM()
            mem = SQLiteMemoryStore(Path(tmp) / "mem.db")
            auditor = WorkspaceAuditorAgent(LocalFileInspector(), _NoSecretScanner(), llm, mem)
            auditor.run(proj, RubricSpec(primary_language="python"), rubric_path=rubric_pdf)

            self.assertEqual(len(llm.prompts), 1)
            self.assertIn("main.py", llm.prompts[0])
            self.assertNotIn("rubric.pdf", llm.prompts[0])

    def test_student_identifier_detected_in_pdf_report_and_csharp_files(self) -> None:
        with TemporaryDirectory() as tmp:
            # 1. PDF-only deliverable (like OWASP report)
            proj_pdf = Path(tmp) / "report_only"
            proj_pdf.mkdir()
            doc = pymupdf.open()
            page = doc.new_page()
            page.insert_text((50, 72), "Prepared by: Ahmed Hassan (2024-CS-64)")
            doc.save(proj_pdf / "FinalReport.pdf")
            doc.close()

            snap_pdf = LocalFileInspector().inspect(proj_pdf)
            rubric = RubricSpec(require_student_identifier=True)
            profile = StudentProfile(student_name="Ahmed Hassan", student_id="2024-CS-64")
            f_pdf, _ = StudentIdentifierCheck().run(proj_pdf, snap_pdf, rubric, profile)
            self.assertTrue(f_pdf[0].passed)

            # 2. C# source file
            proj_cs = Path(tmp) / "csharp_proj"
            proj_cs.mkdir()
            (proj_cs / "Program.cs").write_text("// Author: 2024-CS-64\nclass P {}\n", encoding="utf-8")
            snap_cs = LocalFileInspector().inspect(proj_cs)
            f_cs, _ = StudentIdentifierCheck().run(proj_cs, snap_cs, rubric, profile)
            self.assertTrue(f_cs[0].passed)

    def test_per_project_memory_scoping_prevents_same_project_inflation(self) -> None:
        with TemporaryDirectory() as tmp:
            mem = SQLiteMemoryStore(Path(tmp) / "mem.db")
            p1 = str(Path(tmp) / "Lab01")
            p2 = str(Path(tmp) / "Lab02")

            # Re-running Lab01 five times must keep count at 1
            for _ in range(5):
                mem.record_mistake("path", "hardcoded_paths", course="ABM", project_path=p1)
            self.assertEqual(mem.get_past_mistakes()[0]["occurrences"], 1)
            # Excluding Lab01 should return 0 other projects
            self.assertEqual(mem.get_past_mistakes(exclude_project_path=p1), [])

            # Now occurs in Lab02 -> cross-assignment count becomes 2!
            mem.record_mistake("path", "hardcoded_paths", course="ABM", project_path=p2)
            self.assertEqual(mem.get_past_mistakes()[0]["occurrences"], 2)
            self.assertEqual(mem.get_past_mistakes(exclude_project_path=p2)[0]["occurrences"], 1)

    def test_docker_runner_cleanly_skips_non_python_non_cpp_languages(self) -> None:
        with TemporaryDirectory() as tmp:
            runner = DockerSandboxRunner()
            res_cs = runner.run(Path(tmp), language="csharp")
            self.assertEqual(res_cs.status, "skipped")
            res_unknown = runner.run(Path(tmp), language="unknown")
            self.assertEqual(res_unknown.status, "skipped")

    def test_unchecked_exclude_edits_keep_files_in_zip(self) -> None:
        """Regression test: unchecking `exclude` edits must keep those files in the built zip."""
        from submitsafe.core.agents.checks import JunkFilesCheck

        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Lab03"
            out = Path(tmp) / "out"
            proj.mkdir()
            (proj / "main.py").write_text("print('ok')\n", encoding="utf-8")
            (proj / "__pycache__").mkdir()
            (proj / "__pycache__" / "main.cpython-311.pyc").write_bytes(b"pyc")
            (proj / "a.exe").write_bytes(b"exe")
            (proj / "temp.o").write_bytes(b"obj")

            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(assignment_title="Lab 03")
            findings, edits = JunkFilesCheck().run(proj, snap, rubric, StudentProfile())
            audit = AuditReport(snapshot=snap, findings=findings, proposed_edits=edits)
            trace = RunTrace(run_id="t_excl", project_path=str(proj), rubric_path="", llm_model="m")

            # Student ONLY approves excluding `temp.o`, and unchecks `a.exe` and `__pycache__`
            only_temp_o = [e.edit_id for e in edits if e.relative_path == "temp.o"]
            rejected = [e.edit_id for e in edits if e.relative_path != "temp.o"]
            decision = ApprovalDecision(
                approved_edit_ids=only_temp_o,
                rejected_edit_ids=rejected,
                release_approved=True,
            )

            pkg = PackagerReporterAgent(StagingArchiveBuilder()).run(
                proj, out, rubric, audit, [], decision, trace
            )
            self.assertIsNotNone(pkg)
            with zipfile.ZipFile(pkg.zip_path, "r") as zf:
                names = zf.namelist()

            self.assertIn("main.py", names)
            self.assertIn("a.exe", names)
            self.assertIn("__pycache__/main.cpython-311.pyc", names)
            self.assertNotIn("temp.o", names)


if __name__ == "__main__":
    unittest.main()
