"""SQLite-backed Knowledge Base & Memory Store.

Stores student identifiers, learned ignore patterns, recurring past mistakes,
and cached rubric parses (keyed by PDF SHA-256 hash) with a clean one-command
privacy wipe (`clear_all`).
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from submitsafe.core.schemas import RubricSpec, StudentProfile


class SQLiteMemoryStore:
    """Implements MemoryStoreProtocol using a single local SQLite database."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS student_profile (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    student_name TEXT NOT NULL DEFAULT '',
                    student_id TEXT NOT NULL DEFAULT '',
                    default_course TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS rubric_cache (
                    pdf_sha256 TEXT PRIMARY KEY,
                    spec_json TEXT NOT NULL,
                    cached_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS past_mistakes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL,
                    message TEXT NOT NULL,
                    course TEXT NOT NULL DEFAULT '',
                    occurrences INTEGER NOT NULL DEFAULT 1,
                    last_seen TEXT NOT NULL,
                    UNIQUE(category, message, course)
                );

                CREATE TABLE IF NOT EXISTS mistake_projects (
                    category TEXT NOT NULL,
                    message TEXT NOT NULL,
                    course TEXT NOT NULL DEFAULT '',
                    project_path TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    PRIMARY KEY (category, message, course, project_path)
                );

                CREATE TABLE IF NOT EXISTS ignore_patterns (
                    pattern TEXT PRIMARY KEY,
                    added_at TEXT NOT NULL
                );
                """
            )

    def get_profile(self) -> StudentProfile:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT student_name, student_id, default_course FROM student_profile WHERE id = 1"
            ).fetchone()
        if not row:
            return StudentProfile()
        return StudentProfile(
            student_name=row["student_name"],
            student_id=row["student_id"],
            default_course=row["default_course"],
        )

    def save_profile(self, profile: StudentProfile) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO student_profile (id, student_name, student_id, default_course, updated_at)
                VALUES (1, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    student_name = excluded.student_name,
                    student_id = excluded.student_id,
                    default_course = excluded.default_course,
                    updated_at = excluded.updated_at
                """,
                (profile.student_name, profile.student_id, profile.default_course, now),
            )

    def get_cached_rubric(self, pdf_sha256: str) -> RubricSpec | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT spec_json FROM rubric_cache WHERE pdf_sha256 = ?",
                (pdf_sha256,),
            ).fetchone()
        if not row:
            return None
        return RubricSpec.model_validate_json(row["spec_json"])

    def cache_rubric(self, pdf_sha256: str, spec: RubricSpec) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rubric_cache (pdf_sha256, spec_json, cached_at)
                VALUES (?, ?, ?)
                ON CONFLICT(pdf_sha256) DO UPDATE SET
                    spec_json = excluded.spec_json,
                    cached_at = excluded.cached_at
                """,
                (pdf_sha256, spec.model_dump_json(), now),
            )

    def record_mistake(
        self, category: str, message: str, course: str = "", project_path: str = ""
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        norm_proj = str(Path(project_path).resolve()) if project_path else ""
        with self._connect() as conn:
            if norm_proj:
                existing = conn.execute(
                    """
                    SELECT 1 FROM mistake_projects
                    WHERE category = ? AND message = ? AND course = ? AND project_path = ?
                    """,
                    (category, message, course, norm_proj),
                ).fetchone()
                conn.execute(
                    """
                    INSERT INTO mistake_projects (category, message, course, project_path, last_seen)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(category, message, course, project_path) DO UPDATE SET
                        last_seen = excluded.last_seen
                    """,
                    (category, message, course, norm_proj, now),
                )
                if existing:
                    # Same project re-run: update timestamp without inflating cross-assignment count
                    conn.execute(
                        """
                        UPDATE past_mistakes SET last_seen = ?
                        WHERE category = ? AND message = ? AND course = ?
                        """,
                        (now, category, message, course),
                    )
                    return

            conn.execute(
                """
                INSERT INTO past_mistakes (category, message, course, occurrences, last_seen)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(category, message, course) DO UPDATE SET
                    occurrences = occurrences + 1,
                    last_seen = excluded.last_seen
                """,
                (category, message, course, now),
            )

    def get_past_mistakes(
        self, limit: int = 20, exclude_project_path: str = ""
    ) -> list[dict[str, Any]]:
        norm_excl = str(Path(exclude_project_path).resolve()) if exclude_project_path else ""
        with self._connect() as conn:
            if norm_excl:
                rows = conn.execute(
                    """
                    SELECT
                        pm.category,
                        pm.message,
                        pm.course,
                        MAX(
                            pm.occurrences - (
                                SELECT COUNT(*) FROM mistake_projects mp
                                WHERE mp.category = pm.category
                                  AND mp.message = pm.message
                                  AND mp.course = pm.course
                                  AND mp.project_path = ?
                            ),
                            0
                        ) AS occurrences,
                        pm.last_seen
                    FROM past_mistakes pm
                    ORDER BY occurrences DESC, pm.last_seen DESC
                    LIMIT ?
                    """,
                    (norm_excl, limit),
                ).fetchall()
                return [dict(r) for r in rows if r["occurrences"] > 0]

            rows = conn.execute(
                """
                SELECT category, message, course, occurrences, last_seen
                FROM past_mistakes
                ORDER BY occurrences DESC, last_seen DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_ignore_patterns(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT pattern FROM ignore_patterns ORDER BY pattern ASC"
            ).fetchall()
        return [r["pattern"] for r in rows]

    def add_ignore_pattern(self, pattern: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO ignore_patterns (pattern, added_at) VALUES (?, ?)",
                (pattern.strip(), now),
            )

    def get_summary(self) -> dict[str, Any]:
        with self._connect() as conn:
            rubric_count = conn.execute("SELECT COUNT(*) FROM rubric_cache").fetchone()[0]
            mistake_count = conn.execute("SELECT COUNT(*) FROM past_mistakes").fetchone()[0]
            ignore_count = conn.execute("SELECT COUNT(*) FROM ignore_patterns").fetchone()[0]
        return {
            "db_path": str(self.db_path),
            "profile": self.get_profile().model_dump(),
            "cached_rubrics": rubric_count,
            "recorded_mistakes": mistake_count,
            "ignore_patterns": ignore_count,
            "top_mistakes": self.get_past_mistakes(limit=5),
        }

    def clear_all(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                DELETE FROM student_profile;
                DELETE FROM rubric_cache;
                DELETE FROM past_mistakes;
                DELETE FROM mistake_projects;
                DELETE FROM ignore_patterns;
                """
            )
