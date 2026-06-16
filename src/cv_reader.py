"""Extract text from CV files for form-filling context."""

from __future__ import annotations

from pathlib import Path

from src.logging_config import get_logger

logger = get_logger("cv_reader")

DEFAULT_MAX_CHARS = 6000


def read_cv_text(cv_path: Path, *, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    """Read CV as plain text. Supports PDF; returns empty string if unreadable."""
    if not cv_path.exists():
        logger.warning("CV not found: %s", cv_path)
        return ""

    suffix = cv_path.suffix.lower()
    if suffix == ".pdf":
        text = _read_pdf(cv_path)
    elif suffix in (".txt", ".md"):
        text = cv_path.read_text(encoding="utf-8", errors="replace")
    else:
        logger.warning("Unsupported CV format: %s", cv_path)
        return ""

    text = " ".join(text.split())
    if len(text) > max_chars:
        text = text[:max_chars] + "..."
    return text


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError:
        logger.warning("pypdf not installed; CV text unavailable for Ollama prompts")
        return ""

    try:
        reader = PdfReader(str(path))
        pages: list[str] = []
        for page in reader.pages:
            extracted = page.extract_text()
            if extracted:
                pages.append(extracted)
        return "\n".join(pages)
    except Exception as exc:
        logger.warning("Failed to read CV PDF %s: %s", path, exc)
        return ""
