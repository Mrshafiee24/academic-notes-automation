"""Desktop adapter tests without the optional Qt dependency."""

import json
from contextlib import contextmanager

import pytest

from academic_notes_automation.desktop_service import (
    DesktopService,
    Preferences,
    load_preferences,
    save_preferences,
)
from academic_notes_automation.documents import file_hash


def test_details_use_one_consistent_database_view(tmp_path, monkeypatch):
    service = DesktopService(Preferences.defaults(tmp_path))
    other = DesktopService(service.preferences)
    source = tmp_path / "source.txt"
    source.write_text("Synthetic lecture.", encoding="utf-8")
    ident = service.enqueue([(str(source), "all")], project="p", course="c",
                            number=1, title="Synthetic")
    original = service.queue.transaction
    transactions = []

    @contextmanager
    def interleaved():
        with original() as db:
            yield db
        transactions.append(True)
        if len(transactions) == 1:
            other.queue.control(ident, "pause")

    monkeypatch.setattr(service.queue, "transaction", interleaved)
    details = service.details(ident)
    assert other.queue.get(ident)["status"] == "Paused"
    assert details["task"]["status"] == details["history"][-1]["new"] == "Pending"
    assert len(transactions) == 1
    assert service.details(ident)["task"]["status"] == "Paused"


def test_snapshot_catalog_and_queue_share_one_database_view(tmp_path, monkeypatch):
    service = DesktopService(Preferences.defaults(tmp_path))
    other = DesktopService(service.preferences)
    first, second = tmp_path / "first.txt", tmp_path / "second.md"
    first.write_text("Synthetic first lecture.", encoding="utf-8")
    second.write_text("Synthetic second lecture.", encoding="utf-8")
    ident = service.enqueue([(str(first), "all")], project="p", course="c",
                            number=1, title="First")
    original = service.queue.transaction
    transactions = []

    @contextmanager
    def interleaved():
        with original() as db:
            yield db
        transactions.append(True)
        if len(transactions) == 1:
            other.enqueue([(str(second), "all")], project="p2", course="c2",
                          number=1, title="Second")
            other.queue.set_paused(True)

    monkeypatch.setattr(service.queue, "transaction", interleaved)
    snapshot = service.snapshot()
    assert [task["id"] for task in snapshot["tasks"]] == [ident]
    assert {course["id"] for course in snapshot["courses"]} == {"c"}
    assert {project["id"] for project in snapshot["projects"]} == {"p"}
    assert len(snapshot["sources"]) == 1 and not snapshot["paused"]
    assert snapshot["progress"]["total"] == 1
    assert len(transactions) == 1
    updated = service.snapshot()
    assert updated["paused"] and updated["progress"]["total"] == 2
    assert {course["id"] for course in updated["courses"]} == {"c", "c2"}
    assert len(updated["sources"]) == 2


def test_preferences_roundtrip_and_validation(tmp_path):
    path = tmp_path / "runtime" / "desktop-preferences.json"
    initial = load_preferences(path, tmp_path)
    assert initial.provider == "manual"
    assert initial.render["width"] == 1100
    save_preferences(path, initial)
    assert load_preferences(path, tmp_path) == initial
    with pytest.raises(ValueError):
        Preferences.validated(initial.json() | {"database": "relative.db"})
    with pytest.raises(ValueError):
        Preferences.validated(initial.json() | {"render": {"preset": "academic",
                                                          "selected_pages": [1]}})
    with pytest.raises(ValueError):
        Preferences.validated(initial.json() | {"provider": "remote"})
    path.write_text('{"schema": 99}', encoding="utf-8")
    with pytest.raises(ValueError):
        save_preferences(path, initial)
    assert json.loads(path.read_text(encoding="utf-8")) == {"schema": 99}


