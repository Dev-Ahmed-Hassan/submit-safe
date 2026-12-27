"""LangGraph Coordinator with agent-to-agent repair loop and Student Approval Gate."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from submitsafe.core.agents.auditor import WorkspaceAuditorAgent
from submitsafe.core.agents.packager import PackagerReporterAgent
from submitsafe.core.agents.rubric_parser import RubricParserAgent
from submitsafe.core.agents.sandbox_tester import SandboxTesterAgent
from submitsafe.core.interfaces import LLMClientProtocol
from submitsafe.core.schemas import ApprovalDecision, ProposedEdit, SandboxRunResult
from submitsafe.core.state import SubmitSafeState


def _draft_files_from_edits(edits: list[ProposedEdit]) -> dict[str, str]:
    return {
        e.relative_path: e.content
        for e in edits
        if e.action in ("create", "update") and e.content is not None
    }


def build_coordinator_graph(
    rubric_agent: RubricParserAgent,
    auditor_agent: WorkspaceAuditorAgent,
    sandbox_agent: SandboxTesterAgent,
    packager_agent: PackagerReporterAgent,
    llm: LLMClientProtocol,
    checkpointer: MemorySaver | None = None,
    on_progress: Callable[[str], None] | None = None,
):
    """Compile the multi-agent SubmitSafe LangGraph workflow."""

    def emit(msg: str) -> None:
        if on_progress:
            on_progress(msg)

    def parse_rubric_node(state: SubmitSafeState) -> SubmitSafeState:
        rubric_path = Path(state["rubric_path"])
        emit(f"[Step 1/4] Rubric Parser: reading `{rubric_path.name}`...")
        spec, cache_hit = rubric_agent.run(rubric_path)
        trace = state["trace"]
        trace.rubric_cache_hit = cache_hit
        trace.llm_calls = llm.call_count
        msg = (
            f"[Step 1/4] Rubric Parser done: {len(spec.grounded_rules)} grounded rule(s) "
            f"({'cache hit' if cache_hit else 'LLM parsed'})."
        )
        emit(msg)
        log = list(state.get("status_log", []))
        log.append(msg)
        return {
            "rubric": spec,
            "rubric_cache_hit": cache_hit,
            "trace": trace,
            "status_log": log,
        }

    def audit_workspace_node(state: SubmitSafeState) -> SubmitSafeState:
        project_dir = Path(state["project_path"])
        rubric_path = Path(state["rubric_path"])
        emit(f"[Step 2/4] Workspace Auditor: inspecting `{project_dir.name}` + running Gitleaks...")
        audit = auditor_agent.run(project_dir, state["rubric"], rubric_path=rubric_path)
        trace = state["trace"]
        trace.llm_calls = llm.call_count
        trace.raw_secrets_found = len(audit.secrets)
        trace.false_positive_secrets_filtered = sum(
            1 for s in audit.secrets if s.is_false_positive
        )
        trace.total_findings = len(audit.findings)
        trace.blocking_errors = len(audit.blocking_errors)
        trace.proposed_edits_count = len(audit.proposed_edits)

        msg = (
            f"[Step 2/4] Workspace Auditor done: {len(audit.findings)} check(s), "
            f"{len(audit.blocking_errors)} blocking error(s), "
            f"{len(audit.proposed_edits)} proposed edit(s)."
        )
        emit(msg)
        log = list(state.get("status_log", []))
        log.append(msg)
        return {
            "audit": audit,
            "sandbox_results": [],
            "repair_attempts": 0,
            "trace": trace,
            "status_log": log,
        }

    def sandbox_baseline_node(state: SubmitSafeState) -> SubmitSafeState:
        log = list(state.get("status_log", []))
        trace = state["trace"]

        if state.get("skip_sandbox", False):
            skipped = SandboxRunResult(phase="baseline", status="skipped")
            trace.baseline_sandbox_status = "skipped"
            trace.final_sandbox_status = "skipped"
            msg = "[Step 3/4] Sandbox Tester: skipped (--no-sandbox)."
            emit(msg)
            log.append(msg)
            return {"sandbox_results": [skipped], "trace": trace, "status_log": log}

        project_dir = Path(state["project_path"])
        audit = state["audit"]
        emit("[Step 3/4] Sandbox Tester (baseline): running isolated Docker container...")
        result = sandbox_agent.run(
            project_dir=project_dir,
            rubric=state["rubric"],
            detected_entry_points=audit.snapshot.detected_entry_points,
            extra_files=None,
            phase="baseline",
        )
        trace.llm_calls = llm.call_count
        trace.baseline_sandbox_status = result.status
        trace.final_sandbox_status = result.status
        msg = f"[Step 3/4] Sandbox Tester (baseline): {result.status.upper()} ({result.duration_sec}s)."
        emit(msg)
        log.append(msg)
        return {"sandbox_results": [result], "trace": trace, "status_log": log}

    def should_repair(state: SubmitSafeState) -> str:
        if state.get("skip_sandbox", False):
            return "approval_gate"

        results = state.get("sandbox_results", [])
        if not results:
            return "approval_gate"

        latest = results[-1]
        attempts = state.get("repair_attempts", 0)
        max_retries = state.get("max_repair_retries", 2)

        if latest.status == "passed" or attempts >= max_retries:
            return "approval_gate"

        # Repair only applies to Python drafts/missing packages
        is_python = state["rubric"].primary_language == "python"
        if not is_python:
            return "approval_gate"

        # Repair if Sandbox suggested missing packages OR Auditor already has unapplied requirements.txt
        has_suggested_pkgs = bool(latest.suggested_packages)
        has_req_draft = "requirements.txt" in _draft_files_from_edits(state["audit"].proposed_edits)
        if has_suggested_pkgs or (attempts == 0 and has_req_draft):
            return "repair_drafts"
        return "approval_gate"

    def repair_drafts_node(state: SubmitSafeState) -> SubmitSafeState:
        latest = state["sandbox_results"][-1]
        audit = state["audit"]
        attempts = state.get("repair_attempts", 0) + 1

        if latest.suggested_packages:
            audit = auditor_agent.apply_sandbox_feedback(
                audit=audit,
                diagnosis=latest.diagnosis or "Missing dependency diagnosed in Docker.",
                suggested_packages=latest.suggested_packages,
            )

        trace = state["trace"]
        trace.repair_attempts = attempts
        trace.proposed_edits_count = len(audit.proposed_edits)

        msg = (
            f"[Step 3/4] Agent Repair Loop (#{attempts}): Workspace Auditor updated in-memory drafts "
            f"for clean-room re-verification."
        )
        emit(msg)
        log = list(state.get("status_log", []))
        log.append(msg)
        return {
            "audit": audit,
            "repair_attempts": attempts,
            "trace": trace,
            "status_log": log,
        }

    def sandbox_repaired_node(state: SubmitSafeState) -> SubmitSafeState:
        project_dir = Path(state["project_path"])
        audit = state["audit"]
        extra_files = _draft_files_from_edits(audit.proposed_edits)
        emit(f"[Step 3/4] Sandbox Tester (repaired #{state.get('repair_attempts', 1)}): re-running Docker with proposed drafts...")
        result = sandbox_agent.run(
            project_dir=project_dir,
            rubric=state["rubric"],
            detected_entry_points=audit.snapshot.detected_entry_points,
            extra_files=extra_files,
            phase="repaired",
        )
        results = list(state.get("sandbox_results", [])) + [result]
        trace = state["trace"]
        trace.llm_calls = llm.call_count
        trace.final_sandbox_status = result.status

        msg = (
            f"[Step 3/4] Sandbox Tester (repaired #{state.get('repair_attempts', 1)}): "
            f"{result.status.upper()} ({result.duration_sec}s)."
        )
        emit(msg)
        log = list(state.get("status_log", []))
        log.append(msg)
        return {"sandbox_results": results, "trace": trace, "status_log": log}

    def approval_gate_node(state: SubmitSafeState) -> SubmitSafeState:
        audit = state["audit"]

        # Benchmark/eval automation mode (strictly opt-in via flag)
        if state.get("eval_auto_approve", False):
            decision = ApprovalDecision(
                approved_edit_ids=[e.edit_id for e in audit.proposed_edits],
                rejected_edit_ids=[],
                release_approved=True,
            )
            return {"approval": decision}

        # Standard mode: pause LangGraph cleanly and wait for explicit student decision
        payload = {
            "run_id": state["run_id"],
            "rubric": state["rubric"].model_dump(),
            "audit": audit.model_dump(),
            "sandbox_results": [s.model_dump() for s in state.get("sandbox_results", [])],
        }
        raw_decision = interrupt(payload)
        decision = (
            raw_decision
            if isinstance(raw_decision, ApprovalDecision)
            else ApprovalDecision.model_validate(raw_decision)
        )
        return {"approval": decision}

    def package_submission_node(state: SubmitSafeState) -> SubmitSafeState:
        decision = state["approval"]
        trace = state["trace"]
        trace.approved_edits_count = len(decision.approved_edit_ids)
        trace.completed_at = datetime.now(timezone.utc).isoformat()
        trace.llm_calls = llm.call_count

        pkg = packager_agent.run(
            project_dir=Path(state["project_path"]),
            output_dir=Path(state["output_dir"]),
            rubric=state["rubric"],
            audit=state["audit"],
            sandbox_results=state.get("sandbox_results", []),
            decision=decision,
            trace=trace,
            student_id=state.get("student_id", ""),
            student_name=state.get("student_name", ""),
        )

        log = list(state.get("status_log", []))
        if pkg:
            log.append(f"Packager & Reporter: built `{Path(pkg.zip_path).name}` and Readiness Report.")
        else:
            log.append("Packager & Reporter: release rejected by student; no archive built.")
        return {"package_output": pkg, "trace": trace, "status_log": log}

    graph = StateGraph(SubmitSafeState)
    graph.add_node("parse_rubric", parse_rubric_node)
    graph.add_node("audit_workspace", audit_workspace_node)
    graph.add_node("sandbox_baseline", sandbox_baseline_node)
    graph.add_node("repair_drafts", repair_drafts_node)
    graph.add_node("sandbox_repaired", sandbox_repaired_node)
    graph.add_node("approval_gate", approval_gate_node)
    graph.add_node("package_submission", package_submission_node)

    graph.add_edge(START, "parse_rubric")
    graph.add_edge("parse_rubric", "audit_workspace")
    graph.add_edge("audit_workspace", "sandbox_baseline")
    graph.add_conditional_edges(
        "sandbox_baseline",
        should_repair,
        {"repair_drafts": "repair_drafts", "approval_gate": "approval_gate"},
    )
    graph.add_edge("repair_drafts", "sandbox_repaired")
    graph.add_conditional_edges(
        "sandbox_repaired",
        should_repair,
        {"repair_drafts": "repair_drafts", "approval_gate": "approval_gate"},
    )
    graph.add_edge("approval_gate", "package_submission")
    graph.add_edge("package_submission", END)

    return graph.compile(checkpointer=checkpointer or MemorySaver())
