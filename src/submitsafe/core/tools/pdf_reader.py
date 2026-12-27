"""PDF Reader tool backed by PyMuPDF (`fitz`)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from submitsafe.core.schemas import PDFDocument, PDFPage


class PyMuPDFReader:
    """Implements PDFReaderProtocol using PyMuPDF."""

    def read(self, pdf_path: Path) -> PDFDocument:
        resolved = pdf_path.expanduser().resolve()
        if not resolved.is_file():
            raise FileNotFoundError(f"Rubric PDF not found: {resolved}")

        raw_bytes = resolved.read_bytes()
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        try:
            import pymupdf  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "PyMuPDF (`pymupdf`) is required to read rubric PDFs."
            ) from exc

        pages: list[PDFPage] = []
        with pymupdf.open(stream=raw_bytes, filetype="pdf") as doc:
            for idx, page in enumerate(doc, start=1):
                text = page.get_text("text") or ""
                pages.append(PDFPage(page_number=idx, text=text.strip()))

        return PDFDocument(
            file_path=str(resolved),
            sha256=sha256,
            page_count=len(pages),
            pages=pages,
        )
