"""Deterministic workspace inspector for files, junk paths, imports, and hardcoded paths."""

from __future__ import annotations

import ast
import fnmatch
import re
import sys
from pathlib import Path
from typing import Any

from submitsafe.core.schemas import WorkspaceSnapshot

DEFAULT_FORBIDDEN_PATTERNS: list[str] = [
    "__pycache__",
    ".venv",
    "venv",
    "node_modules",
    ".git",
    ".DS_Store",
    "Thumbs.db",
    "*.pyc",
    "*.pyo",
    "*.o",
    "*.exe",
]

# Matches Windows user paths (C:\Users\... or C:/Users/...) and Unix home paths (/home/user/..., /Users/user/...)
HARDCODED_PATH_RE = re.compile(
    r"""(?P<path>(?:[A-Za-z]:[\\/](?:Users|Documents and Settings)[\\/][^\s"'`]+|(?:/home|/Users)/[A-Za-z0-9._-]+/[^\s"'`]+))"""
)

SOURCE_EXTENSIONS = {
    ".py",
    ".cpp",
    ".cc",
    ".c",
    ".h",
    ".hpp",
    ".js",
    ".ts",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".sh",
    ".bat",
    ".ps1",
}

MAX_TEXT_SCAN_BYTES = 2 * 1024 * 1024  # 2 MB cap per file for text scanning


def _matches_any(rel_posix: str, parts: tuple[str, ...], patterns: list[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(rel_posix, pat):
            return True
        for part in parts:
            if fnmatch.fnmatch(part, pat):
                return True
    return False


class LocalFileInspector:
    """Implements FileInspectorProtocol with pure cross-platform pathlib + AST analysis."""

    def inspect(
        self, project_dir: Path, forbidden_patterns: list[str] | None = None
    ) -> WorkspaceSnapshot:
        root = project_dir.expanduser().resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Project directory not found: {root}")

        patterns = list(forbidden_patterns or DEFAULT_FORBIDDEN_PATTERNS)
        files: list[str] = []
        directories: list[str] = []
        junk_paths: list[str] = []
        hardcoded_paths: list[dict[str, Any]] = []
        raw_imports: set[str] = set()
        local_module_names: set[str] = set()
        entry_points: list[str] = []
        total_size = 0
        has_git = (root / ".git").exists()

        # First pass: walk directory tree
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root)
            rel_posix = rel.as_posix()
            parts = rel.parts

            is_junk = _matches_any(rel_posix, parts, patterns)
            if is_junk:
                # Record top-most junk directory/file once to avoid noise
                top_junk = rel_posix
                for i, part in enumerate(parts):
                    if any(fnmatch.fnmatch(part, pat) for pat in patterns):
                        top_junk = "/".join(parts[: i + 1])
                        break
                if top_junk not in junk_paths:
                    junk_paths.append(top_junk)
                continue

            if path.is_dir():
                directories.append(rel_posix)
                if (path / "__init__.py").is_file():
                    local_module_names.add(path.name)
                continue

            if path.is_file():
                files.append(rel_posix)
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                total_size += size

                if path.suffix == ".py":
                    local_module_names.add(path.stem)

                if path.suffix.lower() in SOURCE_EXTENSIONS and size <= MAX_TEXT_SCAN_BYTES:
                    self._scan_source_file(
                        path=path,
                        rel_posix=rel_posix,
                        hardcoded_paths=hardcoded_paths,
                        raw_imports=raw_imports,
                        entry_points=entry_points,
                    )

        stdlib = set(sys.stdlib_module_names)
        third_party_imports = sorted(
            mod for mod in raw_imports if mod not in stdlib and mod not in local_module_names
        )

        # Rank common entry point filenames first
        priority_names = ("main.py", "app.py", "run.py", "index.py")
        ranked_entries = sorted(
            set(entry_points),
            key=lambda p: (
                0 if Path(p).name in priority_names else 1,
                p.count("/"),
                p,
            ),
        )

        return WorkspaceSnapshot(
            root_path=str(root),
            files=files,
            directories=directories,
            total_size_bytes=total_size,
            has_git_repo=has_git,
            junk_paths=sorted(junk_paths),
            hardcoded_paths=hardcoded_paths,
            detected_python_imports=third_party_imports,
            detected_entry_points=ranked_entries,
        )

    def _scan_source_file(
        self,
        path: Path,
        rel_posix: str,
        hardcoded_paths: list[dict[str, Any]],
        raw_imports: set[str],
        entry_points: list[str],
    ) -> None:
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return

        # 1. Hardcoded local paths
        for line_no, line in enumerate(text.splitlines(), start=1):
            for match in HARDCODED_PATH_RE.finditer(line):
                hardcoded_paths.append(
                    {
                        "file_path": rel_posix,
                        "line_number": line_no,
                        "matched_path": match.group("path"),
                    }
                )

        # 2. Python AST imports & __main__ detection
        if path.suffix == ".py":
            if path.name in {"main.py", "app.py", "run.py"}:
                entry_points.append(rel_posix)
            try:
                tree = ast.parse(text, filename=rel_posix)
            except SyntaxError:
                return

            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top:
                            raw_imports.add(top)
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        top = node.module.split(".")[0]
                        if top:
                            raw_imports.add(top)
                elif isinstance(node, ast.If):
                    if self._is_main_guard(node):
                        entry_points.append(rel_posix)

    @staticmethod
    def _is_main_guard(node: ast.If) -> bool:
        test = node.test
        if not isinstance(test, ast.Compare) or len(test.comparators) != 1:
            return False
        left, right = test.left, test.comparators[0]
        is_name = lambda n: isinstance(n, ast.Name) and n.id == "__name__"
        is_main = lambda n: isinstance(n, ast.Constant) and n.value == "__main__"
        return (is_name(left) and is_main(right)) or (is_main(left) and is_name(right))
