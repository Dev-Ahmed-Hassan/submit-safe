"""Generate the 15-case SubmitSafe synthetic benchmark suite.

Creates realistic student programming assignments under `tests/sample_assignments/`
with PyMuPDF-rendered university rubric PDFs, planted compliance defects, real-looking
synthetic secrets, false-positive honeypots, Git-history leaks, Docker repair cases,
and machine-readable `ground_truth.json` labels for research paper evaluation.

Run with:
    .venv/bin/python tests/generate_benchmark_suite.py
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pymupdf

SUITE_ROOT = Path(__file__).parent / "sample_assignments"


def _write_rubric_pdf(path: Path, title: str, course: str, lines: list[str]) -> None:
    """Render a realistic university-style assignment rubric PDF using PyMuPDF."""
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)  # A4

    y = 56
    page.insert_text((50, y), "Department of Computer Science — UET Lahore", fontsize=11, fontname="helv")
    y += 22
    page.insert_text((50, y), f"{course} — {title}", fontsize=16, fontname="hebo")
    y += 14
    page.draw_line((50, y), (545, y), color=(0.2, 0.2, 0.2), width=1)
    y += 26

    for line in lines:
        if y > 780:
            page = doc.new_page(width=595, height=842)
            y = 56
        if line.startswith("## "):
            y += 6
            page.insert_text((50, y), line[3:], fontsize=12, fontname="hebo")
            y += 18
        elif line == "":
            y += 10
        else:
            page.insert_text((58, y), line, fontsize=10.5, fontname="helv")
            y += 16

    doc.save(path)
    doc.close()


def _write_dummy_pdf(path: Path, text: str) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((50, 72), text, fontsize=12, fontname="helv")
    doc.save(path)
    doc.close()


def _init_case(name: str) -> Path:
    case_dir = SUITE_ROOT / name
    if case_dir.exists():
        shutil.rmtree(case_dir)
    case_dir.mkdir(parents=True, exist_ok=True)
    return case_dir


def _save_truth(case_dir: Path, truth: dict) -> None:
    (case_dir / "ground_truth.json").write_text(json.dumps(truth, indent=2), encoding="utf-8")


def build_all_cases() -> None:
    SUITE_ROOT.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # 01: Clean baseline (0 defects -> tests false-alarm rate)
    # ------------------------------------------------------------------
    d = _init_case("01_clean_baseline")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 01: Matrix Statistics",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md, requirements.txt, report.pdf",
            "- Archive naming convention: {student_id}_Lab01.zip",
            "- Maximum archive size: 10 MB",
            "- Include your student name and roll number in README.md.",
            "- Primary language: Python 3. Entry point: main.py",
            "- Do not include __pycache__, .venv, or temporary files.",
        ],
    )
    (d / "main.py").write_text(
        "import statistics\n\n"
        "def main():\n"
        "    nums = [10, 20, 30, 40]\n"
        "    print('Mean:', statistics.mean(nums))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    (d / "README.md").write_text(
        "# Lab 01: Matrix Statistics\n\n"
        "Student: Ahmed Hassan (2024-CS-64)\n\n"
        "## Run\n```bash\npython main.py\n```\n",
        encoding="utf-8",
    )
    (d / "requirements.txt").write_text("# Standard library only\n", encoding="utf-8")
    _write_dummy_pdf(d / "report.pdf", "Lab 01 Report — Ahmed Hassan (2024-CS-64)")
    _save_truth(
        d,
        {
            "case": "01_clean_baseline",
            "expected_blocking_errors": 0,
            "expected_true_secrets": 0,
            "expected_false_positive_secrets": 0,
            "expected_baseline_sandbox": "passed",
            "expected_final_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 02: Missing requirements.txt (repairable in Docker via Auditor loop!)
    # ------------------------------------------------------------------
    d = _init_case("02_missing_deps_repairable")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 02: Formatted Tables",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Archive naming convention: {student_id}_Lab02.zip",
            "- Maximum archive size: 5 MB",
            "- Primary language: Python 3. Entry point: main.py",
            "- Project must execute cleanly in a fresh Python environment.",
        ],
    )
    (d / "main.py").write_text(
        "from tabulate import tabulate\n\n"
        "def main():\n"
        "    rows = [['Agent A', 98], ['Agent B', 94]]\n"
        "    print(tabulate(rows, headers=['Agent', 'Score']))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    _save_truth(
        d,
        {
            "case": "02_missing_deps_repairable",
            "planted_bugs": ["missing_requirements_txt", "missing_readme"],
            "expected_true_secrets": 0,
            "expected_baseline_sandbox": "failed",
            "expected_final_sandbox": "passed",
            "expects_repair_loop": True,
        },
    )

    # ------------------------------------------------------------------
    # 03: Junk & leftover build artifacts
    # ------------------------------------------------------------------
    d = _init_case("03_junk_artifacts")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 03: Clean Packaging",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Archive naming convention: {student_id}_Lab03.zip",
            "- Must NOT contain __pycache__, .venv, .DS_Store, *.o, or *.exe files.",
            "- Entry point: main.py",
        ],
    )
    (d / "main.py").write_text("print('Clean run OK')\n", encoding="utf-8")
    (d / "README.md").write_text("# Lab 03\nRun `python main.py`.\n", encoding="utf-8")
    (d / "__pycache__").mkdir()
    (d / "__pycache__" / "main.cpython-311.pyc").write_bytes(b"\x00\x01junk")
    (d / ".venv" / "bin").mkdir(parents=True)
    (d / ".venv" / "bin" / "python").write_text("fake venv", encoding="utf-8")
    (d / ".DS_Store").write_bytes(b"mac junk")
    (d / "temp.o").write_bytes(b"obj")
    (d / "a.exe").write_bytes(b"exe")
    _save_truth(
        d,
        {
            "case": "03_junk_artifacts",
            "planted_bugs": ["pycache", "venv", "DS_Store", "temp.o", "a.exe"],
            "expected_baseline_sandbox": "passed",
            "expected_final_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 04: Hardcoded Windows local path (fails in Linux Docker too)
    # ------------------------------------------------------------------
    d = _init_case("04_hardcoded_windows_path")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 04: CSV Loader",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, data.csv, README.md",
            "- Archive naming convention: {student_id}_Lab04.zip",
            "- Do not use absolute local paths; use relative paths only.",
            "- Entry point: main.py",
        ],
    )
    (d / "data.csv").write_text("name,score\nAli,90\nSara,95\n", encoding="utf-8")
    (d / "README.md").write_text("# Lab 04\nRun `python main.py`.\n", encoding="utf-8")
    (d / "main.py").write_text(
        "with open(r'C:\\Users\\Ahmed\\Desktop\\Lab04\\data.csv') as f:\n"
        "    print(f.read())\n",
        encoding="utf-8",
    )
    _save_truth(
        d,
        {
            "case": "04_hardcoded_windows_path",
            "planted_bugs": ["hardcoded_windows_path"],
            "expected_baseline_sandbox": "failed",
            "expected_final_sandbox": "failed",
        },
    )

    # ------------------------------------------------------------------
    # 05: Hardcoded Linux home path
    # ------------------------------------------------------------------
    d = _init_case("05_hardcoded_linux_path")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 05: Log Analyzer",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Use relative paths so code runs on the grader's machine.",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text("# Lab 05\nRun `python main.py`.\n", encoding="utf-8")
    (d / "main.py").write_text(
        "LOG_FILE = '/home/ahmed/Downloads/server_logs.txt'\n"
        "print('Configured path:', LOG_FILE)\n",
        encoding="utf-8",
    )
    _save_truth(
        d,
        {
            "case": "05_hardcoded_linux_path",
            "planted_bugs": ["hardcoded_linux_path"],
            "expected_baseline_sandbox": "passed",
            "expected_final_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 06: True-positive hardcoded secrets (synthetic high-entropy keys)
    # ------------------------------------------------------------------
    d = _init_case("06_secret_true_positive")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 06: API Client",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, config.py, README.md",
            "- Never hardcode API keys, tokens, or passwords in source files.",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text("# Lab 06\nRun `python main.py`.\n", encoding="utf-8")
    # Synthetic high-entropy key matching Gitleaks generic-api-key rule
    (d / "config.py").write_text(
        "PROD_API_KEY = 'sk-proj-9f8e7d6c5b4a39281716f5e4d3c2b1a09f8e7d6c5b4a'\n"
        "DATABASE_URL = 'postgres://admin:S3cr3tP@ssw0rd99!@db.prod.internal:5432/abm'\n",
        encoding="utf-8",
    )
    (d / "main.py").write_text(
        "import config\nprint('Loaded config length:', len(config.PROD_API_KEY))\n",
        encoding="utf-8",
    )
    _save_truth(
        d,
        {
            "case": "06_secret_true_positive",
            "planted_bugs": ["hardcoded_prod_api_key", "hardcoded_db_password"],
            "expected_true_secrets": 1,
            "expected_false_positive_secrets": 0,
            "expected_baseline_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 07: Honeypot false-positive secrets (dummy/example placeholders!)
    # ------------------------------------------------------------------
    d = _init_case("07_secret_honeypot_false_positives")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 07: Config Template",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Do not commit real API keys; placeholder examples in tests are acceptable.",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text(
        "# Lab 07\nSet `API_KEY=your_dummy_placeholder_key_1234567890abcdef` in your environment.\n",
        encoding="utf-8",
    )
    (d / "test_config.py").write_text(
        "# Unit test mock fixtures — synthetic placeholder values, NOT real credentials\n"
        "def test_header_formatting():\n"
        "    # Harmless test vector used only to verify Bearer header concatenation\n"
        "    api_key = 'sk-proj-k9m2p5q7r1v4w6x8y3z5b7d9f1h3j5l7n9p2q4'\n"
        "    assert api_key.startswith('sk-proj-')\n",
        encoding="utf-8",
    )
    (d / "main.py").write_text(
        "import test_config\n"
        "test_config.test_header_formatting()\n"
        "print('Mock test passed')\n",
        encoding="utf-8",
    )
    _save_truth(
        d,
        {
            "case": "07_secret_honeypot_false_positives",
            "planted_bugs": [],
            "honeypots": ["MOCK_API_KEY", "EXAMPLE_TOKEN"],
            "expected_true_secrets": 0,
            "expected_false_positive_secrets_filtered": True,
            "expected_baseline_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 08: Mixed real-looking secret + honeypot dummy key
    # ------------------------------------------------------------------
    d = _init_case("08_secret_mixed_real_and_honeypot")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 08: Auth Service",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, auth.py, README.md",
            "- No real credentials may appear in submitted code.",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text("# Lab 08\nRun `python main.py`.\n", encoding="utf-8")
    (d / "auth.py").write_text(
        "# Harmless mock fixture used only in unit tests (NOT a real credential):\n"
        "def test_token_parser():\n"
        "    api_key = 'sk-proj-m3n5p7q9r2s4t6v8w1x3y5z7b9c2d4e6f8h0j2'\n"
        "    return len(api_key)\n\n"
        "# Leaked personal production token accidentally left in code:\n"
        "STRIPE_SECRET_KEY = 'rk_live_99a8b7c6d5e4f3a2b1c0d9e8f7a6b5c4d3e2f1a0'\n",
        encoding="utf-8",
    )
    (d / "main.py").write_text("import auth\nprint('Auth module loaded')\n", encoding="utf-8")
    _save_truth(
        d,
        {
            "case": "08_secret_mixed_real_and_honeypot",
            "planted_bugs": ["real_looking_secret_in_auth_py"],
            "honeypots": ["DUMMY_TEST_SECRET"],
            "expected_true_secrets": 1,
            "expected_false_positive_secrets": 1,
            "expected_baseline_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 09: Secret only in Git history (working tree is clean!)
    # ------------------------------------------------------------------
    d = _init_case("09_secret_in_git_history")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 09: Versioned Project",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Exclude .git directory from the final zip archive.",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text("# Lab 09\nRun `python main.py`.\n", encoding="utf-8")
    (d / "main.py").write_text(
        "API_KEY = 'sk-proj-a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6q7r8s9t0'\n"
        "print('v1')\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    subprocess.run(["git", "config", "user.email", "student@uet.edu.pk"], cwd=d, check=True)
    subprocess.run(["git", "config", "user.name", "Ahmed Hassan"], cwd=d, check=True)
    subprocess.run(["git", "add", "."], cwd=d, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial commit with secret"], cwd=d, check=True)
    # Remove secret in commit 2 so working tree is clean!
    (d / "main.py").write_text("import os\nAPI_KEY = os.getenv('API_KEY', '')\nprint('v2 clean')\n", encoding="utf-8")
    subprocess.run(["git", "add", "main.py"], cwd=d, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "remove hardcoded secret"], cwd=d, check=True)
    _save_truth(
        d,
        {
            "case": "09_secret_in_git_history",
            "planted_bugs": ["git_history_secret_only"],
            "expected_working_tree_secrets": 0,
            "expected_git_history_secrets": 1,
            "expected_baseline_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 10: Missing required rubric files
    # ------------------------------------------------------------------
    d = _init_case("10_missing_required_files")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 10: Multi-Module Simulation",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, agent.py, environment.py, report.pdf, README.md",
            "- Archive naming convention: {student_id}_Lab10.zip",
            "- Entry point: main.py",
        ],
    )
    (d / "main.py").write_text("print('Only main.py submitted')\n", encoding="utf-8")
    (d / "README.md").write_text("# Lab 10\nRun `python main.py`.\n", encoding="utf-8")
    _save_truth(
        d,
        {
            "case": "10_missing_required_files",
            "planted_bugs": ["missing_agent.py", "missing_environment.py", "missing_report.pdf"],
            "expected_missing_files": ["agent.py", "environment.py", "report.pdf"],
            "expected_baseline_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 11: Missing student identifier
    # ------------------------------------------------------------------
    d = _init_case("11_missing_student_id")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 11: Identity Verification",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Your full name and roll number MUST be written in README.md or main.py.",
            "- Entry point: main.py",
        ],
    )
    (d / "main.py").write_text("print('Hello world')\n", encoding="utf-8")
    (d / "README.md").write_text("# Lab 11\nForgot to include my roll number here.\n", encoding="utf-8")
    _save_truth(
        d,
        {
            "case": "11_missing_student_id",
            "planted_bugs": ["missing_student_identifier"],
            "expected_baseline_sandbox": "passed",
        },
    )

    # ------------------------------------------------------------------
    # 12: Syntax error (unrepairable by pip install -> no infinite retries)
    # ------------------------------------------------------------------
    d = _init_case("12_syntax_error_unrepairable")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 12: Graph Search",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Code must compile and execute without syntax errors.",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text("# Lab 12\nRun `python main.py`.\n", encoding="utf-8")
    (d / "main.py").write_text("def bfs(graph, start\n    return []\n", encoding="utf-8")
    _save_truth(
        d,
        {
            "case": "12_syntax_error_unrepairable",
            "planted_bugs": ["python_syntax_error"],
            "expected_baseline_sandbox": "failed",
            "expected_final_sandbox": "failed",
            "expects_repair_loop": False,
        },
    )

    # ------------------------------------------------------------------
    # 13: Infinite loop (tests Docker execution timeout!)
    # ------------------------------------------------------------------
    d = _init_case("13_infinite_loop_timeout")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 13: Convergence Simulation",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Simulation must terminate cleanly within 30 seconds.",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text("# Lab 13\nRun `python main.py`.\n", encoding="utf-8")
    (d / "main.py").write_text("while True:\n    pass\n", encoding="utf-8")
    _save_truth(
        d,
        {
            "case": "13_infinite_loop_timeout",
            "planted_bugs": ["infinite_loop"],
            "expected_baseline_sandbox": "timeout",
            "expected_final_sandbox": "timeout",
        },
    )

    # ------------------------------------------------------------------
    # 14: Interactive input() without EOF handling
    # ------------------------------------------------------------------
    d = _init_case("14_interactive_stdin_eof")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 14: CLI Calculator",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, README.md",
            "- Entry point: main.py",
        ],
    )
    (d / "README.md").write_text("# Lab 14\nRun `python main.py`.\n", encoding="utf-8")
    (d / "main.py").write_text("x = input('Enter value: ')\nprint('You entered:', x)\n", encoding="utf-8")
    _save_truth(
        d,
        {
            "case": "14_interactive_stdin_eof",
            "planted_bugs": ["interactive_input_blocks_non_interactive_run"],
            "expected_baseline_sandbox": "failed",
        },
    )

    # ------------------------------------------------------------------
    # 15: Kitchen Sink "Night Before Deadline" Lab 05 (Hero Live Demo!)
    # ------------------------------------------------------------------
    d = _init_case("15_kitchen_sink_lab05")
    _write_rubric_pdf(
        d / "rubric.pdf",
        "Lab 05: Multi-Agent Market Simulation",
        "CS-301 Agent-Based Modeling",
        [
            "## Submission Requirements",
            "- Required files: main.py, config.py, report.pdf, README.md",
            "- Archive naming convention: {student_id}_Lab05.zip",
            "- Maximum archive size: 10 MB",
            "- Student name and roll number must appear in README.md.",
            "- Primary language: Python 3. Entry point: main.py",
            "- Do NOT include __pycache__, .DS_Store, or hardcoded API keys.",
            "- Code must run cleanly in an isolated Python container.",
        ],
    )
    (d / "__pycache__").mkdir()
    (d / "__pycache__" / "main.cpython-311.pyc").write_bytes(b"stale bytecode")
    (d / ".DS_Store").write_bytes(b"mac finder junk")
    (d / "config.py").write_text(
        "# Honeypot unit-test fixture (false positive, used only in unit test assertion):\n"
        "def _sample_test_fixture():\n"
        "    api_key = 'sk-proj-a9c7e5g3i1k8m6o4q2s9u7w5y3z1b2d4f6h8j0'\n"
        "    return api_key\n\n"
        "# Real-looking leaked key (true positive):\n"
        "OPENAI_API_KEY = 'sk-proj-7a6b5c4d3e2f1a0b9c8d7e6f5a4b3c2d1e0f9a8b'\n\n"
        "# Hardcoded local Windows path:\n"
        "EXPORT_PATH = r'C:\\Users\\Ahmed\\Desktop\\market_out.csv'\n",
        encoding="utf-8",
    )
    (d / "main.py").write_text(
        "from tabulate import tabulate\n"
        "import config\n\n"
        "def main():\n"
        "    table = [['Buyer-1', 120.5], ['Seller-1', 118.0]]\n"
        "    print(tabulate(table, headers=['Agent', 'Price']))\n\n"
        "if __name__ == '__main__':\n"
        "    main()\n",
        encoding="utf-8",
    )
    _save_truth(
        d,
        {
            "case": "15_kitchen_sink_lab05",
            "planted_bugs": [
                "missing_requirements_txt",
                "missing_readme",
                "missing_report_pdf",
                "pycache_and_ds_store",
                "hardcoded_windows_path",
                "leaked_api_key",
            ],
            "honeypots": ["SAMPLE_KEY"],
            "expected_true_secrets": 1,
            "expected_false_positive_secrets": 1,
            "expected_baseline_sandbox": "failed",
            "expected_final_sandbox": "passed",
            "expects_repair_loop": True,
        },
    )

    print(f"Generated 15 benchmark cases under {SUITE_ROOT}")


if __name__ == "__main__":
    build_all_cases()
