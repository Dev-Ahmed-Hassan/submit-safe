"""Unit tests for SubmitSafe core config, memory, deterministic tools, and checks."""

from __future__ import annotations

import unittest
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from submitsafe.core.agents.checks import (
    DEFAULT_AUDIT_CHECKS,
    DependencyManifestCheck,
    HardcodedPathsCheck,
    RequiredFilesCheck,
)
from submitsafe.core.config import AppConfig, ConfigManager
from submitsafe.core.doctor import run_doctor
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import (
    AuditReport,
    ProposedEdit,
    RubricSpec,
    RunTrace,
    SandboxRunResult,
    StudentProfile,
)
from submitsafe.core.tools.archive_builder import StagingArchiveBuilder
from submitsafe.core.tools.file_inspector import LocalFileInspector
from submitsafe.core.tools.secret_scanner import GitleaksSecretScanner, ToolMissingError


class TestConfigAndMemory(unittest.TestCase):
    def test_config_roundtrip(self) -> None:
        with TemporaryDirectory() as tmp:
            cm = ConfigManager(config_dir=Path(tmp) / "cfg", data_dir=Path(tmp) / "data")
            cfg = AppConfig(
                llm_provider="groq",
                llm_model="groq/llama-3.3-70b-versatile",
                groq_api_key="gsk_test_123",
                student_name="Ahmed Hassan",
                student_id="2024-CS-64",
            )
            cm.save(cfg)
            loaded = cm.load()
            self.assertEqual(loaded.llm_provider, "groq")
            self.assertEqual(loaded.student_id, "2024-CS-64")
            self.assertTrue(loaded.is_llm_configured())

    def test_sqlite_memory_profile_cache_mistakes_and_wipe(self) -> None:
        with TemporaryDirectory() as tmp:
            mem = SQLiteMemoryStore(Path(tmp) / "memory.db")
            mem.save_profile(StudentProfile(student_name="Ahmed", student_id="2024-CS-64"))
            self.assertEqual(mem.get_profile().student_id, "2024-CS-64")

            spec = RubricSpec(assignment_title="Lab 05", required_files=["main.py"])
            mem.cache_rubric("abc123", spec)
            cached = mem.get_cached_rubric("abc123")
            self.assertIsNotNone(cached)
            self.assertEqual(cached.assignment_title, "Lab 05")

            mem.record_mistake("junk", "junk_files", course="ABM")
            mem.record_mistake("junk", "junk_files", course="ABM")
            mistakes = mem.get_past_mistakes()
            self.assertEqual(mistakes[0]["occurrences"], 2)

            mem.clear_all()
            self.assertEqual(mem.get_profile().student_id, "")
            self.assertIsNone(mem.get_cached_rubric("abc123"))
            self.assertEqual(mem.get_past_mistakes(), [])


