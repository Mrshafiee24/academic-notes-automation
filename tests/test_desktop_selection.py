"""Real publication-backed regression for asynchronous chapter selection."""
import os
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from accept_desktop_selection import exercise


def test_selection_scoped_dialogs(tmp_path):
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    exercise(tmp_path / "selection", channel="chrome" if chrome.exists() else None)
