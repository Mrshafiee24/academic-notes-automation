"""M2 queue acceptance and failure-recovery tests using synthetic sources."""

import json
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pymupdf
import pytest

from academic_notes_automation import queue as queue_module
from academic_notes_automation.documents import Chapter, SourceRange, chapter_from_paths
from academic_notes_automation.queue import Queue, QueueError, render_settings, text_hash
from academic_notes_automation.queue_artifacts import (
    PNG_SIGNATURE,
    ArtifactError,
    publication_paths,
    validate_png,
)
from academic_notes_automation.queue_lock import worker_lock


def make_pdf(path: Path, texts: list[str]) -> Path:
    with pymupdf.open() as pdf:
        for text in texts:
            pdf.new_page().insert_text((72, 72), text)
        pdf.save(path)
    return path


def make_text(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(
        ">I", zlib.crc32(kind + data)
    )


def make_png(path: Path, width: int = 320, height: int = 320,
             *, data: bytes | None = None) -> None:
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    compressed = data if data is not None else zlib.compress(
        (b"\x00" + b"\x88\x99\xaa" * width) * height
    )
    path.write_bytes(PNG_SIGNATURE + png_chunk(b"IHDR", header)
                     + png_chunk(b"IDAT", compressed) + png_chunk(b"IEND", b""))


@pytest.fixture
def local_queue(tmp_path):
    return Queue(tmp_path / "queue.sqlite3")


@pytest.fixture
def fake_renderer(monkeypatch):
    calls = []

    def render(html, destination, channel, *, width, height):
        calls.append((html, width, height))
        make_png(destination, width, height)

    monkeypatch.setattr(queue_module, "render_png", render)
    return calls


def enqueue(queue: Queue, tmp_path: Path, number: int, *, provider: str = "mock",
            course: str = "ml", project: str = "ai") -> str:
    path = make_text(tmp_path / f"source-{number}.txt", f"Source {number}")
    chapter = chapter_from_paths([path], number=number, title=f"Chapter {number}")
    return queue.add(chapter, tmp_path / "out", course=course, project=project,
                     provider=provider, render_config={"width": 320, "height": 320})


def status(queue: Queue, ident: str) -> str:
    return queue.get(ident)["status"]


def test_catalog_persistence_idempotency_and_reorder(local_queue, tmp_path):
    q = local_queue
    q.create_project("ai", "Artificial Intelligence")
    q.create_course("ml", "ai", "Machine Learning")
    pdf = make_pdf(tmp_path / "lecture.pdf", ["First", "Second"])
    note = make_text(tmp_path / "supplement.md", "# Supplement\n\nسلام")
    duplicate = tmp_path / "duplicate.pdf"
    duplicate.write_bytes(pdf.read_bytes())
    doc = q.register_source(pdf)
    assert q.register_source(duplicate) == doc
    chapter2 = chapter_from_paths([pdf, note], ["2:2", "all"], number=2, title="Second")
    chapter1 = Chapter(1, "First", (SourceRange(doc, 1, 1),))
    settings = {"detail": "graduate"}
    t2 = q.add(chapter2, tmp_path / "out", course="ml", project="ai",
               prompt_version="3", prompt_config=settings)
    t1 = q.add(chapter1, tmp_path / "out", course="ml", project="ai")
    # Repeat with a newly constructed chapter ID, exactly the same logical chapter.
    again = chapter_from_paths([pdf], ["1:1"], number=1, title="First")
    assert q.add(again, tmp_path / "out", course="ml", project="ai") == t1
    with pytest.raises(QueueError, match="different"):
        q.add(again, tmp_path / "different", course="ml", project="ai")
    reopened = Queue(q.database)
    assert reopened.check_integrity()
    assert reopened.projects() == [{"id": "ai", "title": "Artificial Intelligence"}]
    assert reopened.courses() == [{"id": "ml", "project_id": "ai", "title": "Machine Learning"}]
    assert len(reopened.documents()) == 2
    assert [row["id"] for row in reopened.list()] == [t1, t2]
    restored = reopened.catalog("ml")
    assert [c.id for c in restored.chapters] == [chapter1.id, chapter2.id]
    assert restored.chapters[1].extract() == "Second\n\n# Supplement\n\nسلام"
    assert json.loads(reopened.get(t2)["prompt_config"]) == settings
    assert reopened.get(t2)["prompt_version"] == "3"
    reopened.reorder("ml", [chapter2.id, chapter1.id])
    assert [row["id"] for row in Queue(q.database).list()] == [t2, t1]
    with pytest.raises(QueueError):
        reopened.reorder("ml", [chapter2.id])
    assert reopened.check_integrity()


def test_source_relocation_and_integrity(local_queue, tmp_path):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    original = tmp_path / "source-1.txt"
    moved = tmp_path / "moved.txt"
    original.rename(moved)
    assert q.register_source(moved).path == moved
    assert q.chapter(ident).extract() == "Source 1"
    moved.write_text("changed", encoding="utf-8")
    with pytest.raises(ValueError, match="changed"):
        q.chapter(ident).extract()


def test_order_controls_history_and_idempotent_run(local_queue, tmp_path, fake_renderer):
    q = local_queue
    t4 = enqueue(q, tmp_path, 4)
    t2 = enqueue(q, tmp_path, 2)
    t1 = enqueue(q, tmp_path, 1)
    t3 = enqueue(q, tmp_path, 3)
    with pytest.raises(QueueError):
        q.control(t1, "resume")
    with q.transaction() as db, pytest.raises(QueueError, match="Invalid transition"):
        q._move(db, t1, "Completed", "invalid")
    q.control(t1, "pause")
    q.control(t1, "resume")
    q.control(t3, "skip")
    q.control(t4, "cancel")
    q.set_paused(True)
    reopened = Queue(q.database)
    assert reopened.is_paused()
    assert reopened.run() == []
    reopened.set_paused(False)
    assert reopened.run() == [t1, t2]
    assert reopened.run() == []
    assert len(fake_renderer) == 2
    assert [status(q, t) for t in (t1, t2, t3, t4)] == [
        "Completed", "Completed", "Cancelled", "Cancelled"
    ]
    assert [event["new"] for event in q.history(t1)] == [
        "Pending", "Paused", "Pending", "Preparing", "Generating",
        "Validating", "Rendering", "Exporting", "Completed"
    ]
    assert q.history(t3)[-1]["reason"] == "skip"
    assert q.get(t1)["completed"]
    assert q.verify(t1)
    with pytest.raises(QueueError):
        q.control(t1, "retry")


def test_manual_provider_wait_and_supply(local_queue, tmp_path, fake_renderer):
    q = local_queue
    manual = enqueue(q, tmp_path, 1, provider="manual")
    mock = enqueue(q, tmp_path, 2)
    assert q.run() == [manual, mock]
    assert status(q, manual) == "Awaiting User"
    assert status(q, mock) == "Completed"
    with pytest.raises(QueueError):
        q.supply(manual, " ")
    with pytest.raises(QueueError):
        q.supply(mock, "# Wrong")
    q.control(manual, "pause")
    q.control(manual, "resume")
    assert q.run() == [manual]
    q.supply(manual, "# Manual\n\nسلام")
    assert q.run() == [manual]
    assert q.get(manual)["markdown"] == "# Manual\n\nسلام"
    assert q.verify(manual)


def test_provider_failure_retry_and_error_history(local_queue, tmp_path, fake_renderer, monkeypatch):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    original = queue_module.mock_generate

    def fail(_text):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(queue_module, "mock_generate", fail)
    q.run()
    task = q.get(ident)
    assert task["status"] == "Failed" and task["markdown"] is None
    assert task["error"] == "RuntimeError"
    assert q.history(ident)[-1]["old"] == "Generating"
    q.control(ident, "retry")
    monkeypatch.setattr(queue_module, "mock_generate", original)
    q.run()
    assert q.get(ident)["retries"] == 1
    assert status(q, ident) == "Completed"
    assert q.verify(ident)


def test_render_retry_rerender_restart_and_preserve(local_queue, tmp_path, fake_renderer, monkeypatch):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    render = queue_module.render_png
    generate = queue_module.mock_generate
    calls = []

    def counted(text):
        calls.append(text)
        return generate(text)

    def fail(*_args, **_kwargs):
        raise OSError("renderer failed")

    monkeypatch.setattr(queue_module, "mock_generate", counted)
    monkeypatch.setattr(queue_module, "render_png", fail)
    q.run()
    failed = q.get(ident)
    assert failed["status"] == "Failed"
    assert failed["markdown_hash"] == text_hash(failed["markdown"])
    assert len(calls) == 1
    monkeypatch.setattr(queue_module, "render_png", render)
    q.control(ident, "retry")
    q.run()
    first = q.get(ident)
    old = Path(first["output_dir"])
    old_files = {p.name: p.read_bytes() for p in old.iterdir()}
    assert len(calls) == 1
    # Rendering is independent even if the original source becomes unavailable.
    (tmp_path / "source-1.txt").unlink()
    q.control(ident, "rerender", render_config={"width": 400, "height": 500, "padding": 10})
    q.run()
    second = q.get(ident)
    assert second["status"] == "Completed" and second["output_dir"] != first["output_dir"]
    assert second["markdown_hash"] == first["markdown_hash"]
    assert len(calls) == 1
    assert validate_png(Path(second["output_dir"]) / "1.png") == (400, 500)
    assert {p.name: p.read_bytes() for p in old.iterdir()} == old_files
    assert q.verify(ident)
    assert len([p for p in q.publications(ident) if p["status"] == "published"]) == 2
    # Explicit restart does require source extraction and generation again.
    make_text(tmp_path / "source-1.txt", "Source 1")
    q.control(ident, "restart")
    q.run()
    assert len(calls) == 2
    assert q.verify(ident)
    assert len([p for p in q.publications(ident) if p["status"] == "published"]) == 3


@pytest.mark.parametrize("action,expected", [("pause", "Paused"), ("cancel", "Cancelled")])
def test_control_during_render(local_queue, tmp_path, fake_renderer, monkeypatch, action, expected):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    render = queue_module.render_png

    def interrupt(*args, **kwargs):
        Queue(q.database).control(ident, action)
        render(*args, **kwargs)

    monkeypatch.setattr(queue_module, "render_png", interrupt)
    q.run()
    assert status(q, ident) == expected
    assert not q.get(ident)["output_dir"]
    assert q.publications(ident)[0]["status"] == "abandoned"
    monkeypatch.setattr(queue_module, "render_png", render)
    q.control(ident, "resume" if action == "pause" else "restart")
    q.run()
    assert q.verify(ident)


class SimulatedCrash(BaseException):
    pass


@pytest.mark.parametrize("after_rename", [False, True])
def test_recover_prepared_publication(local_queue, tmp_path, fake_renderer, monkeypatch, after_rename):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    if after_rename:
        move = q._move

        def crash_on_complete(db, task, target, reason, expected=None):
            if target == "Completed":
                raise SimulatedCrash
            move(db, task, target, reason, expected)

        monkeypatch.setattr(q, "_move", crash_on_complete)
    else:
        def crash_before_rename(_ident, _attempt):
            raise SimulatedCrash

        monkeypatch.setattr(q, "_finish_publication", crash_before_rename)
    with pytest.raises(SimulatedCrash):
        q.run()
    task = q.get(ident)
    assert task["status"] == "Exporting"
    stage, final = publication_paths(Path(task["output_root"]), ident, task["attempt"])
    assert final.exists() == after_rename
    assert stage.exists() != after_rename
    reopened = Queue(q.database)
    assert reopened.recover() == 1
    assert status(reopened, ident) == "Completed"
    assert reopened.get(ident)["output_dir"] == str(final)
    assert reopened.verify(ident)
    assert reopened.run() == []
    assert len(fake_renderer) == 1


def test_invalid_prepared_publication_and_retry(local_queue, tmp_path, fake_renderer, monkeypatch):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)

    def crash(_ident, _attempt):
        raise SimulatedCrash

    monkeypatch.setattr(q, "_finish_publication", crash)
    with pytest.raises(SimulatedCrash):
        q.run()
    task = q.get(ident)
    stage, _ = publication_paths(Path(task["output_root"]), ident, task["attempt"])
    (stage / "1.png").write_bytes(b"corrupted")
    reopened = Queue(q.database)
    assert reopened.run() == [ident]
    assert status(reopened, ident) == "Failed"
    assert reopened.get(ident)["error"] == "ArtifactRecoveryError"
    assert stage.exists()
    reopened.control(ident, "retry")
    reopened.run()
    assert reopened.verify(ident)


