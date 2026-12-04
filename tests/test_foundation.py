import json
import sqlite3
import struct
from hashlib import sha256
from pathlib import Path

import pymupdf
import pytest

from academic_notes_automation.documents import Chapter, SourceRange, inspect_document
from academic_notes_automation.foundation import (
    extract_pdf,
    html_from_markdown,
    run_slice,
)


def make_pdf(path, text=None):
    with pymupdf.open() as doc:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
        doc.save(path)


def test_pdf(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source, "Linear regression")
    assert extract_pdf(source) == "Linear regression"


def test_empty_pdf(tmp_path):
    source = tmp_path / "empty.pdf"
    make_pdf(source)
    with pytest.raises(ValueError, match="OCR"):
        extract_pdf(source)


def test_html():
    result = html_from_markdown("# Title\n\nسلام\n\n<script>alert(1)</script>")
    assert "<h1>Title</h1>" in result
    assert "سلام" in result
    assert "<script>" not in result


def test_empty_markdown():
    with pytest.raises(ValueError, match="Empty"):
        html_from_markdown("  ")


def test_failure_persists(tmp_path):
    source = tmp_path / "empty.pdf"
    make_pdf(source)
    db = tmp_path / "state.sqlite"
    with pytest.raises(ValueError):
        run_slice(source, tmp_path / "out", db)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT status, error FROM tasks").fetchone() == (
            "failed", "DocumentError"
        )


def test_real_pipeline(tmp_path):
    source = tmp_path / "source.pdf"
    make_pdf(source, "Linear regression")
    manual = tmp_path / "manual.md"
    manual.write_text("# Regression\n\nسلام World", encoding="utf-8")
    db = tmp_path / "state.sqlite"
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    channel = "chrome" if chrome.exists() else None
    output = run_slice(source, tmp_path / "out", db,
                       manual_markdown=manual, channel=channel)
    assert (output / "notes.md").read_text(encoding="utf-8") == manual.read_text(
        encoding="utf-8"
    )
    png = (output / "1.png").read_bytes()
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert struct.unpack(">II", png[16:24]) == (1100, 1350)
    manifest = json.loads((output / "manifest.json").read_text())
    for name, digest in manifest["artifacts"].items():
        assert sha256((output / name).read_bytes()).hexdigest() == digest
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT status FROM tasks").fetchone() == ("completed",)
    second = run_slice(source, tmp_path / "out", db, channel=channel)
    assert second != output
    assert "Linear regression" in (second / "notes.md").read_text(encoding="utf-8")
    assert (output / "1.png").read_bytes() == png


def test_grouped_pipeline(tmp_path):
    source = tmp_path / "lecture.pdf"
    make_pdf(source, "Regression")
    extra = tmp_path / "extra.txt"
    extra.write_text("Supplement", encoding="utf-8")
    chapter = Chapter(3, "Combined", (
        SourceRange(inspect_document(source)), SourceRange(inspect_document(extra)),
    ))
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    output = run_slice(chapter, tmp_path / "out", tmp_path / "state.db",
                       channel="chrome" if chrome.exists() else None)
    assert "Regression\n\nSupplement" in (output / "notes.md").read_text(encoding="utf-8")
    manifest = json.loads((output / "manifest.json").read_text())
    assert manifest["chapter_id"] == chapter.id
    assert manifest["chapter_number"] == 3
    assert manifest["sources"] == chapter.references()
    assert str(tmp_path) not in json.dumps(manifest)
