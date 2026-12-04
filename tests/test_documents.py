from pathlib import Path

import pymupdf
import pytest

from academic_notes_automation.documents import (
    Chapter,
    DocumentCatalog,
    DocumentError,
    SourceRange,
    filename_chapter,
    inspect_document,
)


def pdf(path, texts):
    with pymupdf.open() as doc:
        for text in texts:
            page = doc.new_page()
            if text:
                page.insert_text((72, 72), text)
        doc.set_metadata({"title": "Lecture"})
        doc.save(path)


def test_pdf_metadata_and_ranges(tmp_path):
    path = tmp_path / "01-intro.pdf"
    pdf(path, ["First", "Second", "Third"])
    doc = inspect_document(path)
    assert (doc.title, doc.page_count, doc.format) == ("Lecture", 3, "pdf")
    assert SourceRange(doc, 2, 3).extract() == "Second\n\nThird"
    assert filename_chapter(path) == (1, "intro")
    with pytest.raises(DocumentError):
        SourceRange(doc, 0, 3)
    with pytest.raises(DocumentError):
        SourceRange(doc, 3, 2)


@pytest.mark.parametrize("suffix", [".md", ".txt"])
def test_utf8(tmp_path, suffix):
    path = tmp_path / ("notes" + suffix)
    path.write_text("سلام world", encoding="utf-8-sig")
    assert SourceRange(inspect_document(path)).extract() == "سلام world"


@pytest.mark.parametrize("name,data", [
    ("bad.pdf", b"not a pdf"), ("empty.txt", b" "), ("bad.md", b"\xff"),
    ("file.exe", b"hello"), ("binary.txt", b"\x00hello"),
])
def test_invalid(tmp_path, name, data):
    path = tmp_path / name
    path.write_bytes(data)
    with pytest.raises(DocumentError):
        inspect_document(path)


def test_partial_ocr(tmp_path):
    path = tmp_path / "partial.pdf"
    pdf(path, ["Good", None])
    doc = inspect_document(path)
    assert doc.blank_pages == (2,)
    assert SourceRange(doc, 1, 1).extract() == "Good"
    with pytest.raises(DocumentError, match="OCR"):
        SourceRange(doc).extract()


def test_encrypted(tmp_path):
    path = tmp_path / "locked.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Secret")
        doc.save(path, encryption=pymupdf.PDF_ENCRYPT_AES_256,
                 owner_pw="owner123", user_pw="user123")
    with pytest.raises(DocumentError):
        inspect_document(path)


def test_catalog_split_group_reorder(tmp_path):
    path = tmp_path / "lecture.pdf"
    pdf(path, ["One", "Two"])
    copy = tmp_path / "copy.pdf"
    copy.write_bytes(path.read_bytes())
    text = tmp_path / "extra.txt"
    text.write_text("Extra", encoding="utf-8")
    catalog = DocumentCatalog()
    doc = catalog.import_file(path)
    assert catalog.import_file(copy) is doc
    extra = catalog.import_file(text)
    assert len(catalog.documents) == 2
    first = Chapter(1, "First", (SourceRange(doc, 1, 1),))
    second = Chapter(2, "Second", (SourceRange(doc, 2, 2), SourceRange(extra)))
    catalog.add_chapter(second)
    catalog.add_chapter(first)
    assert second.extract() == "Two\n\nExtra"
    assert len(second.references()) == 2
    catalog.reorder([second.id, first.id])
    assert [(c.number, c.title) for c in catalog.chapters] == [(1, "Second"), (2, "First")]
    with pytest.raises(DocumentError):
        catalog.reorder([second.id])
    with pytest.raises(DocumentError):
        Chapter(3, "Overlap", (SourceRange(doc), SourceRange(doc, 1, 1)))
    with pytest.raises(DocumentError):
        catalog.add_chapter(first)


def test_changed_source(tmp_path):
    path = tmp_path / "source.txt"
    path.write_text("original")
    source = SourceRange(inspect_document(path))
    path.write_text("modified")
    with pytest.raises(DocumentError, match="changed"):
        source.extract()


def test_filename():
    assert filename_chapter(Path("Chapter_12_Linear_Regression.pdf")) == (
        12, "Linear Regression"
    )
    assert filename_chapter(Path("PCA.pdf")) == (None, "PCA")