def run_child(code: str, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    src = str(Path(__file__).resolve().parents[1] / "src")
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (src, env.get("PYTHONPATH"))))
    return subprocess.run([sys.executable, "-c", code, *args], env=env,
                          capture_output=True, text=True, timeout=timeout, check=False)


def test_worker_lock_prevents_competing_run_and_recovery(local_queue, tmp_path):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    code = (
        "import sys; from pathlib import Path; "
        "from academic_notes_automation.queue import Queue; "
        "from academic_notes_automation.queue_lock import WorkerBusyError; "
        "q=Queue(Path(sys.argv[1])); "
        "exec('try:\\n getattr(q, sys.argv[2])()\\nexcept WorkerBusyError:\\n sys.exit(17)')"
    )
    with worker_lock(q.database):
        for action in ("run", "recover"):
            result = run_child(code, str(q.database), action)
            assert result.returncode == 17, result.stderr
        assert status(q, ident) == "Pending"
    assert q.recover() == 0


def test_actual_process_crash_during_render(local_queue, tmp_path, fake_renderer):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    code = (
        "import os,sys; from pathlib import Path; "
        "from academic_notes_automation import queue; "
        "queue.render_png=lambda *a,**kw: os._exit(23); "
        "queue.Queue(Path(sys.argv[1])).run()"
    )
    result = run_child(code, str(q.database))
    assert result.returncode == 23, result.stderr
    task = q.get(ident)
    assert task["status"] == "Rendering" and task["markdown_hash"]
    stage, final = publication_paths(Path(task["output_root"]), ident, task["attempt"])
    assert stage.exists() and not final.exists()
    reopened = Queue(q.database)
    assert reopened.recover() == 1
    assert status(reopened, ident) == "Pending"
    assert reopened.publications(ident)[0]["status"] == "abandoned"
    reopened.run()
    assert reopened.verify(ident)
    assert stage.exists()


