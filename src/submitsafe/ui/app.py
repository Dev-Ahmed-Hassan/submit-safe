"""FastAPI backend for the local SubmitSafe Web Dashboard.

Wired strictly to SubmitSafeEngine, ConfigManager, SQLiteMemoryStore, and run_doctor.
"""

from __future__ import annotations

import os
import string
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from submitsafe import __version__
from submitsafe.core.config import PROVIDER_DEFAULT_MODELS, AppConfig, ConfigManager
from submitsafe.core.doctor import run_doctor
from submitsafe.core.engine import RunSession, SubmitSafeEngine
from submitsafe.core.memory import SQLiteMemoryStore
from submitsafe.core.schemas import ApprovalDecision, StudentProfile
from submitsafe.core.verdict import compute_verdict

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="SubmitSafe Local UI", version=__version__)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

# In-memory registry of active engines per thread_id so Approval Gate can resume cleanly
_ACTIVE_ENGINES: dict[str, SubmitSafeEngine] = {}
_COMPLETED_ZIPS: dict[str, Path] = {}
_LIVE_JOBS: dict[str, dict[str, Any]] = {}


class ConfigUpdateRequest(BaseModel):
    llm_provider: str = "gemini"
    llm_model: str | None = None
    api_key: str | None = None
    ollama_api_base: str | None = None
    student_name: str = ""
    student_id: str = ""
    default_course: str = ""


def _serialize_session(session: RunSession) -> dict:
    report_md = None
    if session.package_output:
        rp = Path(session.package_output.report_markdown_path)
        if rp.is_file():
            report_md = rp.read_text(encoding="utf-8", errors="replace")
        _COMPLETED_ZIPS[session.thread_id] = Path(session.package_output.zip_path)

    verdict = compute_verdict(session.rubric, session.audit, session.sandbox_results)
    return {
        "thread_id": session.thread_id,
        "status": session.status,
        "verdict": verdict.model_dump(),
        "rubric": session.rubric.model_dump() if session.rubric else None,
        "audit": session.audit.model_dump() if session.audit else None,
        "sandbox_results": [s.model_dump() for s in (session.sandbox_results or [])],
        "package_output": session.package_output.model_dump() if session.package_output else None,
        "trace": session.trace.model_dump() if session.trace else None,
        "status_log": session.status_log or [],
        "report_markdown": report_md,
    }


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    html_file = STATIC_DIR / "index.html"
    return HTMLResponse(html_file.read_text(encoding="utf-8"))


@app.get("/api/doctor")
def api_doctor(no_sandbox: bool = False) -> dict:
    return run_doctor(require_sandbox=not no_sandbox).model_dump()


@app.get("/api/fs/browse")
def api_browse_fs(path: str = "", include_pdfs: bool = False) -> dict:
    """Local filesystem browser for the folder & rubric PDF picker dialog."""
    home = Path.home().resolve()
    cwd = Path.cwd().resolve()

    shortcuts: list[dict[str, str]] = [{"label": "Workspace", "path": str(cwd)}, {"label": "Home", "path": str(home)}]
    for name in ("Desktop", "Documents", "Downloads"):
        candidate = home / name
        if candidate.is_dir():
            shortcuts.append({"label": name, "path": str(candidate)})

    if os.name == "nt":
        for drive in string.ascii_uppercase:
            dp = Path(f"{drive}:\\")
            if dp.exists():
                shortcuts.append({"label": f"{drive}:", "path": str(dp)})

    target = Path(path).expanduser().resolve() if path.strip() else cwd
    if not target.exists():
        target = home
    if target.is_file():
        target = target.parent

    parent_path = str(target.parent) if target.parent != target else None

    directories: list[dict[str, str]] = []
    pdf_files: list[dict[str, str]] = []
    detected_rubric: str | None = None

    try:
        entries = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=f"Permission denied: {target}") from exc
    except OSError as exc:
        raise HTTPException(status_code=400, detail=f"Cannot read folder: {exc}") from exc

    for entry in entries:
        # Hide hidden dotfiles/dotfolders in picker to reduce visual noise
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_dir():
                directories.append({"name": entry.name, "path": str(entry)})
            elif entry.is_file() and entry.suffix.lower() == ".pdf":
                if include_pdfs:
                    pdf_files.append({"name": entry.name, "path": str(entry)})
                if "rubric" in entry.name.lower() or "spec" in entry.name.lower() or "guide" in entry.name.lower():
                    detected_rubric = detected_rubric or str(entry)
        except OSError:
            continue

    return {
        "current_path": str(target),
        "parent_path": parent_path,
        "shortcuts": shortcuts,
        "directories": directories,
        "files": pdf_files,
        "detected_rubric": detected_rubric,
    }


@app.get("/api/config")
def api_get_config() -> dict:
    cfg = ConfigManager().load()
    return {
        "llm_provider": cfg.llm_provider,
        "llm_model": cfg.llm_model,
        "has_api_key": cfg.is_llm_configured(),
        "ollama_api_base": cfg.ollama_api_base,
        "student_name": cfg.student_name,
        "student_id": cfg.student_id,
        "default_course": cfg.default_course,
    }


