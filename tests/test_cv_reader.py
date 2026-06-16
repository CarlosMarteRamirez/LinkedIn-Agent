"""Tests for CV text extraction."""

from __future__ import annotations

from pathlib import Path

from src.cv_reader import read_cv_text


def test_read_cv_text_missing_file(tmp_path: Path) -> None:
    assert read_cv_text(tmp_path / "missing.pdf") == ""


def test_read_cv_text_plain_text(tmp_path: Path) -> None:
    cv = tmp_path / "cv.txt"
    cv.write_text("Python developer with 1 year experience.", encoding="utf-8")
    text = read_cv_text(cv)
    assert "Python developer" in text
