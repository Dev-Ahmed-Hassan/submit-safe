"""Stress tests for Stage 2: File Inspector & 7 Composable Deterministic Checks.

Targets tricky real-world edge cases where directory structure, imports,
hardcoded paths, binary/corrupt files, or naming placeholders can break naive checks.
"""

from __future__ import annotations

import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from submitsafe.core.agents.checks import (
    DEFAULT_AUDIT_CHECKS,
    DocumentationCheck,
    HardcodedPathsCheck,
    RequiredFilesCheck,
)
from submitsafe.core.schemas import AuditReport, RubricSpec, RunTrace, StudentProfile
from submitsafe.core.tools.archive_builder import StagingArchiveBuilder
from submitsafe.core.tools.file_inspector import LocalFileInspector


class TestStage2Stress(unittest.TestCase):
    def test_deeply_nested_junk_and_clean_files(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "nested"
            (proj / "src" / "utils" / "__pycache__").mkdir(parents=True)
            (proj / "src" / "utils" / "__pycache__" / "a.cpython-311.pyc").write_bytes(b"pyc")
            (proj / "src" / "utils" / "__pycache__" / "b.cpython-311.pyc").write_bytes(b"pyc")
            (proj / "a" / "b" / "c").mkdir(parents=True)
            (proj / "a" / "b" / "c" / ".DS_Store").write_bytes(b"ds")
            (proj / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")

            snap = LocalFileInspector().inspect(proj)
            self.assertEqual(snap.files, ["src/main.py"])
            self.assertIn("src/utils/__pycache__", snap.junk_paths)
            self.assertIn("a/b/c/.DS_Store", snap.junk_paths)
            # Should collapse __pycache__ once rather than listing each .pyc inside it
            self.assertEqual(len(snap.junk_paths), 2)

    def test_syntax_error_and_binary_file_do_not_crash_inspector(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "corrupt"
            proj.mkdir()
            (proj / "broken.py").write_text(
                "def bad(\n    p = 'C:/Users/Ahmed/Desktop/file.csv'\n", encoding="utf-8"
            )
            (proj / "valid.py").write_text("import requests\nprint('ok')\n", encoding="utf-8")
            # Invalid UTF-8 bytes masquerading as .py
            (proj / "binary_junk.py").write_bytes(b"\xff\xfe\x00\x01\x80\x90")

            snap = LocalFileInspector().inspect(proj)
            # Still extracts valid imports from valid.py AND hardcoded path from broken.py!
            self.assertEqual(snap.detected_python_imports, ["requests"])
            self.assertEqual(len(snap.hardcoded_paths), 1)
            self.assertEqual(snap.hardcoded_paths[0]["file_path"], "broken.py")

    def test_windows_forward_slash_and_unix_paths_detected(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "paths"
            proj.mkdir()
            (proj / "app.py").write_text(
                "a = 'C:/Users/Ahmed/Documents/a.csv'\n"
                "b = r'C:\\Users\\Ahmed\\Desktop\\b.csv'\n"
                "c = '/home/boss/data/c.csv'\n"
                "d = '/Users/ahmed/Projects/d.csv'\n"
                "ok = './data/sample.csv'\n",
                encoding="utf-8",
            )
            snap = LocalFileInspector().inspect(proj)
            self.assertEqual(len(snap.hardcoded_paths), 4)
            findings, _ = HardcodedPathsCheck().run(
                proj, snap, RubricSpec(), StudentProfile()
            )
            self.assertEqual(len(findings), 4)
            self.assertIn("app.py:1", findings[0].message)

    def test_relative_and_local_package_imports_excluded_from_third_party(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "pkg_proj"
            (proj / "mypkg").mkdir(parents=True)
            (proj / "mypkg" / "__init__.py").write_text("", encoding="utf-8")
            (proj / "mypkg" / "helper.py").write_text("x = 1\n", encoding="utf-8")
            (proj / "mypkg" / "runner.py").write_text(
                "from . import helper\n"
                "import mypkg\n"
                "import json, pathlib\n"
                "import numpy as np\n",
                encoding="utf-8",
            )
            snap = LocalFileInspector().inspect(proj)
            self.assertEqual(snap.detected_python_imports, ["numpy"])

    def test_placeholder_filename_and_nested_required_directories(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "oop_sol"
            (proj / "MyLib" / "DLInterfaces").mkdir(parents=True)
            (proj / "MyLib" / "DL" / "DB").mkdir(parents=True)
            (proj / "MyLib" / "DLInterfaces" / "IStudent.cs").write_text("", encoding="utf-8")
            (proj / "AhmedHassan-Cyberster-OWASP-Audit-Report.pdf").write_bytes(b"%PDF")

            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(
                required_files=["{student_name}-Cyberster-OWASP-Audit-Report.pdf"],
                required_directories=["DLInterfaces", "DL/DB", "DL/FH"],
            )
            profile = StudentProfile(student_name="Ahmed Hassan", student_id="2024-CS-64")
            findings, _ = RequiredFilesCheck().run(proj, snap, rubric, profile)

            by_path = {f.file_path: f.passed for f in findings}
            self.assertTrue(by_path["{student_name}-Cyberster-OWASP-Audit-Report.pdf"])
            self.assertTrue(by_path["DLInterfaces"])
            self.assertTrue(by_path["DL/DB"])
            self.assertFalse(by_path["DL/FH"])  # genuinely missing!

    def test_no_duplicate_readme_warning_when_readme_is_required(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "no_readme"
            proj.mkdir()
            (proj / "main.py").write_text("print(1)\n", encoding="utf-8")
            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(required_files=["main.py", "README.md"])

            doc_findings, _ = DocumentationCheck().run(proj, snap, rubric, StudentProfile())
            self.assertEqual(doc_findings, [])

    def test_dropped_in_rubric_pdf_auto_excluded_from_zip(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "lab"
            out = Path(tmp) / "out"
            proj.mkdir()
            (proj / "main.py").write_text("print(1)\n", encoding="utf-8")
            rubric_pdf = proj / "rubric.pdf"
            rubric_pdf.write_bytes(b"%PDF rubric")

            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(required_files=["main.py"])
            trace = RunTrace(
                run_id="r1",
                project_path=str(proj),
                rubric_path=str(rubric_pdf),
                llm_model="test",
            )
            pkg = StagingArchiveBuilder().build(
                project_dir=proj,
                output_dir=out,
                rubric=rubric,
                audit=AuditReport(snapshot=snap),
                sandbox_results=[],
                approved_edits=[],
                trace=trace,
            )
            with zipfile.ZipFile(pkg.zip_path, "r") as zf:
                names = zf.namelist()
            self.assertIn("main.py", names)
            self.assertNotIn("rubric.pdf", names)


if __name__ == "__main__":
    unittest.main()