def test_actual_process_crash_during_generation(local_queue, tmp_path, fake_renderer):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    code = (
        "import os,sys; from pathlib import Path; "
        "from academic_notes_automation import queue; "
        "queue.mock_generate=lambda *a,**kw: os._exit(25); "
        "queue.Queue(Path(sys.argv[1])).run()"
    )
    result = run_child(code, str(q.database))
    assert result.returncode == 25, result.stderr
    task = q.get(ident)
    assert task["status"] == "Generating" and task["markdown"] is None
    assert q.publications(ident) == []
    reopened = Queue(q.database)
    assert reopened.run() == [ident]
    assert reopened.verify(ident)
    assert len(fake_renderer) == 1
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 2
    assert len(reopened.publications(ident)) == 1


@pytest.mark.parametrize("phase", ["before_rename", "after_rename", "after_commit"])
def test_actual_process_crash_at_publication_boundary(local_queue, tmp_path, phase):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    code = """
import os
import runpy
import sys
from pathlib import Path
from academic_notes_automation import queue

make_png = runpy.run_path(sys.argv[3])["make_png"]
queue.render_png = lambda html, path, channel, *, width, height: make_png(path, width, height)
q = queue.Queue(Path(sys.argv[1]))
phase = sys.argv[2]
finish = q._finish_publication
move = q._move

def crash_finish(ident, attempt):
    if phase == "before_rename":
        os._exit(24)
    finish(ident, attempt)
    if phase == "after_commit":
        os._exit(24)

def crash_move(db, ident, target, reason, expected=None):
    move(db, ident, target, reason, expected)
    if target == "Completed" and phase == "after_rename":
        os._exit(24)

q._finish_publication = crash_finish
q._move = crash_move
q.run()
"""
    result = run_child(code, str(q.database), phase, str(Path(__file__).resolve()))
    assert result.returncode == 24, result.stderr
    reopened = Queue(q.database)
    task = reopened.get(ident)
    publication, = reopened.publications(ident)
    stage, final = publication_paths(Path(publication["root"]), ident, publication["attempt"])
    assert final.exists() == (phase != "before_rename")
    assert stage.exists() == (phase == "before_rename")
    if phase == "after_commit":
        assert task["status"] == "Completed"
        assert reopened.run() == []
    else:
        assert task["status"] == "Exporting"
        assert publication["status"] == "prepared"
        with pytest.raises(QueueError, match="Recover interrupted"):
            reopened.reorder("ml", [task["chapter_id"]])
        assert reopened.run() == [ident]
    assert reopened.get(ident)["output_dir"] == str(final)
    assert reopened.verify(ident)
    assert reopened.check_integrity()
    assert reopened.run() == []
    assert len(reopened.publications(ident)) == 1
    assert sum(e["new"] == "Completed" for e in reopened.history(ident)) == 1


