"""SubmitSafe Command-Line Interface (Typer + Rich)."""

from __future__ import annotations

from pathlib import Path

import typer
from rich.console import Console
from rich.panel import Panel
from rich.prompt import Confirm, Prompt
from rich.table import Table

from submitsafe import __version__
from submitsafe.core.config import PROVIDER_DEFAULT_MODELS, ConfigManager
from submitsafe.core.doctor import run_doctor
from submitsafe.core.engine import SubmitSafeEngine
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import ApprovalDecision, StudentProfile
from submitsafe.core.verdict import compute_verdict

app = typer.Typer(
    name="submitsafe",
    help="SubmitSafe — Agentic AI for pre-submission compliance checking of student assignments.",
    no_args_is_help=True,
)
memory_app = typer.Typer(help="Inspect or wipe local SubmitSafe memory (privacy control).")
app.add_typer(memory_app, name="memory")

console = Console()


@app.command()
def version() -> None:
    """Show the installed SubmitSafe version."""
    console.print(f"SubmitSafe v{__version__}")


@app.command()
def init() -> None:
    """Interactive 30-second setup wizard for SubmitSafe."""
    cm = ConfigManager()
    cfg = cm.load()

    console.print(
        Panel.fit(
            "[bold cyan]SubmitSafe Setup Wizard[/bold cyan]\n"
            "Settings are stored locally in your OS user config directory (never in assignment folders).",
            border_style="cyan",
        )
    )

    student_name = Prompt.ask("Your full name", default=cfg.student_name or "")
    student_id = Prompt.ask("Your roll number / student ID (e.g. 2024-CS-64)", default=cfg.student_id or "")
    default_course = Prompt.ask("Default course name (optional)", default=cfg.default_course or "")

    provider = Prompt.ask(
        "LLM provider",
        choices=["gemini", "groq", "ollama"],
        default=cfg.llm_provider,
    )
    default_model = PROVIDER_DEFAULT_MODELS[provider]
    model = Prompt.ask("LLM model", default=default_model)

    cfg.student_name = student_name.strip()
    cfg.student_id = student_id.strip()
    cfg.default_course = default_course.strip()
    cfg.llm_provider = provider  # type: ignore[assignment]
    cfg.llm_model = model.strip()

    if provider == "gemini":
        key = Prompt.ask(
            "Gemini API key (free at https://aistudio.google.com/apikey)",
            password=True,
            default=cfg.gemini_api_key,
        )
        cfg.gemini_api_key = key.strip()
    elif provider == "groq":
        key = Prompt.ask(
            "Groq API key (free at https://console.groq.com/keys)",
            password=True,
            default=cfg.groq_api_key,
        )
        cfg.groq_api_key = key.strip()
    else:
        base = Prompt.ask("Ollama API base URL", default=cfg.ollama_api_base)
        cfg.ollama_api_base = base.strip()

    saved_path = cm.save(cfg)

    mem = SQLiteMemoryStore(cm.db_file)
    mem.save_profile(
        StudentProfile(
            student_name=cfg.student_name,
            student_id=cfg.student_id,
            default_course=cfg.default_course,
        )
    )

    console.print(f"\n[green]Saved configuration to[/green] {saved_path}")
    console.print("Running environment check (`submitsafe doctor`)...\n")
    doctor(no_sandbox=False)


@app.command()
def doctor(
    no_sandbox: bool = typer.Option(
        False, "--no-sandbox", help="Do not treat Docker as a blocking requirement."
    ),
) -> None:
    """Check Python, LLM config, Gitleaks, and Docker readiness."""
    report = run_doctor(require_sandbox=not no_sandbox)

    table = Table(title=f"SubmitSafe Doctor ({report.os_name})")
    table.add_column("Component", style="bold")
    table.add_column("Status")
    table.add_column("Details")
    table.add_column("Fix Hint")

    color_map = {"ok": "green", "warning": "yellow", "error": "red"}
    for c in report.checks:
        color = color_map[c.status]
        table.add_row(
            c.name,
            f"[{color}]{c.status.upper()}[/{color}]",
            c.detail,
            c.fix_hint or "—",
        )

    console.print(table)
    if not report.is_ready:
        raise typer.Exit(code=1)