@app.post("/api/config")
def api_save_config(req: ConfigUpdateRequest) -> dict:
    cm = ConfigManager()
    cfg: AppConfig = cm.load()
    if req.llm_provider in ("gemini", "groq", "ollama"):
        cfg.llm_provider = req.llm_provider  # type: ignore[assignment]
    cfg.llm_model = (req.llm_model or PROVIDER_DEFAULT_MODELS[cfg.llm_provider]).strip()
    if req.api_key:
        if cfg.llm_provider == "gemini":
            cfg.gemini_api_key = req.api_key.strip()
        elif cfg.llm_provider == "groq":
            cfg.groq_api_key = req.api_key.strip()
    if req.ollama_api_base:
        cfg.ollama_api_base = req.ollama_api_base.strip()
    cfg.student_name = req.student_name.strip()
    cfg.student_id = req.student_id.strip()
    cfg.default_course = req.default_course.strip()
    cm.save(cfg)

    mem = SQLiteMemoryStore(cm.db_file)
    mem.save_profile(
        StudentProfile(
            student_name=cfg.student_name,
            student_id=cfg.student_id,
            default_course=cfg.default_course,
        )
    )
    return {"saved": True, "doctor": run_doctor(cfg).model_dump()}


@app.get("/api/memory")
def api_get_memory() -> dict:
    cm = ConfigManager()
    return SQLiteMemoryStore(cm.db_file).get_summary()


@app.delete("/api/memory")
def api_clear_memory() -> dict:
    cm = ConfigManager()
    SQLiteMemoryStore(cm.db_file).clear_all()
    return {"cleared": True}


async def _validate_run_inputs(
    project_path: str,
    rubric_path: str,
    skip_sandbox: bool,
    rubric_file: UploadFile | None,
) -> tuple[Path, Path, ConfigManager, AppConfig]:
    proj = Path(project_path).expanduser().resolve()
    if not proj.is_dir():
        raise HTTPException(status_code=400, detail=f"Project folder not found: {proj}")

    if rubric_file is not None and rubric_file.filename:
        tmp = Path(tempfile.mkdtemp(prefix="submitsafe_upload_"))
        pdf_path = tmp / Path(rubric_file.filename).name
        pdf_path.write_bytes(await rubric_file.read())
    elif rubric_path.strip():
        pdf_path = Path(rubric_path).expanduser().resolve()
        if not pdf_path.is_file():
            raise HTTPException(status_code=400, detail=f"Rubric PDF not found: {pdf_path}")
    else:
        raise HTTPException(status_code=400, detail="Provide either a rubric PDF path or upload a PDF.")

    cm = ConfigManager()
    cfg = cm.load()
    doc = run_doctor(cfg, require_sandbox=not skip_sandbox)
    if not doc.is_ready:
        missing = [f"{c.name}: {c.detail}" for c in doc.checks if c.status == "error"]
        raise HTTPException(status_code=400, detail="Prerequisites missing: " + "; ".join(missing))

    return proj, pdf_path, cm, cfg


@app.post("/api/runs/start")
async def api_start_run(
    project_path: str = Form(...),
    rubric_path: str = Form(""),
    skip_sandbox: bool = Form(False),
    rubric_file: UploadFile | None = File(None),
) -> dict:
    proj, pdf_path, cm, cfg = await _validate_run_inputs(
        project_path, rubric_path, skip_sandbox, rubric_file
    )
    engine = SubmitSafeEngine(config=cfg, config_manager=cm)
    try:
        session = engine.start_run(
            project_dir=proj,
            rubric_pdf=pdf_path,
            skip_sandbox=skip_sandbox,
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    _ACTIVE_ENGINES[session.thread_id] = engine
    return _serialize_session(session)


@app.post("/api/runs/start_async")
async def api_start_run_async(
    project_path: str = Form(...),
    rubric_path: str = Form(""),
    skip_sandbox: bool = Form(False),
    rubric_file: UploadFile | None = File(None),
) -> dict:
    proj, pdf_path, cm, cfg = await _validate_run_inputs(
        project_path, rubric_path, skip_sandbox, rubric_file
    )
    job_id = uuid.uuid4().hex[:10]
    job_state: dict[str, Any] = {
        "status": "running",
        "events": [],
        "result": None,
        "error": None,
    }
    _LIVE_JOBS[job_id] = job_state

    def _worker() -> None:
        engine = SubmitSafeEngine(
            config=cfg,
            config_manager=cm,
            on_progress=lambda msg: job_state["events"].append(msg),
        )
        try:
            session = engine.start_run(
                project_dir=proj,
                rubric_pdf=pdf_path,
                skip_sandbox=skip_sandbox,
            )
            _ACTIVE_ENGINES[session.thread_id] = engine
            job_state["result"] = _serialize_session(session)
            job_state["status"] = "ready"
        except Exception as exc:
            job_state["error"] = str(exc)
            job_state["status"] = "error"

    threading.Thread(target=_worker, daemon=True).start()
    return {"job_id": job_id}


@app.get("/api/runs/jobs/{job_id}")
def api_get_job_status(job_id: str) -> dict:
    job = _LIVE_JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@app.post("/api/runs/{thread_id}/approve")
def api_approve_run(thread_id: str, decision: ApprovalDecision) -> dict:
    engine = _ACTIVE_ENGINES.get(thread_id)
    if not engine:
        raise HTTPException(status_code=404, detail="Run session not found or expired.")
    try:
        session = engine.resume_with_approval(thread_id, decision)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return _serialize_session(session)


@app.get("/api/runs/{thread_id}/download")
def api_download_zip(thread_id: str) -> FileResponse:
    zip_path = _COMPLETED_ZIPS.get(thread_id)
    if not zip_path or not zip_path.is_file():
        raise HTTPException(status_code=404, detail="Archive not found.")
    return FileResponse(path=zip_path, filename=zip_path.name, media_type="application/zip")
