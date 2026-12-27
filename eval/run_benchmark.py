"""Automated research benchmark runner for SubmitSafe.

Sweeps all synthetic assignments under `tests/sample_assignments/`, executes
SubmitSafe in `--eval-auto-approve` mode, and writes paper-ready CSV + Markdown
summary tables to `eval/results/`.
"""

from __future__ import annotations

import csv
import json
import time
from pathlib import Path

from submitsafe.core.engine import SubmitSafeEngine
from submitsafe.core.memory import SQLiteMemoryStore


def run_benchmark(
    dataset_dir: Path = Path("tests/sample_assignments"),
    results_dir: Path = Path("eval/results"),
    delay_sec: float = 2.0,
    skip_sandbox: bool = False,
) -> None:
    results_dir.mkdir(parents=True, exist_ok=True)
    # Use an isolated SQLite DB so benchmark runs never pollute the user's personal memory
    bench_memory = SQLiteMemoryStore(results_dir / "benchmark_memory.db")
    engine = SubmitSafeEngine(memory=bench_memory)

    rows: list[dict] = []
    for case_dir in sorted(p for p in dataset_dir.iterdir() if p.is_dir()):
        rubric_pdf = case_dir / "rubric.pdf"
        if not rubric_pdf.is_file():
            continue

        print(f"[Benchmark] Running {case_dir.name}...")
        session = engine.start_run(
            project_dir=case_dir,
            rubric_pdf=rubric_pdf,
            output_dir=results_dir / case_dir.name,
            skip_sandbox=skip_sandbox,
            eval_auto_approve=True,
        )
        if session.trace:
            rows.append(session.trace.model_dump())

        if delay_sec > 0:
            time.sleep(delay_sec)

    if not rows:
        print(f"No benchmark cases found in {dataset_dir} (each case folder needs a rubric.pdf).")
        return

    csv_path = results_dir / "benchmark_summary.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    json_path = results_dir / "benchmark_summary.json"
    json_path.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"Saved {len(rows)} benchmark run(s) to {csv_path}")


if __name__ == "__main__":
    run_benchmark()
