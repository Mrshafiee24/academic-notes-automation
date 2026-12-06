"""Installed M5 desktop acceptance with real Qt widgets and a synthetic workspace.

Run with the isolated installed interpreter, from outside the source tree:
python -I accept_installed_m5.py NEW_ROOT
The Windows platform plugin is used unless QT_QPA_PLATFORM is explicitly set.
Only dialog inputs and acknowledgement prompts are automated.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from threading import Event
from unittest.mock import patch

import pymupdf
from PySide6.QtCore import QMimeData, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import QDropEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox, QTabWidget

import academic_notes_automation as ana
from academic_notes_automation import queue as queue_module
from academic_notes_automation.desktop_preferences import PreferencesDialog
from academic_notes_automation.desktop_preview import PublicationPreview
from academic_notes_automation.desktop_service import (
    DesktopService,
    load_preferences,
)
from academic_notes_automation.desktop_ui import DesktopWindow
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue_artifacts import verify_publication


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--expected-version", default="0.6.0")
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    assert Path(ana.__file__).is_relative_to(Path(sys.prefix))
    assert ana.__version__ == args.expected_version and "PYTHONPATH" not in os.environ
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    print("Qt platform:", app.platformName(), flush=True)
    screens = root / "screenshots"
    screens.mkdir()
    pref_path = root / "preferences.json"
    service = DesktopService(load_preferences(pref_path, root))
    window = DesktopWindow(service, pref_path)
    window.show()
    messages = []
    errors = []

    def wait(predicate, timeout=90):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.015)
        assert predicate(), "Timed out waiting for GUI or worker"

    def capture(widget, name):
        app.processEvents()
        assert widget.isVisible()
        assert widget.grab().save(str(screens / (name + ".png")))
        print("SCREENSHOT", name, widget.width(), widget.height(), flush=True)

    def idle():
        wait(lambda: not window.action_pending and not window.worker_active
             and not window.snapshot_pending and not window.detail_pending)

    def click(name):
        button = window.buttons[name]
        assert button.isEnabled(), (name, window.status.text())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)

    def refresh_until(predicate):
        window.refresh()
        wait(predicate)
        idle()

    executable = Path(sys.executable).with_name("ana.exe" if os.name == "nt" else "ana")

    def cli(*command, code=0):
        result = subprocess.run([str(executable), *map(str, command)], cwd=root,
                                capture_output=True, encoding="utf-8", timeout=120,
                                env={**os.environ, "PYTHONUTF8": "1"}, check=False)
        assert result.returncode == code, (command, result.stdout, result.stderr)
        return result.stdout

    def select(ident):
        for i in range(window.table.rowCount()):
            if window.table.item(i, 0).data(Qt.ItemDataRole.UserRole) == ident:
                window.table.selectRow(i)
                wait(lambda: ident in window.detail.toPlainText())
                return
        raise AssertionError("Task missing from table")

    pdf_path = root / "lecture.pdf"
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 50), "Synthetic lecture: linear regression and gradient descent.")
        pdf.save(pdf_path)
    assets = root / "assets"
    assets.mkdir()
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=320, height=160)
        page.draw_line((20, 140), (300, 20), color=(0.1, 0.3, 0.8), width=3)
        page.get_pixmap().save(assets / "plot.png")
    try:
        with patch.object(QMessageBox, "information",
                          side_effect=lambda *a: messages.append(str(a[2]))), \
                patch.object(QMessageBox, "warning",
                             side_effect=lambda *a: errors.append(str(a[2]))):
            idle()

            def edit_preferences():
                dialog = app.activeModalWidget()
                assert isinstance(dialog, PreferencesDialog)
                dialog.render_fields["width"].setValue(900)
                dialog.render_fields["height"].setValue(1100)
                dialog.render_fields["asset_root"].setText(str(assets))
                capture(dialog, "01-preferences")
                dialog.accept()

            QTimer.singleShot(100, edit_preferences)
            click("Preferences")
            idle()
            assert load_preferences(pref_path, root) == service.preferences
            assert service.preferences.render["width"] == 900
            main_tabs = window.findChildren(QTabWidget)[0]
            main_tabs.setCurrentIndex(1)
            window.project.setText("synthetic")
            window.course.setText("ml")
            window.title.setText("مدل خطی — Linear regression")
            mime = QMimeData()
            mime.setUrls([QUrl.fromLocalFile(str(pdf_path)), QUrl("https://example.invalid/x.pdf")])
            event = QDropEvent(QPointF(5, 5), Qt.DropAction.CopyAction, mime,
                               Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            window.source_table.dropEvent(event)
            assert window.source_table.rowCount() == 1
            window.source_table.item(0, 1).setText("1:1")
            capture(window, "02-new-chapter")
            click("Enqueue using preferences")
            wait(lambda: window.table.rowCount() == 1)
            idle()
            ident = service.queue.list()[0]["id"]
            main_tabs.setCurrentIndex(0)
            select(ident)
            assert window.buttons["Pause"].isEnabled()
            click("Pause")
            refresh_until(lambda: service.queue.get(ident)["status"] == "Paused"
                          and window.buttons["Resume"].isEnabled())
            click("Resume")
            refresh_until(lambda: service.queue.get(ident)["status"] == "Pending")
            click("Run queue")
            wait(lambda: not window.worker_active)
            refresh_until(lambda: window.buttons["Import response"].isEnabled())
            assert service.queue.get(ident)["status"] == "Awaiting User"
            capture(window, "03-awaiting-user")
            request = service.queue.generation.preview(ident, 1)
            response = root / "answer.md"
            response.write_text("### Linear model\n\n" + "\n\n".join(
                f"Observation {i:02d}: مقدار مدل $x_i^2$ و خطا (n = 32). " * 2
                for i in range(24)) + "\n\n| Model | Loss |\n| --- | --- |\n"
                + "\n".join(f"| ROW_{i:02d} | $x_{{{i}}}^2$ |" for i in range(16))
                + "\n\n![Plot](plot.png)\n\nFINAL_MARKER: پایان فصل.\n\n"
                + request["completion_marker"], encoding="utf-8")
            with patch.object(QInputDialog, "getInt", return_value=(1, True)), \
                    patch.object(QFileDialog, "getOpenFileName", return_value=(str(response), "")), \
                    patch.object(window, "text_dialog", side_effect=lambda *a: messages.append(a[0])):
                click("Import response")
                wait(lambda: service.queue.get(ident)["status"] == "Pending")
                idle()
            # Hold the real rendering function at its entry to observe the real
            # persisted Rendering state, then run Chromium without substitutions.
            entered, release = Event(), Event()
            renderer = queue_module.render_advanced

            def observed_render(*args, **kwargs):
                entered.set()
                assert release.wait(60)
                return renderer(*args, **kwargs)

            with patch.object(queue_module, "render_advanced", observed_render):
                try:
                    click("Run queue")
                    wait(entered.is_set)
                    refresh_until_active = lambda: "Rendering" in window.stage.text()
                    window.refresh()
                    wait(refresh_until_active)
                    assert not window.buttons["Run queue"].isEnabled()
                    assert window.buttons["Pause queue"].isEnabled()
                    capture(window, "04-live-rendering")
                finally:
                    release.set()
                wait(lambda: not window.worker_active, 180)
                idle()
            first = service.queue.get(ident)
            assert first["status"] == "Completed" and service.queue.verify(ident)
            folder, hashes = service.publication(ident)
            record = service.queue.publications(ident)[0]
            attempt = record["attempt"]
            summary = service.publication_summary(ident, attempt)
            assert summary["pages"] > 1
            capture(window, "05-completed")
            inspector = window.history.parentWidget().parentWidget()
            if isinstance(inspector, QTabWidget):
                inspector.setCurrentWidget(window.history)
            capture(window, "06-history")

            preview = PublicationPreview(window, ident, attempt, summary)
            preview.show()
            wait(lambda: not preview.busy)
            assert preview.status.text().startswith("Verified")
            capture(preview, "07-png-preview")
            preview.next.click()
            wait(lambda: not preview.busy)
            assert preview.artifact.currentText() == "2.png"
            preview.artifact.setCurrentText("notes.pdf")
            wait(lambda: not preview.busy)
            preview.next.click()
            wait(lambda: not preview.busy)
            assert preview.page.value() == 2 and "page 2" in preview.status.text()
            app.processEvents()
            assert preview.image.pixmap().width() <= preview.scroll.viewport().width()
            capture(preview, "08-pdf-page-2")
            preview.resize(760, 580)
            app.processEvents()
            assert preview.image.pixmap().width() <= preview.scroll.viewport().width()
            capture(preview, "08b-pdf-resized")
            preview.artifact.setCurrentText("notes.md")
            wait(lambda: not preview.busy)
            assert "FINAL_MARKER" in preview.text.toPlainText()
            capture(preview, "09-markdown-preview")
            preview.artifact.setCurrentText("notes.html")
            wait(lambda: not preview.busy)
            assert "<html" in preview.text.toPlainText().lower()
            preview.close()
            idle()

            # Full revision export through the GUI action and explicit local dialog inputs.
            with patch.object(QInputDialog, "getItem", return_value=("Export entire revision", True)), \
                    patch.object(QFileDialog, "getExistingDirectory", return_value=str(root)), \
                    patch.object(QInputDialog, "getText", return_value=("exported", True)):
                window.choose_artifact(ident, attempt, summary)
                wait(lambda: (root / "exported" / "export-manifest.json").exists())
                idle()
            export = root / "exported"
            export_manifest = json.loads((export / "export-manifest.json").read_text(encoding="utf-8"))
            assert export_manifest["artifacts"] == hashes
            assert export_manifest["task_id"] == ident and export_manifest["attempt_id"] == attempt
            assert {p.name for p in export.iterdir()} == set(hashes) | {"export-manifest.json"}
            assert all(file_hash(export / n) == h for n, h in hashes.items())
            verify_publication(folder, hashes, ident, attempt)
            with patch.object(QInputDialog, "getMultiLineText", return_value=('{"theme":"dark"}', True)):
                click("Rerender")
                refresh_until(lambda: service.queue.get(ident)["status"] == "Pending")
            # Interrupt a real child worker after rename, before its SQLite commit.
            child = """
