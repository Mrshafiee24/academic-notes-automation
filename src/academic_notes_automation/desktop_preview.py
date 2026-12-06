"""Verified local artifact browser. HTML is shown as inert source, never executed."""
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
)


def artifact_order(name):
    return (0, int(Path(name).stem)) if name.endswith(".png") and Path(name).stem.isdigit() else (1, name)


class PublicationPreview(QDialog):
    def __init__(self, window, ident, attempt, summary):
        super().__init__(window)
        self.window = window
        self.ident = ident
        self.attempt = attempt
        self.busy = False
        self.closed = False
        self.original_pixmap = QPixmap()
        self.setWindowTitle("Verified publication preview")
        self.resize(950, 690)
        layout = QVBoxLayout(self)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.artifact = QComboBox()
        self.artifact.addItems(sorted(summary["artifacts"], key=artifact_order))
        row.addWidget(self.artifact, 1)
        self.page = QSpinBox()
        self.page.setRange(1, summary["pages"])
        row.addWidget(QLabel("PDF page"))
        row.addWidget(self.page)
        self.previous = QPushButton("Previous")
        self.next = QPushButton("Next")
        row.addWidget(self.previous)
        row.addWidget(self.next)
        self.status = QLabel("Loading verified artifact…")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.stack = QStackedWidget()
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        option = self.text.document().defaultTextOption()
        option.setTextDirection(Qt.LayoutDirection.LeftToRight)
        self.text.document().setDefaultTextOption(option)
        self.stack.addWidget(self.text)
        self.image = QLabel()
        self.image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.scroll = QScrollArea()
        self.scroll.setWidget(self.image)
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
        self.scroll.viewport().installEventFilter(self)
        self.stack.addWidget(self.scroll)
        layout.addWidget(self.stack, 1)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        layout.addWidget(close)
        self.artifact.currentIndexChanged.connect(self.load)
        self.page.valueChanged.connect(self.load)
        self.previous.clicked.connect(lambda: self.move(-1))
        self.next.clicked.connect(lambda: self.move(1))
        self.finished.connect(self.mark_closed)
        self.load()

    def mark_closed(self, _):
        self.closed = True

    def controls(self):
        name = self.artifact.currentText()
        pdf = name == "notes.pdf"
        self.artifact.setEnabled(not self.busy)
        self.page.setEnabled(pdf and not self.busy)
        index = self.page.value() - 1 if pdf else self.artifact.currentIndex()
        maximum = self.page.maximum() if pdf else self.artifact.count()
        self.previous.setEnabled(not self.busy and index > 0)
        self.next.setEnabled(not self.busy and index + 1 < maximum)

    def move(self, offset):
        if self.artifact.currentText() == "notes.pdf":
            self.page.setValue(self.page.value() + offset)
        else:
            self.artifact.setCurrentIndex(self.artifact.currentIndex() + offset)

    def fit_image(self):
        if self.original_pixmap.isNull():
            return
        width = max(1, self.scroll.viewport().width() - 4)
        pixmap = self.original_pixmap
        if pixmap.width() > width:
            pixmap = pixmap.scaledToWidth(width, Qt.TransformationMode.SmoothTransformation)
        self.image.setPixmap(pixmap)
        self.image.setMinimumSize(0, pixmap.height())

    def eventFilter(self, watched, event):
        if watched == self.scroll.viewport() and event.type() == QEvent.Type.Resize:
            self.fit_image()
        return super().eventFilter(watched, event)

    def load(self, _=None):
        if self.closed or self.busy:
            return
        name, page = self.artifact.currentText(), self.page.value()
        self.busy = True
        self.text.clear()
        self.image.clear()
        self.image.setMinimumSize(0, 0)
        self.original_pixmap = QPixmap()
        self.status.setText("Verifying publication and reading artifact…")
        self.controls()

        def failed(message):
            if not self.closed:
                self.busy = False
                self.status.setText(str(message))
                self.controls()

        def done(result):
            if self.closed:
                return
            kind, data = result
            self.busy = False
            if kind == "text":
                self.text.setPlainText(data.decode("utf-8"))
                self.stack.setCurrentIndex(0)
            else:
                pixmap = QPixmap()
                if not pixmap.loadFromData(data):
                    failed("Image preview failed")
                    return
                self.original_pixmap = pixmap
                self.stack.setCurrentIndex(1)
                self.fit_image()
                self.scroll.verticalScrollBar().setValue(0)
            self.status.setText("Verified — " + name + (f" / page {page}" if name == "notes.pdf" else ""))
            self.controls()

        self.window.submit(lambda: self.window.service.preview(
            self.ident, name, attempt=self.attempt, page=page), done, failed)
