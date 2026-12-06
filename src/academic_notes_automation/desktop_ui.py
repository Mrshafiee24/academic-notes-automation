"""PySide6 desktop interface. All queue and file operations use background jobs."""

from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from . import __version__
from .desktop_preferences import PreferencesDialog
from .desktop_preview import PublicationPreview, artifact_order
from .desktop_service import DesktopService, load_preferences, save_preferences
from .queue import ACTIVE


class JobSignals(QObject):
    finished = Signal(object, bool, object)


class Job(QRunnable):
    def __init__(self, function):
        super().__init__()
        self.function = function
        self.signals = JobSignals()

    @Slot()
    def run(self):
        try:
            self.signals.finished.emit(self, True, self.function())
        except Exception as exc:  # noqa: BLE001 - worker boundary must report failures
            self.signals.finished.emit(self, False, f"{type(exc).__name__}: {exc}")


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, default=str)


class SourceTable(QTableWidget):
    """Accept local document drops; Queue remains responsible for validation."""

    def __init__(self):
        super().__init__(0, 2)
        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragDropMode(QTableWidget.DragDropMode.DropOnly)

    def append_paths(self, paths):
        for path in paths:
            row = self.rowCount()
            self.insertRow(row)
            self.setItem(row, 0, QTableWidgetItem(str(path)))
            self.setItem(row, 1, QTableWidgetItem("all"))

    @staticmethod
    def local_documents(mime):
        return [url.toLocalFile() for url in mime.urls()
                if url.isLocalFile() and Path(url.toLocalFile()).suffix.lower()
                in {".pdf", ".md", ".txt"}]

    def dragEnterEvent(self, event):
        if self.local_documents(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragMoveEvent(self, event):
        self.dragEnterEvent(event)

    def dropEvent(self, event):
        paths = self.local_documents(event.mimeData())
        if paths:
            self.append_paths(paths)
            event.acceptProposedAction()
        else:
            event.ignore()


class DesktopWindow(QMainWindow):
    def __init__(self, service: DesktopService, preferences_path: Path):
        super().__init__()
        self.service = service
        self.preferences_path = preferences_path
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(3)
        self.jobs = {}
        self.snapshot_pending = False
        self.worker_active = False
        self.detail_pending = False
        self.detail_ident = None
        self.selection_epoch = 0
        self.read_epoch = 0
        self.state_epoch = 0
        self.state_ready = False
        self.closing = False
        self.close_requested = False
        self.data = {}
        self.pending_preferences = None
        self.action_pending = False
        self.buttons = {}
        self.setWindowTitle(f"Academic Notes Automation — Desktop {__version__}")
        self.resize(1250, 780)
        body = QWidget()
        self.setCentralWidget(body)
        layout = QVBoxLayout(body)
        self.status = QLabel("Local workspace")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setFormat("Completed chapters: %v / %m")
        layout.addWidget(self.progress)
        self.stage = QLabel("No active chapter")
        self.stage.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.stage)
        controls = QHBoxLayout()
        layout.addLayout(controls)
        self.button(controls, "Run queue", self.run_queue)
        self.button(controls, "Pause queue", lambda: self.action(
            lambda: self.service.queue.set_paused(True)))
        self.button(controls, "Resume queue", lambda: self.action(
            lambda: self.service.queue.set_paused(False)))
        self.button(controls, "Recover", lambda: self.action(self.service.queue.recover))
        self.button(controls, "Refresh", self.refresh)
        self.button(controls, "Preferences", self.preferences)
        controls.addStretch()
        tabs = QTabWidget()
        layout.addWidget(tabs)
        tasks_page = QWidget()
        task_layout = QVBoxLayout(tasks_page)
        split = QSplitter()
        task_layout.addWidget(split)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Course", "Chapter", "Title", "Provider", "State", "Revision"])
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self.refresh_details)
        split.addWidget(self.table)
        inspector = QTabWidget()
        self.detail = QPlainTextEdit()
        self.history = QPlainTextEdit()
        self.revisions = QPlainTextEdit()
        for label, view in (("Task", self.detail), ("History", self.history),
                            ("Revisions", self.revisions)):
            view.setReadOnly(True)
            inspector.addTab(view, label)
        split.addWidget(inspector)
        split.setSizes([730, 420])
        row = QHBoxLayout()
        task_layout.addLayout(row)
        for label, action in (
            ("Pause", "pause"), ("Resume", "resume"), ("Cancel", "cancel"), ("Skip", "skip"),
            ("Retry", "retry"), ("Restart", "restart"), ("Rerender", "rerender"),
        ):
            self.button(row, label, lambda a=action: self.control(a))
        self.button(row, "Chapter ↑", lambda: self.move_chapter(-1))
        self.button(row, "Chapter ↓", lambda: self.move_chapter(1))
        row = QGridLayout()
        task_layout.addLayout(row)
        for index, (label, handler) in enumerate((
            ("Prepare", self.prepare), ("Prompt", self.prompt),
            ("Export request", self.export_request), ("Import response", self.import_response),
            ("Review", self.review), ("Approve", self.approve),
            ("Verify outputs", self.verify), ("Preview / export", self.outputs),
        )):
            self.button(row, label, handler, position=(index // 4, index % 4))
        tabs.addTab(tasks_page, "Queue")
        tabs.addTab(self.chapter_page(), "New chapter")
        tabs.addTab(self.catalog_page(), "Catalog")
        self.timer = QTimer(self)
        self.timer.setInterval(1500)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        self.update_controls()
        self.refresh()

    def button(self, layout, label, handler, position=None):
        button = QPushButton(label)
        button.clicked.connect(lambda: handler())
        layout.addWidget(button, *position) if position else layout.addWidget(button)
        if label != "Close":
            self.buttons[label] = button
        return button

    def update_controls(self):
        tasks = self.data.get("tasks", [])
        task = next((t for t in tasks if t["id"] == self.selected()), {})
        state = task.get("status")
        enabled = not self.action_pending and not self.close_requested
        rules = {
            "Run queue": bool(self.data) and not self.worker_active and not self.data.get("paused", False),
            "Recover": not self.worker_active,
            "Pause queue": not self.data.get("paused", False),
            "Resume queue": self.data.get("paused", False),
            "Pause": state in ("Pending", "Awaiting User", *ACTIVE),
            "Resume": state == "Paused",
            "Cancel": state in ("Pending", "Awaiting User", "Paused", *ACTIVE),
            "Skip": state in ("Pending", "Awaiting User", "Paused"),
            "Retry": state == "Failed",
            "Restart": state in ("Completed", "Failed", "Cancelled"),
            "Rerender": state in ("Completed", "Failed") and bool(task.get("markdown_hash")),
            "Prepare": state in ("Pending", "Awaiting User") and not self.worker_active,
            "Prompt": bool(task),
            "Export request": bool(task),
            "Import response": state == "Awaiting User",
            "Review": state == "Awaiting User",
            "Approve": state == "Awaiting User",
            "Verify outputs": bool(task.get("output_dir")),
            "Preview / export": bool(task.get("output_dir")),
            "Preferences": not self.worker_active,
            "Chapter ↑": bool(task) and not self.worker_active and state not in ACTIVE,
            "Chapter ↓": bool(task) and not self.worker_active and state not in ACTIVE,
            "Enqueue using preferences": self.pending_preferences is None,
        }
        for label, button in self.buttons.items():
            if label != "Close":
                button.setEnabled(enabled and (self.state_ready or label == "Refresh")
                                  and rules.get(label, True))

    def submit(self, function, done=None, failed=None):
        if self.closing or self.close_requested:
            return
        job = Job(function)
        key = id(job)
        self.jobs[key] = (job, done, failed or self.error)
        job.signals.finished.connect(self.job_finished, Qt.ConnectionType.QueuedConnection)
        self.pool.start(job)

    @Slot(object, bool, object)
    def job_finished(self, job, success, result):
        _, done, failed = self.jobs.pop(id(job))
        if not self.closing and not self.close_requested:
            callback = done if success else failed
            if callback:
                callback(result)
        if self.close_requested and not self.jobs:
            self.worker_active = False
            self.close()

    def error(self, error):
        QMessageBox.warning(self, "Operation failed", str(error))

    def action(self, function, done=None, *, selection=None):
        if (self.action_pending or self.close_requested or not self.state_ready
                or (selection is not None and selection != self.selection_token())):
            return
        # A mutation can make pending read-only dialogs obsolete. Its own
        # target is captured by the caller and must never be retargeted.
        self.read_epoch += 1
        self.action_pending = True
        self.update_controls()

        def completed(result):
            self.action_pending = False
            self.refresh_committed_state()
            if done and (selection is None or selection == self.selection_token()):
                done(result)
        def failed(message):
            self.action_pending = False
            self.refresh_committed_state()
            self.error(f"Task {selection[0]}: {message}" if selection else message)
        self.submit(function, completed, failed)

    def selected(self):
        rows = self.table.selectionModel().selectedRows()
        item = self.table.item(rows[0].row(), 0) if rows else None
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def require_task(self):
        ident = self.selected()
        if not ident:
            self.error("Select a task first.")
        return ident

    def selection_token(self):
        return self.selected(), self.selection_epoch

    def read_token(self):
        return self.selection_token(), self.read_epoch

    def begin_read(self):
        self.read_epoch += 1
        return self.read_token()

    def submit_selected(self, token, function, done):
        """Only the latest explicit read for the current selection may open a dialog."""
        if token != self.read_token() or not self.state_ready or self.action_pending:
            return

        def guarded(callback):
            def deliver(result):
                if token == self.read_token():
                    callback(result)
            return deliver

        self.submit(function, guarded(done), guarded(self.error))

    def invalidate_details(self):
        self.state_epoch += 1
        self.read_epoch += 1
        self.detail.setPlainText("Loading chapter…" if self.selected() else "")
        self.history.clear()
        self.revisions.clear()

    def refresh_committed_state(self):
        """A completed mutation invalidates even reads of the same selected task."""
        self.state_ready = False
        self.invalidate_details()
        self.status.setText("Refreshing committed queue state…")
        self.update_controls()
        self.refresh()

    def refresh(self):
        if self.snapshot_pending or self.closing or self.close_requested:
            return
        self.snapshot_pending = True
        epoch = self.state_epoch

        def failed(message):
            self.snapshot_pending = False
            if epoch != self.state_epoch:
                self.refresh()
                return
            self.state_ready = False
            self.invalidate_details()
            self.status.setText(f"Refresh failed: {message}")
            if self.selected():
                self.detail.setPlainText("Queue state unavailable. Refresh to retry.")
            self.update_controls()

        def loaded(data):
            self.snapshot_pending = False
            if epoch != self.state_epoch:
                self.refresh()
                return
            previous = self.selected()
            old_tasks = self.data.get("tasks", [])
            old_task = next((t for t in old_tasks if t["id"] == previous), None)
            new_task = next((t for t in data["tasks"] if t["id"] == previous), None)
            if old_task != new_task:
                self.invalidate_details()
            self.data = data
            self.state_ready = True
            self.table.blockSignals(True)
            self.table.setRowCount(len(data["tasks"]))
            selected_row = -1
            for index, task in enumerate(data["tasks"]):
                for column, key in enumerate(
                    ("course_id", "number", "title", "provider", "status", "revision")
                ):
                    item = QTableWidgetItem(str(task[key]))
                    item.setData(Qt.ItemDataRole.UserRole, task["id"])
                    self.table.setItem(index, column, item)
                if task["id"] == previous:
                    selected_row = index
            if selected_row >= 0:
                self.table.selectRow(selected_row)
            elif data["tasks"] and not old_tasks:
                self.table.selectRow(0)
            else:
                self.table.clearSelection()
            self.table.blockSignals(False)
            self.status.setText(
                f"{len(data['tasks'])} tasks | Queue "
                f"{'paused' if data['paused'] else 'enabled'} | "
                f"{'worker running' if self.worker_active else 'local worker idle'}")
            progress = data["progress"]
            self.progress.setRange(0, max(1, progress["total"]))
            self.progress.setValue(progress["completed"])
            self.progress.setFormat(
                f"Completed chapters: {progress['completed']} / {progress['total']}")
            self.stage.setText(" | ".join(
                f"{item['title']}: {item['stage']}" for item in progress["active"])
                or "No active chapter")
            self.update_controls()
            self.catalog.setPlainText(json_text({
                key: data[key] for key in ("projects", "courses", "sources", "templates")}))
            self.refresh_details()

        self.submit(self.service.snapshot, loaded, failed)

    def refresh_details(self):
        self.update_controls()
        if self.close_requested:
            return
        ident = self.selected()
        if ident != self.detail_ident:
            self.detail_ident = ident
            self.selection_epoch += 1
            self.detail.setPlainText(("Loading chapter…" if self.state_ready else
                                      "Waiting for queue refresh…") if ident else "")
            self.history.clear()
            self.revisions.clear()
        if self.detail_pending or not ident or not self.state_ready:
            return
        self.detail_pending = True
        token = (self.selection_token(), self.state_epoch)

        def done(data):
            self.detail_pending = False
            if self.state_ready and (self.selection_token(), self.state_epoch) == token:
                # The inspector and queue snapshot are independently scheduled.
                # A concurrent CLI/worker commit may fall between their reads.
                summary = next((t for t in self.data["tasks"] if t["id"] == ident), None)
                if summary is None or any(data["task"].get(k) != v for k, v in summary.items()):
                    self.refresh_committed_state()
                    return
                self.detail.setPlainText(json_text({
                    k: v for k, v in data.items() if k not in {"history", "publications"}}))
                self.history.setPlainText("\n\n".join(
                    f"{event['at']}\n{event['old'] or 'New'} → {event['new']}\n{event['reason']}"
                    for event in data["history"]))
                self.revisions.setPlainText("\n\n".join(
                    f"Revision {record['revision']} — {record['status']}\n"
                    f"Attempt: {record['attempt']}\n"
                    f"Created: {record['created']}\nCompleted: {record['completed'] or '—'}"
                    for record in data["publications"]))
            else:
                self.refresh_details()

        def failed(message):
            self.detail_pending = False
            if self.state_ready and (self.selection_token(), self.state_epoch) == token:
                self.detail.setPlainText(message)
                self.history.clear()
                self.revisions.clear()
            else:
                self.refresh_details()

        self.submit(lambda: self.service.details(ident), done, failed)

    def run_queue(self):
        if (self.worker_active or self.action_pending or self.close_requested
                or not self.state_ready):
            return
        self.read_epoch += 1
        self.worker_active = True
        self.update_controls()

        def completed(result):
            self.worker_active = False
            self.refresh_committed_state()

        def failed(message):
            self.worker_active = False
            self.refresh_committed_state()
            self.error(message)

        self.submit(self.service.queue.run, completed, failed)

    def control(self, action):
        ident = self.require_task()
        if not ident:
            return
        selection = self.selection_token()
        if action in ("restart", "cancel") and QMessageBox.question(
            self, action.title(), f"{action.title()} selected task?"
        ) != QMessageBox.StandardButton.Yes:
            return
        config = None
        if action == "rerender":
            value, ok = QInputDialog.getMultiLineText(
                self, "Rerender", "Rendering overrides (JSON); {} keeps current settings", "{}")
            if not ok:
                return
            try:
                config = json.loads(value)
                if not isinstance(config, dict):
                    raise TypeError("Expected a JSON object")
            except (ValueError, TypeError) as exc:
                self.error(exc)
                return
        self.action(lambda: self.service.queue.control(ident, action, render_config=config),
                    selection=selection)

    def move_chapter(self, offset):
        ident = self.require_task()
        if ident:
            self.action(lambda: self.service.move_chapter(ident, offset),
                        selection=self.selection_token())

    def section(self):
        return QInputDialog.getInt(self, "Section", "Section ordinal", 1, 1, 100000)

    def prepare(self):
        ident = self.require_task()
        if ident:
            self.action(lambda: self.service.queue.generation.prepare(ident),
                        selection=self.selection_token())

    def prompt(self):
        ident = self.require_task()
        if ident:
            token = self.begin_read()
            section, ok = self.section()
            if ok:
                self.submit_selected(
                    token, lambda: self.service.queue.generation.preview(ident, section),
                    lambda result: self.text_dialog("Private prompt", result["prompt"]))

    def export_request(self):
        ident = self.require_task()
        if not ident:
            return
        selection = self.selection_token()
        section, ok = self.section()
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "Export private request", "section.ana-request.json", "JSON (*.json)")
        if path:
            self.action(lambda: self.service.export_request(ident, section, Path(path)),
                        selection=selection)

    def import_response(self):
        ident = self.require_task()
        if not ident:
            return
        selection = self.selection_token()
        section, ok = QInputDialog.getInt(
            self, "Import response", "Section ordinal (0 for legacy or single section)", 0, 0)
        if not ok:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Import response", "", "Markdown (*.md *.txt)")
        if path:
            self.action(lambda: self.service.import_response(ident, Path(path), section or None),
                        lambda report: self.text_dialog("Validation", json_text(report)),
                        selection=selection)

    def review(self):
        ident = self.require_task()
        if ident:
            self.submit_selected(
                self.begin_read(), lambda: self.service.queue.generation.review_content(ident),
                lambda result: self.text_dialog("Private review", json_text(result)))

    def approve(self):
        ident = self.require_task()
        selection = self.selection_token()
        if ident and QMessageBox.question(
            self, "Approve", "Approve the reviewed content? This is not scientific validation."
        ) == QMessageBox.StandardButton.Yes:
            self.action(lambda: self.service.queue.generation.approve(ident),
                        selection=selection)

    def verify(self):
        ident = self.require_task()
        if ident:
            self.submit_selected(
                self.begin_read(), lambda: self.service.queue.verify(ident),
                lambda _: QMessageBox.information(self, "Integrity", "Artifacts verified."))

    def text_dialog(self, title, text):
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        layout = QVBoxLayout(dialog)
        view = QPlainTextEdit(text)
        view.setReadOnly(True)
        layout.addWidget(view)
        self.button(layout, "Close", dialog.accept)
        dialog.resize(850, 620)
        dialog.exec()

    def outputs(self):
        ident = self.require_task()
        if ident:
            token = self.begin_read()
            self.submit_selected(token, lambda: self.service.queue.publications(ident),
                                 lambda records: self.choose_publication(ident, records, token))

    def choose_publication(self, ident, records, token=None):
        if self.selected() != ident:
            return
        token = self.begin_read() if token is None else token
        if token != self.read_token():
            return
        published = [r for r in records if r["status"] == "published"]
        if not published:
            self.error("No published artifacts.")
            return
        labels = [f"Revision {r['revision']} — {r['attempt']}" for r in published]
        label, ok = QInputDialog.getItem(self, "Publication", "Revision", labels, len(labels)-1, False)
        if not ok:
            return
        attempt = published[labels.index(label)]["attempt"]
        self.submit_selected(token, lambda: self.service.publication_summary(ident, attempt),
                             lambda data: self.choose_artifact(ident, attempt, data))

    def choose_artifact(self, ident, attempt, summary):
        if self.selected() != ident:
            return
        token = self.read_token()
        selection = self.selection_token()
        action, ok = QInputDialog.getItem(
            self, "Publication", "Action", ["Preview", "Export copy", "Export entire revision"],
            0, False)
        if not ok or token != self.read_token():
            return
        if action == "Preview":
            PublicationPreview(self, ident, attempt, summary).exec()
            return
        if action == "Export entire revision":
            parent = QFileDialog.getExistingDirectory(self, "Choose export parent")
            if parent:
                name, ok = QInputDialog.getText(self, "Export revision", "New directory name",
                                               text=f"revision-{attempt}")
                if (ok and name and Path(name).name == name and name not in {".", ".."}
                        and token == self.read_token()):
                    self.action(lambda: self.service.export_publication(
                        ident, Path(parent) / name, attempt),
                        lambda path: QMessageBox.information(self, "Export verified", str(path)),
                        selection=selection)
            return
        name, ok = QInputDialog.getItem(
            self, "Artifact", "Verified file",
            sorted(summary["artifacts"], key=artifact_order), 0, False)
        if not ok:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export copy", name)
        if path and token == self.read_token():
            self.action(lambda: self.service.export_artifact(ident, name, Path(path), attempt),
                        selection=selection)

    def chapter_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        layout.addLayout(form)
        self.project = QLineEdit("default")
        self.course = QLineEdit("default")
        self.number = QLineEdit("1")
        self.title = QLineEdit()
        for name, field in (("Project ID", self.project), ("Course ID", self.course),
                            ("Chapter number", self.number), ("Title", self.title)):
            form.addRow(name, field)
        self.source_table = SourceTable()
        self.source_table.setHorizontalHeaderLabels(["Source path", "Pages: all or START:END"])
        self.source_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.source_table)
        layout.addWidget(QLabel("Drop local PDF / Markdown / TXT files here, or use Add sources."))
        row = QHBoxLayout()
        layout.addLayout(row)
        self.button(row, "Add sources", self.add_sources)
        self.button(row, "Remove selected", self.remove_source)
        self.button(row, "Move up", lambda: self.move_source(-1))
        self.button(row, "Move down", lambda: self.move_source(1))
        self.button(row, "Enqueue using preferences", self.enqueue)
        return page

    def add_sources(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add sources", "", "Documents (*.pdf *.md *.txt)")
        self.source_table.append_paths(paths)

    def remove_source(self):
        if self.source_table.currentRow() >= 0:
            self.source_table.removeRow(self.source_table.currentRow())

    def move_source(self, direction):
        row = self.source_table.currentRow()
        target = row + direction
        if row < 0 or not 0 <= target < self.source_table.rowCount():
            return
        for column in range(2):
            a = self.source_table.takeItem(row, column)
            b = self.source_table.takeItem(target, column)
            self.source_table.setItem(row, column, b)
            self.source_table.setItem(target, column, a)
        self.source_table.selectRow(target)

    def enqueue(self):
        try:
            sources = [(self.source_table.item(row, 0).text(),
                        self.source_table.item(row, 1).text())
                       for row in range(self.source_table.rowCount())]
            params = {"project": self.project.text().strip(), "course": self.course.text().strip(),
                      "number": int(self.number.text()), "title": self.title.text().strip()}
            pref = self.service.preferences
        except (ValueError, AttributeError) as exc:
            self.error(exc)
            return
        self.action(lambda: self.service.enqueue(sources, preferences=pref, **params),
                    lambda ident: QMessageBox.information(self, "Enqueued", ident))

    def catalog_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.button(row, "New project", self.new_project)
        self.button(row, "New course", self.new_course)
        self.button(row, "Register source", self.register_source)
        self.button(row, "Add template version", self.add_template)
        self.catalog = QPlainTextEdit()
        self.catalog.setReadOnly(True)
        layout.addWidget(self.catalog)
        return page

    def new_project(self):
        ident, ok = QInputDialog.getText(self, "Project", "Project ID")
        if ok:
            title, ok = QInputDialog.getText(self, "Project", "Title")
            if ok:
                self.action(lambda: self.service.queue.create_project(ident, title))

    def new_course(self):
        project, ok = QInputDialog.getText(self, "Course", "Existing project ID")
        if not ok:
            return
        ident, ok = QInputDialog.getText(self, "Course", "Course ID")
        if ok:
            title, ok = QInputDialog.getText(self, "Course", "Title")
            if ok:
                self.action(lambda: self.service.queue.create_course(ident, project, title))

    def register_source(self):
        path, _ = QFileDialog.getOpenFileName(self, "Register source", "", "Documents (*.pdf *.md *.txt)")
        if path:
            self.action(lambda: self.service.queue.register_source(Path(path)))

    def add_template(self):
        name, ok = QInputDialog.getText(self, "Template", "Name")
        if not ok:
            return
        version, ok = QInputDialog.getText(self, "Template", "New version")
        if ok:
            body, ok = QInputDialog.getMultiLineText(self, "Template", "Template instructions")
            if ok:
                self.action(lambda: self.service.queue.generation.add_template(name, version, body))

    def preferences(self):
        dialog = PreferencesDialog(self.pending_preferences or self.service.preferences, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        pref = dialog.result_preferences
        path = self.preferences_path

        def saved(_):
            if pref.database == self.service.preferences.database:
                self.service.preferences = pref
                self.pending_preferences = None
            else:
                self.pending_preferences = pref
                QMessageBox.information(self, "Preferences", "Restart to use the new database.")
            self.update_controls()

        self.action(lambda: save_preferences(path, pref), saved)

    def closeEvent(self, event):
        self.timer.stop()
        self.close_requested = True
        self.update_controls()
        if self.jobs or self.worker_active:
            self.status.setText("Closing when current operations finish. No new operations accepted.")
            event.ignore()
            return
        self.closing = True
        self.timer.stop()
        event.accept()


def launch(workspace: Path, preferences_path: Path | None = None) -> int:
    app = QApplication.instance() or QApplication([])
    path = (preferences_path or workspace / "runtime" / "desktop-preferences.json").resolve()
    try:
        service = DesktopService(load_preferences(path, workspace))
    except (ValueError, OSError, TypeError) as exc:
        QMessageBox.critical(None, "Workspace error", str(exc))
        return 2
    window = DesktopWindow(service, path)
    window.show()
    return app.exec()
