"""Targeted native Qt acceptance for asynchronous chapter selection.

Run with the installed interpreter and -I, using a fresh synthetic workspace.
Only dialog responses and the timing of real service calls are controlled.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QMessageBox

import academic_notes_automation as ana
from academic_notes_automation.desktop_preview import PublicationPreview
from academic_notes_automation.desktop_service import DesktopService, Preferences
from academic_notes_automation.desktop_ui import DesktopWindow
from academic_notes_automation.documents import file_hash


def exercise(root, *, channel="chrome", capture=False):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    app = QApplication.instance() or QApplication([])
    pref = Preferences.validated(Preferences.defaults(root).json() | {
        "channel": channel, "render": {"preset": "academic", "width": 900, "height": 1100}})
    service = DesktopService(pref)
    q = service.queue
    ids = []
    for number, token in enumerate(("ALPHA_PRIVATE_FIXTURE", "BETA_PRIVATE_FIXTURE"), 1):
        source = root / f"source-{number}.txt"
        source.write_text(token, encoding="utf-8")
        ident = service.enqueue([(str(source), "all")], project="p", course="c",
                                number=number, title=f"Chapter {number}")
        ids.append(ident)
    assert q.run() == ids
    for ident, token in zip(ids, ("ALPHA_PRIVATE_FIXTURE", "BETA_PRIVATE_FIXTURE")):
        marker = q.generation.preview(ident, 1)["completion_marker"]
        report = q.supply(ident, "### Explanation\n\n" + token
                          + " — مقدار مدل $x^2$.\n\n" + marker, 1)
        assert not any(i["severity"] == "error" for i in report), report
    assert q.run() == ids
    before = {ident: service.publication(ident) for ident in ids}
    generation_counts = {ident: sum(e["new"] == "Generating" for e in q.history(ident))
                         for ident in ids}
    q.control(ids[0], "rerender", render_config={"theme": "dark"})
    assert q.run() == [ids[0]]
    revised = service.publication(ids[0])
    assert revised[1]["notes.md"] == before[ids[0]][1]["notes.md"]
    window = DesktopWindow(service, root / "preferences.json")
    window.show()
    messages = []
    gates = []

    def wait(predicate, timeout=30):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(.01)
        assert predicate(), "Timed out waiting for selection or worker"

    def idle():
        wait(lambda: not window.jobs and not window.detail_pending)

    def select(ident):
        for i in range(window.table.rowCount()):
            if window.table.item(i, 0).data(Qt.ItemDataRole.UserRole) == ident:
                window.table.selectRow(i)
                return
        raise AssertionError("Missing task")

    def screenshot(name, widget=None):
        if capture:
            app.processEvents()
            assert (widget or window).grab().save(str(root / (name + ".png")))

    def delayed(real, fail=False):
        entered, release = Event(), Event()
        gates.append(release)

        def call(*args, **kwargs):
            result = real(*args, **kwargs)
            entered.set()
            assert release.wait(20)
            if fail:
                raise ValueError("Synthetic stale failure")
            return result
        return call, entered, release

    def stale(obj, method, launch, *, fail=False, aba=False):
        select(ids[0])
        idle()
        call, entered, release = delayed(getattr(obj, method), fail)
        messages.clear()
        with patch.object(obj, method, call):
            launch()
            wait(entered.is_set)
            select(ids[1])
            if aba:
                select(ids[0])
            release.set()
            idle()
        assert not messages, (method, aba, messages)

    try:
        wait(lambda: window.table.rowCount() == 2)
        window.timer.stop()
        idle()
        choose_publication, choose_artifact = window.choose_publication, window.choose_artifact
        with patch.object(window, "text_dialog", side_effect=lambda *a: messages.append(a)), \
                patch.object(QMessageBox, "information", side_effect=lambda *a: messages.append(a[2])), \
                patch.object(QMessageBox, "warning", side_effect=lambda *a: messages.append(a[2])), \
                patch.object(window, "choose_publication", side_effect=lambda *a: messages.append(a)), \
                patch.object(window, "choose_artifact", side_effect=lambda *a: messages.append(a)), \
                patch.object(QInputDialog, "getInt", return_value=(1, True)):
            stale(q.generation, "preview", window.prompt)
            stale(q.generation, "preview", window.prompt, aba=True)
            # A current request for B can finish before the delayed request for A.
            select(ids[0])
            idle()
            real = q.generation.preview
            slow, entered, release = delayed(real)
            messages.clear()

            def reversed_prompt(ident, ordinal):
                return (slow if ident == ids[0] else real)(ident, ordinal)

            with patch.object(q.generation, "preview", reversed_prompt):
                window.prompt()
                wait(entered.is_set)
                select(ids[1])
                window.prompt()
                wait(lambda: len(messages) == 1)
                assert "BETA_PRIVATE_FIXTURE" in messages[0][1]
                release.set()
                idle()
            assert len(messages) == 1
            stale(q.generation, "review_content", window.review)
            stale(q, "verify", window.verify)
            stale(q, "verify", window.verify, fail=True)
            stale(q, "publications", window.outputs)
            # The second asynchronous stage must carry the original selection too.
            records = q.publications(ids[0])
            label = f"Revision {records[0]['revision']} — {records[0]['attempt']}"
            # Call the original chooser directly while replacing only its dialog input.
            with patch.object(QInputDialog, "getItem", return_value=(label, True)):
                stale(service, "publication_summary", lambda: DesktopWindow.choose_publication(
                    window, ids[0], records))
            # Two revision requests for the same selection, completed in reverse order.
            select(ids[0])
            idle()
            previewed = []
            old, new = records
            old_label = f"Revision {old['revision']} — {old['attempt']}"
            new_label = f"Revision {new['revision']} — {new['attempt']}"
            summary = service.publication_summary
            slow, entered, release = delayed(summary)
            messages.clear()

            def reversed_summary(ident, attempt):
                return (slow if attempt == old["attempt"] else summary)(ident, attempt)

            with patch.object(service, "publication_summary", reversed_summary):
                with patch.object(QInputDialog, "getItem", return_value=(old_label, True)):
                    DesktopWindow.choose_publication(window, ids[0], records)
                wait(entered.is_set)
                with patch.object(QInputDialog, "getItem", return_value=(new_label, True)):
                    DesktopWindow.choose_publication(window, ids[0], records)
                wait(lambda: len(messages) == 1)
                assert messages[0][1] == new["attempt"]
                release.set()
                idle()
            assert len(messages) == 1, "Late revision chooser opened after newer revision"
            # An ABA Inspector response must be discarded even when its task ID matches again.
            select(ids[0])
            idle()
            details = service.details
            entered, release = Event(), Event()
            gates.append(release)
            calls = []

            def slow_details(ident):
                result = details(ident)
                calls.append(ident)
                if len(calls) == 1:
                    entered.set()
                    assert release.wait(20)
                    result["task"]["title"] = "STALE_INSPECTOR_FIXTURE"
                return result

            with patch.object(service, "details", slow_details):
                window.refresh_details()
                wait(entered.is_set)
                select(ids[1])
                select(ids[0])
                assert "Loading" in window.detail.toPlainText()
                assert not window.history.toPlainText() and not window.revisions.toPlainText()
                screenshot("loading-aba")
                release.set()
                idle()
                assert calls == [ids[0], ids[0]]
                assert "STALE_INSPECTOR_FIXTURE" not in window.detail.toPlainText()
            # No current row is an actual selection after clearSelection().
            window.table.clearSelection()
            assert window.selected() is None
            assert not window.detail.toPlainText()
            assert not window.buttons["Preview / export"].isEnabled()
            select(ids[1])
            idle()
            assert ids[1] in window.detail.toPlainText()
            assert ids[0] not in window.detail.toPlainText()
            assert q.publications(ids[1])[0]["attempt"] in window.revisions.toPlainText()
            assert all(r["attempt"] not in window.revisions.toPlainText()
                       for r in q.publications(ids[0]))
            screenshot("selected-beta")
            messages.clear()
            window.prompt()
            idle()
            assert len(messages) == 1 and "BETA_PRIVATE_FIXTURE" in messages[0][1]
            assert "ALPHA_PRIVATE_FIXTURE" not in messages[0][1]
            messages.clear()
            window.verify()
            idle()
            assert len(messages) == 1 and "verified" in messages[0].lower()
            # A current verification failure is visible, not swallowed by stale guards.
            victim = before[ids[1]][0] / "1.png"
            original = victim.read_bytes()
            try:
                victim.write_bytes(b"synthetic damaged artifact")
                messages.clear()
                window.verify()
                idle()
                assert len(messages) == 1 and "digest" in messages[0].lower()
            finally:
                victim.write_bytes(original)
            # Current two-stage publication flow uses the exact requested revision.
            select(ids[0])
            idle()

            def show_preview(dialog):
                dialog.show()
                try:
                    wait(lambda: not dialog.busy)
                    assert dialog.ident == ids[0] and dialog.attempt == old["attempt"]
                    dialog.artifact.setCurrentText("notes.md")
                    wait(lambda: not dialog.busy)
                    assert dialog.status.text().startswith("Verified")
                    assert "ALPHA_PRIVATE_FIXTURE" in dialog.text.toPlainText()
                    assert "BETA_PRIVATE_FIXTURE" not in dialog.text.toPlainText()
                    screenshot("historical-preview", dialog)
                    previewed.append(dialog.attempt)
                finally:
                    dialog.close()
                return 0

            with patch.object(window, "choose_publication", choose_publication), \
                    patch.object(window, "choose_artifact", choose_artifact):
                with patch.object(QInputDialog, "getItem",
                                  side_effect=[(old_label, True), ("Preview", True)]), \
                        patch.object(PublicationPreview, "exec", show_preview):
                    window.outputs()
                    idle()
                assert previewed == [old["attempt"]]
                messages.clear()
                with patch.object(QInputDialog, "getItem",
                                  side_effect=[(new_label, True), ("Export entire revision", True)]), \
                        patch.object(QFileDialog, "getExistingDirectory", return_value=str(root)), \
                        patch.object(QInputDialog, "getText", return_value=("exported", True)):
                    window.outputs()
                    idle()
                assert messages == [str(root / "exported")]
            exported = root / "exported"
            marker = json.loads((exported / "export-manifest.json").read_text(encoding="utf-8"))
            assert marker["task_id"] == ids[0] and marker["attempt_id"] == new["attempt"]
            assert marker["artifacts"] == revised[1]
            assert all(file_hash(exported / n) == h for n, h in revised[1].items())
            assert {p.name for p in exported.iterdir()} == set(revised[1]) | {"export-manifest.json"}
            # A submitted mutation remains tied to the original task after selection changes.
            select(ids[1])
            idle()
            move, entered, release = delayed(service.move_chapter)
            messages.clear()
            with patch.object(service, "move_chapter", move):
                window.move_chapter(-1)
                wait(entered.is_set)
                assert window.action_pending and not window.buttons["Run queue"].isEnabled()
                select(ids[0])
                release.set()
                idle()
            assert window.selected() == ids[0]
            assert service.queue.list()[0]["id"] == ids[1]
            assert not window.action_pending and window.buttons["Run queue"].isEnabled()
            assert not messages
            # Reorder and refresh while preserving the selected stable task ID.
            select(ids[1])
            window.refresh()
            idle()
            assert window.selected() == ids[1]
            assert service.queue.list()[0]["id"] == ids[1]
            screenshot("reordered-beta")
        reopened = DesktopService(pref)
        assert [row["id"] for row in reopened.queue.list()] == ids[::-1]
        for ident, (folder, hashes) in before.items():
            attempt = q.publications(ident)[0]["attempt"]
            assert reopened.publication(ident, attempt) == (folder, hashes)
            assert all(file_hash(folder / n) == h for n, h in hashes.items())
            assert sum(e["new"] == "Generating" for e in q.history(ident)) == generation_counts[ident]
        assert reopened.queue.check_integrity()
        assert reopened.publication(ids[0]) == revised
        # Closing with a pending explicit read waits for the worker and suppresses its dialog.
        select(ids[0])
        idle()
        slow, entered, release = delayed(q.generation.preview)
        messages.clear()
        with patch.object(q.generation, "preview", slow), \
                patch.object(QInputDialog, "getInt", return_value=(1, True)), \
                patch.object(window, "text_dialog", side_effect=lambda *a: messages.append(a)):
            window.prompt()
            wait(entered.is_set)
            window.close()
            assert window.close_requested and window.isVisible()
            release.set()
            wait(lambda: not window.jobs and not window.isVisible())
        assert not messages
        print(json.dumps({"selection": "PASS", "platform": app.platformName(),
                          "tasks": len(ids), "revisions": 3,
                          "verified_hashes": sum(len(h) for _, h in before.values()) + len(revised[1]),
                          "exported_hashes": len(revised[1]), "extra_generation": 0,
                          "screenshots": len(list(root.glob("*.png")))}), flush=True)
    finally:
        for gate in gates:
            gate.set()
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
