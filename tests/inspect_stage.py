"""Interactive stage-by-stage inspector for SubmitSafe.

Lets you run and inspect ONE stage at a time with full visibility into inputs,
prompts, and outputs before moving to the next stage.

Usage:
    .venv/bin/python tests/inspect_stage.py stage1 <rubric.pdf>
    .venv/bin/python tests/inspect_stage.py stage2 <project_dir> <rubric.pdf>
    .venv/bin/python tests/inspect_stage.py stage3 <project_dir>
    .venv/bin/python tests/inspect_stage.py stage5 <project_dir> [timeout_sec]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from submitsafe.core.agents.auditor import AUDITOR_SYSTEM_PROMPT, AuditorLLMResponse, _read_snippet
from submitsafe.core.agents.checks import DEFAULT_AUDIT_CHECKS
from submitsafe.core.agents.rubric_parser import RUBRIC_SYSTEM_PROMPT, RubricParserAgent
from submitsafe.core.agents.sandbox_tester import SandboxTesterAgent
from submitsafe.core.config import ConfigManager
from submitsafe.core.llm import LiteLLMClient
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import RubricSpec
from submitsafe.core.tools.docker_runner import DockerSandboxRunner
from submitsafe.core.tools.file_inspector import LocalFileInspector
from submitsafe.core.tools.pdf_reader import PyMuPDFReader
from submitsafe.core.tools.secret_scanner import GitleaksSecretScanner


def run_stage1(pdf_path: Path) -> None:
    reader = PyMuPDFReader()
    doc = reader.read(pdf_path)

    print("=" * 70)
    print(f"STAGE 1A — PyMuPDF EXTRACTION ({pdf_path.name}, {doc.page_count} page(s))")
    print(f"SHA-256: {doc.sha256[:16]}...")
    print("=" * 70)
    print(doc.full_text)

    print("\n" + "=" * 70)
    print("STAGE 1B — SYSTEM PROMPT SENT TO LLM")
    print("=" * 70)
    print(RUBRIC_SYSTEM_PROMPT.strip())

    cm = ConfigManager()
    cfg = cm.load()
    llm = LiteLLMClient(cfg, on_event=lambda msg: print(f"[LLM] {msg}"))
    mem = SQLiteMemoryStore(cm.db_file)
    agent = RubricParserAgent(reader, llm, mem)

    print("\n" + "=" * 70)
    print("STAGE 1C — LIVE LLM STRUCTURED OUTPUT (bypassing cache)")
    print("=" * 70)
    spec, _ = agent.run(pdf_path, bypass_cache=True)
    print(spec.model_dump_json(indent=2))

    print("\n" + "=" * 70)
    print("STAGE 1D — CACHE VERIFICATION (2nd call should be instant, 0 LLM calls)")
    print("=" * 70)
    calls_before = llm.call_count
    _, cache_hit = agent.run(pdf_path, bypass_cache=False)
    print(f"cache_hit={cache_hit} | extra_llm_calls={llm.call_count - calls_before}")


def run_stage2(project_dir: Path, rubric_pdf: Path) -> None:
    cm = ConfigManager()
    cfg = cm.load()
    mem = SQLiteMemoryStore(cm.db_file)
    profile = mem.get_profile()
    reader = PyMuPDFReader()
    llm = LiteLLMClient(cfg, on_event=lambda msg: print(f"[LLM] {msg}"))
    spec, cache_hit = RubricParserAgent(reader, llm, mem).run(rubric_pdf)

    print("=" * 70)
    print(f"STAGE 2A — WORKSPACE SNAPSHOT (NO AI CALLS) — {project_dir}")
    print(f"Rubric: {spec.assignment_title} (cache_hit={cache_hit})")
    print("=" * 70)
    snapshot = LocalFileInspector().inspect(project_dir, forbidden_patterns=spec.forbidden_patterns)
    print(snapshot.model_dump_json(indent=2))

    print("\n" + "=" * 70)
    print("STAGE 2B — 7 COMPOSABLE DETERMINISTIC CHECKS (NO AI CALLS)")
    print("=" * 70)
    all_edits = []
    for chk in DEFAULT_AUDIT_CHECKS:
        findings, edits = chk.run(project_dir, snapshot, spec, profile)
        all_edits.extend(edits)
        print(f"\n[{chk.name}] -> {len(findings)} finding(s), {len(edits)} proposed edit(s)")
        for f in findings:
            tag = "PASS" if f.passed else f.severity.value.upper()
            loc = f" ({f.file_path})" if f.file_path else ""
            print(f"  - {tag}{loc}: {f.message}")

    print("\n" + "=" * 70)
    print("STAGE 2C — IN-MEMORY PROPOSED EDITS FROM DETERMINISTIC CHECKS")
    print("=" * 70)
    print(json.dumps([e.model_dump() for e in all_edits], indent=2))


def run_stage3(project_dir: Path) -> None:
    scanner = GitleaksSecretScanner()
    matches = scanner.scan(project_dir)

    print("=" * 70)
    print(f"STAGE 3A — RAW GITLEAKS MATCHES ({len(matches)} found) — {project_dir}")
    print("=" * 70)
    for m in matches:
        print(
            f"- [{m.match_id}] loc={m.location_type} | rule={m.rule_id} | "
            f"{m.file_path}:{m.line_number} | redacted={m.redacted_secret}"
        )

    if not matches:
        print("(No secrets found — 0 LLM calls needed.)")
        return

    print("\n" + "=" * 70)
    print("STAGE 3B — CODE SNIPPETS EXTRACTED FOR LLM FILTER")
    print("=" * 70)
    parts = ["--- GITLEAKS SECRET MATCHES TO EVALUATE ---"]
    for m in matches:
        snippet = _read_snippet(
            project_dir,
            m.file_path,
            m.line_number,
            location_type=m.location_type,
            commit_sha=m.commit_sha,
            raw_secret=m.secret_fingerprint,
            redacted_secret=m.redacted_secret,
        )
        block = (
            f"match_id={m.match_id} | rule={m.rule_id} | loc={m.location_type} "
            f"| file={m.file_path}:{m.line_number} | redacted={m.redacted_secret}\n"
            f"Snippet:\n{snippet}\n"
        )
        print(block)
        parts.append(block)

    cm = ConfigManager()
    llm = LiteLLMClient(cm.load(), on_event=lambda msg: print(f"[LLM] {msg}"))
    print("=" * 70)
    print("STAGE 3C — LIVE LLM FALSE-POSITIVE FILTER DECISIONS")
    print("=" * 70)
    resp = llm.generate_structured(
        system_prompt=AUDITOR_SYSTEM_PROMPT,
        user_prompt="\n".join(parts),
        response_model=AuditorLLMResponse,
    )
    print(json.dumps([d.model_dump() for d in resp.secret_decisions], indent=2))


def run_stage5(project_dir: Path, timeout_sec: int = 10) -> None:
    cm = ConfigManager()
    cfg = cm.load()
    snap = LocalFileInspector().inspect(project_dir)
    runner = DockerSandboxRunner(
        image=cfg.docker_image,
        timeout_sec=timeout_sec,
        memory_limit=cfg.docker_memory_limit,
    )
    llm = LiteLLMClient(cfg, on_event=lambda msg: print(f"[LLM] {msg}"))
    agent = SandboxTesterAgent(runner, llm)
    rubric = RubricSpec(
        assignment_title=project_dir.name,
        primary_language="python",
        entry_point_hint=snap.detected_entry_points[0] if snap.detected_entry_points else None,
    )

    print("=" * 70)
    print(f"STAGE 5A — BASELINE DOCKER RUN ({project_dir.name}, timeout={timeout_sec}s)")
    print("=" * 70)
    base = agent.run(project_dir, rubric, snap.detected_entry_points, phase="baseline")
    print(base.model_dump_json(indent=2))

    if base.status != "passed" and base.suggested_packages:
        print("\n" + "=" * 70)
        print(f"STAGE 5B — REPAIR LOOP RE-VERIFICATION (installing: {base.suggested_packages})")
        print("=" * 70)
        extra = {"requirements.txt": "\n".join(base.suggested_packages) + "\n"}
        repaired = agent.run(
            project_dir, rubric, snap.detected_entry_points, extra_files=extra, phase="repaired"
        )
        print(repaired.model_dump_json(indent=2))
    elif base.status != "passed":
        print("\n[Stage 5B] No pip packages suggested -> Repair Loop correctly skipped (no wasted retries).")


def main() -> None:
    if len(sys.argv) < 3:
        print("Usage:")
        print("  .venv/bin/python tests/inspect_stage.py stage1 <path/to/rubric.pdf>")
        print("  .venv/bin/python tests/inspect_stage.py stage2 <project_dir> <path/to/rubric.pdf>")
        print("  .venv/bin/python tests/inspect_stage.py stage3 <project_dir>")
        print("  .venv/bin/python tests/inspect_stage.py stage5 <project_dir> [timeout_sec]")
        sys.exit(1)

    stage = sys.argv[1].lower()
    if stage == "stage1":
        run_stage1(Path(sys.argv[2]))
    elif stage == "stage2":
        if len(sys.argv) < 4:
            print("Usage: .venv/bin/python tests/inspect_stage.py stage2 <project_dir> <path/to/rubric.pdf>")
            sys.exit(1)
        run_stage2(Path(sys.argv[2]), Path(sys.argv[3]))
    elif stage == "stage3":
        run_stage3(Path(sys.argv[2]))
    elif stage == "stage5":
        t = int(sys.argv[3]) if len(sys.argv) >= 4 else 10
        run_stage5(Path(sys.argv[2]), timeout_sec=t)
    else:
        print(f"Unknown stage: {stage}")
        sys.exit(1)


if __name__ == "__main__":
    main()
