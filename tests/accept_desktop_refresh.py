"""Deterministic native Qt refresh/mutation acceptance on synthetic SQLite data."""
import argparse
import json
import os
import sys
import time
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

import academic_notes_automation as ana
from academic_notes_automation.desktop_service import DesktopService, Preferences
from academic_notes_automation.desktop_ui import DesktopWindow


def exercise(root, *, capture=False):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    app = QApplication.instance() or QApplication([])
    pref = Preferences.defaults(root)
    service = DesktopService(pref)
    sources = []
    for name in ("alpha.txt", "beta.md"):
        path = root / name
        path.write_text("Synthetic lecture " + name, encoding="utf-8")
        sources.append((str(path), "all"))
    a = service.enqueue(sources, project="p", course="c", number=1, title="Alpha")
    b = service.enqueue(sources[::-1], project="p", course="c", number=2, title="Beta")
    source_order = {ident: service.queue.chapter(ident).references() for ident in (a, b)}
    assert source_order[a] == source_order[b][::-1]
    window = DesktopWindow(service, root / "preferences.json")
    window.show()
    gates = []
    warnings = []

    def wait(predicate, timeout=15):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert predicate(), "Timed out waiting for Qt state"

    def idle():
        wait(lambda: not window.jobs and not window.snapshot_pending
             and not window.detail_pending and not window.action_pending)

    def capture_screen(name):
        if capture:
            app.processEvents()
            assert window.grab().save(str(root / (name + ".png")))

    def gate_first(real, *, fail=False):
        entered, release = Event(), Event()
        gates.append(release)
        calls = []

        def delayed(*args):
            result = real(*args)
            calls.append(args)
            if len(calls) == 1:
                entered.set()
                assert release.wait(12)
                if fail:
                    raise OSError("Synthetic obsolete read failure")
            return result
        return delayed, entered, release, calls

    def status(ident):
        return next(t["status"] for t in window.data["tasks"] if t["id"] == ident)

    try:
        window.timer.stop()
        idle()
        assert window.selected() == a
        # A periodic snapshot and inspector read are captured before a local
        # pause commits; deliver both only after the mutation callback.
        snap, se, sr, sc = gate_first(service.snapshot)
        detail, de, dr, dc = gate_first(service.details)
        with patch.object(service, "snapshot", snap), patch.object(service, "details", detail):
            window.timer.timeout.emit()
            window.refresh_details()
            wait(lambda: se.is_set() and de.is_set())
            window.control("pause")
            wait(lambda: not window.action_pending)
            assert service.queue.get(a)["status"] == "Paused"
            assert service.queue.get(b)["status"] == "Pending"
            assert not window.buttons["Pause"].isEnabled()
            assert not window.buttons["Resume"].isEnabled()
            dr.set()
            wait(lambda: not window.detail_pending)
            assert "Loading" in window.detail.toPlainText()
            assert not window.history.toPlainText()
            sr.set()
            idle()
            assert status(a) == "Paused", "A pre-mutation snapshot replaced the committed state"
            assert json.loads(window.detail.toPlainText())["task"]["status"] == "Paused"
            assert "Paused" in window.history.toPlainText()
            assert len(sc) >= 2 and len(dc) >= 2
            assert window.buttons["Resume"].isEnabled()
            assert not window.buttons["Pause"].isEnabled()
            capture_screen("paused-after-refresh")
        # A deliberately cleared selection survives subsequent periodic refresh.
        window.table.clearSelection()
        window.timer.timeout.emit()
        idle()
        assert window.selected() is None
        assert not window.detail.toPlainText() and not window.history.toPlainText()
        assert not window.buttons["Cancel"].isEnabled()
        capture_screen("no-selection")
        window.table.selectRow(0)
        idle()
        # A stale failure from before a successful mutation must not poison
        # the new state, and the next refresh must happen without a timer tick.
        snap, se, sr, sc = gate_first(service.snapshot, fail=True)
        detail, de, dr, dc = gate_first(service.details, fail=True)
        with patch.object(service, "snapshot", snap), patch.object(service, "details", detail):
            window.refresh()
            window.refresh_details()
            wait(lambda: se.is_set() and de.is_set())
            window.control("resume")
            wait(lambda: not window.action_pending)
            sr.set()
            wait(lambda: len(sc) >= 2 and not window.snapshot_pending)
            assert status(a) == "Pending"
            assert "Loading" in window.detail.toPlainText()
            dr.set()
            idle()
            assert status(a) == "Pending" and len(sc) >= 2 and len(dc) >= 2
            assert "obsolete" not in window.status.text() + window.detail.toPlainText()
        # A current refresh failure must make state-sensitive actions unavailable
        # until an explicit retry succeeds. Selection and DB state remain intact.
        def fail_snapshot():
            raise OSError("Synthetic current refresh failure")

        with patch.object(service, "snapshot", fail_snapshot):
            window.refresh()
            idle()
            assert "current refresh failure" in window.status.text()
            assert not window.buttons["Cancel"].isEnabled()
            assert not window.buttons["Run queue"].isEnabled()
            assert window.buttons["Refresh"].isEnabled()
            capture_screen("refresh-failed")
        window.refresh()
        idle()
        assert status(a) == "Pending" and window.buttons["Cancel"].isEnabled()
        # Mutation failure must refresh actual state and identify the original task.
        with patch.object(QMessageBox, "warning", side_effect=lambda *args: warnings.append(args[2])):
            window.control("resume")  # invalid when Pending
            window.table.selectRow(1)
            idle()
            assert len(warnings) == 1 and a in warnings[0]
            assert window.selected() == b and status(b) == "Pending"
        # Reverse ordering: a snapshot may be older than the Inspector read
        # started by that snapshot. Neither view may settle on mixed states.
        other = DesktopService(pref)
        snap, se, sr, sc = gate_first(service.snapshot)
        with patch.object(service, "snapshot", snap):
            window.refresh()
            wait(se.is_set)
            other.queue.control(b, "pause")
            sr.set()
            idle()
            assert status(b) == "Paused", "Inspector newer than queue table"
            assert json.loads(window.detail.toPlainText())["task"]["status"] == "Paused"
            assert len(sc) >= 2 and window.buttons["Resume"].isEnabled()
        other.queue.control(b, "resume")
        window.refresh()
        idle()
        # Independent writer changes the selected task while an old inspector is in flight.
        detail, de, dr, dc = gate_first(service.details)
        with patch.object(service, "details", detail):
            window.refresh_details()
            wait(de.is_set)
            other.queue.control(b, "pause")
            window.refresh()
            wait(lambda: not window.snapshot_pending)
            assert status(b) == "Paused"
            dr.set()
            idle()
            assert json.loads(window.detail.toPlainText())["task"]["status"] == "Paused"
            assert len(dc) >= 2 and window.buttons["Resume"].isEnabled()
        # Current Inspector I/O failure clears History/Revision and permits retry.
        def fail_details(_):
            raise OSError("Synthetic current Inspector failure")

        with patch.object(service, "details", fail_details):
            window.refresh_details()
            idle()
            assert "current Inspector failure" in window.detail.toPlainText()
            assert not window.history.toPlainText() and not window.revisions.toPlainText()
        window.refresh_details()
        idle()
        assert json.loads(window.detail.toPlainText())["task"]["status"] == "Paused"
        # A real worker completes while both pre-worker reads are in flight.
        window.table.selectRow(0)
        idle()
        snap, se, sr, sc = gate_first(service.snapshot)
        detail, de, dr, dc = gate_first(service.details)
        with patch.object(service, "snapshot", snap), patch.object(service, "details", detail):
            window.refresh()
            window.refresh_details()
            wait(lambda: se.is_set() and de.is_set())
            window.run_queue()
            assert window.worker_active
            assert not window.buttons["Run queue"].isEnabled()
            window.run_queue()
            wait(lambda: not window.worker_active)
            assert service.queue.get(a)["status"] == "Awaiting User"
            sr.set()
            dr.set()
            idle()
            assert status(a) == "Awaiting User"
            assert json.loads(window.detail.toPlainText())["task"]["status"] == "Awaiting User"
            assert len(sc) >= 2 and len(dc) >= 2
            assert status(b) == "Paused" and window.buttons["Import response"].isEnabled()
            capture_screen("worker-awaiting-user")
        # Close during a pending failed refresh; the next window uses a fresh service.
        snap, se, sr, _ = gate_first(service.snapshot, fail=True)
        with patch.object(service, "snapshot", snap):
            window.refresh()
            wait(se.is_set)
            window.close()
            assert window.close_requested and window.isVisible()
            sr.set()
            wait(lambda: not window.jobs and not window.isVisible())
        reopened = DesktopService(pref)
        assert reopened.queue.get(a)["status"] == "Awaiting User"
        assert reopened.queue.get(b)["status"] == "Paused"
        assert [row["id"] for row in reopened.queue.list()] == [a, b]
        assert all(reopened.queue.chapter(ident).references() == source_order[ident]
                   for ident in (a, b))
        assert reopened.queue.check_integrity()
        fresh = DesktopWindow(reopened, root / "preferences.json")
        fresh.show()
        fresh.timer.stop()
        try:
            wait(lambda: not fresh.jobs and fresh.table.rowCount() == 2)
            assert fresh.selected() == a and fresh.buttons["Pause"].isEnabled()
            assert "failure" not in fresh.status.text()
        finally:
            fresh.close()
            wait(lambda: not fresh.jobs and not fresh.isVisible())
        print(json.dumps({"refresh": "PASS", "platform": app.platformName(),
                          "tasks": 2, "screenshots": len(list(root.glob("*.png")))}), flush=True)
    finally:
        for release in gates:
            release.set()
        window.timer.stop()
        wait(lambda: not window.jobs)
        window.close()
        app.processEvents()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    args = parser.parse_args()
    assert ana.__version__ == "0.9.0"
    assert Path(ana.__file__).is_relative_to(Path(sys.prefix))
    assert "PYTHONPATH" not in os.environ
    exercise(args.root, capture=True)


if __name__ == "__main__":
    main()