@pytest.mark.parametrize("phase", ["generation", "rendering"])
@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_cross_process_control_at_active_checkpoint(local_queue, tmp_path, fake_renderer,
                                                    monkeypatch, phase, action):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    function = "mock_generate" if phase == "generation" else "render_png"
    original = getattr(queue_module, function)
    expected_state = "Generating" if phase == "generation" else "Rendering"

    def interrupt(*args, **kwargs):
        assert status(q, ident) == expected_state
        code = ("import sys; from pathlib import Path; "
                "from academic_notes_automation.queue import Queue; "
                "Queue(Path(sys.argv[1])).control(sys.argv[2],sys.argv[3])")
        result = run_child(code, str(q.database), ident, action)
        assert result.returncode == 0, result.stderr
        return original(*args, **kwargs)

    monkeypatch.setattr(queue_module, function, interrupt)
    assert q.run() == [ident]
    assert status(q, ident) == ("Paused" if action == "pause" else "Cancelled")
    assert q.get(ident)["output_dir"] is None
    assert q.get(ident)["error"] is None
    assert bool(q.get(ident)["markdown"]) == (phase == "rendering")
    monkeypatch.setattr(queue_module, function, original)
    q.control(ident, "resume" if action == "pause" else "restart")
    assert q.run() == [ident]
    assert q.verify(ident)


