"""Refresh races at the Qt/SQLite boundary."""
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")

from accept_desktop_refresh import exercise


def test_refresh_during_mutation(tmp_path):
    exercise(tmp_path / "refresh")
