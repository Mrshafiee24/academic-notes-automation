"""M5 integration regressions using real local queue and Qt operations."""
import json
import os
import time
from threading import Event

import pymupdf
import pytest

from academic_notes_automation import desktop_service
from academic_notes_automation.desktop_service import (
    DesktopService,
    Preferences,
    load_preferences,
    save_preferences,
)
from academic_notes_automation.documents import file_hash


@pytest.fixture
def publication(tmp_path):
    pref = Preferences.validated(Preferences.defaults(tmp_path).json() | {
        "provider": "manual", "render": {"preset": "academic", "width": 640, "height": 480}})
    service = DesktopService(pref)
    source = tmp_path / "source.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 40), "Synthetic source: linear models and regression.")
        pdf.save(source)
    ident = service.enqueue([(str(source), "1:1")], project="p", course="ml",
                            number=1, title="Linear models")
    assert service.queue.run() == [ident]
    request = service.queue.generation.preview(ident, 1)
    response = tmp_path / "response.md"
    response.write_text("### Linear model\n\n" + "\n\n".join(
        f"Observation {i}: مقدار مدل $x_i^2$ (n = 32)." for i in range(24))
        + "\n\n| Model | Loss |\n| --- | --- |\n| A | $x^2$ |\n\n"
        + request["completion_marker"], encoding="utf-8")
    report = service.import_response(ident, response, 1)
    assert not any(i["severity"] == "error" for i in report), report
    assert service.queue.run() == [ident]
    assert service.queue.get(ident)["status"] == "Completed"
    return service, ident


def test_export_rejects_mutation_after_verification(publication, tmp_path, monkeypatch):
    service, ident = publication
    folder, hashes = service.publication(ident)
    destination = tmp_path / "export"
    verify = desktop_service.verify_publication

    def replace(directory, *args, **kwargs):
        verify(directory, *args, **kwargs)
        if directory == destination:
            (directory / "notes.md").write_bytes(b"synthetic mutation")

    monkeypatch.setattr(desktop_service, "verify_publication", replace)
    with pytest.raises(ValueError):
        service.export_publication(ident, destination)
    assert not (destination / "export-manifest.json").exists()
    assert all(file_hash(folder / n) == h for n, h in hashes.items())