@pytest.mark.parametrize("inconsistency", [
    "missing_hashes", "provenance", "markdown", "cached_text", "revision", "root",
])
def test_recovery_rejects_inconsistent_prepared_record(local_queue, tmp_path, fake_renderer,
                                                      monkeypatch, inconsistency):
    from academic_notes_automation.documents import file_hash

    q = local_queue
    ident = enqueue(q, tmp_path, 1)

    def crash(_ident, _attempt):
        raise SimulatedCrash

    monkeypatch.setattr(q, "_finish_publication", crash)
    with pytest.raises(SimulatedCrash):
        q.run()
    task = q.get(ident)
    attempt = task["attempt"]
    stage, final = publication_paths(Path(task["output_root"]), ident, attempt)
    with q.transaction() as db:
        if inconsistency == "missing_hashes":
            db.execute("UPDATE publications SET hashes=NULL WHERE attempt=?", (attempt,))
        elif inconsistency == "markdown":
            db.execute("UPDATE queue_tasks SET markdown_hash=? WHERE id=?", ("0" * 64, ident))
        elif inconsistency == "cached_text":
            db.execute("UPDATE queue_tasks SET markdown='modified' WHERE id=?", (ident,))
        elif inconsistency == "revision":
            db.execute("UPDATE publications SET revision=revision+1 WHERE attempt=?", (attempt,))
        elif inconsistency == "root":
            db.execute("UPDATE publications SET root=? WHERE attempt=?",
                       (str(tmp_path / "wrong-root"), attempt))
        else:
            path = stage / "manifest.json"
            manifest = json.loads(path.read_text(encoding="utf-8"))
            manifest["chapter_id"] = "wrong-chapter"
            path.write_text(json.dumps(manifest), encoding="utf-8")
            hashes = json.loads(
                db.execute("SELECT hashes FROM publications WHERE attempt=?",
                           (attempt,)).fetchone()[0])
            hashes["manifest.json"] = file_hash(path)
            db.execute("UPDATE publications SET hashes=? WHERE attempt=?",
                       (json.dumps(hashes), attempt))
    reopened = Queue(q.database)
    assert reopened.run() == [ident]
    assert status(reopened, ident) == "Failed"
    assert reopened.get(ident)["error"] == "ArtifactRecoveryError"
    assert stage.exists() and not final.exists()
    assert reopened.publications(ident)[0]["status"] == "abandoned"


def test_publication_collision_and_tamper(local_queue, tmp_path, fake_renderer, monkeypatch):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    prepare = q._prepare_publication
    sentinels = []

    def collide(task_id, attempt, hashes):
        prepare(task_id, attempt, hashes)
        _, final = publication_paths(tmp_path / "out", task_id, attempt)
        final.mkdir()
        sentinel = final / "existing.txt"
        sentinel.write_text("preserve")
        sentinels.append(sentinel)

    monkeypatch.setattr(q, "_prepare_publication", collide)
    q.run()
    assert status(q, ident) == "Failed"
    assert sentinels[0].read_text() == "preserve"
    monkeypatch.setattr(q, "_prepare_publication", prepare)
    q.control(ident, "retry")
    q.run()
    assert q.verify(ident)
    artifact = Path(q.get(ident)["output_dir"]) / "notes.md"
    artifact.write_text("tampered", encoding="utf-8")
    with pytest.raises(ArtifactError, match="digest"):
        q.verify(ident)
    assert q.run() == []
    assert artifact.read_text() == "tampered"