@app.command()
def check(
    project_dir: Path = typer.Argument(
        ..., exists=True, file_okay=False, dir_okay=True, help="Path to your assignment folder."
    ),
    rubric: Path = typer.Option(
        ..., "--rubric", "-r", exists=True, file_okay=True, dir_okay=False, help="Path to the rubric PDF."
    ),
    output: Path | None = typer.Option(
        None, "--output", "-o", help="Staging output directory (defaults beside project folder)."
    ),
    no_sandbox: bool = typer.Option(
        False, "--no-sandbox", help="Explicitly skip Docker clean-room sandbox testing."
    ),
    eval_auto_approve: bool = typer.Option(
        False,
        "--eval-auto-approve",
        help="Auto-approve edits for automated research benchmarks (bypasses interactive prompt).",
    ),
    verbose: bool = typer.Option(
        True,
        "--verbose/--quiet",
        "-v/-q",
        help="Show live step-by-step agent, LLM, and Docker progress.",
    ),
) -> None:
    """Run SubmitSafe pre-submission compliance check on a local project folder."""
    cm = ConfigManager()
    cfg = cm.load()

    # Fail-fast prerequisite check
    doc_report = run_doctor(cfg, require_sandbox=not no_sandbox)
    if not doc_report.is_ready:
        console.print("[bold red]Environment prerequisites missing.[/bold red] Fix these first:\n")
        for c in doc_report.checks:
            if c.status == "error":
                console.print(f"  [red]✗ {c.name}[/red]: {c.detail}")
                if c.fix_hint:
                    console.print(f"    [dim]→ {c.fix_hint}[/dim]")
        raise typer.Exit(code=1)

    def _log_progress(msg: str) -> None:
        if verbose:
            console.print(f"[dim]▸[/dim] {msg}")

    engine = SubmitSafeEngine(config=cfg, config_manager=cm, on_progress=_log_progress)

    try:
        session = engine.start_run(
            project_dir=project_dir,
            rubric_pdf=rubric,
            output_dir=output,
            skip_sandbox=no_sandbox,
            eval_auto_approve=eval_auto_approve,
        )
    except Exception as exc:
        console.print(Panel(f"[bold red]Run failed:[/bold red]\n{exc}", border_style="red"))
        raise typer.Exit(code=1)

    verdict = compute_verdict(session.rubric, session.audit, session.sandbox_results)

    # 1. Top Verdict Banner
    verdict_colors = {"READY": "green", "NEEDS_APPROVAL": "cyan", "BLOCKED": "red"}
    vcolor = verdict_colors[verdict.status]
    title_line = (
        f"[bold]{session.rubric.assignment_title}[/bold] "
        f"({session.rubric.primary_language}, {len(session.rubric.grounded_rules)} rubric rule(s))\n"
        if session.rubric
        else ""
    )
    console.print(
        Panel.fit(
            f"{title_line}[bold {vcolor}]{verdict.headline}[/bold {vcolor}]",
            title="SubmitSafe Verdict",
            border_style=vcolor,
        )
    )

    # 2. Tier 2 — Must Fix Yourself (Hard Blockers)
    if verdict.must_fix_manually:
        blocker_lines = []
        for idx, b in enumerate(verdict.must_fix_manually, start=1):
            loc = f"`{b.file_path}`" if b.file_path else "Project"
            hint = f"\n     [dim]Fix: {b.suggestion}[/dim]" if b.suggestion else ""
            blocker_lines.append(f"[bold red]{idx}.[/bold red] \\[{b.category.value}] {loc}: {b.message}{hint}")
        console.print(
            Panel(
                "\n".join(blocker_lines),
                title="Must Fix Yourself (Blocks Compliant Submission)",
                border_style="red",
            )
        )

    # 3. Clean-Room Docker Sandbox Summary
    if session.sandbox_results:
        sb_lines = []
        for sr in session.sandbox_results:
            color = "green" if sr.status == "passed" else ("yellow" if sr.status == "skipped" else "red")
            detail = sr.diagnosis or sr.command_executed or ""
            sb_lines.append(f"[{color}]• {sr.phase.upper()}: {sr.status.upper()}[/{color}] ({sr.duration_sec}s) — {detail}")
        console.print(Panel("\n".join(sb_lines), title="Clean-Room Docker Sandbox", border_style="blue"))

    # 4. Tier 3 — Warnings & Manual Rubric Self-Checklist
    if verdict.advisory_warnings or verdict.manual_rubric_checklist:
        adv_lines = []
        for w in verdict.advisory_warnings:
            adv_lines.append(f"[yellow]⚠ \\[{w.category.value}][/yellow] {w.message}")
        for mr in verdict.manual_rubric_checklist:
            adv_lines.append(f"[dim]☐[/dim] {mr.description} [dim](p.{mr.page})[/dim]")
        console.print(
            Panel(
                "\n".join(adv_lines),
                title="Warnings & Manual Pre-Upload Self-Checklist",
                border_style="yellow",
            )
        )

    # 5. Passed Checks (compact summary so screen isn't drowned in green noise)
    if verdict.passed_checks:
        console.print(
            f"[green]✓ {len(verdict.passed_checks)} automated check(s) passed[/green] "
            f"[dim](full details saved in READINESS_REPORT.md)[/dim]\n"
        )

    # 6. Interactive Student Approval Gate (Enforces Hard-Block Policy)
    if session.status == "awaiting_approval" and session.audit:
        approved_ids: list[str] = []
        rejected_ids: list[str] = []

        if verdict.is_blocked:
            if verdict.auto_fixable_edits:
                edit_summary = "\n".join(
                    f"  • [bold]{e.action.upper()}[/bold] `{e.relative_path}` — {e.reason}"
                    for e in verdict.auto_fixable_edits
                )
                console.print(
                    Panel(
                        edit_summary,
                        title="Auto-Fixes Ready Once You Fix the Red Blockers Above",
                        border_style="cyan",
                    )
                )
            console.print(
                "\n[bold red]Submission is BLOCKED.[/bold red] "
                "Fix the red items above in your project folder and re-run `submitsafe check`."
            )
            force_draft = Confirm.ask(
                "Export an incomplete DRAFT_INCOMPLETE_*.zip anyway (NOT submission-ready)?",
                default=False,
            )
            if force_draft and verdict.auto_fixable_edits:
                for edit in verdict.auto_fixable_edits:
                    if Confirm.ask(f"Include `{edit.action}: {edit.relative_path}` in draft?", default=True):
                        approved_ids.append(edit.edit_id)
                    else:
                        rejected_ids.append(edit.edit_id)
            decision = ApprovalDecision(
                approved_edit_ids=approved_ids,
                rejected_edit_ids=rejected_ids,
                release_approved=force_draft,
                force_draft_export=force_draft,
            )
        else:
            if verdict.auto_fixable_edits:
                console.print(
                    Panel.fit(
                        "[bold cyan]SubmitSafe Can Fix These For You (Staged Copy Only)[/bold cyan]\n"
                        "Your original folder is NEVER modified. Review each proposed edit below.",
                        border_style="cyan",
                    )
                )
                for edit in verdict.auto_fixable_edits:
                    console.print(
                        f"\n[bold]{edit.action.upper()}[/bold] `{edit.relative_path}` — {edit.reason}"
                    )
                    if edit.content:
                        preview = "\n".join(edit.content.splitlines()[:12])
                        console.print(Panel(preview, title=f"Draft Preview: {edit.relative_path}", border_style="dim"))
                    if Confirm.ask(f"Approve `{edit.action}: {edit.relative_path}`?", default=True):
                        approved_ids.append(edit.edit_id)
                    else:
                        rejected_ids.append(edit.edit_id)

            release_ok = Confirm.ask(
                "\nBuild final compliant .zip and Readiness Report in staging folder?",
                default=True,
            )
            decision = ApprovalDecision(
                approved_edit_ids=approved_ids,
                rejected_edit_ids=rejected_ids,
                release_approved=release_ok,
                force_draft_export=False,
            )

        session = engine.resume_with_approval(session.thread_id, decision)

    # 7. Final Output Summary
    if session.package_output:
        pkg = session.package_output
        is_draft = Path(pkg.zip_path).name.startswith("DRAFT_INCOMPLETE_")
        if is_draft:
            console.print(
                Panel.fit(
                    f"[bold yellow]Incomplete Draft Exported (NOT Submission-Ready)[/bold yellow]\n"
                    f"Archive: [cyan]{pkg.zip_path}[/cyan] ({pkg.zip_size_bytes / 1024:.1f} KB)\n"
                    f"Report:  [cyan]{pkg.report_markdown_path}[/cyan]\n"
                    f"Fix the remaining red items and re-run SubmitSafe before uploading.",
                    title="Staging Output (Draft Only)",
                    border_style="yellow",
                )
            )
        else:
            console.print(
                Panel.fit(
                    f"[bold green]Submission Ready![/bold green]\n"
                    f"Archive: [cyan]{pkg.zip_path}[/cyan] ({pkg.zip_size_bytes / 1024:.1f} KB)\n"
                    f"Report:  [cyan]{pkg.report_markdown_path}[/cyan]\n"
                    f"Trace:   [cyan]{pkg.trace_json_path}[/cyan]\n"
                    f"Included files: {len(pkg.included_files)} | Excluded: {len(pkg.excluded_files)}",
                    title="Final Output (Staging Copy)",
                    border_style="green",
                )
            )
    elif verdict.is_blocked:
        console.print("[dim]No zip built (blocked by unresolved issues). Original folder untouched.[/dim]")
    else:
        console.print("[yellow]Packaging cancelled by student. No archive was created.[/yellow]")


