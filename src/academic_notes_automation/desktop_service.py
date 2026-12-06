"""Local desktop adapter over the existing queue and generation contracts.

No Qt dependency, network provider, or independent task database.
"""

from __future__ import annotations

import json
import os
import shutil
from collections import Counter
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pymupdf

from .documents import chapter_from_paths, file_hash
from .prompts import effective_settings
from .queue import ACTIVE, Queue
from .queue_artifacts import digest_artifacts, publication_paths, verify_publication, write_durable
from .render_config import settings


@dataclass(frozen=True)
class Preferences:
    database: str
    output: str
    provider: str = "manual"
    template: str = "academic"
    version: str = "1"
    channel: str | None = "chrome"
    prompt: dict = field(default_factory=dict)
    render: dict = field(default_factory=lambda: {"preset": "academic"})

    @classmethod
    def defaults(cls, workspace: Path) -> Preferences:
        workspace = workspace.resolve()
        return cls(str(workspace / "runtime" / "ana.sqlite3"), str(workspace / "output"))

    @classmethod
    def validated(cls, data: dict) -> Preferences:
        if not isinstance(data, dict):
            raise TypeError("Preferences must be a JSON object")
        result = cls(**data)
        for key in ("database", "output"):
            value = getattr(result, key)
            if not isinstance(value, str) or not Path(value).is_absolute():
                raise ValueError(f"{key} must be an absolute local path")
        if Path(result.database).exists() and not Path(result.database).is_file():
            raise ValueError("Database path must be a file")
        if Path(result.output).exists() and not Path(result.output).is_dir():
            raise ValueError("Output path must be a directory")
        if result.provider not in ("manual", "mock"):
            raise ValueError("Unsupported provider")
        if result.channel not in (None, "chrome", "msedge"):
            raise ValueError("Unsupported browser channel")
        for value in (result.template, result.version):
            if not isinstance(value, str) or not value.strip() or "\x00" in value:
                raise ValueError("Template and version are required")
        render = settings(result.render)
        if render.get("selected_pages"):
            raise ValueError("Selected pages are only valid for a specific rerender")
        return cls(str(Path(result.database).resolve()), str(Path(result.output).resolve()),
                   result.provider, result.template, result.version, result.channel,
                   effective_settings(result.prompt), render)

    def json(self) -> dict:
        return asdict(self)


def load_preferences(path: Path, workspace: Path) -> Preferences:
    if path.is_symlink():
        raise ValueError("Preferences file must not redirect")
    if not path.exists():
        return Preferences.validated(Preferences.defaults(workspace).json())
    if not path.is_file() or path.stat().st_size > 1024 * 1024:
        raise ValueError("Invalid preferences file")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(data, dict) or set(data) != {"schema", "preferences"}
            or type(data["schema"]) is not int or data["schema"] != 1):
        raise ValueError("Unsupported desktop preferences schema")
    return Preferences.validated(data["preferences"])


