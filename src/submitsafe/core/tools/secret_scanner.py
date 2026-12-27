"""First-class Gitleaks secret scanner distinguishing working tree vs. Git history."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

from submitsafe.core.schemas import SecretMatch


class ToolMissingError(RuntimeError):
    """Raised when a required external binary (e.g. gitleaks) is missing."""


def _redact(secret: str) -> str:
    if not secret:
        return "***"
    if len(secret) <= 6:
        return "*" * len(secret)
    return f"{secret[:3]}...{secret[-3:]}"


class GitleaksSecretScanner:
    """Implements SecretScannerProtocol using Gitleaks directly (fail-fast if absent)."""

    def __init__(self, binary_path: str | None = None, timeout_sec: int = 60) -> None:
        self._binary_override = binary_path
        self.timeout_sec = timeout_sec

    def _resolve_binary(self) -> str:
        binary = self._binary_override or shutil.which("gitleaks")
        if not binary:
            raise ToolMissingError(
                "Gitleaks binary not found on PATH. Run `submitsafe doctor` for install instructions."
            )
        return binary

    def scan(self, project_dir: Path) -> list[SecretMatch]:
        root = project_dir.expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Project directory not found: {root}")

        binary = self._resolve_binary()
        matches: list[SecretMatch] = []
        seen_keys: set[tuple[str, int, str]] = set()

        # 1. Scan current working tree (--no-git) -> hard blockers
        wt_raw = self._run_gitleaks(binary, root, scan_git=False)
        for idx, item in enumerate(wt_raw, start=1):
            m = self._to_match(item, f"wt-{idx}", "working_tree", root)
            seen_keys.add((m.file_path, m.line_number, m.rule_id))
            matches.append(m)

        # 2. If .git exists, scan git history -> separate warnings
        if (root / ".git").exists():
            git_raw = self._run_gitleaks(binary, root, scan_git=True)
            hist_idx = 0
            for item in git_raw:
                m = self._to_match(item, f"git-{hist_idx + 1}", "git_history", root)
                key = (m.file_path, m.line_number, m.rule_id)
                if key in seen_keys:
                    continue
                hist_idx += 1
                m.match_id = f"git-{hist_idx}"
                matches.append(m)

        return matches

    def _run_gitleaks(self, binary: str, root: Path, scan_git: bool) -> list[dict]:
        with tempfile.TemporaryDirectory(prefix="submitsafe_gl_") as tmpdir:
            report_path = Path(tmpdir) / "report.json"
            cmd = [
                binary,
                "detect",
                "--source",
                str(root),
                "--report-format",
                "json",
                "--report-path",
                str(report_path),
                "--exit-code",
                "0",
            ]
            if not scan_git:
                cmd.append("--no-git")

            res = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=self.timeout_sec,
                check=False,
            )
            if res.returncode not in (0, 1):
                raise RuntimeError(
                    f"Gitleaks failed (exit {res.returncode}): {(res.stderr or res.stdout).strip()}"
                )

            if not report_path.is_file():
                return []
            raw_text = report_path.read_text(encoding="utf-8").strip()
            if not raw_text:
                return []
            data = json.loads(raw_text)
            return data if isinstance(data, list) else []

    @staticmethod
    def _to_match(
        item: dict,
        match_id: str,
        location_type: Literal["working_tree", "git_history"],
        root: Path,
    ) -> SecretMatch:
        raw_file = str(item.get("File", ""))
        try:
            rel = Path(raw_file).resolve().relative_to(root).as_posix()
        except (ValueError, OSError):
            rel = raw_file.replace("\\", "/")

        raw_secret = str(item.get("Secret", ""))
        return SecretMatch(
            match_id=match_id,
            rule_id=str(item.get("RuleID", "unknown-rule")),
            description=str(item.get("Description", "Potential secret detected")),
            file_path=rel,
            line_number=int(item.get("StartLine", 0) or 0),
            redacted_secret=_redact(raw_secret),
            location_type=location_type,
            commit_sha=str(item.get("Commit", "")) or None,
            secret_fingerprint=raw_secret,
        )
