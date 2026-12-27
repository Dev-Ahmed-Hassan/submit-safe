"""Cross-platform environment diagnostics (`submitsafe doctor`).

Checks Python, LLM configuration, Docker daemon, and Gitleaks upfront so
users on Arch, Ubuntu/Debian, macOS, or Windows get exact, actionable fix
commands instead of cryptic runtime failures.
"""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys

from submitsafe.core.config import AppConfig, ConfigManager
from submitsafe.core.schemas import DoctorCheckResult, DoctorReport


def _detect_linux_distro() -> str:
    try:
        with open("/etc/os-release", encoding="utf-8") as f:
            text = f.read().lower()
        if "arch" in text or "manjaro" in text or "endeavouros" in text:
            return "arch"
        if "ubuntu" in text or "debian" in text:
            return "debian"
        if "fedora" in text:
            return "fedora"
    except OSError:
        pass
    return "linux"


def _gitleaks_install_hint() -> str:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        return "Install Gitleaks: winget install Gitleaks.Gitleaks"
    if sys_name == "darwin":
        return "Install Gitleaks: brew install gitleaks"
    distro = _detect_linux_distro()
    if distro == "arch":
        return "Install Gitleaks: sudo pacman -S gitleaks"
    if distro == "debian":
        return "Install Gitleaks: see https://github.com/gitleaks/gitleaks/releases (or brew install gitleaks)"
    if distro == "fedora":
        return "Install Gitleaks: sudo dnf install gitleaks"
    return "Install Gitleaks from https://github.com/gitleaks/gitleaks/releases and add it to PATH."


def _docker_start_hint(installed: bool) -> str:
    sys_name = platform.system().lower()
    if sys_name == "windows":
        if installed:
            return "Start Docker Desktop and wait for the engine to become ready."
        return "Install Docker Desktop: winget install Docker.DockerDesktop"
    if sys_name == "darwin":
        if installed:
            return "Open Docker Desktop and wait for the engine to start."
        return "Install Docker Desktop: brew install --cask docker"
    distro = _detect_linux_distro()
    if installed:
        return "Start Docker daemon: sudo systemctl enable --now docker (and ensure your user is in the 'docker' group)."
    if distro == "arch":
        return "Install Docker: sudo pacman -S docker && sudo systemctl enable --now docker"
    if distro == "debian":
        return "Install Docker: sudo apt install docker.io && sudo systemctl enable --now docker"
    return "Install Docker Engine and start the docker service."


def run_doctor(config: AppConfig | None = None, require_sandbox: bool = True) -> DoctorReport:
    cfg = config or ConfigManager().load()
    checks: list[DoctorCheckResult] = []

    # 1. Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    if sys.version_info >= (3, 11):
        checks.append(
            DoctorCheckResult(name="Python", status="ok", detail=f"Python {py_ver}")
        )
    else:
        checks.append(
            DoctorCheckResult(
                name="Python",
                status="error",
                detail=f"Python {py_ver} detected (3.11+ required)",
                fix_hint="Install Python 3.11 or newer.",
            )
        )

    # 2. LLM configuration
    if cfg.is_llm_configured():
        checks.append(
            DoctorCheckResult(
                name="LLM Provider",
                status="ok",
                detail=f"{cfg.llm_provider} ({cfg.llm_model})",
            )
        )
    else:
        checks.append(
            DoctorCheckResult(
                name="LLM Provider",
                status="error",
                detail=f"No API key configured for provider '{cfg.llm_provider}'",
                fix_hint="Run `submitsafe init` to configure a free Gemini, Groq, or local Ollama model.",
            )
        )

    # 3. Gitleaks (first-class secret scanner)
    gitleaks_bin = shutil.which("gitleaks")
    if gitleaks_bin:
        try:
            res = subprocess.run(
                [gitleaks_bin, "version"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            ver = (res.stdout or res.stderr).strip() or "installed"
            checks.append(
                DoctorCheckResult(
                    name="Gitleaks",
                    status="ok",
                    detail=f"{ver} ({gitleaks_bin})",
                )
            )
        except OSError as exc:
            checks.append(
                DoctorCheckResult(
                    name="Gitleaks",
                    status="error",
                    detail=f"Failed to execute gitleaks: {exc}",
                    fix_hint=_gitleaks_install_hint(),
                )
            )
    else:
        checks.append(
            DoctorCheckResult(
                name="Gitleaks",
                status="error",
                detail="Not found on PATH",
                fix_hint=_gitleaks_install_hint(),
            )
        )

    # 4. Docker (first-class sandbox runner)
    docker_bin = shutil.which("docker")
    if not docker_bin:
        checks.append(
            DoctorCheckResult(
                name="Docker",
                status="error" if require_sandbox else "warning",
                detail="Docker CLI not found on PATH",
                fix_hint=_docker_start_hint(installed=False),
            )
        )
    else:
        try:
            res = subprocess.run(
                [docker_bin, "info", "--format", "{{.ServerVersion}}"],
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            if res.returncode == 0 and res.stdout.strip():
                checks.append(
                    DoctorCheckResult(
                        name="Docker",
                        status="ok",
                        detail=f"Docker Engine {res.stdout.strip()} running",
                    )
                )
            else:
                err_msg = (res.stderr or res.stdout).strip().splitlines()[:1]
                checks.append(
                    DoctorCheckResult(
                        name="Docker",
                        status="error" if require_sandbox else "warning",
                        detail=f"Docker daemon unreachable ({err_msg[0] if err_msg else 'exit ' + str(res.returncode)})",
                        fix_hint=_docker_start_hint(installed=True),
                    )
                )
        except (OSError, subprocess.TimeoutExpired) as exc:
            checks.append(
                DoctorCheckResult(
                    name="Docker",
                    status="error" if require_sandbox else "warning",
                    detail=f"Docker check timed out or failed: {exc}",
                    fix_hint=_docker_start_hint(installed=True),
                )
            )

    return DoctorReport(
        os_name=f"{platform.system()} {platform.release()}",
        python_version=py_ver,
        checks=checks,
    )
