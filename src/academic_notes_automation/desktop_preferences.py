"""Structured Qt preferences; shared validation remains in the desktop service."""
import json

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QScrollArea,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .desktop_service import Preferences
from .render_config import ACADEMIC, settings


class PreferencesDialog(QDialog):
    def __init__(self, preferences, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Workspace preferences")
        self.resize(650, 700)
        self.result_preferences = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Defaults for new chapters. Database changes require restart."))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        layout.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        form = QFormLayout(body)
        self.fields = {}
        self.render_fields = {}

        def line(group, key, value):
            widget = QLineEdit(str(value or ""))
            group[key] = widget
            form.addRow(key.replace("_", " ").title(), widget)

        def choice(group, key, value, options):
            widget = QComboBox()
            for option in options:
                widget.addItem(option or "Bundled Chromium", option)
            widget.setCurrentIndex(widget.findData(value))
            group[key] = widget
            form.addRow(key.replace("_", " ").title(), widget)

        for key in ("database", "output", "template", "version"):
            line(self.fields, key, getattr(preferences, key))
        choice(self.fields, "provider", preferences.provider, ("manual", "mock"))
        choice(self.fields, "channel", preferences.channel, ("chrome", "msedge", None))
        render = ACADEMIC | preferences.render
        choice(self.render_fields, "preset", preferences.render.get("preset", "legacy"),
               ("academic", "legacy"))
        for key, options in (("theme", ("light", "sepia", "dark")),
                             ("format", ("both", "png", "pdf")),
                             ("font", ("system", "serif")),
                             ("segmentation", ("semantic", "section"))):
            choice(self.render_fields, key, render[key], options)
        for key, low, high in (("width", 320, 4000), ("height", 320, 6000),
                               ("padding", 0, 1000)):
            widget = QSpinBox()
            widget.setRange(low, high)
            widget.setValue(render[key])
            self.render_fields[key] = widget
            form.addRow(key.title(), widget)
        for key, low, high in (("font_size", 12, 32), ("code_size", 10, 28),
                               ("line_height", 1.2, 2.4), ("math_scale", .75, 1.5)):
            widget = QDoubleSpinBox()
            widget.setRange(low, high)
            widget.setDecimals(2)
            widget.setSingleStep(.05)
            widget.setValue(render[key])
            self.render_fields[key] = widget
            form.addRow(key.replace("_", " ").title(), widget)
        for key in ("background", "asset_root"):
            line(self.render_fields, key, render[key])
        self.prompt = QPlainTextEdit(json.dumps(preferences.prompt, ensure_ascii=False, indent=2))
        self.prompt.setMinimumHeight(190)
        form.addRow("Advanced prompt settings (JSON)", self.prompt)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def values(fields):
        return {key: (widget.currentData() if isinstance(widget, QComboBox)
                      else widget.text() if isinstance(widget, QLineEdit) else widget.value())
                for key, widget in fields.items()}

    def accept(self):
        try:
            data = self.values(self.fields)
            render = self.values(self.render_fields)
            render["asset_root"] = render["asset_root"] or None
            if render["preset"] == "legacy":
                render = {key: render[key] for key in ("width", "height", "padding")}
            data.update(render=settings(render), prompt=json.loads(self.prompt.toPlainText()))
            self.result_preferences = Preferences.validated(data)
        except (ValueError, TypeError, OSError) as exc:
            self.error.setText(str(exc))
            return
        super().accept()