def test_catalog_manual_workflow_and_restart(tmp_path):
    pref = Preferences.defaults(tmp_path)
    service = DesktopService(pref)
    service.queue.create_project("p", "Synthetic project")
    service.queue.create_course("ml", "p", "Machine Learning")
    first = tmp_path / "chapter.txt"
    second = tmp_path / "supplement.md"
    first.write_text("Synthetic source about linear models.", encoding="utf-8")
    second.write_text("Synthetic supplement.", encoding="utf-8")
    task = service.enqueue([(str(first), "all"), (str(second), "all")],
                           project="p", course="ml", number=1, title="Linear models")
    snap = service.snapshot()
    assert snap["tasks"][0]["id"] == task
    assert "prompt_config" not in snap["tasks"][0]
    assert len(snap["sources"]) == 2
    assert service.queue.run() == [task]
    detail = service.details(task)
    assert detail["task"]["status"] == "Awaiting User"
    assert "markdown" not in detail["task"]
    assert "manual" not in detail["task"]
    sections = detail["sections"]
    assert len(sections) == 2
    for section in sections:
        ordinal = section["ordinal"]
        request = service.queue.generation.preview(task, ordinal)
        package = tmp_path / f"section-{ordinal}.json"
        service.queue.generation.export(task, ordinal, package)
        with pytest.raises(FileExistsError):
            service.queue.generation.export(task, ordinal, package)
        answer = tmp_path / f"answer-{ordinal}.md"
        answer.write_text("### Linear model\n\nSynthetic explanation.\n\n"
                          + request["completion_marker"], encoding="utf-8")
        assert not any(i["severity"] == "error"
                       for i in service.import_response(task, answer, ordinal))
    assert service.details(task)["task"]["status"] == "Pending"
    reopened = DesktopService(pref)
    assert reopened.details(task)["task"]["status"] == "Pending"
    reopened.queue.control(task, "pause")
    assert reopened.details(task)["task"]["status"] == "Paused"
    reopened.queue.control(task, "resume")
    assert reopened.queue.check_integrity()


def test_verified_publications_export_and_preview(tmp_path):
    from test_advanced_render import chrome

    channel = chrome()
    service = DesktopService(Preferences.validated(
        Preferences.defaults(tmp_path).json() | {"provider": "mock", "channel": channel}))
    source = tmp_path / "lecture.txt"
    source.write_text("Synthetic lecture on the gradient of a function.", encoding="utf-8")
    task = service.enqueue([(str(source), "all")], project="p", course="ml",
                           number=1, title="Synthetic lecture")
    assert service.queue.run() == [task]
    assert service.queue.get(task)["status"] == "Completed"
    folder, hashes = service.publication(task)
    old = service.queue.get(task)["markdown_hash"]
    assert service.preview(task, "1.png")[0] == "png"
    kind, data = service.preview(task, "notes.pdf")
    assert kind == "png" and data.startswith(b"\x89PNG")
    assert service.preview(task, "notes.md")[0] == "text"
    with pytest.raises(ValueError):
        service.preview(task, "../other.txt")
    with pytest.raises(ValueError):
        service.preview(task, "notes.pdf", page=999)
    target = tmp_path / "copy.pdf"
    service.export_artifact(task, "notes.pdf", target)
    assert file_hash(target) == hashes["notes.pdf"]
    with pytest.raises(FileExistsError):
        service.export_artifact(task, "notes.pdf", target)
    with pytest.raises(ValueError):
        service.export_artifact(task, "notes.pdf", folder / "extra.pdf")
    attempt = service.queue.get(task)["attempt"]
    assert attempt is None
    record = service.queue.publications(task)[0]
    service.queue.control(task, "rerender", render_config={"theme": "dark"})
    assert service.queue.run() == [task]
    assert service.queue.get(task)["markdown_hash"] == old
    assert sum(h["new"] == "Generating" for h in service.queue.history(task)) == 1
    assert service.publication(task, record["attempt"])[0] == folder
    assert service.publication(task)[0] != folder
    (folder / "notes.md").write_text("tampered", encoding="utf-8")
    with pytest.raises(ValueError):
        service.preview(task, "notes.md", attempt=record["attempt"])


def test_cli_desktop_help_does_not_require_qt():
    from academic_notes_automation.desktop_entry import main

    with pytest.raises(SystemExit) as exc:
        main(["--help"])
    assert exc.value.code == 0
