"""M4 acceptance beyond isolated renderer fixtures."""
import json
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Locator
from test_advanced_render import enqueue, render, supply
from test_queue import run_child
from test_render_hardening import inspect_html

from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.render_config import RenderError, settings
from academic_notes_automation.render_markup import structured


def test_zero_based_ordered_list_across_default_pages(tmp_path):
    items = [f"{i}. Iteration ZERO_{i:03d} — synthetic gradient update." for i in range(90)]
    md = "# Zero-based optimization\n\n" + "\n".join(items)
    stage, _, _, layout = render(tmp_path, md, width=1100, height=1350)
    lists = inspect_html(stage / "notes.html", """() =>
        [...document.querySelectorAll('.inner > ol')].map(el => ({
            start: el.start, items: [...el.children].map(li=>li.textContent.trim())
        }))""")
    assert len(lists) > 1
    offset = 0
    for part in lists:
        assert part["start"] == offset
        for item in part["items"]:
            assert f"ZERO_{offset:03d}" in item
            offset += 1
    assert offset == 90
    assert layout["coverage"] == "verified"


def test_continuation_keeps_original_paragraph_direction(tmp_path):
    english = " ".join(f"English scientific statement {i:03d} (n = 32)." for i in range(140))
    md = "تحلیل عددی: " + english
    stage, _, _, layout = render(tmp_path, md, width=1100, height=1350)
    parts = inspect_html(stage / "notes.html", """() =>
        [...document.querySelectorAll('.inner > p')].map(el => ({
            text: el.textContent, direction: getComputedStyle(el).direction
        }))""")
    assert len(parts) > 1
    assert "".join(p["text"] for p in parts) == md
    assert {p["direction"] for p in parts} == {"rtl"}
    assert layout["coverage"] == "verified"


def test_heading_chain_with_oversized_paragraph(tmp_path):
    md = "# Chapter\n\n## Section\n\n### Topic\n\n" + "Scientific text. " * 1200
    _, _, _, layout = render(tmp_path, md, width=1100, height=1350)
    first = layout["pages"][0]["blocks"]
    assert [entry["block"] for entry in first] == [1, 2, 3, 4]
    assert not any(w["code"] == "HEADING_ORPHAN" for w in layout["warnings"])


@pytest.mark.parametrize("target", ["invalid%00.png", "invalid%0A.png", "invalid%FF.png",
                                    "http://%5Bbroken/a.png", "NUL.png"])
def test_malformed_asset_url_is_actionable(tmp_path, target):
    root = tmp_path / "assets"
    root.mkdir()
    with pytest.raises(RenderError):
        structured(f"![Synthetic]({target})", settings({
            "preset": "academic", "asset_root": str(root),
        }))


def test_actual_render_context_is_offline(tmp_path, monkeypatch):
    observed = {}
    requests = []
    original = Browser.new_page

    def observe(browser, **kwargs):
        page = original(browser, **kwargs)
        observed.update(online=page.evaluate("navigator.onLine"),
                        service_workers=kwargs.get("service_workers"))
        page.on("request", lambda request: requests.append(request.url))
        # A fetch attempt inside the actual render context must fail even
        # before the production route handler is installed. No external host.
        observed["fetch_blocked"] = page.evaluate("""
            async () => {
                try { await fetch('http://127.0.0.1:9/ana-offline-probe'); return false; }
                catch (_) { return true; }
            }
        """)
        requests.clear()
        return page

    monkeypatch.setattr(Browser, "new_page", observe)
    md = ('# Offline scientific fixture\n\n'
          '<iframe src="http://127.0.0.1:9/unsafe"></iframe>\n\n'
          '[inert](http://127.0.0.1:9/link) and $x^2$.')
    stage, _, _, layout = render(tmp_path, md, width=1100, height=1350)
    assert observed == {"online": False, "service_workers": "block", "fetch_blocked": True}
    assert not [url for url in requests if url.startswith(("http:", "https:", "file:"))]
    assert layout["math_count"] == 1
    html = (stage / "notes.html").read_text(encoding="utf-8")
    assert "&lt;iframe" in html and "<iframe" not in html


def test_browser_failure_during_capture_preserves_history(tmp_path, monkeypatch):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True, config={
        "preset": "academic", "width": 1100, "height": 1350,
    })
    md = "### Synthetic model\n\n" + "\n\n".join(
        f"Scientific paragraph {i:03d}: " + "gradient update $x_i$ and convergence. " * 6
        for i in range(24))
    supply(q, ident, md, versioned=True)
    assert q.run() == [ident] and q.verify(ident)
    before = q.get(ident)
    folder = Path(before["output_dir"])
    hashes = json.loads(before["artifacts"])
    assert len([n for n in hashes if n.endswith(".png")]) > 1
    q.control(ident, "rerender", render_config={"theme": "dark"})
    original = Locator.screenshot
    captures = []

    def interrupt(locator, **kwargs):
        result = original(locator, **kwargs)
        captures.append(kwargs["path"])
        if len(captures) == 1:
            locator.page.context.browser.close()
        return result

    monkeypatch.setattr(Locator, "screenshot", interrupt)
    assert q.run() == [ident]
    assert len(captures) == 1
    assert q.get(ident)["status"] == "Failed"
    assert q.verify(ident)
    assert q.get(ident)["markdown_hash"] == before["markdown_hash"]
    assert all(file_hash(folder / n) == h for n, h in hashes.items())
    assert [r["status"] for r in q.publications(ident)] == ["published", "abandoned"]
    monkeypatch.setattr(Locator, "screenshot", original)
    q.control(ident, "retry")
    assert q.run() == [ident] and q.verify(ident)
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1
    assert q.run() == []


def test_process_exit_after_first_png_preserves_cache(tmp_path):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True, config={
        "preset": "academic", "width": 1100, "height": 1350,
    })
    supply(q, ident, "### Synthetic model\n\n" + "Gradient update $x_i$. " * 250,
           versioned=True)
    child = """
import os,sys
from pathlib import Path
from playwright.sync_api import Locator
from academic_notes_automation.queue import Queue
original=Locator.screenshot
def interrupt(locator,**kwargs):
    original(locator,**kwargs)
    locator.page.context.browser.close()
    os._exit(37)
Locator.screenshot=interrupt
Queue(Path(sys.argv[1])).run()
"""
    result = run_child(child, str(q.database), timeout=120)
    assert result.returncode == 37, result.stderr
    reopened = Queue(q.database)
    interrupted = reopened.get(ident)
    assert interrupted["status"] == "Rendering" and interrupted["markdown_hash"]
    record = reopened.publications(ident)[0]
    stage = Path(record["root"]) / (".partial-" + ident + "-" + record["attempt"])
    assert len(list(stage.glob("*.png"))) == 1
    assert not (stage / "manifest.json").exists()
    assert reopened.run() == [ident] and reopened.verify(ident)
    assert reopened.get(ident)["markdown_hash"] == interrupted["markdown_hash"]
    assert [r["status"] for r in reopened.publications(ident)] == ["abandoned", "published"]
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    assert reopened.run() == []