def save_preferences(path: Path, preferences: Preferences) -> None:
    preferences = Preferences.validated(preferences.json())
    if path.is_symlink():
        raise ValueError("Preferences file must not redirect")
    if path.exists():
        # Never replace an unrelated file selected as the settings destination.
        load_preferences(path, path.parent)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(".partial-" + uuid4().hex)
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump({"schema": 1, "preferences": preferences.json()}, stream,
                      ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


class DesktopService:
    """Synchronous operations; the GUI must call these outside its event loop."""

    def __init__(self, preferences: Preferences):
        self.preferences = Preferences.validated(preferences.json())
        self.queue = Queue(Path(self.preferences.database))

    def snapshot(self) -> dict:
        # All rows in one view describe the same committed SQLite state.
        with self.queue.transaction() as db:
            tasks = self.queue.list(connection=db)
            paused = self.queue.is_paused(connection=db)
            projects = self.queue.projects(connection=db)
            courses = self.queue.courses(connection=db)
            templates = self.queue.generation.templates(connection=db)
            documents = self.queue.documents(connection=db)
        counts = dict(Counter(task["status"] for task in tasks))
        # Do not expose private prompt configuration or note bodies in list views.
        fields = ("id", "course_id", "number", "title", "provider", "status",
                  "revision", "error", "output_dir", "markdown_hash")
        return {
            "paused": paused,
            "progress": {"total": len(tasks), "completed": counts.get("Completed", 0),
                         "counts": counts, "active": [
                             {"id": task["id"], "title": task["title"], "stage": task["status"]}
                             for task in tasks if task["status"] in ACTIVE]},
            "tasks": [{key: task[key] for key in fields} for task in tasks],
            "projects": projects,
            "courses": courses,
            "templates": templates,
            "sources": [asdict(doc) | {"path": str(doc.path)} for doc in documents],
        }

    def enqueue(self, sources: list[tuple[str, str]], *, project: str, course: str,
                number: int, title: str, preferences: Preferences | None = None) -> str:
        pref = Preferences.validated((preferences or self.preferences).json())
        if pref.database != self.preferences.database:
            raise ValueError("Changing database requires reopening the desktop application")
        chapter = chapter_from_paths([Path(path) for path, _ in sources],
                                     [pages for _, pages in sources],
                                     number=number, title=title)
        return self.queue.add(chapter, Path(pref.output), project=project, course=course,
                              provider=pref.provider, template=pref.template,
                              prompt_version=pref.version, prompt_config=pref.prompt,
                              channel=pref.channel, render_config=pref.render)

    def details(self, ident: str) -> dict:
        with self.queue.transaction() as db:
            task = self.queue.get(ident, connection=db)
            task.pop("markdown", None)
            task.pop("manual", None)
            run = self.queue.generation.state(ident, connection=db)
            return {
                "task": task,
                "sources": self.queue.chapter(ident, connection=db).references(),
                "history": self.queue.history(ident, connection=db),
                "publications": self.queue.publications(ident, connection=db),
                "sections": self.queue.generation.sections(ident, connection=db) if run else [],
                "review": run["review"] if run else None,
                "validation": json.loads(run["report"]) if run else [],
            }

    def move_chapter(self, ident: str, offset: int) -> None:
        if offset not in (-1, 1):
            raise ValueError("Chapter offset must be -1 or 1")
        task = self.queue.get(ident)
        course = task["course_id"]
        ids = [row["chapter_id"] for row in self.queue.list() if row["course_id"] == course]
        index = ids.index(task["chapter_id"])
        target = index + offset
        if not 0 <= target < len(ids):
            raise ValueError("Chapter is already at the course boundary")
        ids[index], ids[target] = ids[target], ids[index]
        self.queue.reorder(course, ids)

    def publication_summary(self, ident: str, attempt: str) -> dict:
        folder, expected = self.publication(ident, attempt)
        manifest = json.loads(self._preview_bytes(
            folder / "manifest.json", expected["manifest.json"], 8 * 1024 * 1024))
        layout = manifest.get("layout") or {}
        pages = len(layout.get("pages", [])) or 1
        return {"artifacts": list(expected), "pages": pages}

    def import_response(self, ident: str, path: Path, ordinal: int | None = None) -> list:
        limit = 4 * 1024 * 1024
        if not path.is_file() or path.stat().st_size > limit:
            raise ValueError("Response must be a local UTF-8 file of at most 4 MiB")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Response must be a local UTF-8 file of at most 4 MiB")
        return self.queue.supply(ident, data.decode("utf-8-sig"), ordinal) or []

    def publication(self, ident: str, attempt: str | None = None) -> tuple[Path, dict]:
        task = self.queue.get(ident)
        for record in self.queue.publications(ident):
            if record["status"] != "published":
                continue
            _, folder = publication_paths(Path(record["root"]), ident, record["attempt"])
            if (attempt is None and str(folder) != task["output_dir"]) or (
                attempt is not None and record["attempt"] != attempt
            ):
                continue
            expected = json.loads(record["hashes"])
            verify_publication(folder, expected, ident, record["attempt"])
            if str(folder) == task["output_dir"]:
                self.queue.verify(ident)
            return folder, expected
        raise ValueError("No matching verified publication")

    def preview(self, ident: str, name: str, *, attempt: str | None = None,
                page: int = 1) -> tuple[str, bytes]:
        folder, expected = self.publication(ident, attempt)
        if name not in expected:
            raise ValueError("Artifact is not part of this publication")
        path = folder / name
        if name.endswith(".png"):
            return "png", self._preview_bytes(path, expected[name], 128 * 1024 * 1024)
        if name == "notes.pdf":
            data = self._preview_bytes(path, expected[name], 128 * 1024 * 1024)
            with pymupdf.open(stream=data, filetype="pdf") as pdf:
                if type(page) is not int or not 1 <= page <= len(pdf):
                    raise ValueError("PDF page does not exist")
                sheet = pdf[page - 1]
                scale = min(2, 1600 / max(sheet.rect.width, sheet.rect.height))
                return "png", sheet.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("png")
        if name in {"notes.md", "manifest.json", "notes.html"}:
            return "text", self._preview_bytes(path, expected[name], 8 * 1024 * 1024)
        raise ValueError("Unsupported preview format")

    @staticmethod
    def _preview_bytes(path: Path, expected: str, limit: int) -> bytes:
        if path.resolve() != path or path.stat().st_size > limit:
            raise ValueError("Invalid or oversized preview; use explicit export instead")
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit or sha256(data).hexdigest() != expected:
            raise ValueError("Artifact changed or exceeds preview limit")
        return data

    def export_destination(self, destination: Path) -> Path:
        if destination.exists() or destination.is_symlink():
            raise FileExistsError("Export destination already exists")
        destination = destination.resolve()
        # Also protect historical publications and publications of other tasks.
        with self.queue.transaction() as db:
            records = db.execute("SELECT root,task_id,attempt FROM publications").fetchall()
        for record in records:
            stage, final = publication_paths(
                Path(record["root"]), record["task_id"], record["attempt"])
            if destination.is_relative_to(stage) or destination.is_relative_to(final):
                raise ValueError("Cannot export into a publication directory")
        if not destination.parent.is_dir():
            raise ValueError("Export parent directory must exist")
        return destination

    def export_request(self, ident: str, ordinal: int, destination: Path):
        return self.queue.generation.export(ident, ordinal, self.export_destination(destination))

    @staticmethod
    def _copy_verified(source: Path, target: Path, expected: str) -> None:
        if source.resolve() != source:
            raise ValueError("Redirected export source")
        with target.open("xb") as stream, source.open("rb") as original:
            shutil.copyfileobj(original, stream, 1024 * 1024)
            stream.flush()
            os.fsync(stream.fileno())
        if file_hash(target) != expected:
            raise ValueError("Artifact changed during export")

    def export_artifact(self, ident: str, name: str, destination: Path,
                        attempt: str | None = None) -> Path:
        folder, expected = self.publication(ident, attempt)
        if name not in expected:
            raise ValueError("Unknown artifact")
        destination = self.export_destination(destination)
        if destination.suffix.lower() != Path(name).suffix.lower():
            raise ValueError("Export extension must match the artifact")
        temporary = destination.with_name(".partial-" + uuid4().hex)
        try:
            self._copy_verified(folder / name, temporary, expected[name])
            if os.name == "nt":
                temporary.rename(destination)
            else:
                os.link(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return destination

    def export_publication(self, ident: str, destination: Path,
                           attempt: str | None = None) -> Path:
        """Export a new, verified revision directory; completion marker is written last.

        A crash may leave an incomplete directory without export-manifest.json.
        No existing directory is replaced, and original artifact names stay intact.
        """
        folder, expected = self.publication(ident, attempt)
        destination = self.export_destination(destination)
        # Exclusive directory creation also prevents an empty directory overwrite
        # on platforms where rename would otherwise replace it.
        destination.mkdir()
        marker = destination / "export-manifest.json"
        temporary = destination / (".partial-" + uuid4().hex)
        try:
            for name, digest in expected.items():
                self._copy_verified(folder / name, destination / name, digest)
            if digest_artifacts(destination, tuple(expected)) != expected:
                raise ValueError("Export artifact mismatch")
            original = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
            verify_publication(destination, expected, ident, original["attempt_id"])
            payload = {"schema": 1, "task_id": ident, "attempt_id": original["attempt_id"],
                       "revision": original["revision"], "artifacts": expected}
            marker_text = json.dumps(payload, indent=2, sort_keys=True)
            write_durable(temporary, marker_text)
            if ({p.name for p in destination.iterdir()} != set(expected) | {temporary.name}
                    or digest_artifacts(destination, tuple(expected)) != expected
                    or file_hash(temporary) != sha256(marker_text.encode("utf-8")).hexdigest()):
                raise ValueError("Export changed before completion")
            if os.name == "nt":
                temporary.rename(marker)
            else:
                os.link(temporary, marker)
                temporary.unlink()
        except Exception:
            # Only our exclusive new directory is eligible for cleanup. Never
            # recursively delete arbitrary contents introduced by another writer.
            temporary.unlink(missing_ok=True)
            for name in expected:
                (destination / name).unlink(missing_ok=True)
            if not any(destination.iterdir()):
                destination.rmdir()
            raise
        return destination
