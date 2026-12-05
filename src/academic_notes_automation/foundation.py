"""Minimal local vertical slice; richer domain services belong to later milestones."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from markdown_it import MarkdownIt
from playwright.sync_api import sync_playwright

from .documents import Chapter, SourceRange, file_hash, inspect_document


def extract_pdf(source: Path) -> str:
    return SourceRange(inspect_document(source)).extract()


def mock_generate(text: str) -> str:
    # A deterministic fixture provider, not an academic summarizer.
    return "# Mock notes\n\n" + text


def html_from_markdown(markdown: str, *, padding: int = 24) -> str:
    if not markdown.strip():
        raise ValueError("Empty notes")
    body = MarkdownIt("commonmark", {"html": False}).enable("table").render(markdown)
    return (
        '<!doctype html><html lang="fa"><meta charset="utf-8">'
        f'<style>body{{margin:0;padding:{padding}px;font:18px/1.65 Arial,sans-serif;'
        'overflow-wrap:anywhere}pre{white-space:pre-wrap;direction:ltr}'
        'table{border-collapse:collapse;max-width:100%}td,th{border:1px solid #aaa;'
        'padding:6px}img{max-width:100%}p,h1,h2,h3,li,td,th{unicode-bidi:plaintext}'
        '</style><body dir="auto">' + body + "</body></html>"
    )


def render_png(html: str, destination: Path, channel: str | None = None, *,
               width: int = 1100, height: int = 1350) -> None:
    with sync_playwright() as playwright:
        options = {"headless": True}
        if channel:
            options["channel"] = channel
        browser = playwright.chromium.launch(**options)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route("**/*", lambda route: route.abort())
            page.set_content(html, wait_until="load")
            page.screenshot(path=str(destination), full_page=True, animations="disabled")
        finally:
            browser.close()


def run_slice(
    source: Path | Chapter,
    output_root: Path,
    database: Path,
    *,
    manual_markdown: Path | None = None,
    channel: str | None = None,
) -> Path:
    """Store task state and unique output directory without replacing existing notes."""
    task_id = uuid4().hex
    output = output_root / task_id
    database.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(database)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, status TEXT NOT NULL, "
            "source_hash TEXT NOT NULL, output_id TEXT NOT NULL, error TEXT)"
        )
        digest = (file_hash(source) if isinstance(source, Path) else
                  sha256(json.dumps(source.references(), sort_keys=True).encode()).hexdigest())
        db.execute("INSERT INTO tasks VALUES (?, ?, ?, ?, NULL)",
                   (task_id, "preparing", digest, task_id))
        db.commit()
        try:
            chapter = (Chapter(1, source.stem, (SourceRange(inspect_document(source)),))
                       if isinstance(source, Path) else source)
            text = chapter.extract()
            markdown = (
                manual_markdown.read_text(encoding="utf-8")
                if manual_markdown else mock_generate(text)
            )
            html = html_from_markdown(markdown)
            output.mkdir(parents=True, exist_ok=False)
            (output / "notes.md").write_text(markdown, encoding="utf-8")
            (output / "notes.html").write_text(html, encoding="utf-8")
            db.execute("UPDATE tasks SET status='rendering' WHERE id=?", (task_id,))
            db.commit()
            render_png(html, output / "1.png", channel)
            artifacts = {}
            for name in ("notes.md", "notes.html", "1.png"):
                payload = (output / name).read_bytes()
                if not payload:
                    raise ValueError("Empty artifact")
                artifacts[name] = sha256(payload).hexdigest()
            manifest = {
                "task_id": task_id, "source_sha256": digest,
                "chapter_id": chapter.id, "chapter_number": chapter.number,
                "sources": chapter.references(),
                "provider": "manual" if manual_markdown else "mock",
                "status": "completed", "artifacts": artifacts,
            }
            (output / "manifest.json").write_text(
                json.dumps(manifest, indent=2), encoding="utf-8"
            )
            db.execute("UPDATE tasks SET status='completed' WHERE id=?", (task_id,))
        except Exception as exc:
            db.execute("UPDATE tasks SET status='failed', error=? WHERE id=?",
                       (type(exc).__name__, task_id))
            raise
        finally:
            db.commit()
    return output