import os
import sys
from pathlib import Path
from academic_notes_automation.queue import Queue
rename = Path.rename
def interrupt(path, target):
    result = rename(path, target)
    if path.name.startswith(".partial-"):
        os._exit(37)
    return result
Path.rename = interrupt
Queue(Path(sys.argv[1])).run()
"""
            result = subprocess.run([sys.executable, "-I", "-c", child, service.preferences.database],
                                    cwd=root, capture_output=True, timeout=180, check=False)
            assert result.returncode == 37, result.stderr
            assert service.queue.get(ident)["status"] == "Exporting"
            window.close()
            wait(lambda: not window.isVisible())
            service = DesktopService(load_preferences(pref_path, root))
            window = DesktopWindow(service, pref_path)
            window.show()
            idle()
            select(ident)
            capture(window, "10-restart-prepared")
            click("Recover")
            refresh_until(lambda: service.queue.get(ident)["status"] == "Completed")
            assert service.queue.verify(ident) and service.queue.recover() == 0
            assert service.queue.get(ident)["markdown_hash"] == first["markdown_hash"]
            assert sum(e["new"] == "Generating" for e in service.queue.history(ident)) == 1
            assert all(file_hash(folder / n) == h for n, h in hashes.items())
            latest, latest_hashes = service.publication(ident)
            latest_record = service.queue.publications(ident)[-1]
            verify_publication(latest, latest_hashes, ident, latest_record["attempt"])
            assert service.queue.check_integrity()
            assert json.loads(cli("queue", "--database", service.preferences.database,
                                  "verify", ident)) == {"verified": True}
            assert "Local ANA desktop" in cli("desktop", "--help")
            window.resize(1024, 700)
            capture(window, "11-recovered-resized")
            assert window.width() <= 1100
            # A corrupted disposable historical artifact must be rejected by the preview.
            victim = folder / "1.png"
            original = victim.read_bytes()
            try:
                victim.write_bytes(b"synthetic corruption")
                preview = PublicationPreview(window, ident, attempt, summary)
                preview.show()
                wait(lambda: not preview.busy)
                assert "digest" in preview.status.text().lower()
                assert not preview.status.text().startswith("Verified")
                capture(preview, "12-rejected-artifact")
                preview.close()
            finally:
                victim.write_bytes(original)
            idle()
            assert service.publication(ident, attempt)[1] == hashes
            assert not errors, errors
            print(json.dumps({"desktop": "PASS", "platform": app.platformName(),
                              "task": ident, "pages": summary["pages"],
                              "published_revisions": 2, "verified_hashes": len(hashes) + len(latest_hashes),
                              "exported_hashes": len(hashes), "generation_count": 1,
                              "screenshots": len(list(screens.glob("*.png")))}), flush=True)
    finally:
        window.timer.stop()
        wait(lambda: not window.jobs)
        window.close()
        app.processEvents()


if __name__ == "__main__":
    main()
