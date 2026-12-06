"""Persistent local chapter queue."""
from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager, nullcontext
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from . import generation
from .advanced_render import render_advanced
from .documents import Chapter, Document, DocumentCatalog, SourceRange, file_hash, inspect_document
from .foundation import html_from_markdown, mock_generate, render_png
from .prompts import effective_settings
from .queue_artifacts import (
    NAMES,
    ArtifactError,
    digest_artifacts,
    publication_paths,
    sync_file,
    validate_png,
    verify_capture_hashes,
    verify_publication,
    write_durable,
)
from .queue_lock import worker_lock
from .render_config import RenderError, settings

LOG = logging.getLogger(__name__)
ACTIVE = ("Preparing", "Generating", "Validating", "Rendering", "Exporting")
TRANSITIONS = {
    "Pending": {"Preparing", "Paused", "Cancelled"},
    "Preparing": {"Generating", "Validating", "Awaiting User"},
    "Generating": {"Validating", "Awaiting User"},
    "Awaiting User": {"Pending", "Paused", "Cancelled"},
    "Validating": {"Rendering"},
    "Rendering": {"Exporting"},
    "Exporting": {"Completed"},
    "Paused": {"Pending", "Cancelled"},
    "Failed": {"Pending", "Cancelled"},
    "Cancelled": {"Pending"},
    "Completed": {"Pending"},
}
for state in ACTIVE:
    TRANSITIONS[state].update({"Failed", "Paused", "Cancelled", "Pending"})

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS courses(id TEXT PRIMARY KEY, project_id TEXT NOT NULL
 REFERENCES projects(id), title TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chapters(id TEXT PRIMARY KEY, course_id TEXT NOT NULL
 REFERENCES courses(id), number INTEGER NOT NULL, title TEXT NOT NULL,
 UNIQUE(course_id, number));
CREATE TABLE IF NOT EXISTS documents(digest TEXT PRIMARY KEY, path TEXT NOT NULL,
 size INTEGER NOT NULL, format TEXT NOT NULL, pages INTEGER NOT NULL,
 title TEXT NOT NULL, blank TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS chapter_sources(chapter_id TEXT REFERENCES chapters(id),
 ordinal INTEGER NOT NULL, digest TEXT REFERENCES documents(digest),
 first_page INTEGER NOT NULL, last_page INTEGER NOT NULL,
 PRIMARY KEY(chapter_id, ordinal));
CREATE TABLE IF NOT EXISTS queue_tasks(id TEXT PRIMARY KEY, chapter_id TEXT NOT NULL
 UNIQUE REFERENCES chapters(id), status TEXT NOT NULL, provider TEXT NOT NULL,
 prompt_version TEXT NOT NULL, prompt_config TEXT NOT NULL, output_root TEXT NOT NULL,
 channel TEXT, created TEXT NOT NULL, completed TEXT, retries INTEGER NOT NULL DEFAULT 0,
 error TEXT, markdown TEXT, manual TEXT, artifacts TEXT, output_dir TEXT,
 revision INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS transitions(seq INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id TEXT NOT NULL REFERENCES queue_tasks(id), old TEXT, new TEXT NOT NULL,
 at TEXT NOT NULL, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS publications(
 attempt TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES queue_tasks(id),
 revision INTEGER NOT NULL, root TEXT NOT NULL, status TEXT NOT NULL,
 hashes TEXT, created TEXT NOT NULL, completed TEXT);
CREATE TABLE IF NOT EXISTS queue_settings(
 id INTEGER PRIMARY KEY CHECK(id=1), paused INTEGER NOT NULL CHECK(paused IN (0,1)));
INSERT OR IGNORE INTO queue_settings VALUES(1,0);
CREATE INDEX IF NOT EXISTS queue_status ON queue_tasks(status);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


class QueueError(ValueError):
    """Invalid queue operation."""


DEFAULT_RENDER = {"width": 1100, "height": 1350, "padding": 24}


def render_settings(values: dict | None = None) -> dict:
    try:
        return settings(values)
    except RenderError as exc:
        raise QueueError(str(exc)) from exc


def text_hash(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def validate_markdown(markdown: str) -> None:
    if not isinstance(markdown, str) or not markdown.strip():
        raise QueueError("Empty or invalid Markdown")
    if "\x00" in markdown:
        raise QueueError("Markdown must not contain NUL characters")
    try:
        markdown.encode("utf-8")
    except UnicodeError as exc:
        raise QueueError("Markdown must be valid UTF-8") from exc


class Queue:
    def __init__(self, database: Path):
        self.database = database.resolve()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            # executescript implicitly commits. Run each statement in our transaction instead.
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    db.execute(statement)
            columns = {row["name"] for row in db.execute("PRAGMA table_info(queue_tasks)")}
            for name, definition in {
                "attempt": "TEXT",
                "markdown_hash": "TEXT",
                "render_config": "TEXT NOT NULL DEFAULT '{}'",
            }.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE queue_tasks ADD COLUMN {name} {definition}")
            # Only the schema migration may adopt draft content. Never silently
            # regenerate a missing integrity hash on ordinary database reopen.
            if "markdown_hash" not in columns:
                for row in db.execute("SELECT id,markdown FROM queue_tasks WHERE "
                                      "markdown IS NOT NULL AND markdown_hash IS NULL"):
                    db.execute("UPDATE queue_tasks SET markdown_hash=? WHERE id=?",
                               (text_hash(row["markdown"]), row["id"]))
            generation.initialize(db)
        self.generation = generation.GenerationEngine(self)

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with closing(sqlite3.connect(self.database, timeout=30)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            with db:
                yield db

    def create_project(self, ident: str, title: str) -> None:
        if not ident.strip() or not title.strip():
            raise QueueError("Project ID and title are required")
        with self.transaction() as db:
            self._create_project(db, ident, title)
            if db.execute("SELECT title FROM projects WHERE id=?", (ident,)).fetchone()[0] != title:
                raise QueueError("Project ID already has a different title")

    @staticmethod
    def _create_project(db: sqlite3.Connection, ident: str, title: str) -> None:
        db.execute("INSERT OR IGNORE INTO projects VALUES (?,?)", (ident, title))

    def create_course(self, ident: str, project: str, title: str) -> None:
        if not all(value.strip() for value in (ident, project, title)):
            raise QueueError("Course ID, project ID and title are required")
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone():
                raise QueueError("Unknown project")
            self._create_course(db, ident, project, title)
            if db.execute("SELECT title FROM courses WHERE id=?", (ident,)).fetchone()[0] != title:
                raise QueueError("Course ID already has a different title")

    @staticmethod
    def _create_course(db: sqlite3.Connection, ident: str, project: str, title: str) -> None:
        db.execute("INSERT OR IGNORE INTO courses VALUES (?,?,?)", (ident, project, title))
        if db.execute("SELECT project_id FROM courses WHERE id=?", (ident,)).fetchone()[0] != project:
            raise QueueError("Course belongs to another project")

    def projects(self, *, connection: sqlite3.Connection | None = None) -> list[dict]:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            return [dict(row) for row in db.execute("SELECT * FROM projects ORDER BY id")]

    def courses(self, *, connection: sqlite3.Connection | None = None) -> list[dict]:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            return [dict(row) for row in db.execute("SELECT * FROM courses ORDER BY project_id,id")]

    def register_source(self, path: Path) -> Document:
        document = inspect_document(path)
        with self.transaction() as db:
            self._register_document(db, document)
            row = db.execute("SELECT * FROM documents WHERE digest=?",
                             (document.digest,)).fetchone()
            return self._document(row)

    @staticmethod
    def _document(row: sqlite3.Row) -> Document:
        return Document(Path(row["path"]), row["digest"], row["size"], row["format"],
                        row["pages"], row["title"], tuple(json.loads(row["blank"])))

    def documents(self, *, connection: sqlite3.Connection | None = None) -> list[Document]:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            return [self._document(row) for row in db.execute("SELECT * FROM documents ORDER BY path")]

    @staticmethod
    def _register_document(db: sqlite3.Connection, document: Document) -> None:
        if file_hash(document.path) != document.digest:
            raise QueueError("Source changed")
        current = db.execute("SELECT path,format FROM documents WHERE digest=?",
                             (document.digest,)).fetchone()
        canonical = document.path
        if current is not None:
            if current["format"] != document.format:
                raise QueueError("Duplicate content with conflicting source format")
            old_path = Path(current["path"])
            if old_path.is_file() and file_hash(old_path) == document.digest:
                canonical = old_path
        db.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?) "
                   "ON CONFLICT(digest) DO UPDATE SET path=excluded.path",
                   (document.digest, str(canonical), document.size, document.format,
                    document.page_count, document.title, json.dumps(document.blank_pages)))

    def add(self, chapter: Chapter, output: Path, *, project: str = "default",
            course: str = "default", provider: str = "mock",
            prompt_version: str = "1", prompt_config: dict | None = None,
            channel: str | None = None, render_config: dict | None = None,
            template: str | None = None) -> str:
        if provider not in {"mock", "manual"}:
            raise QueueError("Unsupported provider")
        if channel not in {None, "chrome", "msedge"}:
            raise QueueError("Unsupported browser")
        if not all(value.strip() for value in (project, course, prompt_version)):
            raise QueueError("Project, course and prompt version are required")
        if prompt_config is not None and not isinstance(prompt_config, dict):
            raise QueueError("Prompt configuration must be an object")
        config = json.dumps(render_settings(render_config), sort_keys=True)
        if json.loads(config).get("selected_pages"):
            raise QueueError("Selected pages require rerender of an existing publication")
        settings = effective_settings(prompt_config) if template is not None else prompt_config or {}
        prompt = json.dumps(settings, sort_keys=True, allow_nan=False)
        root = output.resolve()
        if root.exists() and not root.is_dir():
            raise QueueError("Output root must be a directory")
        ident = uuid4().hex
        with self.transaction() as db:
            self._create_project(db, project, project)
            self._create_course(db, course, project, course)
            for source in chapter.sources:
                self._register_document(db, source.document)
            existing = db.execute(
                "SELECT t.*,c.title FROM queue_tasks t JOIN chapters c ON c.id=t.chapter_id "
                "WHERE c.course_id=? AND c.number=?", (course, chapter.number)
            ).fetchone()
            if existing is not None:
                previous = self._chapter(db, existing["id"])
                old_run = generation.current(db, existing["id"])
                if (previous.title == chapter.title and previous.references() == chapter.references()
                        and (old_run["snapshot"]["template"] if old_run else None) == template
                        and existing["provider"] == provider
                        and existing["prompt_version"] == prompt_version
                        and json.loads(existing["prompt_config"]) == json.loads(prompt)
                        and existing["output_root"] == str(root)
                        and existing["channel"] == channel
                        and render_settings(json.loads(existing["render_config"]))
                        == json.loads(config)):
                    return existing["id"]
                raise QueueError("Chapter number already exists with different settings or sources")
            db.execute("INSERT INTO chapters VALUES (?,?,?,?)",
                       (chapter.id, course, chapter.number, chapter.title))
            for i, source in enumerate(chapter.sources):
                db.execute("INSERT INTO chapter_sources VALUES (?,?,?,?,?)",
                           (chapter.id, i, source.document.digest, source.start, source.end))
            db.execute("INSERT INTO queue_tasks(id,chapter_id,status,provider,prompt_version,"
                       "prompt_config,output_root,channel,created,render_config) "
                       "VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (ident, chapter.id, "Pending", provider, prompt_version,
                        prompt, str(root), channel, now(), config))
            db.execute("INSERT INTO transitions(task_id,new,at,reason) VALUES (?,?,?,?)",
                       (ident, "Pending", now(), "created"))
            if template is not None:
                snapshot = generation.make_snapshot(db, template, prompt_version, settings,
                                                    course, chapter, provider)
                generation.create_run(db, ident, snapshot)
        return ident

    def get(self, ident: str, *, connection: sqlite3.Connection | None = None) -> dict:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            row = db.execute("SELECT t.*,c.number,c.title,c.course_id FROM queue_tasks t "
                             "JOIN chapters c ON c.id=t.chapter_id WHERE t.id=?",
                             (ident,)).fetchone()
            if row is None:
                raise QueueError("Unknown task")
            return dict(row)

    def list(self, *, connection: sqlite3.Connection | None = None) -> list[dict]:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            return [dict(row) for row in db.execute(
                "SELECT t.id,t.chapter_id,t.status,t.provider,t.prompt_version,t.prompt_config,"
                "t.output_root,t.channel,t.created,t.completed,t.retries,t.error,t.artifacts,"
                "t.output_dir,t.revision,t.attempt,t.markdown_hash,t.render_config,"
                "c.number,c.title,c.course_id FROM queue_tasks t JOIN chapters c "
                "ON c.id=t.chapter_id ORDER BY c.course_id,c.number,t.created")]

    def chapter(self, ident: str, *, connection: sqlite3.Connection | None = None) -> Chapter:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            return self._chapter(db, ident)

    @staticmethod
    def _chapter(db: sqlite3.Connection, ident: str) -> Chapter:
        c = db.execute("SELECT c.* FROM chapters c JOIN queue_tasks t "
                       "ON t.chapter_id=c.id WHERE t.id=?", (ident,)).fetchone()
        if c is None:
            raise QueueError("Unknown task")
        rows = db.execute("SELECT d.*,s.first_page,s.last_page FROM chapter_sources s "
                          "JOIN documents d ON d.digest=s.digest WHERE s.chapter_id=? "
                          "ORDER BY s.ordinal", (c["id"],))
        sources = tuple(SourceRange(Queue._document(r), r["first_page"], r["last_page"])
                        for r in rows)
        return Chapter(c["number"], c["title"], sources, c["id"])

    def catalog(self, course: str) -> DocumentCatalog:
        """Restore M1 domain objects using the persistent source catalog."""
        catalog = DocumentCatalog()
        with self.transaction() as db:
            for row in db.execute("SELECT t.id FROM queue_tasks t JOIN chapters c "
                                  "ON c.id=t.chapter_id WHERE c.course_id=? ORDER BY c.number",
                                  (course,)):
                chapter = self._chapter(db, row["id"])
                for source in chapter.sources:
                    catalog.documents[source.document.digest] = source.document
                catalog.add_chapter(chapter)
        return catalog

    def reorder(self, course: str, chapter_ids: list[str]) -> None:
        with worker_lock(self.database), self.transaction() as db:
            if not db.execute("SELECT 1 FROM courses WHERE id=?", (course,)).fetchone():
                raise QueueError("Unknown course")
            if db.execute("SELECT 1 FROM queue_tasks t JOIN chapters c ON c.id=t.chapter_id "
                          "WHERE c.course_id=? AND t.status IN (?,?,?,?,?)",
                          (course, *ACTIVE)).fetchone():
                raise QueueError("Recover interrupted tasks before reordering")
            ids = {r[0] for r in db.execute("SELECT id FROM chapters WHERE course_id=?", (course,))}
            if set(chapter_ids) != ids or len(chapter_ids) != len(ids):
                raise QueueError("Reorder must contain every course chapter exactly once")
            db.execute("UPDATE chapters SET number=-number WHERE course_id=?", (course,))
            for number, chapter_id in enumerate(chapter_ids, 1):
                db.execute("UPDATE chapters SET number=? WHERE id=?", (number, chapter_id))

    def history(self, ident: str, *, connection: sqlite3.Connection | None = None) -> list[dict]:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            if not db.execute("SELECT 1 FROM queue_tasks WHERE id=?", (ident,)).fetchone():
                raise QueueError("Unknown task")
            return [dict(r) for r in db.execute("SELECT * FROM transitions WHERE task_id=? "
                                                "ORDER BY seq", (ident,))]

    def _move(self, db: sqlite3.Connection, ident: str, target: str,
              reason: str, expected: str | None = None) -> None:
        row = db.execute("SELECT status FROM queue_tasks WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise QueueError("Unknown task")
        old = row[0]
        if (expected is not None and old != expected) or target not in TRANSITIONS[old]:
            raise QueueError(f"Invalid transition: {old} -> {target}")
        db.execute("UPDATE queue_tasks SET status=?,completed=? WHERE id=?",
                   (target, now() if target in {"Completed", "Failed", "Cancelled"} else None,
                    ident))
        db.execute("INSERT INTO transitions(task_id,old,new,at,reason) VALUES (?,?,?,?,?)",
                   (ident, old, target, now(), reason))

    def control(self, ident: str, action: str, *, render_config: dict | None = None) -> None:
        targets = {"pause": "Paused", "resume": "Pending", "cancel": "Cancelled",
                   "skip": "Cancelled", "retry": "Pending", "restart": "Pending",
                   "rerender": "Pending"}
        allowed = {"pause": {"Pending", "Awaiting User", *ACTIVE},
                   "resume": {"Paused"}, "cancel": {"Pending", "Paused", "Awaiting User", *ACTIVE},
                   "skip": {"Pending", "Paused", "Awaiting User"},
                   "retry": {"Failed"}, "restart": {"Completed", "Failed", "Cancelled"},
                   "rerender": {"Completed", "Failed"}}
        if action not in targets:
            raise QueueError("Unknown action")
        with self.transaction() as db:
            row = db.execute("SELECT status,markdown,render_config FROM queue_tasks WHERE id=?",
                             (ident,)).fetchone()
            if row is None or row["status"] not in allowed[action]:
                raise QueueError("Invalid control for current state")
            if action == "rerender" and not row["markdown"]:
                raise QueueError("No saved Markdown")
            if render_config is not None:
                if action != "rerender":
                    raise QueueError("Rendering settings require rerender")
                previous = json.loads(row["render_config"])
                if "selected_pages" in previous:
                    previous["selected_pages"] = []
                merged = render_settings(previous | render_config)
                db.execute("UPDATE queue_tasks SET render_config=? WHERE id=?",
                           (json.dumps(merged, sort_keys=True), ident))
            elif action in {"restart", "rerender"}:
                previous = json.loads(row["render_config"])
                if previous.get("selected_pages"):
                    previous["selected_pages"] = []
                    db.execute("UPDATE queue_tasks SET render_config=? WHERE id=?",
                               (json.dumps(previous, sort_keys=True), ident))
            self._move(db, ident, targets[action], action)
            if action == "retry":
                db.execute("UPDATE queue_tasks SET retries=retries+1,error=NULL WHERE id=?",
                           (ident,))
            if action in {"restart", "rerender"}:
                db.execute("UPDATE queue_tasks SET revision=revision+1,error=NULL WHERE id=?",
                           (ident,))
                if action == "restart":
                    generation.reset(db, ident)
                    db.execute("UPDATE queue_tasks SET markdown=NULL,markdown_hash=NULL,"
                               "manual=NULL WHERE id=?",
                               (ident,))

    def supply(self, ident: str, markdown: str, ordinal: int | None = None) -> list[dict] | None:
        if self.generation.state(ident) is not None:
            return self.generation.supply(ident, markdown, ordinal)
        if ordinal is not None:
            raise QueueError("Legacy task has no sections")
        validate_markdown(markdown)
        with self.transaction() as db:
            row = db.execute("SELECT provider FROM queue_tasks WHERE id=?", (ident,)).fetchone()
            if row is None or row["provider"] != "manual":
                raise QueueError("Task is not a manual provider task")
            self._move(db, ident, "Pending", "manual import", "Awaiting User")
            db.execute("UPDATE queue_tasks SET manual=? WHERE id=?", (markdown, ident))
        return None

    def recover(self) -> int:
        """The OS lock prevents recovery from racing a live worker."""
        with worker_lock(self.database):
            return self._recover()

    def _recover(self) -> int:
        tasks = [task for task in self.list() if task["status"] in ACTIVE]
        for task in tasks:
            ident = task["id"]
            if task["status"] == "Exporting" and task["attempt"]:
                try:
                    self._finish_publication(ident, task["attempt"])
                    continue
                except (OSError, ValueError):
                    self._fail(ident, "ArtifactRecoveryError")
                    continue
            with self.transaction() as db:
                current = db.execute("SELECT status,attempt FROM queue_tasks WHERE id=?",
                                     (ident,)).fetchone()
                if current["status"] in ACTIVE:
                    self._move(db, ident, "Pending", "interrupted")
                    self._abandon(db, ident)
        with self.transaction() as db:
            # Also account for a crash after a user paused/cancelled a live worker.
            db.execute("UPDATE publications SET status='abandoned' WHERE status IN "
                       "('staging','prepared') AND task_id IN (SELECT id FROM queue_tasks "
                       "WHERE status NOT IN (?,?,?,?,?))", ACTIVE)
            db.execute("UPDATE queue_tasks SET attempt=NULL WHERE status NOT IN (?,?,?,?,?)",
                       ACTIVE)
        return len(tasks)

    def set_paused(self, paused: bool) -> None:
        """Pause the queue between tasks; per-task pause is cooperative at checkpoints."""
        with self.transaction() as db:
            db.execute("UPDATE queue_settings SET paused=? WHERE id=1", (int(paused),))

    def is_paused(self, *, connection: sqlite3.Connection | None = None) -> bool:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            return bool(db.execute("SELECT paused FROM queue_settings WHERE id=1").fetchone()[0])

    def check_integrity(self) -> bool:
        with self.transaction() as db:
            if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise QueueError("SQLite integrity check failed")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise QueueError("SQLite foreign key check failed")
        return True

    def _claim(self) -> str | None:
        with self.transaction() as db:
            if db.execute("SELECT paused FROM queue_settings WHERE id=1").fetchone()[0]:
                return None
            if db.execute("SELECT 1 FROM queue_tasks WHERE status IN (?,?,?,?,?)", ACTIVE).fetchone():
                return None
            row = db.execute("SELECT t.id FROM queue_tasks t JOIN chapters c ON c.id=t.chapter_id "
                             "WHERE t.status='Pending' ORDER BY c.course_id,c.number,t.created "
                             "LIMIT 1").fetchone()
            if row is None:
                return None
            self._move(db, row[0], "Preparing", "claimed")
            return row[0]

    def _advance(self, ident: str, old: str, new: str, **values: str) -> None:
        with self.transaction() as db:
            self._move(db, ident, new, "pipeline", old)
            for key, value in values.items():
                if key not in {"markdown", "markdown_hash", "artifacts", "output_dir", "error"}:
                    raise QueueError("Invalid field")
                db.execute(f"UPDATE queue_tasks SET {key}=? WHERE id=?", (value, ident))

    def run(self) -> list[str]:
        processed = []
        with worker_lock(self.database):
            interrupted = [task["id"] for task in self.list() if task["status"] in ACTIVE]
            self._recover()
            # Surface recovered completions/failures to the caller, including the CLI.
            processed.extend(ident for ident in interrupted
                             if self.get(ident)["status"] in {"Completed", "Failed"})
            while (ident := self._claim()) is not None:
                self._process(ident)
                processed.append(ident)
        return processed

    def publications(self, ident: str, *, connection: sqlite3.Connection | None = None) -> list[dict]:
        with (self.transaction() if connection is None else nullcontext(connection)) as db:
            return [dict(row) for row in db.execute(
                "SELECT * FROM publications WHERE task_id=? ORDER BY created,attempt", (ident,))]

    def verify(self, ident: str) -> bool:
        task = self.get(ident)
        if not task["output_dir"] or not task["artifacts"]:
            raise QueueError("No published artifacts")
        for publication in self.publications(ident):
            if publication["status"] != "published":
                continue
            _, final = publication_paths(Path(publication["root"]), ident, publication["attempt"])
            if str(final) == task["output_dir"]:
                expected = json.loads(publication["hashes"])
                if (not isinstance(expected, dict)
                        or expected != json.loads(task["artifacts"])):
                    raise QueueError("Publication reference mismatch")
                metadata = {
                    "chapter_id": task["chapter_id"],
                    "sources": self.chapter(ident).references(),
                    "provider": task["provider"],
                    "prompt_version": task["prompt_version"],
                    "revision": publication["revision"],
                    "generation": None,
                }
                with self.transaction() as db:
                    link = db.execute("SELECT run_id FROM generation_publications WHERE attempt=?",
                                      (publication["attempt"],)).fetchone()
                    if link:
                        provenance = self.generation.metadata_in_transaction(
                            db, ident, expected["notes.md"], link["run_id"])
                        historical = generation.current(db, ident, link["run_id"])
                        metadata.update(generation=provenance, provider=provenance["provider"],
                                        prompt_version=provenance["version"],
                                        sources=historical["snapshot"]["sources"])
                verify_publication(final, expected, ident, publication["attempt"],
                                   metadata=metadata)
                return True
        raise QueueError("Missing publication record")

    @staticmethod
    def _abandon(db: sqlite3.Connection, ident: str) -> None:
        db.execute("UPDATE publications SET status='abandoned' WHERE attempt="
                   "(SELECT attempt FROM queue_tasks WHERE id=?) AND status!='published'",
                   (ident,))
        db.execute("UPDATE queue_tasks SET attempt=NULL WHERE id=?", (ident,))

    def _fail(self, ident: str, error: str) -> None:
        with self.transaction() as db:
            status = db.execute("SELECT status FROM queue_tasks WHERE id=?",
                                (ident,)).fetchone()[0]
            if status in ACTIVE:
                self._move(db, ident, "Failed", "pipeline error")
                db.execute("UPDATE queue_tasks SET error=? WHERE id=?", (error, ident))
            self._abandon(db, ident)

    def _begin_attempt(self, ident: str, task: dict) -> str:
        attempt = uuid4().hex
        with self.transaction() as db:
            self._move(db, ident, "Rendering", "pipeline", "Validating")
            db.execute("INSERT INTO publications(attempt,task_id,revision,root,status,created)"
                       " VALUES(?,?,?,?,?,?)",
                       (attempt, ident, task["revision"], task["output_root"], "staging", now()))
            run = generation.current(db, ident)
            if run:
                db.execute("INSERT INTO generation_publications VALUES(?,?)", (attempt, run["id"]))
            db.execute("UPDATE queue_tasks SET attempt=? WHERE id=?", (attempt, ident))
        return attempt

    def _prepare_publication(self, ident: str, attempt: str, hashes: dict) -> None:
        with self.transaction() as db:
            self._move(db, ident, "Exporting", "artifacts prepared", "Rendering")
            db.execute("UPDATE publications SET hashes=?,status='prepared' WHERE attempt=?",
                       (json.dumps(hashes, sort_keys=True), attempt))

    def _finish_publication(self, ident: str, attempt: str) -> None:
        """Publish a prepared directory, or reconcile it after a crash following rename."""
        with self.transaction() as db:
            row = db.execute("SELECT t.status,t.attempt,t.markdown,t.markdown_hash,t.chapter_id,"
                             "t.provider,t.prompt_version,t.render_config,t.revision,t.output_root,"
                             "p.root,p.hashes,p.revision AS publication_revision,p.status AS phase "
                             "FROM queue_tasks t JOIN publications p ON p.task_id=t.id "
                             "WHERE t.id=? AND p.attempt=?", (ident, attempt)).fetchone()
            if (row is None or row["status"] != "Exporting" or row["attempt"] != attempt
                    or row["phase"] != "prepared"):
                raise QueueError("Publication no longer eligible")
            if row["revision"] != row["publication_revision"] or row["output_root"] != row["root"]:
                raise QueueError("Publication revision or root does not match task")
            stage, final = publication_paths(Path(row["root"]), ident, attempt)
            if not isinstance(row["hashes"], str):
                raise QueueError("Prepared publication lacks artifact hashes")
            hashes = json.loads(row["hashes"])
            validate_markdown(row["markdown"])
            if (not isinstance(hashes, dict) or hashes.get("notes.md") != row["markdown_hash"]
                    or text_hash(row["markdown"]) != row["markdown_hash"]):
                raise QueueError("Prepared publication does not match cached Markdown")
            chapter = self._chapter(db, ident)
            metadata = {
                "chapter_id": row["chapter_id"],
                "chapter_number": chapter.number,
                "sources": chapter.references(),
                "provider": row["provider"],
                "prompt_version": row["prompt_version"],
                "render_config": render_settings(json.loads(row["render_config"])),
                "revision": row["revision"],
                "generation": None,
            }
            run = generation.current(db, ident)
            link = db.execute("SELECT run_id FROM generation_publications WHERE attempt=?",
                              (attempt,)).fetchone()
            if run:
                if not link or link["run_id"] != run["id"]:
                    raise QueueError("Publication generation identity mismatch")
                metadata["generation"] = self.generation.metadata_in_transaction(
                    db, ident, row["markdown_hash"])
            elif link:
                raise QueueError("Missing current generation run")
            if final.exists():
                if stage.exists():
                    raise QueueError("Publication destination already exists")
                verify_publication(final, hashes, ident, attempt, metadata=metadata)
            else:
                verify_publication(stage, hashes, ident, attempt, metadata=metadata)
                stage.rename(final)
            # The same final guard applies to a normal rename and to recovery
            # of an already renamed, verified directory.
            if ({p.name for p in final.iterdir()} != set(hashes)
                    or digest_artifacts(final, tuple(hashes)) != hashes):
                raise ArtifactError("Publication changed before completion")
            # If the process dies after rename and before COMMIT, the prepared record
            # still points to this exact immutable directory on the next launch.
            self._move(db, ident, "Completed", "published", "Exporting")
            db.execute("UPDATE publications SET status='published',completed=? WHERE attempt=?",
                       (now(), attempt))
            db.execute("UPDATE queue_tasks SET artifacts=?,output_dir=?,error=NULL,attempt=NULL "
                       "WHERE id=?", (json.dumps(hashes, sort_keys=True), str(final), ident))

    def _process(self, ident: str) -> None:
        try:
            task = self.get(ident)
            chapter = self.chapter(ident)
            markdown = task["markdown"]
            run = self.generation.state(ident)
            if markdown is None:
                if run is not None:
                    markdown = self.generation.generate(ident, chapter, run)
                    if markdown is None:
                        return
                else:
                    text = chapter.extract()
                    if task["provider"] == "manual" and task["manual"] is None:
                        self._advance(ident, "Preparing", "Awaiting User")
                        return
                    self._advance(ident, "Preparing", "Generating")
                    markdown = task["manual"] if task["provider"] == "manual" else mock_generate(text)
                validate_markdown(markdown)
                self._advance(ident, "Generating", "Validating", markdown=markdown,
                              markdown_hash=text_hash(markdown))
            else:
                validate_markdown(markdown)
                if task["markdown_hash"] != text_hash(markdown):
                    raise QueueError("Saved Markdown integrity check failed")
                self._advance(ident, "Preparing", "Validating")
            config = render_settings(json.loads(task["render_config"]))
            provenance = self.generation.metadata(ident, text_hash(markdown)) if run else None
            root = Path(task["output_root"])
            attempt = self._begin_attempt(ident, task)
            staging, destination = publication_paths(root, ident, attempt)
            root.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                raise QueueError("Publication destination already exists")
            staging.mkdir()
            write_durable(staging / "notes.md", markdown)
            layout = None
            if config.get("preset") == "academic":
                previous = None
                previous_manifest_sha256 = None
                if config["selected_pages"]:
                    self.verify(ident)
                    previous = Path(task["output_dir"])
                    previous_manifest_sha256 = json.loads(task["artifacts"])["manifest.json"]
                names, layout = render_advanced(markdown, staging, config, task["channel"],
                                                previous=previous,
                                                previous_manifest_sha256=previous_manifest_sha256)
            else:
                html = html_from_markdown(markdown, padding=config["padding"])
                write_durable(staging / "notes.html", html)
                render_png(html, staging / "1.png", task["channel"],
                           width=config["width"], height=config["height"])
                sync_file(staging / "1.png")
                width, height = validate_png(staging / "1.png")
                if width != config["width"] or height < config["height"]:
                    raise QueueError("Unexpected PNG dimensions")
                names = NAMES
            hashes = digest_artifacts(staging, names)
            if layout is not None:
                verify_capture_hashes(layout, hashes, required=True)
            manifest = {
                "task_id": ident, "attempt_id": attempt, "chapter_id": chapter.id,
                "chapter_number": chapter.number, "sources": chapter.references(),
                "provider": task["provider"], "prompt_version": task["prompt_version"],
                "render_config": config, "revision": task["revision"],
                "status": "completed", "artifacts": hashes}
            if run is not None:
                manifest["generation"] = provenance
            if layout is not None:
                manifest["layout"] = layout
            manifest_text = json.dumps(manifest, indent=2)
            expected_hashes = hashes | {"manifest.json": text_hash(manifest_text)}
            write_durable(staging / "manifest.json", manifest_text)
            hashes = digest_artifacts(staging, (*names, "manifest.json"))
            if hashes != expected_hashes:
                raise ArtifactError("Publication differs from prepared manifest snapshot")
            self._prepare_publication(ident, attempt, hashes)
            self._finish_publication(ident, attempt)
        except Exception as exc:
            LOG.warning("Task %s stopped: %s", ident, type(exc).__name__)
            # A database failure after rename must leave the prepared record recoverable.
            if isinstance(exc, sqlite3.Error) and self.get(ident)["status"] == "Exporting":
                raise
            self._fail(ident, ("RenderError: " + str(exc)) if isinstance(exc, RenderError)
                       else type(exc).__name__)