@app.command()
def ui(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host (default localhost)."),
    port: int = typer.Option(8000, "--port", "-p", help="Port for local web dashboard."),
    no_browser: bool = typer.Option(
        False, "--no-browser", help="Do not automatically open the browser."
    ),
) -> None:
    """Launch the local SubmitSafe Web Dashboard."""
    import threading
    import webbrowser

    import uvicorn

    url = f"http://{host}:{port}"
    console.print(
        Panel.fit(
            f"[bold cyan]SubmitSafe Local Web UI[/bold cyan]\n"
            f"Open [link={url}]{url}[/link] in your browser.\n"
            f"Press Ctrl+C to stop.",
            border_style="cyan",
        )
    )
    if not no_browser:
        threading.Timer(1.0, webbrowser.open, args=[url]).start()
    uvicorn.run("submitsafe.ui.app:app", host=host, port=port, reload=False)


@memory_app.command("show")
def memory_show() -> None:
    """Show stored profile, cached rubrics, and recurring mistakes."""
    cm = ConfigManager()
    mem = SQLiteMemoryStore(cm.db_file)
    summary = mem.get_summary()
    console.print_json(data=summary)


@memory_app.command("clear")
def memory_clear(
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip confirmation prompt."),
) -> None:
    """Wipe all personal data, cached rubrics, and mistake history from local SQLite."""
    if not yes and not Confirm.ask("Wipe all SubmitSafe local memory (profile, cache, mistakes)?", default=False):
        console.print("Cancelled.")
        return
    cm = ConfigManager()
    mem = SQLiteMemoryStore(cm.db_file)
    mem.clear_all()
    console.print("[green]Local SubmitSafe memory cleared.[/green]")
