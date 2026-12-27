"""Two-phase isolated Docker clean-room Sandbox Runner (Python & C/C++ tracks).

Python Track (`python:3.11-slim`):
  - Phase A (Install): Network enabled strictly to `pip install -r requirements.txt`
  - Phase B (Run/Test): `--network=none`, CPU & memory limits, closed stdin, strict timeout

C / C++ Track (`gcc:13`):
  - Phase A (Compile): `--network=none`, runs `Makefile` or `g++ -std=c++17` / `gcc -std=c11`
  - Phase B (Run/Test): `--network=none`, executes compiled binary or `test_command`

Other / Report-Only Languages:
  - Cleanly skipped (`status="skipped"`) so non-Python/C++ projects are never falsely blocked.
"""

from __future__ import annotations

import os
import shlex
import shutil
import tempfile
import time
from pathlib import Path

from submitsafe.core.schemas import SandboxRunResult

IGNORED_COPY_NAMES = {".git", "__pycache__", ".venv", "venv", "node_modules"}
SUPPORTED_SANDBOX_LANGUAGES = {"python", "cpp", "c"}


class DockerSandboxRunner:
    """Implements SandboxRunnerProtocol via `docker-py` for Python and C/C++."""

    def __init__(
        self,
        image: str = "python:3.11-slim",
        cpp_image: str = "gcc:13",
        timeout_sec: int = 30,
        memory_limit: str = "512m",
        nano_cpus: int = 1_000_000_000,
    ) -> None:
        self.image = image
        self.cpp_image = cpp_image
        self.timeout_sec = timeout_sec
        self.memory_limit = memory_limit
        self.nano_cpus = nano_cpus

    def _get_client(self):
        try:
            import docker  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "Docker SDK (`docker`) is required for sandbox testing."
            ) from exc
        try:
            client = docker.from_env()
            client.ping()
            return client
        except Exception as exc:
            raise RuntimeError(
                f"Docker daemon is not reachable ({exc}). Run `submitsafe doctor` for fix steps."
            ) from exc

    def run(
        self,
        project_dir: Path,
        entry_point: str | None = None,
        test_command: str | None = None,
        extra_files: dict[str, str] | None = None,
        phase: str = "baseline",
        language: str = "python",
    ) -> SandboxRunResult:
        lang = (language or "unknown").lower().strip()
        phase_label = "repaired" if phase == "repaired" else "baseline"

        if lang not in SUPPORTED_SANDBOX_LANGUAGES:
            return SandboxRunResult(
                phase=phase_label,
                status="skipped",
                diagnosis=(
                    f"Clean-room sandbox skipped: target language is '{lang}' "
                    "(Docker runner executes Python and C/C++ projects)."
                ),
            )

        root = project_dir.expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Project directory not found: {root}")

        client = self._get_client()
        started = time.monotonic()

        with tempfile.TemporaryDirectory(prefix="submitsafe_sandbox_") as tmpdir:
            work_dir = Path(tmpdir) / "workspace"
            shutil.copytree(
                root,
                work_dir,
                ignore=shutil.ignore_patterns(*IGNORED_COPY_NAMES),
            )

            # Overlay in-memory proposed drafts (never modifies original project_dir)
            for rel_path, content in (extra_files or {}).items():
                target = (work_dir / rel_path).resolve()
                if work_dir.resolve() not in target.parents and target != work_dir.resolve():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")

            if lang in ("cpp", "c"):
                return self._run_cpp_track(
                    client=client,
                    work_dir=work_dir,
                    entry_point=entry_point,
                    test_command=test_command,
                    phase_label=phase_label,
                    lang=lang,
                    started=started,
                )

            return self._run_python_track(
                client=client,
                work_dir=work_dir,
                entry_point=entry_point,
                test_command=test_command,
                phase_label=phase_label,
                started=started,
            )

    def _run_python_track(
        self,
        client,
        work_dir: Path,
        entry_point: str | None,
        test_command: str | None,
        phase_label: str,
        started: float,
    ) -> SandboxRunResult:
        py_files = list(work_dir.rglob("*.py"))
        if not py_files and not entry_point and not test_command:
            return SandboxRunResult(
                phase=phase_label,  # type: ignore[arg-type]
                status="skipped",
                diagnosis="No Python source files found to execute.",
            )

        install_log = ""
        req_file = work_dir / "requirements.txt"

        # Phase A: Dependency installation (network enabled, capped resources)
        if req_file.is_file() and req_file.read_text(encoding="utf-8", errors="ignore").strip():
            install_cmd = [
                "pip",
                "install",
                "--no-cache-dir",
                "--target",
                "/workspace/.submitsafe_pkgs",
                "-r",
                "/workspace/requirements.txt",
            ]
            exit_code, install_log, timed_out = self._run_container(
                client=client,
                image=self.image,
                host_dir=work_dir,
                command=install_cmd,
                network_disabled=False,
                timeout_sec=max(self.timeout_sec, 120),
            )
            if timed_out or exit_code != 0:
                return SandboxRunResult(
                    phase=phase_label,  # type: ignore[arg-type]
                    status="timeout" if timed_out else "failed",
                    exit_code=None if timed_out else exit_code,
                    install_log=install_log,
                    duration_sec=round(time.monotonic() - started, 2),
                    command_executed=" ".join(install_cmd),
                )

        # Phase B: Isolated code / test execution (network disabled, closed stdin)
        if test_command:
            exec_cmd = shlex.split(test_command)
        elif entry_point:
            ep = entry_point.strip()
            if " " in ep or ep.startswith(("python ", "python3 ", "./")):
                exec_cmd = shlex.split(ep)
            else:
                exec_cmd = ["python", ep]
        else:
            exec_cmd = ["python", "-m", "compileall", "-q", "."]

        exit_code, run_log, timed_out = self._run_container(
            client=client,
            image=self.image,
            host_dir=work_dir,
            command=exec_cmd,
            network_disabled=True,
            timeout_sec=self.timeout_sec,
        )

        duration = round(time.monotonic() - started, 2)
        status = "timeout" if timed_out else ("passed" if exit_code == 0 else "failed")
        return SandboxRunResult(
            phase=phase_label,  # type: ignore[arg-type]
            status=status,
            exit_code=None if timed_out else exit_code,
            install_log=install_log,
            run_log=run_log,
            duration_sec=duration,
            command_executed=" ".join(exec_cmd),
        )

    def _run_cpp_track(
        self,
        client,
        work_dir: Path,
        entry_point: str | None,
        test_command: str | None,
        phase_label: str,
        lang: str,
        started: float,
    ) -> SandboxRunResult:
        has_makefile = (work_dir / "Makefile").is_file() or (work_dir / "makefile").is_file()
        exts = ("*.cpp", "*.cc", "*.cxx") if lang == "cpp" else ("*.c",)
        sources = [
            p.relative_to(work_dir).as_posix()
            for ext in exts
            for p in sorted(work_dir.rglob(ext))
        ]

        if not has_makefile and not sources:
            return SandboxRunResult(
                phase=phase_label,  # type: ignore[arg-type]
                status="skipped",
                diagnosis=f"No {lang.upper()} source files or Makefile found to compile.",
            )

        # Phase A: Compile (`--network=none`)
        built_default_bin = False
        if has_makefile:
            compile_cmd = ["make"]
        elif lang == "cpp":
            compile_cmd = ["g++", "-std=c++17", "-O2", "-Wall", *sources, "-o", "/workspace/.submitsafe_bin"]
            built_default_bin = True
        else:
            compile_cmd = ["gcc", "-std=c11", "-O2", "-Wall", *sources, "-o", "/workspace/.submitsafe_bin"]
            built_default_bin = True

        c_exit, compile_log, c_timed_out = self._run_container(
            client=client,
            image=self.cpp_image,
            host_dir=work_dir,
            command=compile_cmd,
            network_disabled=True,
            timeout_sec=max(self.timeout_sec, 60),
        )
        if c_timed_out or c_exit != 0:
            return SandboxRunResult(
                phase=phase_label,  # type: ignore[arg-type]
                status="timeout" if c_timed_out else "failed",
                exit_code=None if c_timed_out else c_exit,
                install_log=compile_log,
                duration_sec=round(time.monotonic() - started, 2),
                command_executed=" ".join(compile_cmd),
            )

        # Phase B: Execute binary or test command (`--network=none`)
        if test_command:
            exec_cmd = shlex.split(test_command)
        elif entry_point and (entry_point.startswith("./") or " " in entry_point):
            exec_cmd = shlex.split(entry_point)
        elif built_default_bin:
            exec_cmd = ["/workspace/.submitsafe_bin"]
        else:
            # Makefile succeeded and no run command specified -> compile verification passed
            return SandboxRunResult(
                phase=phase_label,  # type: ignore[arg-type]
                status="passed",
                exit_code=0,
                install_log=compile_log,
                run_log="Makefile build succeeded.\n",
                duration_sec=round(time.monotonic() - started, 2),
                command_executed=" ".join(compile_cmd),
            )

        r_exit, run_log, r_timed_out = self._run_container(
            client=client,
            image=self.cpp_image,
            host_dir=work_dir,
            command=exec_cmd,
            network_disabled=True,
            timeout_sec=self.timeout_sec,
        )
        duration = round(time.monotonic() - started, 2)
        status = "timeout" if r_timed_out else ("passed" if r_exit == 0 else "failed")
        return SandboxRunResult(
            phase=phase_label,  # type: ignore[arg-type]
            status=status,
            exit_code=None if r_timed_out else r_exit,
            install_log=compile_log,
            run_log=run_log,
            duration_sec=duration,
            command_executed=" ".join(exec_cmd),
        )

    def _run_container(
        self,
        client,
        image: str,
        host_dir: Path,
        command: list[str],
        network_disabled: bool,
        timeout_sec: int,
    ) -> tuple[int, str, bool]:
        run_kwargs: dict = {
            "command": command,
            "working_dir": "/workspace",
            "volumes": {str(host_dir): {"bind": "/workspace", "mode": "rw"}},
            "environment": {
                "PYTHONPATH": "/workspace:/workspace/.submitsafe_pkgs",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
                "HOME": "/tmp",
                "PIP_CACHE_DIR": "/tmp/.pip-cache",
            },
            "network_disabled": network_disabled,
            "mem_limit": self.memory_limit,
            "nano_cpus": self.nano_cpus,
            "stdin_open": False,
            "detach": True,
        }
        if hasattr(os, "getuid") and hasattr(os, "getgid"):
            run_kwargs["user"] = f"{os.getuid()}:{os.getgid()}"

        container = client.containers.run(image, **run_kwargs)
        timed_out = False
        exit_code = -1
        try:
            try:
                result = container.wait(timeout=timeout_sec)
                exit_code = int(result.get("StatusCode", -1))
            except Exception:
                timed_out = True
                try:
                    container.kill()
                except Exception:
                    pass
            logs = container.logs(stdout=True, stderr=True).decode("utf-8", errors="replace")
            return exit_code, logs, timed_out
        finally:
            try:
                container.remove(force=True)
            except Exception:
                pass
