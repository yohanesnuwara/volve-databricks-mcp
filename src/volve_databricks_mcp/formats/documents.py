"""Text extraction from reports: PDF (pypdf), Word .docx, PowerPoint .pptx."""

from __future__ import annotations

import logging
from pathlib import Path

from ..storage import VolveError
from .common import clean, truncate

logging.getLogger("pypdf").setLevel(logging.ERROR)

DOC_EXTS = {".pdf", ".docx", ".docm", ".pptx"}


def _pdf(path: Path, start_page: int, max_pages: int) -> dict:
    from pypdf import PdfReader

    try:
        reader = PdfReader(str(path), strict=False)
    except Exception as exc:  # noqa: BLE001
        raise VolveError(f"pypdf could not open the PDF: {exc}") from exc
    if reader.is_encrypted:
        try:
            reader.decrypt("")
        except Exception as exc:  # noqa: BLE001
            raise VolveError("PDF is encrypted.") from exc
    n = len(reader.pages)
    meta = {}
    try:
        meta = {k.lstrip("/"): clean(str(v)) for k, v in (reader.metadata or {}).items()}
    except Exception:  # noqa: BLE001
        pass
    first = max(1, start_page)
    last = min(n, first + max_pages - 1)
    pages, empty = [], 0
    for i in range(first - 1, last):
        try:
            text = reader.pages[i].extract_text() or ""
        except Exception as exc:  # noqa: BLE001
            text = f"[text extraction failed: {exc}]"
        if not text.strip():
            empty += 1
        pages.append(f"--- page {i + 1} ---\n{text.strip()}")
    out = {"n_pages": n, "pages_returned": [first, last] if n else [], "metadata": meta,
           "text": "\n\n".join(pages)}
    if pages and empty == len(pages):
        out["warning"] = "No extractable text on these pages: the PDF is probably scanned images (needs OCR)."
    if last < n:
        out["next_start_page"] = last + 1
    return out


def _docx(path: Path) -> dict:
    import docx

    try:
        d = docx.Document(str(path))
    except Exception as exc:  # noqa: BLE001
        raise VolveError(f"python-docx could not open the document: {exc}") from exc
    parts = []
    for p in d.paragraphs:
        if p.text.strip():
            style = (p.style.name or "") if p.style is not None else ""
            prefix = "#" * int(style[-1]) + " " if style.startswith("Heading") and style[-1:].isdigit() else ""
            parts.append(prefix + p.text.strip())
    for t_i, table in enumerate(d.tables, 1):
        parts.append(f"\n[table {t_i}]")
        for row in table.rows:
            parts.append("\t".join(c.text.strip() for c in row.cells))
    props = d.core_properties
    meta = {k: clean(getattr(props, k, None)) for k in ("title", "author", "created", "modified", "subject")}
    return {"metadata": {k: v for k, v in meta.items() if v}, "n_paragraphs": len(d.paragraphs),
            "n_tables": len(d.tables), "text": "\n".join(parts)}


def _pptx(path: Path) -> dict:
    from pptx import Presentation

    try:
        prs = Presentation(str(path))
    except Exception as exc:  # noqa: BLE001
        raise VolveError(f"python-pptx could not open the presentation: {exc}") from exc
    slides = []
    for i, slide in enumerate(prs.slides, 1):
        texts = [sh.text_frame.text.strip() for sh in slide.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
        slides.append(f"--- slide {i} ---\n" + "\n".join(texts))
    return {"n_slides": len(prs.slides), "text": "\n\n".join(slides)}


def read_document(path: Path, start_page: int = 1, max_pages: int = 10, max_chars: int = 40000) -> dict:
    ext = path.suffix.lower()
    if ext == ".pdf":
        out = _pdf(path, start_page, max_pages)
    elif ext in (".docx", ".docm"):
        out = _docx(path)
    elif ext == ".pptx":
        out = _pptx(path)
    elif ext in (".doc", ".ppt", ".xls"):
        raise VolveError(
            f"Legacy binary Office format ({ext}) is not supported for text extraction. "
            "Use download_file and convert it locally (e.g. LibreOffice)."
        )
    else:
        raise VolveError(f"Not a supported document type: {ext}. Supported: {sorted(DOC_EXTS)}")
    out["text"], cut = truncate(out["text"], max_chars)
    if cut:
        out["truncated"] = f"text cut at {max_chars} characters; raise max_chars or page through"
    return out