@pytest.mark.parametrize("corruption", ["signature", "crc", "truncated", "compression", "pixels"])
def test_png_validation(tmp_path, corruption):
    path = tmp_path / "image.png"
    make_png(path)
    assert validate_png(path) == (320, 320)
    raw = bytearray(path.read_bytes())
    if corruption == "signature":
        raw[0] = 0
    elif corruption == "crc":
        raw[-1] ^= 1
    elif corruption == "truncated":
        raw = raw[:-8]
    elif corruption == "compression":
        make_png(path, data=b"not zlib")
        raw = path.read_bytes()
    else:
        make_png(path, data=zlib.compress(b"\x00"))
        raw = path.read_bytes()
    path.write_bytes(raw)
    with pytest.raises(ArtifactError):
        validate_png(path)


@pytest.mark.parametrize("kind", [b"ABCD", b"abca", b"PLTE", b"tEXt"])
def test_png_rejects_invalid_chunk_order_or_type(tmp_path, kind):
    path = tmp_path / "image.png"
    make_png(path)
    original = path.read_bytes()
    header = original[:33]
    stream = zlib.compress((b"\x00" + b"\x88\x99\xaa" * 320) * 320)
    midpoint = len(stream) // 2
    path.write_bytes(header + png_chunk(b"IDAT", stream[:midpoint])
                     + png_chunk(kind, b"abc") + png_chunk(b"IDAT", stream[midpoint:])
                     + png_chunk(b"IEND", b""))
    with pytest.raises(ArtifactError):
        validate_png(path)


def test_path_and_render_setting_validation(tmp_path):
    with pytest.raises(ArtifactError):
        publication_paths(tmp_path, "../bad", "a" * 32)
    with pytest.raises(ArtifactError):
        publication_paths(Path("relative"), "a" * 32, "b" * 32)
    for config in ({"width": 1}, {"height": True}, {"padding": 1000}, {"unknown": 1}):
        with pytest.raises(QueueError):
            render_settings(config)


def test_saved_markdown_hash_detects_corruption(local_queue, tmp_path, fake_renderer):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    q.run()
    first = q.get(ident)
    q.control(ident, "rerender")
    with q.transaction() as db:
        db.execute("UPDATE queue_tasks SET markdown='corrupt' WHERE id=?", (ident,))
    q.run()
    assert status(q, ident) == "Failed"
    assert q.get(ident)["output_dir"] == first["output_dir"]
    assert q.verify(ident)


def test_reopen_does_not_repair_missing_markdown_hash(local_queue, tmp_path, fake_renderer):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    q.run()
    original = q.get(ident)["output_dir"]
    q.control(ident, "rerender")
    with q.transaction() as db:
        db.execute("UPDATE queue_tasks SET markdown='modified', markdown_hash=NULL WHERE id=?",
                   (ident,))
    reopened = Queue(q.database)
    assert reopened.get(ident)["markdown_hash"] is None
    assert reopened.run() == [ident]
    assert status(reopened, ident) == "Failed"
    assert reopened.get(ident)["output_dir"] == original
    assert reopened.verify(ident)
    assert len(fake_renderer) == 1


def test_published_manifest_survives_chapter_reorder(local_queue, tmp_path, fake_renderer):
    q = local_queue
    first = enqueue(q, tmp_path, 1)
    second = enqueue(q, tmp_path, 2)
    assert q.run() == [first, second]
    old_dir = Path(q.get(first)["output_dir"])
    old_manifest = (old_dir / "manifest.json").read_bytes()
    q.reorder("ml", [q.get(second)["chapter_id"], q.get(first)["chapter_id"]])
    assert q.get(first)["number"] == 2
    assert q.verify(first) and q.verify(second)
    assert q.run() == []
    assert (old_dir / "manifest.json").read_bytes() == old_manifest


