"""Real multi-chapter integration contract, also exercised on the installed wheel."""
from pathlib import Path

from accept_installed_m6 import exercise


def test_multichapter_cli_desktop_recovery(tmp_path):
    chrome = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    metrics = exercise(tmp_path / "acceptance", channel="chrome" if chrome.exists() else None)
    assert metrics["chapters"] == 4
    assert metrics["published_revisions"] == 5
    assert metrics["extra_generation_on_recovery"] == 0
