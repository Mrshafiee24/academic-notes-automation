"""Persistent M3 section plans, provider execution, and assisted review."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING
from uuid import uuid4

from .content_validation import has_errors, validate_content
from .documents import Chapter, DocumentError
from .prompts import DEFAULT_TEMPLATE, canonical, compose, digest, effective_settings
from .providers import ProviderError, ProviderExecutionError, ProviderTimeout, Request, provider_for

if TYPE_CHECKING:
    from .queue import Queue

SCHEMA = """
CREATE TABLE IF NOT EXISTS prompt_templates(
 name TEXT NOT NULL, version TEXT NOT NULL, body TEXT NOT NULL, sha256 TEXT NOT NULL,
 PRIMARY KEY(name,version));
CREATE TABLE IF NOT EXISTS generation_runs(
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES queue_tasks(id),
 snapshot TEXT NOT NULL, sha256 TEXT NOT NULL, planned INTEGER NOT NULL DEFAULT 0,
 report TEXT NOT NULL DEFAULT '[]', review TEXT NOT NULL DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS generation_coverage(
 run_id TEXT PRIMARY KEY REFERENCES generation_runs(id), plan_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS generation_current(
 task_id TEXT PRIMARY KEY REFERENCES queue_tasks(id), run_id TEXT NOT NULL
 REFERENCES generation_runs(id));
CREATE TABLE IF NOT EXISTS generation_publications(
 attempt TEXT PRIMARY KEY REFERENCES publications(attempt),
 run_id TEXT NOT NULL REFERENCES generation_runs(id));
CREATE TABLE IF NOT EXISTS generation_sections(
 run_id TEXT NOT NULL REFERENCES generation_runs(id), ordinal INTEGER NOT NULL,
 source TEXT NOT NULL, source_hash TEXT NOT NULL, reference TEXT NOT NULL,
 body TEXT, body_hash TEXT, report TEXT NOT NULL DEFAULT '[]',
 metadata TEXT NOT NULL DEFAULT '{}', attempts INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(run_id,ordinal));
CREATE TABLE IF NOT EXISTS generation_responses(
 id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
 ordinal INTEGER NOT NULL, response TEXT NOT NULL, sha256 TEXT NOT NULL,
 report TEXT NOT NULL, metadata TEXT NOT NULL,
 FOREIGN KEY(run_id,ordinal) REFERENCES generation_sections(run_id,ordinal));
"""


def initialize(db: sqlite3.Connection) -> None:
    for sql in SCHEMA.split(";"):
        if sql.strip():
            db.execute(sql)
    db.execute("INSERT OR IGNORE INTO prompt_templates VALUES(?,?,?,?)",
               ("academic", "1", DEFAULT_TEMPLATE, digest(DEFAULT_TEMPLATE)))


def issue(code: str, detail: str, action: str) -> list[dict]:
    return [{"severity": "error", "code": code, "detail": detail, "action": action}]


def template_row(db: sqlite3.Connection, name: str, version: str) -> dict:
    row = db.execute("SELECT * FROM prompt_templates WHERE name=? AND version=?",
                     (name, version)).fetchone()
    if row is None:
        raise ValueError("Unknown prompt template/version")
    result = dict(row)
    if digest(result["body"]) != result["sha256"]:
        raise ValueError("Prompt template integrity mismatch")
    return result


def make_snapshot(db: sqlite3.Connection, template: str, version: str, settings: dict,
                  course: str, chapter: Chapter, provider: str) -> dict:
    record = template_row(db, template, version)
    return {
        "template": template, "version": version, "template_sha256": record["sha256"],
        "settings": settings, "provider": provider, "chapter_id": chapter.id,
        "chapter_title": chapter.title, "sources": chapter.references(),
        "prompt": compose(record["body"], settings, course, chapter.title),
    }


def create_run(db: sqlite3.Connection, task_id: str, snapshot: dict) -> str:
    run = uuid4().hex
    payload = canonical(snapshot)
    review = "pending" if snapshot["settings"]["require_review"] else "not_required"
    db.execute("INSERT INTO generation_runs(id,task_id,snapshot,sha256,review) VALUES(?,?,?,?,?)",
               (run, task_id, payload, digest(payload), review))
    db.execute("INSERT INTO generation_current VALUES(?,?) ON CONFLICT(task_id) "
               "DO UPDATE SET run_id=excluded.run_id", (task_id, run))
    # Page selection belongs to the old canonical content, never a new generation.
    config = json.loads(db.execute("SELECT render_config FROM queue_tasks WHERE id=?",
                                   (task_id,)).fetchone()[0])
    if config.get("selected_pages"):
        config["selected_pages"] = []
        db.execute("UPDATE queue_tasks SET render_config=? WHERE id=?",
                   (canonical(config), task_id))
    return run


def current(db: sqlite3.Connection, task_id: str, run_id: str | None = None) -> dict | None:
    if run_id is None:
        row = db.execute("SELECT r.* FROM generation_current c JOIN generation_runs r "
                         "ON r.id=c.run_id WHERE c.task_id=?", (task_id,)).fetchone()
    else:
        row = db.execute("SELECT * FROM generation_runs WHERE task_id=? AND id=?",
                         (task_id, run_id)).fetchone()
    if row is None:
        if run_id is None and db.execute("SELECT 1 FROM generation_runs WHERE task_id=?",
                                         (task_id,)).fetchone():
            raise ValueError("Missing current generation reference")
        return None
    result = dict(row)
    if result["task_id"] != task_id:
        raise ValueError("Generation run belongs to another task")
    if digest(result["snapshot"]) != result["sha256"]:
        raise ValueError("Generation snapshot integrity mismatch")
    result["snapshot"] = json.loads(result["snapshot"])
    return result


def reset(db: sqlite3.Connection, task_id: str) -> None:
    run = current(db, task_id)
    if run:
        create_run(db, task_id, run["snapshot"])


def plan_hash(rows: list[dict]) -> str:
    return digest(canonical([[r["ordinal"], r["source_hash"], r["reference"]] for r in rows]))


def request_for(snapshot: dict, run_id: str, ordinal: int, source: str,
                reference: dict) -> Request:
    settings = snapshot["settings"]
    marker = f"ANA-END:{run_id}:{ordinal}"
    prompt = (snapshot["prompt"] + "\n\nSECTION " + str(ordinal) + "\n"
              + "Source provenance: " + canonical(reference) + "\n"
              + "Completion marker: " + marker)
    return Request(prompt, canonical(source), marker, settings["context_bytes"],
                   settings["output_reserve_bytes"], settings["timeout_seconds"])


def assemble_plan(chapter: Chapter, snapshot: dict, run_id: str) -> list[tuple]:
    """Split by exact UTF-8 request size, preserving every extracted character."""
    plan = []
    for source_index, source in enumerate(chapter.sources, 1):
        text = source.extract()
        start = 0
        while start < len(text):
            ordinal = len(plan) + 1
            lo, hi = 1, len(text) - start
            # Bound search allocations and mock output expansion.
            hi = min(hi, snapshot["settings"]["context_bytes"])
            if snapshot["provider"] == "mock":
                hi = min(hi, max(1, (snapshot["settings"]["output_reserve_bytes"] - 150) // 5))
            size = 0
            while lo <= hi:
                mid = (lo + hi) // 2
                ref = source.reference() | {"source_index": source_index,
                                            "start_char": start, "end_char": start + mid}
                req = request_for(snapshot, run_id, ordinal, text[start:start + mid], ref)
                if len(req.payload().encode("utf-8")) + req.output_reserve_bytes <= req.context_bytes:
                    size = mid
                    lo = mid + 1
                else:
                    hi = mid - 1
            if not size:
                raise ValueError("Context budget cannot fit prompt and one source character")
            end = start + size
            # Prefer a whitespace boundary without dropping the whitespace itself.
            if end < len(text):
                split = max(text.rfind(" ", start, end), text.rfind("\n", start, end))
                if split >= start + size // 2:
                    end = split + 1
            part = text[start:end]
            ref = source.reference() | {"source_index": source_index,
                                        "start_char": start, "end_char": end}
            req = request_for(snapshot, run_id, ordinal, part, ref)
            req.check_budget()
            plan.append((ordinal, part, digest(part), canonical(ref)))
            start = end
    if not plan:
        raise ValueError("No usable source content")
    return plan


class GenerationEngine:
    def __init__(self, queue: Queue):
        self.queue = queue

    def add_template(self, name: str, version: str, body: str) -> None:
        if not name.strip() or not version.strip() or not body.strip() or "\x00" in body:
            raise ValueError("Template name, version and UTF-8 body are required")
        with self.queue.transaction() as db:
            db.execute("INSERT OR IGNORE INTO prompt_templates VALUES(?,?,?,?)",
                       (name, version, body, digest(body)))
            if template_row(db, name, version)["body"] != body:
                raise ValueError("Template version is immutable; choose a new version")

    def templates(self, *, connection: sqlite3.Connection | None = None) -> list[dict]:
        with (self.queue.transaction() if connection is None else nullcontext(connection)) as db:
            return [dict(row) for row in db.execute(
                "SELECT name,version,sha256 FROM prompt_templates ORDER BY name,version")]

    def template(self, name: str, version: str) -> dict:
        with self.queue.transaction() as db:
            return template_row(db, name, version)

    def state(self, task_id: str, *, connection: sqlite3.Connection | None = None) -> dict | None:
        with (self.queue.transaction() if connection is None else nullcontext(connection)) as db:
            return current(db, task_id)

    def history(self, task_id: str) -> list[dict]:
        with self.queue.transaction() as db:
            ids = [row[0] for row in db.execute(
                "SELECT id FROM generation_runs WHERE task_id=? ORDER BY rowid", (task_id,))]
            result = []
            for run_id in ids:
                run = current(db, task_id, run_id)
                result.append({"id": run_id, "snapshot_sha256": run["sha256"],
                               "template": run["snapshot"]["template"],
                               "version": run["snapshot"]["version"],
                               "provider": run["snapshot"]["provider"], "review": run["review"],
                               "planned": bool(run["planned"])})
            return result

    def _checked(self, db: sqlite3.Connection, task_id: str, run_id: str,
                 status: str) -> dict:
        run = current(db, task_id)
        row = db.execute("SELECT status FROM queue_tasks WHERE id=?", (task_id,)).fetchone()
        if not run or run["id"] != run_id or row is None or row["status"] != status:
            raise ValueError("Generation checkpoint interrupted")
        return run

    def _sections(self, db: sqlite3.Connection, run_id: str) -> list[dict]:
        return [dict(row) for row in db.execute(
            "SELECT * FROM generation_sections WHERE run_id=? ORDER BY ordinal", (run_id,))]

    def _seal_plan(self, db: sqlite3.Connection, run_id: str) -> None:
        db.execute("INSERT INTO generation_coverage VALUES(?,?)",
                   (run_id, plan_hash(self._sections(db, run_id))))

    def _check_plan(self, db: sqlite3.Connection, run_id: str) -> list[dict]:
        rows = self._sections(db, run_id)
        seal = db.execute("SELECT plan_hash FROM generation_coverage WHERE run_id=?",
                          (run_id,)).fetchone()
        if not seal or seal[0] != plan_hash(rows):
            raise ValueError("Section plan integrity mismatch")
        return rows

    def sections(self, task_id: str, *, connection: sqlite3.Connection | None = None) -> list[dict]:
        with (self.queue.transaction() if connection is None else nullcontext(connection)) as db:
            run = current(db, task_id)
            if run is None:
                raise ValueError("Task has no versioned generation plan")
            rows = self._check_plan(db, run["id"]) if run["planned"] else []
            return self.sections_from_rows(rows)

    def preview(self, task_id: str, ordinal: int) -> dict:
        with self.queue.transaction() as db:
            run = current(db, task_id)
            if run is None:
                raise ValueError("Task has no versioned generation plan")
            if not run["planned"]:
                raise ValueError("Prepare the task before previewing sections")
            self._check_plan(db, run["id"])
            row = db.execute("SELECT * FROM generation_sections WHERE run_id=? AND ordinal=?",
                             (run["id"], ordinal)).fetchone()
            if row is None:
                raise ValueError("Unknown section; run the task to prepare its plan")
            request = self._request(run, dict(row))
            return {"task_id": task_id, "run_id": run["id"], "section": ordinal,
                    "template": run["snapshot"]["template"],
                    "version": run["snapshot"]["version"],
                    "provider": run["snapshot"]["provider"], "snapshot_sha256": run["sha256"],
                    "source_reference": json.loads(row["reference"]),
                    "prompt": request.payload(), "completion_marker": request.marker,
                    "input_bytes": len(request.payload().encode("utf-8")),
                    "context_bytes": request.context_bytes,
                    "output_reserve_bytes": request.output_reserve_bytes,
                    "source_sha256": row["source_hash"]}

    def export(self, task_id: str, ordinal: int, destination: Path) -> Path:
        # Only explicit local export; exclusive creation prevents overwrite.
        if destination.is_symlink():
            raise ValueError("Manual package destination must not be a symlink")
        destination = destination.resolve()
        if destination.suffix.lower() != ".json":
            raise ValueError("Manual package must use a .json filename")
        payload = json.dumps(self.preview(task_id, ordinal), ensure_ascii=False, indent=2)
        temporary = destination.with_name(".partial-" + uuid4().hex)
        owned = False
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as stream:
                owned = True
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            if os.name == "nt":
                # Windows rename fails if the destination already exists.
                temporary.rename(destination)
            else:
                # POSIX rename can overwrite; link is an atomic no-replace publish.
                os.link(temporary, destination)
        finally:
            if owned:
                temporary.unlink(missing_ok=True)
        return destination

    @staticmethod
    def _request(run: dict, row: dict) -> Request:
        if digest(row["source"]) != row["source_hash"]:
            raise ValueError("Stored source section integrity mismatch")
        req = request_for(run["snapshot"], run["id"], row["ordinal"], row["source"],
                          json.loads(row["reference"]))
        req.check_budget()
        return req

    def _record(self, db: sqlite3.Connection, run: dict, row: dict,
                markdown: str, metadata: dict) -> bool:
        req = self._request(run, row)
        if not isinstance(markdown, str):
            reports = issue("INVALID_RESPONSE", "Provider did not return text", "Retry the section")
            markdown = ""
        elif len(markdown.encode("utf-8", errors="replace")) > req.output_reserve_bytes:
            reports = issue("OUTPUT_BUDGET", "Response exceeds configured output budget",
                            "Use shorter sections or a larger output budget")
            # Do not keep arbitrarily large invalid responses.
            markdown = ""
        else:
            reports = validate_content(markdown, marker=req.marker, section=True)
        # Reject malformed text without persisting invalid Unicode in SQLite.
        if any(item["code"] == "ENCODING" for item in reports):
            markdown = ""
        payload = canonical(reports)
        attempt = db.execute("SELECT attempts FROM generation_sections WHERE run_id=? AND "
                             "ordinal=?", (run["id"], row["ordinal"])).fetchone()[0]
        metadata = dict(metadata) | {"request_sha256": digest(req.payload()),
                                     "response_sha256": digest(markdown), "attempt": attempt,
                                     "outcome": "rejected" if has_errors(reports) else "accepted"}
        db.execute("INSERT INTO generation_responses(run_id,ordinal,response,sha256,report,metadata)"
                   " VALUES(?,?,?,?,?,?)", (run["id"], row["ordinal"], markdown,
                                            digest(markdown), payload, canonical(metadata)))
        valid = not has_errors(reports)
        body = markdown.strip()[:-len(req.marker)].rstrip() if valid else None
        db.execute("UPDATE generation_sections SET body=?,body_hash=?,report=?,metadata=? "
                   "WHERE run_id=? AND ordinal=?", (body, digest(body) if valid else None,
                    payload, canonical(metadata), run["id"], row["ordinal"]))
        return valid

    def supply(self, task_id: str, markdown: str, ordinal: int | None = None) -> list[dict]:
        if not isinstance(markdown, str):
            raise TypeError("Expected Markdown text")
        with self.queue.transaction() as db:
            run = current(db, task_id)
            if run is None or run["snapshot"]["provider"] != "manual":
                raise ValueError("Not a versioned manual task")
            self._checked(db, task_id, run["id"], "Awaiting User")
            rows = [row for row in self._check_plan(db, run["id"]) if row["body"] is None]
            if ordinal is None and len(rows) == 1:
                ordinal = rows[0]["ordinal"]
            row = next((r for r in rows if r["ordinal"] == ordinal), None)
            if row is None:
                raise ValueError("Choose an outstanding section; accepted responses are immutable")
            db.execute("UPDATE generation_sections SET attempts=attempts+1 "
                       "WHERE run_id=? AND ordinal=?", (run["id"], ordinal))
            valid = self._record(db, run, row, markdown, {"provider": "manual",
                                 "academic_correctness": "not_assessed"})
            report = json.loads(db.execute("SELECT report FROM generation_sections "
                                           "WHERE run_id=? AND ordinal=?",
                                           (run["id"], ordinal)).fetchone()[0])
            if valid and len(rows) == 1:
                self.queue._move(db, task_id, "Pending", "all sections imported", "Awaiting User")
            return report

    def resume_source(self, task_id: str) -> None:
        with self.queue.transaction() as db:
            run = current(db, task_id)
            if not run or run["planned"]:
                raise ValueError("No blocked source preparation")
            self.queue._move(db, task_id, "Pending", "retry source", "Awaiting User")

    def approve(self, task_id: str) -> None:
        with self.queue.transaction() as db:
            run = current(db, task_id)
            if not run or run["review"] != "waiting":
                raise ValueError("No pending review")
            rows = self._check_plan(db, run["id"])
            if not rows or any(row["body"] is None or digest(row["body"]) != row["body_hash"]
                               for row in rows):
                raise ValueError("Cannot approve incomplete or corrupt sections")
            if has_errors(validate_content(self._assemble(run, rows))):
                raise ValueError("Cannot approve structurally invalid chapter")
            self.queue._move(db, task_id, "Pending", "manual review", "Awaiting User")
            db.execute("UPDATE generation_runs SET review='approved' WHERE id=?", (run["id"],))

    def review_content(self, task_id: str, run_id: str | None = None) -> list[dict]:
        """Explicit private-content access for human review, never automatic logging."""
        with self.queue.transaction() as db:
            run = current(db, task_id, run_id)
            if not run:
                raise ValueError("No versioned generation plan")
            rows = self._check_plan(db, run["id"])
            return [{"ordinal": row["ordinal"], "body": row["body"],
                     "content_sha256": row["body_hash"]} for row in rows]

    def reconfigure(self, task_id: str, template: str, version: str,
                    overrides: dict | None = None, provider: str | None = None) -> None:
        """Create a new immutable generation run without rewriting prior publications."""
        from .queue_lock import worker_lock

        with worker_lock(self.queue.database), self.queue.transaction() as db:
            run = current(db, task_id)
            task = db.execute("SELECT t.*,c.course_id FROM queue_tasks t JOIN chapters c "
                              "ON c.id=t.chapter_id WHERE t.id=?", (task_id,)).fetchone()
            if not run or not task or task["status"] not in {
                    "Pending", "Awaiting User", "Paused", "Failed", "Cancelled", "Completed"}:
                raise ValueError("Reconfigure a non-active versioned task")
            if overrides is not None and not isinstance(overrides, dict):
                raise ValueError("Prompt settings must be an object")
            provider = provider or task["provider"]
            provider_for(provider)
            settings = effective_settings(run["snapshot"]["settings"] | (overrides or {}))
            chapter = self.queue._chapter(db, task_id)
            snapshot = make_snapshot(db, template, version, settings, task["course_id"],
                                     chapter, provider)
            create_run(db, task_id, snapshot)
            if task["status"] != "Pending":
                self.queue._move(db, task_id, "Pending", "prompt reconfigured")
            db.execute("UPDATE queue_tasks SET provider=?,prompt_version=?,prompt_config=?,"
                       "revision=revision+1,markdown=NULL,markdown_hash=NULL,manual=NULL,"
                       "error=NULL WHERE id=?", (provider, version, canonical(settings), task_id))

    def replace_sources(self, task_id: str, chapter: Chapter) -> None:
        """Explicitly replace unavailable sources before planning; retain old run snapshots."""
        from .queue_lock import worker_lock

        with worker_lock(self.queue.database), self.queue.transaction() as db:
            run = current(db, task_id)
            task = db.execute("SELECT t.*,c.number,c.title,c.course_id FROM queue_tasks t "
                              "JOIN chapters c ON c.id=t.chapter_id WHERE t.id=?",
                              (task_id,)).fetchone()
            if (not run or run["planned"] or not task or task["status"] != "Awaiting User"
                    or not any(i["code"] == "SOURCE_UNAVAILABLE"
                               for i in json.loads(run["report"]))):
                raise ValueError("Source replacement requires a blocked, unplanned task")
            replacement = Chapter(task["number"], task["title"], chapter.sources,
                                  task["chapter_id"])
            for source in replacement.sources:
                self.queue._register_document(db, source.document)
            db.execute("DELETE FROM chapter_sources WHERE chapter_id=?", (replacement.id,))
            db.executemany("INSERT INTO chapter_sources VALUES(?,?,?,?,?)", [
                (replacement.id, i, source.document.digest, source.start, source.end)
                for i, source in enumerate(replacement.sources)])
            old = run["snapshot"]
            snapshot = make_snapshot(db, old["template"], old["version"], old["settings"],
                                     task["course_id"], replacement, old["provider"])
            create_run(db, task_id, snapshot)
            self.queue._move(db, task_id, "Pending", "source replaced", "Awaiting User")
            db.execute("UPDATE queue_tasks SET revision=revision+1,error=NULL WHERE id=?",
                       (task_id,))

    def retry_section(self, task_id: str, ordinal: int, correction: str | None = None) -> None:
        # Clone accepted sections rather than deleting historical responses.
        from .queue_lock import worker_lock

        with worker_lock(self.queue.database), self.queue.transaction() as db:
            run = current(db, task_id)
            if run is None or not run["planned"]:
                raise ValueError("No prepared generation plan")
            rows = self._check_plan(db, run["id"])
            if ordinal not in {row["ordinal"] for row in rows}:
                raise ValueError("Unknown section")
            task = db.execute("SELECT status FROM queue_tasks WHERE id=?", (task_id,)).fetchone()
            if task["status"] not in {"Awaiting User", "Failed", "Completed", "Cancelled", "Paused"}:
                raise ValueError("Pause or finish task before selective regeneration")
            new = create_run(db, task_id, run["snapshot"])
            for row in rows:
                keep = row["ordinal"] != ordinal
                metadata = json.loads(row["metadata"]) if keep else {}
                if keep and row["body"] is not None:
                    metadata.setdefault("accepted_from_run", run["id"])
                db.execute("INSERT INTO generation_sections VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (new, row["ordinal"], row["source"], row["source_hash"], row["reference"],
                            row["body"] if keep else None, row["body_hash"] if keep else None,
                            row["report"] if keep else "[]", canonical(metadata),
                            row["attempts"] if keep else 0))
            db.execute("UPDATE generation_runs SET planned=1 WHERE id=?", (new,))
            self._seal_plan(db, new)
            if correction is not None:
                # The correction is explicit human input, not a provider response.
                new_run = current(db, task_id)
                row = next(r for r in self._sections(db, new) if r["ordinal"] == ordinal)
                marker = self._request(new_run, row).marker
                db.execute("UPDATE generation_sections SET attempts=1 WHERE run_id=? AND ordinal=?",
                           (new, ordinal))
                if not self._record(db, new_run, row, correction.rstrip() + "\n\n" + marker,
                                    {"provider": "manual-correction",
                                     "academic_correctness": "not_assessed"}):
                    raise ValueError("Correction failed structural validation or output budget")
            self.queue._move(db, task_id, "Pending", "selective regeneration")
            db.execute("UPDATE queue_tasks SET revision=revision+1,markdown=NULL,markdown_hash=NULL,"
                       "manual=NULL,error=NULL WHERE id=?", (task_id,))

    def _prepare_plan(self, task_id: str, chapter: Chapter, run: dict) -> bool:
        run_id = run["id"]
        snapshot = run["snapshot"]
        if (snapshot["chapter_id"] != chapter.id or snapshot["sources"] != chapter.references()
                or snapshot["chapter_title"] != chapter.title):
            raise ValueError("Generation snapshot does not match chapter")
        if not run["planned"]:
            try:
                plan = assemble_plan(chapter, snapshot, run_id)
            except (DocumentError, OSError) as exc:
                with self.queue.transaction() as db:
                    self._checked(db, task_id, run_id, "Preparing")
                    db.execute("UPDATE generation_runs SET report=? WHERE id=?",
                               (canonical(issue("SOURCE_UNAVAILABLE",
                                                str(exc) if isinstance(exc, DocumentError)
                                                else type(exc).__name__,
                                                "Restore the source or explicitly replace it "
                                                "with a validated text/OCR version")),
                                run_id))
                    self.queue._move(db, task_id, "Awaiting User", "source unavailable", "Preparing")
                return False
            except ValueError:
                with self.queue.transaction() as db:
                    self._checked(db, task_id, run_id, "Preparing")
                    db.execute("UPDATE generation_runs SET report=? WHERE id=?",
                               (canonical(issue("CONTEXT_BUDGET", "Cannot fit source and prompt",
                                                "Choose a larger budget with reconfigure")), run_id))
                raise
            with self.queue.transaction() as db:
                self._checked(db, task_id, run_id, "Preparing")
                db.executemany("INSERT INTO generation_sections(run_id,ordinal,source,source_hash,"
                               "reference) VALUES(?,?,?,?,?)", [(run_id, *row) for row in plan])
                db.execute("UPDATE generation_runs SET planned=1,report='[]' WHERE id=?", (run_id,))
                self._seal_plan(db, run_id)
        return True

    def prepare(self, task_id: str) -> list[dict]:
        """Persist a plan without calling a generation provider."""
        from .queue_lock import worker_lock

        with worker_lock(self.queue.database):
            with self.queue.transaction() as db:
                run = current(db, task_id)
                if run is None:
                    raise ValueError("Task has no versioned generation plan")
                if run["planned"]:
                    self._check_plan(db, run["id"])
                    return self.sections_from_rows(self._sections(db, run["id"]))
                self.queue._move(db, task_id, "Preparing", "prepare only", "Pending")
            try:
                if self._prepare_plan(task_id, self.queue.chapter(task_id), run):
                    with self.queue.transaction() as db:
                        self._checked(db, task_id, run["id"], "Preparing")
                        self.queue._move(db, task_id, "Pending", "plan ready", "Preparing")
            except Exception as exc:
                self.queue._fail(task_id, type(exc).__name__)
                raise
        return self.sections(task_id)

    @staticmethod
    def sections_from_rows(rows: list[dict]) -> list[dict]:
        return [{key: json.loads(value) if key in {"reference", "report", "metadata"} else value
                 for key, value in row.items() if key not in {"source", "body"}} for row in rows]

    def generate(self, task_id: str, chapter: Chapter, run: dict) -> str | None:
        """Called only by the queue worker, with state checks at every commit."""
        run_id = run["id"]
        snapshot = run["snapshot"]
        if not self._prepare_plan(task_id, chapter, run):
            return None
        with self.queue.transaction() as db:
            self._checked(db, task_id, run_id, "Preparing")
            rows = self._check_plan(db, run_id)
            if snapshot["provider"] == "manual" and any(row["body"] is None for row in rows):
                self.queue._move(db, task_id, "Awaiting User", "manual sections", "Preparing")
                return None
            self.queue._move(db, task_id, "Generating", "section generation", "Preparing")
        provider = provider_for(snapshot["provider"])
        for row in rows:
            if row["body"] is not None:
                continue
            request = self._request(run, row)
            valid = False
            for _ in range(snapshot["settings"]["max_attempts"]):
                with self.queue.transaction() as db:
                    self._checked(db, task_id, run_id, "Generating")
                    db.execute("UPDATE generation_sections SET attempts=attempts+1 "
                               "WHERE run_id=? AND ordinal=?", (run_id, row["ordinal"]))
                try:
                    started = monotonic()
                    try:
                        result = provider.generate(request)
                    except ProviderError:
                        raise
                    except Exception as exc:
                        raise ProviderExecutionError("Unexpected provider failure") from exc
                    if monotonic() - started > request.timeout_seconds:
                        raise ProviderTimeout("Provider exceeded its deadline")
                except ProviderError as exc:
                    with self.queue.transaction() as db:
                        self._checked(db, task_id, run_id, "Generating")
                        report = canonical(issue(type(exc).__name__, "Provider execution failed",
                                                 "Retry or reconfigure this section"))
                        db.execute("UPDATE generation_sections SET report=? WHERE run_id=? "
                                   "AND ordinal=?", (report, run_id, row["ordinal"]))
                        attempt = db.execute("SELECT attempts FROM generation_sections WHERE "
                                             "run_id=? AND ordinal=?",
                                             (run_id, row["ordinal"])).fetchone()[0]
                        db.execute("INSERT INTO generation_responses(run_id,ordinal,response,"
                                   "sha256,report,metadata) VALUES(?,?,?,?,?,?)",
                                   (run_id, row["ordinal"], "", digest(""), report,
                                    canonical({"provider": snapshot["provider"],
                                               "attempt": attempt, "outcome": "provider_error",
                                               "request_sha256": digest(request.payload())})))
                    if not exc.retryable:
                        break
                    continue
                with self.queue.transaction() as db:
                    self._checked(db, task_id, run_id, "Generating")
                    valid = self._record(db, run, row, result.markdown, result.metadata)
                if valid:
                    break
            if not valid:
                raise ProviderError("Section exhausted retry budget")
        with self.queue.transaction() as db:
            live = self._checked(db, task_id, run_id, "Generating")
            rows = self._check_plan(db, run_id)
            if not rows or any(row["body"] is None or digest(row["body"]) != row["body_hash"]
                               for row in rows):
                raise ValueError("Incomplete or corrupt section content")
            markdown = self._assemble(run, rows)
            report = validate_content(markdown)
            db.execute("UPDATE generation_runs SET report=? WHERE id=?", (canonical(report), run_id))
            if has_errors(report):
                # Commit diagnostics and failure atomically.
                self.queue._move(db, task_id, "Failed", "content validation", "Generating")
                db.execute("UPDATE queue_tasks SET error='ContentValidationError' WHERE id=?",
                           (task_id,))
                return None
            if snapshot["settings"]["require_review"] and live["review"] != "approved":
                db.execute("UPDATE generation_runs SET review='waiting' WHERE id=?", (run_id,))
                self.queue._move(db, task_id, "Awaiting User", "manual review", "Generating")
                return None
            return markdown

    def _assemble(self, run: dict, rows: list[dict]) -> str:
        snapshot = run["snapshot"]
        expected = 0
        previous = 0
        blocks = ["# " + " ".join(snapshot["chapter_title"].splitlines())]
        for index, row in enumerate(rows, 1):
            self._request(run, row)
            if row["body"] is None or digest(row["body"]) != row["body_hash"]:
                raise ValueError("Incomplete or corrupt section content")
            if has_errors(validate_content(row["body"], section=True)):
                raise ValueError("Section content failed structural validation")
            ref = json.loads(row["reference"])
            if not 1 <= ref["source_index"] <= len(snapshot["sources"]):
                raise ValueError("Invalid source reference")
            if any(ref.get(key) != value
                   for key, value in snapshot["sources"][ref["source_index"] - 1].items()):
                raise ValueError("Section source provenance mismatch")
            if ref["source_index"] != previous:
                if ref["source_index"] != previous + 1:
                    raise ValueError("Missing source in section plan")
                previous = ref["source_index"]
                expected = 0
            if row["ordinal"] != index or ref["start_char"] != expected:
                raise ValueError("Section coverage gap")
            expected = ref["end_char"]
            if expected - ref["start_char"] != len(row["source"]):
                raise ValueError("Section coverage length mismatch")
            blocks.append(f"## Section {index}\n\n" + row["body"])
        if previous != len(snapshot["sources"]):
            raise ValueError("Missing source in section plan")
        return "\n\n".join(blocks)

    def metadata_in_transaction(self, db: sqlite3.Connection, task_id: str,
                                markdown_hash: str, run_id: str | None = None) -> dict | None:
        run = current(db, task_id, run_id)
        if not run:
            if run_id is not None:
                raise ValueError("Unknown historical generation run")
            return None
        rows = self._check_plan(db, run["id"])
        markdown = self._assemble(run, rows)
        report = validate_content(markdown)
        if digest(markdown) != markdown_hash or has_errors(report):
            raise ValueError("Generation sections do not match validated Markdown")
        if json.loads(run["report"]) != report:
            raise ValueError("Stored chapter validation report mismatch")
        if run["snapshot"]["settings"]["require_review"] and run["review"] != "approved":
            raise ValueError("Required human review is not approved")
        return {"run_id": run["id"], "snapshot_sha256": run["sha256"],
                "template": run["snapshot"]["template"], "version": run["snapshot"]["version"],
                "provider": run["snapshot"]["provider"], "review": run["review"],
                "plan_sha256": plan_hash(rows), "validation": json.loads(run["report"]),
                "academic_correctness": "not_assessed", "sections": [
                    {"ordinal": row["ordinal"], "source_sha256": row["source_hash"],
                     "content_sha256": row["body_hash"], "reference": json.loads(row["reference"]),
                     "provider_metadata": json.loads(row["metadata"])} for row in rows]}

    def metadata(self, task_id: str, markdown_hash: str) -> dict | None:
        with self.queue.transaction() as db:
            return self.metadata_in_transaction(db, task_id, markdown_hash)
