"""Integration tests for LangGraph coordinator, repair loop, approval gate, and FastAPI UI."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypeVar

from fastapi.testclient import TestClient
from pydantic import BaseModel

from submitsafe.core.config import AppConfig, ConfigManager
from submitsafe.core.engine import SubmitSafeEngine
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import (
    ApprovalDecision,
    GroundedRule,
    CheckCategory,
    PDFDocument,
    PDFPage,
    RubricSpec,
    SandboxRunResult,
    SecretMatch,
)
from submitsafe.ui.app import app as fastapi_app

TModel = TypeVar("TModel", bound=BaseModel)


class FakePDFReader:
    def read(self, pdf_path: Path) -> PDFDocument:
        return PDFDocument(
            file_path=str(pdf_path),
            sha256="fakehash123",
            page_count=1,
            pages=[PDFPage(page_number=1, text="Submit main.py and README.md as 2024-CS-64_Lab05.zip")],
        )


class FakeSecretScanner:
    def scan(self, project_dir: Path) -> list[SecretMatch]:
        return [
            SecretMatch(
                match_id="wt-1",
                rule_id="generic-api-key",
                description="Generic API Key",
                file_path="config.py",
                line_number=1,
                redacted_secret="tes...123",
                location_type="working_tree",
            )
        ]


class FakeSandboxRunner:
    """Fails baseline when requirements.txt is missing, passes once repaired draft is provided."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def run(
        self,
        project_dir: Path,
        entry_point: str | None = None,
        test_command: str | None = None,
        extra_files: dict[str, str] | None = None,
        phase: str = "baseline",
        language: str = "python",
    ) -> SandboxRunResult:
        self.calls.append({"phase": phase, "extra_files": extra_files})
        if extra_files and "requirements.txt" in extra_files and "pandas" in extra_files["requirements.txt"]:
            return SandboxRunResult(
                phase="repaired",
                status="passed",
                exit_code=0,
                run_log="OK\n",
                duration_sec=0.5,
                command_executed="python main.py",
            )
        return SandboxRunResult(
            phase="baseline",
            status="failed",
            exit_code=1,
            run_log="ModuleNotFoundError: No module named 'pandas'\n",
            duration_sec=0.4,
            command_executed="python main.py",
        )


class FakeLLMClient:
    def __init__(self) -> None:
        self._calls = 0

    @property
    def model_name(self) -> str:
        return "fake/test-model"

    @property
    def call_count(self) -> int:
        return self._calls

    def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
    ) -> TModel:
        self._calls += 1
        name = response_model.__name__
        if name == "RubricSpec":
            return response_model.model_validate(
                {
                    "assignment_title": "Lab 05",
                    "required_files": ["main.py", "README.md"],
                    "archive_name_pattern": "{student_id}_Lab05.zip",
                    "primary_language": "python",
                    "entry_point_hint": "main.py",
                    "grounded_rules": [
                        {
                            "rule_id": "R1",
                            "category": CheckCategory.STRUCTURE.value,
                            "description": "Submit main.py and README.md",
                            "source_quote": "Submit main.py and README.md",
                            "page": 1,
                        }
                    ],
                }
            )
        if name == "AuditorLLMResponse":
            return response_model.model_validate(
                {
                    "secret_decisions": [
                        {
                            "match_id": "wt-1",
                            "is_false_positive": True,
                            "reason": "Dummy placeholder test key",
                        }
                    ],
                    "drafted_readme": "# Lab 05\nRun with `python main.py`.\n",
                    "refined_requirements": "pandas\n",
                }
            )
        if name == "SandboxDiagnosis":
            return response_model.model_validate(
                {
                    "diagnosis": "Missing third-party dependency `pandas`.",
                    "suggested_packages": ["pandas"],
                }
            )
        raise AssertionError(f"Unexpected response_model: {name}")