class TestDeterministicTools(unittest.TestCase):
    def test_file_inspector_detects_junk_paths_imports_and_entry_point(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Lab05"
            proj.mkdir()
            (proj / "__pycache__").mkdir()
            (proj / "__pycache__" / "main.cpython-311.pyc").write_bytes(b"pyc")
            (proj / "helper.py").write_text("def greet(): return 'hi'\n", encoding="utf-8")
            (proj / "main.py").write_text(
                "import os\n"
                "import pandas as pd\n"
                "import helper\n"
                "DATA = r'C:\\Users\\Ahmed\\Desktop\\data.csv'\n"
                "if __name__ == '__main__':\n"
                "    print(helper.greet())\n",
                encoding="utf-8",
            )

            inspector = LocalFileInspector()
            snap = inspector.inspect(proj)

            self.assertIn("main.py", snap.files)
            self.assertIn("helper.py", snap.files)
            self.assertIn("__pycache__", snap.junk_paths)
            self.assertEqual(snap.detected_python_imports, ["pandas"])
            self.assertIn("main.py", snap.detected_entry_points)
            self.assertEqual(len(snap.hardcoded_paths), 1)
            self.assertEqual(snap.hardcoded_paths[0]["line_number"], 4)

    def test_composable_checks_run_cleanly(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Lab05"
            proj.mkdir()
            (proj / "main.py").write_text(
                "import numpy\nPATH = '/home/ahmed/secret/data.csv'\n",
                encoding="utf-8",
            )
            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(
                assignment_title="Lab 05",
                required_files=["main.py", "report.pdf"],
                required_directories=["DLInterfaces"],
                require_student_identifier=True,
                primary_language="python",
            )
            profile = StudentProfile(student_name="Ahmed", student_id="2024-CS-64")

            req_findings, _ = RequiredFilesCheck().run(proj, snap, rubric, profile)
            self.assertEqual(len(req_findings), 3)
            self.assertTrue(req_findings[0].passed)
            self.assertFalse(req_findings[1].passed)
            self.assertFalse(req_findings[2].passed)

            path_findings, _ = HardcodedPathsCheck().run(proj, snap, rubric, profile)
            self.assertFalse(path_findings[0].passed)

            dep_findings, dep_edits = DependencyManifestCheck().run(proj, snap, rubric, profile)
            self.assertFalse(dep_findings[0].passed)
            self.assertEqual(len(dep_edits), 1)
            self.assertEqual(dep_edits[0].relative_path, "requirements.txt")
            self.assertIn("numpy", dep_edits[0].content or "")

            # Ensure full default check suite executes without errors
            all_findings = []
            for chk in DEFAULT_AUDIT_CHECKS:
                f, _ = chk.run(proj, snap, rubric, profile)
                all_findings.extend(f)
            self.assertGreater(len(all_findings), 0)

    def test_gitleaks_fails_fast_when_binary_missing(self) -> None:
        with TemporaryDirectory() as tmp:
            scanner = GitleaksSecretScanner(binary_path="")
            # Force missing by pointing to a non-existent binary path via monkeypatch-like override
            scanner._binary_override = None
            import shutil

            orig_which = shutil.which
            shutil.which = lambda _: None  # type: ignore[assignment]
            try:
                with self.assertRaises(ToolMissingError):
                    scanner.scan(Path(tmp))
            finally:
                shutil.which = orig_which  # type: ignore[assignment]

    def test_archive_builder_is_non_destructive_and_strips_junk(self) -> None:
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Lab05"
            out = Path(tmp) / "out"
            proj.mkdir()
            (proj / "__pycache__").mkdir()
            (proj / "__pycache__" / "x.pyc").write_bytes(b"123")
            (proj / "main.py").write_text("print('ok')\n", encoding="utf-8")

            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(
                assignment_title="Lab 05",
                archive_name_pattern="{student_id}_Lab05.zip",
            )
            audit = AuditReport(snapshot=snap)
            approved = [
                ProposedEdit(
                    edit_id="e1",
                    action="create",
                    relative_path="README.md",
                    reason="Drafted README",
                    content="# Lab 05\n",
                    approved=True,
                )
            ]
            trace = RunTrace(
                run_id="test123",
                project_path=str(proj),
                rubric_path="rubric.pdf",
                llm_model="test-model",
            )

            pkg = StagingArchiveBuilder().build(
                project_dir=proj,
                output_dir=out,
                rubric=rubric,
                audit=audit,
                sandbox_results=[SandboxRunResult(phase="baseline", status="passed")],
                approved_edits=approved,
                trace=trace,
                student_id="2024-CS-64",
            )

            # Original folder must remain untouched (no README.md written there!)
            self.assertFalse((proj / "README.md").exists())
            self.assertTrue((proj / "__pycache__" / "x.pyc").exists())

            # Staged zip must exist, be properly named, include README.md, exclude __pycache__
            zip_path = Path(pkg.zip_path)
            self.assertEqual(zip_path.name, "2024-CS-64_Lab05.zip")
            self.assertTrue(zip_path.is_file())
            with zipfile.ZipFile(zip_path, "r") as zf:
                names = zf.namelist()
            self.assertIn("main.py", names)
            self.assertIn("README.md", names)
            self.assertFalse(any("__pycache__" in n for n in names))
            self.assertTrue(Path(pkg.report_markdown_path).is_file())
            self.assertTrue(Path(pkg.trace_json_path).is_file())

    def test_doctor_runs_cleanly(self) -> None:
        report = run_doctor(config=AppConfig(), require_sandbox=False)
        self.assertGreaterEqual(len(report.checks), 4)


if __name__ == "__main__":
    unittest.main()
