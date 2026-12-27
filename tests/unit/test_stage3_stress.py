"""Sophisticated security & adversarial stress tests for Stage 3 (Gitleaks + Git History + Redaction)."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TypeVar

from pydantic import BaseModel

from submitsafe.core.agents.auditor import WorkspaceAuditorAgent, _read_snippet
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import RubricSpec
from submitsafe.core.tools.file_inspector import LocalFileInspector
from submitsafe.core.tools.secret_scanner import GitleaksSecretScanner

TModel = TypeVar("TModel", bound=BaseModel)


class PromptCapturingLLM:
    """Mock LLM that captures every prompt sent to it so we can prove zero secret leakage."""

    def __init__(self) -> None:
        self.captured_prompts: list[str] = []

    @property
    def model_name(self) -> str:
        return "capture/test"

    @property
    def call_count(self) -> int:
        return len(self.captured_prompts)

    def generate_structured(
        self, system_prompt: str, user_prompt: str, response_model: type[TModel]
    ) -> TModel:
        self.captured_prompts.append(user_prompt)
        return response_model.model_validate({"secret_decisions": []})


@unittest.skipUnless(shutil.which("gitleaks"), "gitleaks binary required for Stage 3 stress tests")
class TestStage3SecurityStress(unittest.TestCase):
    def test_zero_plaintext_secret_leakage_in_serialization_and_llm_prompts(self) -> None:
        raw_secret = "rk_live_91a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0"
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            proj.mkdir()
            (proj / "README.md").write_text("# Demo\n", encoding="utf-8")
            (proj / "client.py").write_text(
                f"STRIPE_KEY = '{raw_secret}'\nprint('ready')\n",
                encoding="utf-8",
            )

            scanner = GitleaksSecretScanner()
            matches = scanner.scan(proj)
            self.assertEqual(len(matches), 1)
            m = matches[0]

            # 1. Serialized JSON must NEVER contain raw secret
            self.assertNotIn(raw_secret, m.model_dump_json())

            # 2. Snippet sent to LLM must NEVER contain raw secret
            snippet = _read_snippet(
                proj,
                m.file_path,
                m.line_number,
                location_type=m.location_type,
                commit_sha=m.commit_sha,
                raw_secret=m.secret_fingerprint,
                redacted_secret=m.redacted_secret,
            )
            self.assertNotIn(raw_secret, snippet)
            self.assertIn("<REDACTED:", snippet)
            self.assertIn("STRIPE_KEY", snippet)

            # 3. Full WorkspaceAuditorAgent prompt to LLM must NEVER contain raw secret
            llm = PromptCapturingLLM()
            mem = SQLiteMemoryStore(Path(tmp) / "mem.db")
            auditor = WorkspaceAuditorAgent(LocalFileInspector(), scanner, llm, mem)
            auditor.run(proj, RubricSpec(primary_language="python"))
            self.assertEqual(len(llm.captured_prompts), 1)
            self.assertNotIn(raw_secret, llm.captured_prompts[0])
            self.assertIn("<REDACTED:", llm.captured_prompts[0])

    def test_secret_in_completely_deleted_file_in_git_history(self) -> None:
        raw_secret = "sk-proj-z9y8x7w6v5u4t3s2r1q0p9o8n7m6l5k4j3i2h1g0"
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "deleted_hist"
            proj.mkdir()
            (proj / "old_creds.py").write_text(f"API_KEY = '{raw_secret}'\n", encoding="utf-8")
            (proj / "main.py").write_text("print('v1')\n", encoding="utf-8")

            subprocess.run(["git", "init", "-q"], cwd=proj, check=True)
            subprocess.run(["git", "config", "user.email", "a@b.com"], cwd=proj, check=True)
            subprocess.run(["git", "config", "user.name", "Student"], cwd=proj, check=True)
            subprocess.run(["git", "add", "."], cwd=proj, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "add creds"], cwd=proj, check=True)

            # Delete old_creds.py completely in commit 2
            (proj / "old_creds.py").unlink()
            subprocess.run(["git", "add", "-A"], cwd=proj, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "delete creds"], cwd=proj, check=True)

            matches = GitleaksSecretScanner().scan(proj)
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].location_type, "git_history")
            self.assertEqual(matches[0].file_path, "old_creds.py")

            snippet = _read_snippet(
                proj,
                matches[0].file_path,
                matches[0].line_number,
                location_type=matches[0].location_type,
                commit_sha=matches[0].commit_sha,
                raw_secret=matches[0].secret_fingerprint,
                redacted_secret=matches[0].redacted_secret,
            )
            self.assertIn("API_KEY", snippet)
            self.assertIn("<REDACTED:", snippet)
            self.assertNotIn(raw_secret, snippet)

    def test_working_tree_secret_not_duplicated_when_also_in_git_history(self) -> None:
        raw_secret = "rk_live_55a4b3c2d1e0f9a8b7c6d5e4f3a2b1c0d9e8f7a6"
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "dedup"
            proj.mkdir()
            (proj / "app.py").write_text(f"KEY = '{raw_secret}'\n", encoding="utf-8")
            subprocess.run(["git", "init", "-q"], cwd=proj, check=True)
            subprocess.run(["git", "config", "user.email", "a@b.com"], cwd=proj, check=True)
            subprocess.run(["git", "config", "user.name", "Student"], cwd=proj, check=True)
            subprocess.run(["git", "add", "."], cwd=proj, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "commit secret"], cwd=proj, check=True)

            matches = GitleaksSecretScanner().scan(proj)
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].location_type, "working_tree")

    def test_live_dotenv_file_detected(self) -> None:
        raw_secret = "sk-proj-q1w2e3r4t5y6u7i8o9p0a1s2d3f4g5h6j7k8l9z0"
        with TemporaryDirectory() as tmp:
            proj = Path(tmp) / "dotenv_proj"
            proj.mkdir()
            (proj / ".env").write_text(f"OPENAI_API_KEY={raw_secret}\n", encoding="utf-8")

            matches = GitleaksSecretScanner().scan(proj)
            self.assertEqual(len(matches), 1)
            self.assertEqual(matches[0].file_path, ".env")
            self.assertEqual(matches[0].location_type, "working_tree")


if __name__ == "__main__":
    unittest.main()
