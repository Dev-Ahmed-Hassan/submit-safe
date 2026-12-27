"""SubmitSafeEngine: single facade decoupling CLI and Web UI from LangGraph & tools.

Both `cli/main.py` and `ui/app.py` talk exclusively to SubmitSafeEngine.
All tools, agents, and stores are injected via constructor overrides so any
component can be swapped or mocked cleanly.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Command

from submitsafe.core.agents.auditor import WorkspaceAuditorAgent
from submitsafe.core.agents.packager import PackagerReporterAgent
from submitsafe.core.agents.rubric_parser import RubricParserAgent
from submitsafe.core.agents.sandbox_tester import SandboxTesterAgent
from submitsafe.core.config import AppConfig, ConfigManager
from submitsafe.core.graph import build_coordinator_graph
from submitsafe.core.interfaces import (
    ArchiveBuilderProtocol,
    AuditCheckProtocol,
    FileInspectorProtocol,
    LLMClientProtocol,
    MemoryStoreProtocol,
    PDFReaderProtocol,
    SandboxRunnerProtocol,
    SecretScannerProtocol,
)
from submitsafe.core.llm import LiteLLMClient
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import (
    ApprovalDecision,
    AuditReport,
    PackageOutput,
    RubricSpec,
    RunTrace,
    SandboxRunResult,
)
from submitsafe.core.tools.archive_builder import StagingArchiveBuilder
from submitsafe.core.tools.docker_runner import DockerSandboxRunner
from submitsafe.core.tools.file_inspector import LocalFileInspector
from submitsafe.core.tools.pdf_reader import PyMuPDFReader
from submitsafe.core.tools.secret_scanner import GitleaksSecretScanner


@dataclass
class RunSession:
    thread_id: str
    status: str  # "awaiting_approval" | "completed"
    rubric: RubricSpec | None = None
    audit: AuditReport | None = None
    sandbox_results: list[SandboxRunResult] | None = None
    package_output: PackageOutput | None = None
    trace: RunTrace | None = None
    status_log: list[str] | None = None


class SubmitSafeEngine:
    """High-level orchestrator facade for CLI, Web UI, and benchmark scripts."""

    def __init__(
        self,
        config: AppConfig | None = None,
        config_manager: ConfigManager | None = None,
        memory: MemoryStoreProtocol | None = None,
        llm: LLMClientProtocol | None = None,
        pdf_reader: PDFReaderProtocol | None = None,
        file_inspector: FileInspectorProtocol | None = None,
        secret_scanner: SecretScannerProtocol | None = None,
        sandbox_runner: SandboxRunnerProtocol | None = None,
        archive_builder: ArchiveBuilderProtocol | None = None,
        audit_checks: list[AuditCheckProtocol] | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> None:
        self.config_manager = config_manager or ConfigManager()
        self.config = config or self.config_manager.load()
        self.memory: MemoryStoreProtocol = memory or SQLiteMemoryStore(self.config_manager.db_file)
        self.llm: LLMClientProtocol = llm or LiteLLMClient(self.config, on_event=on_progress)
        self.pdf_reader: PDFReaderProtocol = pdf_reader or PyMuPDFReader()
        self.file_inspector: FileInspectorProtocol = file_inspector or LocalFileInspector()
        self.secret_scanner: SecretScannerProtocol = secret_scanner or GitleaksSecretScanner()
        self.sandbox_runner: SandboxRunnerProtocol = sandbox_runner or DockerSandboxRunner(
            image=self.config.docker_image,
            cpp_image=self.config.cpp_docker_image,
            timeout_sec=self.config.docker_timeout_sec,
            memory_limit=self.config.docker_memory_limit,
        )
        self.archive_builder: ArchiveBuilderProtocol = archive_builder or StagingArchiveBuilder()

        self._checkpointer = MemorySaver(
            serde=JsonPlusSerializer(
                allowed_msgpack_modules=[
                    ("submitsafe.core.schemas", "ApprovalDecision"),
                    ("submitsafe.core.schemas", "AuditFinding"),
                    ("submitsafe.core.schemas", "AuditReport"),
                    ("submitsafe.core.schemas", "CheckCategory"),
                    ("submitsafe.core.schemas", "GroundedRule"),
                    ("submitsafe.core.schemas", "PackageOutput"),
                    ("submitsafe.core.schemas", "ProposedEdit"),
                    ("submitsafe.core.schemas", "RubricSpec"),
                    ("submitsafe.core.schemas", "RunTrace"),
                    ("submitsafe.core.schemas", "SandboxRunResult"),
                    ("submitsafe.core.schemas", "SecretMatch"),
                    ("submitsafe.core.schemas", "Severity"),
                    ("submitsafe.core.schemas", "WorkspaceSnapshot"),
                ]
            )
        )
        self._start_times: dict[str, float] = {}

        self._graph = build_coordinator_graph(
            rubric_agent=RubricParserAgent(self.pdf_reader, self.llm, self.memory),
            auditor_agent=WorkspaceAuditorAgent(
                file_inspector=self.file_inspector,
                secret_scanner=self.secret_scanner,
                llm=self.llm,
                memory=self.memory,
                checks=audit_checks,
            ),
            sandbox_agent=SandboxTesterAgent(self.sandbox_runner, self.llm),
            packager_agent=PackagerReporterAgent(self.archive_builder),
            llm=self.llm,
            checkpointer=self._checkpointer,
            on_progress=on_progress,
        )

    def start_run(
        self,
        project_dir: Path,
        rubric_pdf: Path,
        output_dir: Path | None = None,
        skip_sandbox: bool = False,
        eval_auto_approve: bool = False,
    ) -> RunSession:
        resolved_proj = project_dir.expanduser().resolve()
        resolved_rubric = rubric_pdf.expanduser().resolve()
        resolved_out = (
            output_dir.expanduser().resolve()
            if output_dir
            else resolved_proj.parent / f"{resolved_proj.name}_submitsafe_output"
        )

        run_id = uuid.uuid4().hex[:10]
        self._start_times[run_id] = time.monotonic()

        profile = self.memory.get_profile()
        student_id = profile.student_id or self.config.student_id
        student_name = profile.student_name or self.config.student_name

        trace = RunTrace(
            run_id=run_id,
            project_path=str(resolved_proj),
            rubric_path=str(resolved_rubric),
            llm_model=self.llm.model_name,
        )

        initial_state = {
            "run_id": run_id,
            "project_path": str(resolved_proj),
            "rubric_path": str(resolved_rubric),
            "output_dir": str(resolved_out),
            "student_id": student_id,
            "student_name": student_name,
            "skip_sandbox": skip_sandbox,
            "max_repair_retries": self.config.max_repair_retries,
            "eval_auto_approve": eval_auto_approve,
            "trace": trace,
            "status_log": [],
        }

        cfg = {"configurable": {"thread_id": run_id}}
        self._graph.invoke(initial_state, config=cfg)
        return self._snapshot_session(run_id)

    def resume_with_approval(self, thread_id: str, decision: ApprovalDecision) -> RunSession:
        cfg = {"configurable": {"thread_id": thread_id}}
        self._graph.invoke(Command(resume=decision), config=cfg)
        return self._snapshot_session(thread_id)

    def get_session(self, thread_id: str) -> RunSession:
        return self._snapshot_session(thread_id)

    def _snapshot_session(self, thread_id: str) -> RunSession:
        cfg = {"configurable": {"thread_id": thread_id}}
        snapshot = self._graph.get_state(cfg)
        values = snapshot.values
        is_waiting = bool(snapshot.next)

        trace = values.get("trace")
        if trace and not is_waiting and thread_id in self._start_times:
            trace.duration_sec = round(time.monotonic() - self._start_times[thread_id], 2)

        return RunSession(
            thread_id=thread_id,
            status="awaiting_approval" if is_waiting else "completed",
            rubric=values.get("rubric"),
            audit=values.get("audit"),
            sandbox_results=values.get("sandbox_results", []),
            package_output=values.get("package_output"),
            trace=trace,
            status_log=values.get("status_log", []),
        )
