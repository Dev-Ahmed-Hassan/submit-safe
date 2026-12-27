"""Rubric Parser Agent: turns unstructured rubric PDFs into grounded RubricSpecs."""

from __future__ import annotations

from pathlib import Path

from submitsafe.core.interfaces import (
    LLMClientProtocol,
    MemoryStoreProtocol,
    PDFReaderProtocol,
)
from submitsafe.core.schemas import RubricSpec
from submitsafe.core.tools.file_inspector import DEFAULT_FORBIDDEN_PATTERNS

RUBRIC_SYSTEM_PROMPT = """You are the Rubric Parser Agent inside SubmitSafe.
Your job is to extract ALL concrete, verifiable pre-submission compliance requirements from an assignment rubric or template PDF.

CRITICAL ANTI-HALLUCINATION & COMPLETENESS RULES:
1. Extract ONLY requirements explicitly stated in the PDF text. Never invent required files, size limits, or naming rules.
2. Extract EVERY submission requirement and checklist item in the PDF into `grounded_rules` — do not skip report/content checklist items!
   - Tag file presence, naming, junk exclusion, archive size, student ID, secret redaction, and code/sandbox rules as `verification_type: "automated"`.
   - Tag content/report/screenshot requirements (e.g., "All 25 labs covered", "Include Steps to Reproduce and Remediation", "Use full-window readable screenshots") with `category: "content"` and `verification_type: "manual"`.
3. For EVERY rule in `grounded_rules` (and whenever `require_student_identifier` is true), include the verbatim `source_quote` and exact 1-indexed `page` number from the PDF.
4. Normalize placeholder filenames in `required_files` and `archive_name_pattern`: replace full-name placeholders (`YourName`, `<Name>`, `[Name]`) with `{student_name}`, last-name placeholders (`<LastName>`, `LastName`) with `{last_name}`, and ID placeholders (`RollNo`, `<RollNumber>`, `StudentID`) with `{student_id}`. Set `require_top_level_folder: true` if the rubric requires files inside the .zip to sit under a single top-level folder matching the archive name.
5. Put ONLY unconditionally mandatory files for `primary_language` in `required_files` — never include optional files (e.g. "Required ONLY if optional...") or files belonging only to an alternate language track (e.g. do not put `Makefile` if `primary_language` is `"python"`).
6. Extract any explicitly required folder/directory names into `required_directories` (e.g., `"DLInterfaces"`, `"DL/DB"`, `"UI"`).
7. Keep `entry_point_hint` (relative file path ONLY, e.g. `"src/main.py"`), `run_command_hint` (full CLI command if exact flags are required), and `test_command_hint` strictly consistent with `primary_language` (leave `null` if unspecified for that track).
8. If a field (like `max_archive_size_mb` or `archive_name_pattern`) is not mentioned in the PDF, leave it null. If the rubric is for a report-only or non-code assignment, set `primary_language` to `"unknown"`.
"""


class RubricParserAgent:
    """Reads a rubric PDF, checks SQLite hash cache, and extracts a grounded RubricSpec."""

    def __init__(
        self,
        pdf_reader: PDFReaderProtocol,
        llm: LLMClientProtocol,
        memory: MemoryStoreProtocol,
    ) -> None:
        self.pdf_reader = pdf_reader
        self.llm = llm
        self.memory = memory

    def run(self, rubric_pdf_path: Path, bypass_cache: bool = False) -> tuple[RubricSpec, bool]:
        doc = self.pdf_reader.read(rubric_pdf_path)

        if not bypass_cache:
            cached = self.memory.get_cached_rubric(doc.sha256)
            if cached is not None:
                return cached, True

        user_prompt = (
            f"Rubric File: {Path(doc.file_path).name}\n"
            f"Total Pages: {doc.page_count}\n\n"
            f"{doc.full_text}"
        )
        spec = self.llm.generate_structured(
            system_prompt=RUBRIC_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=RubricSpec,
        )
        spec.rubric_sha256 = doc.sha256
        # Normalize trailing slashes (e.g. "build/" -> "build") and preserve base junk defaults
        cleaned_patterns = [
            p.strip().rstrip("/") for p in spec.forbidden_patterns if p and p.strip().rstrip("/")
        ]
        spec.forbidden_patterns = list(
            dict.fromkeys(list(DEFAULT_FORBIDDEN_PATTERNS) + cleaned_patterns)
        )
        self.memory.cache_rubric(doc.sha256, spec)
        return spec, False