@pytest.mark.parametrize("invalid", ["\x00", "# Invalid\x00text", "\ud800", None])
def test_manual_markdown_rejects_invalid_input(local_queue, tmp_path, invalid):
    q = local_queue
    ident = enqueue(q, tmp_path, 1, provider="manual")
    q.run()
    with pytest.raises(QueueError):
        q.supply(ident, invalid)
    assert status(q, ident) == "Awaiting User"
    assert q.get(ident)["manual"] is None

def test_pause_resume_before_render_returns(local_queue, tmp_path, fake_renderer, monkeypatch):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)
    render = queue_module.render_png
    calls = []

    def interrupt_once(*args, **kwargs):
        if not calls:
            control = Queue(q.database)
            control.control(ident, "pause")
            control.control(ident, "resume")
        calls.append(1)
        render(*args, **kwargs)

    monkeypatch.setattr(queue_module, "render_png", interrupt_once)
    assert q.run() == [ident, ident]
    assert q.verify(ident)
    assert [p["status"] for p in q.publications(ident)] == ["abandoned", "published"]
    assert len(calls) == 2
    assert sum(event["new"] == "Generating" for event in q.history(ident)) == 1


def test_recover_valid_export_via_run(local_queue, tmp_path, fake_renderer, monkeypatch):
    q = local_queue
    ident = enqueue(q, tmp_path, 1)

    def crash(_ident, _attempt):
        raise SimulatedCrash

    monkeypatch.setattr(q, "_finish_publication", crash)
    with pytest.raises(SimulatedCrash):
        q.run()
    reopened = Queue(q.database)
    assert reopened.run() == [ident]
    assert reopened.verify(ident)
    assert len(fake_renderer) == 1
    assert reopened.run() == []


def test_real_multichapter_pipeline(tmp_path):
    q = Queue(tmp_path / "real.sqlite3")
    pdf = make_pdf(tmp_path / "lecture.pdf", ["Introduction", "Regression"])
    text = make_text(tmp_path / "supplement.txt", "Additional text")
    md = make_text(tmp_path / "summary.md", "# Theory\n\nسلام")
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    channel = "chrome" if chrome.exists() else None
    c2 = chapter_from_paths([pdf, md], ["2:2", "all"], number=2, title="Regression")
    c1 = chapter_from_paths([pdf, text], ["1:1", "all"], number=1, title="Introduction")
    t2 = q.add(c2, tmp_path / "real-out", channel=channel)
    t1 = q.add(c1, tmp_path / "real-out", channel=channel)
    assert q.run() == [t1, t2]
    reopened = Queue(q.database)
    for ident, chapter in ((t1, c1), (t2, c2)):
        task = reopened.get(ident)
        assert task["status"] == "Completed"
        folder = Path(task["output_dir"])
        assert validate_png(folder / "1.png") == (1100, 1350)
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["sources"] == chapter.references()
        assert manifest["status"] == "completed"
        assert task["markdown"] == "# Mock notes\n\n" + chapter.extract()
        assert "<h1>Mock notes</h1>" in (folder / "notes.html").read_text(encoding="utf-8")
        assert reopened.verify(ident)
    assert reopened.check_integrity()
    assert reopened.run() == []


def test_queue_cli_real_commands(tmp_path):
    database = tmp_path / "cli.sqlite3"
    path = make_text(tmp_path / "source.txt", "CLI source")
    notes = make_text(tmp_path / "manual.md", "# Imported\n\nسلام")
    # Exercise the actual installed module entry point in separate processes.
    def cli(*args):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        command = [sys.executable, "-m", "academic_notes_automation.cli", "queue",
                   "--database", str(database), *map(str, args)]
        result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30,
                                check=False)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    cli("project-add", "ai", "AI")
    cli("course-add", "ml", "ai", "ML")
    assert cli("source-add", path)["format"] == "txt"
    ident = cli("add", path, "--project", "ai", "--course", "ml",
                "--provider", "manual", "--output", tmp_path / "out")["id"]
    assert cli("show", ident)["status"] == "Pending"
    cli("pause-queue")
    assert cli("run") == []
    cli("resume-queue")
    assert cli("run") == [{"id": ident, "status": "Awaiting User"}]
    cli("supply", ident, notes)
    cli("pause", ident)
    cli("resume", ident)
    cli("cancel", ident)
    assert cli("list")["tasks"][0]["status"] == "Cancelled"
    assert cli("history", ident)[-1]["new"] == "Cancelled"
    assert cli("check") == {"integrity": True}