def test_export_revision_history_and_io_failure(publication, tmp_path, monkeypatch):
    service, ident = publication
    folder, hashes = service.publication(ident)
    record = service.queue.publications(ident)[0]
    attempt = record["attempt"]
    assert service.preview(ident, "notes.html")[0] == "text"
    assert service.preview(ident, "notes.md")[0] == "text"
    assert service.preview(ident, "notes.pdf", page=2)[0] == "png"
    destination = service.export_publication(ident, tmp_path / "export", attempt)
    manifest = json.loads((destination / "export-manifest.json").read_text(encoding="utf-8"))
    assert manifest["artifacts"] == hashes and manifest["attempt_id"] == attempt
    assert {p.name for p in destination.iterdir()} == set(hashes) | {"export-manifest.json"}
    assert all(file_hash(destination / n) == h for n, h in hashes.items())
    with pytest.raises(FileExistsError):
        service.export_publication(ident, destination)
    with pytest.raises(ValueError):
        service.export_publication(ident, folder / "extra")
    with pytest.raises(ValueError):
        service.export_artifact(ident, "../notes.md", tmp_path / "bad.md")
    copy = service._copy_verified

    def fail(source, target, digest):
        if target.name == "notes.html":
            raise PermissionError("Synthetic copy denial")
        copy(source, target, digest)

    with monkeypatch.context() as patch:
        patch.setattr(service, "_copy_verified", fail)
        with pytest.raises(PermissionError):
            service.export_publication(ident, tmp_path / "failed")
    assert not (tmp_path / "failed" / "export-manifest.json").exists()
    before = service.queue.get(ident)
    service.queue.control(ident, "rerender", render_config={"theme": "dark"})
    assert service.queue.run() == [ident] and service.queue.verify(ident)
    reopened = DesktopService(service.preferences)
    assert reopened.queue.get(ident)["markdown_hash"] == before["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in reopened.queue.history(ident)) == 1
    assert reopened.publication(ident, attempt)[0] == folder
    assert all(file_hash(folder / n) == h for n, h in hashes.items())
    assert reopened.queue.check_integrity()
    latest, _ = reopened.publication(ident)
    (latest / "1.png").write_bytes(b"invalid")
    with pytest.raises(ValueError):
        reopened.preview(ident, "1.png")
    with pytest.raises(ValueError):
        reopened.export_publication(ident, tmp_path / "bad")


def test_preferences_io_failure_preserves_previous(tmp_path, monkeypatch):
    path = tmp_path / "preferences.json"
    pref = Preferences.validated(Preferences.defaults(tmp_path).json())
    save_preferences(path, pref)
    before = path.read_bytes()

    def deny(*args):
        raise PermissionError("Synthetic settings write failure")

    monkeypatch.setattr(os, "replace", deny)
    with pytest.raises(PermissionError):
        save_preferences(path, Preferences.validated(pref.json() | {"provider": "mock"}))
    assert path.read_bytes() == before and load_preferences(path, tmp_path) == pref
    assert not list(tmp_path.glob(".partial-*"))


def qt_app():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_chapter_order_is_persistent(tmp_path):
    service = DesktopService(Preferences.defaults(tmp_path))
    ids = []
    for number in (1, 2):
        source = tmp_path / f"source-{number}.txt"
        source.write_text(f"Synthetic chapter {number}.", encoding="utf-8")
        ids.append(service.enqueue([(str(source), "all")], project="p", course="c",
                                   number=number, title=f"Chapter {number}"))
    original = {t["id"]: t["chapter_id"] for t in service.queue.list()}
    service.move_chapter(ids[1], -1)
    reopened = DesktopService(service.preferences)
    assert [t["id"] for t in reopened.queue.list()] == ids[::-1]
    assert {t["id"]: t["chapter_id"] for t in reopened.queue.list()} == original
    with pytest.raises(ValueError):
        reopened.move_chapter(ids[1], -1)
    reopened.move_chapter(ids[1], 1)
    assert [t["id"] for t in reopened.queue.list()] == ids
    assert reopened.queue.check_integrity()


def wait(app, predicate, timeout=30):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert predicate()


def test_preview_fits_viewport_after_scrollbar_and_resize(tmp_path, monkeypatch):
    app = qt_app()
    from academic_notes_automation.desktop_preview import PublicationPreview
    from academic_notes_automation.desktop_ui import DesktopWindow

    service = DesktopService(Preferences.defaults(tmp_path))
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=1200, height=1600)
        page.insert_text((40, 40), "Synthetic large page")
        data = page.get_pixmap().tobytes("png")
    monkeypatch.setattr(service, "preview", lambda *a, **k: ("png", data))
    window = DesktopWindow(service, tmp_path / "preferences.json")
    window.show()
    preview = PublicationPreview(window, "synthetic", "synthetic",
                                 {"artifacts": ["1.png", "notes.pdf"], "pages": 2})
    preview.show()
    try:
        wait(app, lambda: not preview.busy)
        app.processEvents()
        assert preview.image.pixmap().width() <= preview.scroll.viewport().width()
        preview.artifact.setCurrentText("notes.pdf")
        wait(app, lambda: not preview.busy)
        preview.page.setValue(2)
        wait(app, lambda: not preview.busy)
        for width in (740, 1000, 680):
            preview.resize(width, 560)
            app.processEvents()
            assert preview.image.pixmap().width() <= preview.scroll.viewport().width()
            assert preview.image.pixmap().width() >= preview.scroll.viewport().width() - 6
        assert preview.page.value() == 2 and "Verified" in preview.status.text()
    finally:
        preview.close()
        window.timer.stop()
        wait(app, lambda: not window.jobs)
        window.close()
        app.processEvents()


def test_qt_preferences_and_safe_close(tmp_path, monkeypatch):
    app = qt_app()
    from PySide6.QtWidgets import QMessageBox

    from academic_notes_automation.desktop_preferences import PreferencesDialog
    from academic_notes_automation.desktop_ui import DesktopWindow

    service = DesktopService(Preferences.defaults(tmp_path))
    dialog = PreferencesDialog(service.preferences)
    dialog.render_fields["width"].setValue(900)
    dialog.render_fields["theme"].setCurrentIndex(dialog.render_fields["theme"].findData("sepia"))
    dialog.accept()
    pref = dialog.result_preferences
    assert pref.render["width"] == 900 and pref.render["theme"] == "sepia"
    path = tmp_path / "preferences.json"
    save_preferences(path, pref)
    assert load_preferences(path, tmp_path) == pref
    window = DesktopWindow(service, path)
    window.show()
    entered, release = Event(), Event()
    calls = []

    def slow():
        calls.append(True)
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(service.queue, "run", slow)
    monkeypatch.setattr(QMessageBox, "information", lambda *args: None)
    try:
        wait(app, lambda: not window.snapshot_pending)
        window.run_queue()
        wait(app, entered.is_set)
        window.run_queue()
        assert calls == [True] and not window.buttons["Run queue"].isEnabled()
        window.close()
        assert window.close_requested and window.isVisible()
        assert not window.buttons["Run queue"].isEnabled()
        release.set()
        wait(app, lambda: not window.isVisible() and not window.jobs)
    finally:
        release.set()
        window.timer.stop()
        wait(app, lambda: not window.jobs)
        window.close()
        app.processEvents()
