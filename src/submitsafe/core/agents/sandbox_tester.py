"""Sandbox Tester Agent: runs clean-room Docker tests and diagnoses failures."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field

from submitsafe.core.interfaces import LLMClientProtocol, SandboxRunnerProtocol
from submitsafe.core.schemas import RubricSpec, SandboxRunResult

SANDBOX_DIAGNOSIS_PROMPT = """You are the Sandbox Tester Agent inside SubmitSafe.
A student's project failed to compile, install, or run inside a clean Linux Docker container.
Analyze the compile/install/run logs and produce:
1. A clear, 1-2 sentence root-cause `diagnosis` (e.g. missing Python package, C/C++ compiler error, hardcoded local path, syntax error, runtime bug).
2. ONLY if this is a Python project AND the failure is caused by missing PyPI packages (`ModuleNotFoundError` / `ImportError`), list the exact PyPI package names in `suggested_packages` (e.g., `["pandas", "scikit-learn"]`). Otherwise return an empty list.
"""


class SandboxDiagnosis(BaseModel):
    diagnosis: str
    suggested_packages: list[str] = Field(default_factory=list)


class SandboxTesterAgent:
    """Runs isolated Docker tests and uses LLM diagnosis only when a run fails."""

    def __init__(
        self,
        sandbox_runner: SandboxRunnerProtocol,
        llm: LLMClientProtocol,
    ) -> None:
        self.sandbox_runner = sandbox_runner
        self.llm = llm

    def run(
        self,
        project_dir: Path,
        rubric: RubricSpec,
        detected_entry_points: list[str],
        extra_files: dict[str, str] | None = None,
        phase: str = "baseline",
    ) -> SandboxRunResult:
        entry_point = (
            rubric.run_command_hint
            or rubric.entry_point_hint
            or (detected_entry_points[0] if detected_entry_points else None)
        )
        result = self.sandbox_runner.run(
            project_dir=project_dir,
            entry_point=entry_point,
            test_command=rubric.test_command_hint,
            extra_files=extra_files,
            phase=phase,
            language=rubric.primary_language,
        )

        if result.status in ("failed", "timeout"):
            log_excerpt = (
                f"Command: {result.command_executed}\n"
                f"Status: {result.status} (exit_code={result.exit_code})\n"
                f"Install Log (tail):\n{result.install_log[-2000:]}\n\n"
                f"Run Log (tail):\n{result.run_log[-2000:]}"
            )
            diag = self.llm.generate_structured(
                system_prompt=SANDBOX_DIAGNOSIS_PROMPT,
                user_prompt=log_excerpt,
                response_model=SandboxDiagnosis,
            )
            result.diagnosis = diag.diagnosis
            result.suggested_packages = diag.suggested_packages

        return result