class TestLangGraphAndUI(unittest.TestCase):
    def test_full_agent_loop_with_repair_and_approval_gate(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj = tmp_path / "Lab05"
            proj.mkdir()
            (proj / "main.py").write_text("import pandas as pd\nprint('ok')\n", encoding="utf-8")
            (proj / "config.py").write_text("API_KEY = 'test_key_123'\n", encoding="utf-8")
            rubric_pdf = tmp_path / "rubric.pdf"
            rubric_pdf.write_bytes(b"%PDF-1.4 fake")
            out_dir = tmp_path / "out"

            cm = ConfigManager(config_dir=tmp_path / "cfg", data_dir=tmp_path / "data")
            cfg = AppConfig(student_name="Ahmed Hassan", student_id="2024-CS-64")
            mem = SQLiteMemoryStore(cm.db_file)
            llm = FakeLLMClient()
            sandbox = FakeSandboxRunner()

            engine = SubmitSafeEngine(
                config=cfg,
                config_manager=cm,
                memory=mem,
                llm=llm,
                pdf_reader=FakePDFReader(),
                secret_scanner=FakeSecretScanner(),
                sandbox_runner=sandbox,
            )

            # 1. Start run -> should pause at Student Approval Gate after repair loop!
            session = engine.start_run(project_dir=proj, rubric_pdf=rubric_pdf, output_dir=out_dir)
            self.assertEqual(session.status, "awaiting_approval")
            self.assertIsNotNone(session.rubric)
            self.assertIsNotNone(session.audit)
            self.assertEqual(len(session.sandbox_results), 2)
            self.assertEqual(session.sandbox_results[0].status, "failed")
            self.assertEqual(session.sandbox_results[1].status, "passed")
            # False positive secret was filtered by Auditor LLM
            self.assertEqual(session.trace.raw_secrets_found, 1)
            self.assertEqual(session.trace.false_positive_secrets_filtered, 1)
            self.assertEqual(session.trace.repair_attempts, 1)

            # Original folder must still be completely untouched
            self.assertFalse((proj / "README.md").exists())
            self.assertFalse((proj / "requirements.txt").exists())

            # 2. Resume with Student Approval -> should build staging zip & report
            edit_ids = [e.edit_id for e in session.audit.proposed_edits]
            decision = ApprovalDecision(approved_edit_ids=edit_ids, release_approved=True)
            final = engine.resume_with_approval(session.thread_id, decision)

            self.assertEqual(final.status, "completed")
            self.assertIsNotNone(final.package_output)
            self.assertTrue(Path(final.package_output.zip_path).is_file())
            self.assertIn("README.md", final.package_output.included_files)
            self.assertIn("requirements.txt", final.package_output.included_files)
            # Original folder STILL untouched
            self.assertFalse((proj / "README.md").exists())

    def test_hard_block_prevents_compliant_zip_unless_draft_forced(self) -> None:
        from submitsafe.core.agents.packager import PackagerReporterAgent
        from submitsafe.core.schemas import AuditFinding, AuditReport, Severity
        from submitsafe.core.tools.archive_builder import StagingArchiveBuilder
        from submitsafe.core.tools.file_inspector import LocalFileInspector

        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "Lab"
            out = Path(tmp) / "out"
            proj.mkdir()
            (proj / "main.py").write_text("print(1)\n", encoding="utf-8")
            snap = LocalFileInspector().inspect(proj)
            rubric = RubricSpec(required_files=["main.py", "report.pdf"], archive_name_pattern="Lab.zip")
            audit = AuditReport(
                snapshot=snap,
                findings=[
                    AuditFinding(
                        finding_id="req-2",
                        check_name="required_files",
                        category=CheckCategory.STRUCTURE,
                        severity=Severity.ERROR,
                        message="Missing required file: report.pdf",
                        file_path="report.pdf",
                        passed=False,
                    )
                ],
            )
            from submitsafe.core.schemas import RunTrace

            trace = RunTrace(run_id="hb1", project_path=str(proj), rubric_path="r.pdf", llm_model="t")
            packager = PackagerReporterAgent(StagingArchiveBuilder())

            # 1. Normal approval without force_draft_export -> Hard Blocked (returns None)
            blocked = packager.run(
                proj, out, rubric, audit, [], ApprovalDecision(release_approved=True), trace
            )
            self.assertIsNone(blocked)

            # 2. Explicit force_draft_export=True -> builds DRAFT_INCOMPLETE_Lab.zip
            draft = packager.run(
                proj,
                out,
                rubric,
                audit,
                [],
                ApprovalDecision(release_approved=True, force_draft_export=True),
                trace,
            )
            self.assertIsNotNone(draft)
            self.assertTrue(Path(draft.zip_path).name.startswith("DRAFT_INCOMPLETE_"))

    def test_fastapi_ui_endpoints_respond(self) -> None:
        client = TestClient(fastapi_app)
        res_home = client.get("/")
        self.assertEqual(res_home.status_code, 200)
        self.assertIn("SubmitSafe", res_home.text)

        res_doc = client.get("/api/doctor?no_sandbox=true")
        self.assertEqual(res_doc.status_code, 200)
        self.assertIn("checks", res_doc.json())

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            (tmp_path / "Lab05").mkdir()
            (tmp_path / "rubric.pdf").write_bytes(b"%PDF")

            res_fs = client.get(f"/api/fs/browse?path={tmp}&include_pdfs=true")
            self.assertEqual(res_fs.status_code, 200)
            body = res_fs.json()
            self.assertEqual(body["current_path"], str(tmp_path.resolve()))
            self.assertTrue(any(d["name"] == "Lab05" for d in body["directories"]))
            self.assertTrue(any(f["name"] == "rubric.pdf" for f in body["files"]))
            self.assertIsNotNone(body["detected_rubric"])


if __name__ == "__main__":
    unittest.main()
