"""Optional Qt integration tests; absence of Qt is an explicit skip."""

import os
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication

from academic_notes_automation.desktop_service import DesktopService, Preferences
from academic_notes_automation.desktop_ui import DesktopWindow


def test_window_async_snapshot(tmp_path):
    app = QApplication.instance() or QApplication([])
    service = DesktopService(Preferences.defaults(tmp_path))
    source = tmp_path / "source.txt"
    source.write_text("Synthetic lecture.", encoding="utf-8")
    ident = service.enqueue([(str(source), "all")], project="p", course="c",
                            number=1, title="Synthetic")
    window = DesktopWindow(service, tmp_path / "preferences.json")
    window.show()

    def wait(predicate):
        deadline = time.monotonic() + 10
        while not predicate() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert predicate()

    try:
        wait(lambda: window.table.rowCount() == 1)
        window.table.selectRow(0)
        wait(lambda: ident in window.detail.toPlainText())
        window.run_queue()
        wait(lambda: not window.worker_active)
        wait(lambda: service.queue.get(ident)["status"] == "Awaiting User")
    finally:
        window.timer.stop()
        wait(lambda: not window.jobs)
        window.close()
        app.processEvents()
