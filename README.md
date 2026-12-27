# SubmitSafe

**Agentic AI for Pre-Submission Compliance Checking of Student Programming Assignments**

SubmitSafe is a local-first, cross-platform, multi-agent tool that reads your assignment rubric PDF, audits your workspace for missing files, junk artifacts, hardcoded local paths, and leaked secrets, verifies clean-room reproducibility inside an isolated Docker container (with an agent-to-agent repair loop), pauses for your explicit approval, and builds a compliant `.zip` archive plus a Readiness Report—**without ever modifying your original project folder**.

---

## Prerequisites

* **Python 3.11+**
* **Free LLM API Key** — [Google AI Studio (Gemini)](https://aistudio.google.com/apikey), [Groq Console](https://console.groq.com/keys), or local [Ollama](https://ollama.com)
* **Gitleaks** (first-class secret scanner):
  * Arch Linux: `sudo pacman -S gitleaks`
  * macOS: `brew install gitleaks`
  * Windows: `winget install Gitleaks.Gitleaks`
* **Docker** (for clean-room sandbox testing):
  * Arch Linux: `sudo pacman -S docker && sudo systemctl enable --now docker`
  * Ubuntu/Debian: `sudo apt install docker.io && sudo systemctl enable --now docker`
  * Windows/macOS: Docker Desktop

---

## Installation (Linux / Arch / macOS / Windows)

SubmitSafe respects **PEP 668** (never uses bare system `pip install` on Arch/Ubuntu/Debian).

### Linux & macOS
```bash
bash install.sh
```
*(Or manually via `uv tool install .`, `pipx install .`, or `python3 -m venv .venv && source .venv/bin/activate && pip install -e .`)*

### Windows (PowerShell)
```powershell
.\install.ps1
```

---

## Quickstart

### 1. First-Time Setup (30 seconds)
```bash
submitsafe init
```
This saves your student name/ID and free LLM provider key securely in your OS user config directory (never inside your assignment folders) and runs `submitsafe doctor` to verify Docker and Gitleaks.

### 2. Run via CLI
```bash
submitsafe check ./Lab05 --rubric ./Lab05/rubric.pdf
```
Optional flags:
* `--output ./out` — Custom staging output directory
* `--no-sandbox` — Explicitly skip Docker sandbox testing

### 3. Run via Local Web Dashboard
```bash
submitsafe ui
```
Open `http://127.0.0.1:8000` in your browser.

### 4. Privacy & Local Memory Controls
```bash
submitsafe memory show
submitsafe memory clear
```

---

## Modular Architecture

* **Protocol Contracts (`src/submitsafe/core/interfaces.py`):** Every tool (`PDFReader`, `FileInspector`, `SecretScanner`, `SandboxRunner`, `ArchiveBuilder`, `MemoryStore`, `LLMClient`) sits behind a Python `Protocol`.
* **Typed Data Boundaries (`src/submitsafe/core/schemas.py`):** Strict Pydantic models shared across all agents, tools, CLI, and UI.
* **Composable Check Registry (`src/submitsafe/core/agents/checks.py`):** Add, remove, or customize audit checks independently.
* **Multi-Agent Graph (`src/submitsafe/core/graph.py`):** LangGraph coordinator with a `sandbox_tester ↔ auditor` repair loop (`max_retries=2`) and a `langgraph.types.interrupt()` **Student Approval Gate**.
* **Engine Facade (`src/submitsafe/core/engine.py`):** Single entry point powering both the CLI (`cli/`) and FastAPI Web UI (`ui/`).
