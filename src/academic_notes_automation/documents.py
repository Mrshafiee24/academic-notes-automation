"""Validated local source catalog and ordered chapter definitions."""

import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pymupdf


class DocumentError(ValueError):
    """Invalid or changed source document."""


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return sha256_stream(stream)


def sha256_stream(stream) -> str:
    digest = sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class Document:
    path: Path
    digest: str
    size: int
    format: str
    page_count: int
    title: str
    blank_pages: tuple[int, ...] = ()


def inspect_document(path: Path) -> Document:
    path = path.resolve()
    kind = path.suffix.lower()
    if kind not in {".pdf", ".md", ".txt"}:
        raise DocumentError("Supported formats: PDF, Markdown, TXT")
    try:
        if not path.is_file():
            raise DocumentError("Source must be a regular file")
        digest = file_hash(path)
        size = path.stat().st_size
        title = path.stem
        blank = ()
        count = 1
        if kind == ".pdf":
            with pymupdf.open(path) as pdf:
                if not pdf.is_pdf or pdf.needs_pass or pdf.is_repaired:
                    raise DocumentError("Expected an intact unlocked PDF")
                count = len(pdf)
                blank = tuple(i for i, page in enumerate(pdf, 1)
                              if not page.get_text().strip())
                title = (pdf.metadata or {}).get("title") or title
                if count == 0 or len(blank) == count:
                    raise DocumentError("PDF has no usable text; OCR may be required")
        else:
            content = path.read_text(encoding="utf-8-sig")
            if not content.strip() or "\x00" in content:
                raise DocumentError("Expected nonempty UTF-8 text")
        if file_hash(path) != digest:
            raise DocumentError("Source changed during inspection")
        return Document(path, digest, size, kind[1:], count, title, blank)
    except DocumentError:
        raise
    except (OSError, UnicodeError, RuntimeError, ValueError) as exc:
        raise DocumentError("Cannot read source; check format, encoding and integrity") from exc


@dataclass(frozen=True)
class SourceRange:
    document: Document
    start: int = 1
    end: int | None = None

    def __post_init__(self):
        end = self.document.page_count if self.end is None else self.end
        if type(self.start) is not int or type(end) is not int:
            raise DocumentError("Page bounds must be integers")
        if not 1 <= self.start <= end <= self.document.page_count:
            raise DocumentError("Page range is outside source bounds")
        object.__setattr__(self, "end", end)

    def reference(self) -> dict:
        return {"sha256": self.document.digest, "format": self.document.format,
                "start_page": self.start, "end_page": self.end}

    def extract(self) -> str:
        doc = self.document
        if file_hash(doc.path) != doc.digest:
            raise DocumentError("Source changed after import")
        if doc.format == "pdf":
            with pymupdf.open(doc.path) as pdf:
                pages = [pdf[i].get_text().strip()
                         for i in range(self.start - 1, self.end)]
            if any(not page for page in pages):
                raise DocumentError("Selected range contains pages without text; OCR or review required")
            text = "\n\n".join(pages)
        else:
            text = doc.path.read_text(encoding="utf-8-sig").strip()
        if file_hash(doc.path) != doc.digest:
            raise DocumentError("Source changed during extraction")
        return text


@dataclass(frozen=True)
class Chapter:
    number: int
    title: str
    sources: tuple[SourceRange, ...]
    id: str = field(default_factory=lambda: uuid4().hex)

    def __post_init__(self):
        if type(self.number) is not int or self.number < 1:
            raise DocumentError("Chapter number must be positive")
        if not self.title.strip() or not self.sources:
            raise DocumentError("Chapter requires a title and at least one source")
        seen = set()
        for source in self.sources:
            for page in range(source.start, source.end + 1):
                key = (source.document.digest, page)
                if key in seen:
                    raise DocumentError("Overlapping source pages in chapter")
                seen.add(key)

    def extract(self) -> str:
        return "\n\n".join(source.extract() for source in self.sources)

    def references(self) -> list[dict]:
        return [source.reference() for source in self.sources]


def filename_chapter(path: Path) -> tuple[int | None, str]:
    stem = path.stem
    match = re.match(r"^(?:chapter[ _-]*)?(\d+)[ _.-]+(.*)$", stem, re.IGNORECASE)
    if match:
        return int(match[1]), match[2].replace("_", " ").strip() or stem
    return None, stem.replace("_", " ").strip()


class DocumentCatalog:
    """Deduplicate by content; preserve canonical local source references."""

    def __init__(self):
        self.documents: dict[str, Document] = {}
        self.chapters: list[Chapter] = []

    def import_file(self, path: Path) -> Document:
        document = inspect_document(path)
        existing = self.documents.get(document.digest)
        if existing and existing.path.is_file() and file_hash(existing.path) == existing.digest:
            return existing
        self.documents[document.digest] = document
        return document

    def add_chapter(self, chapter: Chapter) -> None:
        if any(c.id == chapter.id or c.number == chapter.number for c in self.chapters):
            raise DocumentError("Duplicate chapter ID or number")
        if any(s.document.digest not in self.documents for s in chapter.sources):
            raise DocumentError("Import chapter sources first")
        self.chapters.append(chapter)
        self.chapters.sort(key=lambda c: c.number)

    def reorder(self, ids: list[str]) -> None:
        from dataclasses import replace
        by_id = {c.id: c for c in self.chapters}
        if len(ids) != len(by_id) or set(ids) != set(by_id):
            raise DocumentError("Reorder must contain every chapter exactly once")
        self.chapters = [replace(by_id[ident], number=i)
                         for i, ident in enumerate(ids, 1)]


def chapter_from_paths(paths: list[Path], pages: list[str] | None = None, *,
                       number: int | None = None, title: str | None = None) -> Chapter:
    """Build a chapter from user-selected files and inclusive page ranges."""
    if not paths:
        raise DocumentError("At least one source is required")
    if pages and len(pages) != len(paths):
        raise DocumentError("Provide one page range per source")
    catalog = DocumentCatalog()
    documents = [catalog.import_file(path) for path in paths]
    sources = []
    for doc, spec in zip(documents, pages or ["all"] * len(paths)):
        if spec == "all":
            sources.append(SourceRange(doc))
        else:
            try:
                start, end = map(int, spec.split(":"))
            except ValueError as exc:
                raise DocumentError("Page range must be START:END or all") from exc
            sources.append(SourceRange(doc, start, end))
    inferred_number, inferred_title = filename_chapter(paths[0])
    chapter = Chapter(number if number is not None else inferred_number or 1,
                      title if title is not None else inferred_title, tuple(sources))
    catalog.add_chapter(chapter)
    return chapter
