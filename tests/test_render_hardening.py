"""Focused regressions for scientific layout, offline resources and recovery."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
import pytest
from playwright.sync_api import sync_playwright
from test_advanced_render import chrome, enqueue, manifest_for, render, supply
from test_queue import make_png, run_child

from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_artifacts import (
    ArtifactError,
    verify_publication,
)
from academic_notes_automation.render_config import RenderError


def inspect_html(path, expression):
    """Inspect exported DOM with a real, network-isolated Chromium context."""
    with sync_playwright() as playwright:
        options = {"channel": chrome()} if chrome() else {}
        browser = playwright.chromium.launch(**options)
        try:
            page = browser.new_page(offline=True)
            page.route("**/*", lambda route: route.abort())
            page.set_content(path.read_text(encoding="utf-8"))
            page.evaluate("document.fonts.ready")
            return page.evaluate(expression)
        finally:
            browser.close()


def test_split_nested_inline_formatting_and_code(tmp_path):
    prose = " ".join(f"emphasis_marker_{i:03d}" for i in range(70))
    literal = "\n".join(f"literal_marker_{i:03d}" for i in range(45))
    md = "**" + prose + "**\n\n~~~python\ntext = '''\n" + literal + "\n'''\n~~~\n"
    stage, config, names, layout = render(tmp_path, md, width=480, height=360)
    assert layout["coverage"] == "verified"
    actual = inspect_html(stage / "notes.html", """() => ({
        prose: [...document.querySelectorAll('.inner > p')].map(p => ({
            text: p.textContent,
            strong: [...p.querySelectorAll('strong')].map(n => n.textContent).join('')
        })),
        code: [...document.querySelectorAll('.inner > pre')].map(p => ({
            text: p.textContent, code: p.querySelector('code')?.textContent,
            styled: [...p.querySelectorAll('.s1,.s2')].map(n=>n.textContent).join('')
        }))
    })""")
    assert len(actual["prose"]) > 1 and len(actual["code"]) > 1
    assert "".join(p["text"] for p in actual["prose"]) == prose
    assert all(p["text"] == p["strong"] for p in actual["prose"])
    assert all(p["text"] == p["code"] for p in actual["code"])
    assert all(f"literal_marker_{i:03d}" in "".join(
        p["styled"] for p in actual["code"]) for i in range(45))
    verify_publication(stage, manifest_for(stage, config, names, layout), "a"*32, "b"*32)


def test_math_must_not_overlap_neighboring_table_cell(tmp_path):
    # A formula fits the page but not its narrow first column.
    md = "| Formula | Neighbor | Result |\n| --- | --- | --- |\n"
    md += r"| $\frac{" + "+".join(f"x_{{{i}}}" for i in range(25)) + "}{n}$ | NEXT_CELL | 42 |\n"
    with pytest.raises(RenderError, match="LAYOUT_(CELL_OVERFLOW|UNSPLITTABLE|ELEMENT_OVERFLOW)"):
        render(tmp_path, md, width=1100, height=1350)


def test_cli_cell_overflow_rerender_preserves_markdown(tmp_path):
    database = tmp_path / "cli.sqlite3"
    source = tmp_path / "source.txt"
    source.write_text("Synthetic mathematical source.", encoding="utf-8")
    answer = tmp_path / "answer.md"
    md = "| Formula | Neighbor | Result |\n| --- | --- | --- |\n"
    md += r"| $\frac{" + "+".join(f"x_{{{i}}}" for i in range(25)) + "}{n}$ | NEXT_CELL | 42 |\n"
    answer.write_text(md, encoding="utf-8")

    def cli(*args, code=0):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONUTF8"] = "1"
        result = subprocess.run(
            [sys.executable, "-m", "academic_notes_automation.cli", "queue",
             "--database", str(database), *map(str, args)],
            env=env, capture_output=True, encoding="utf-8", timeout=120, check=False,
        )
        assert result.returncode == code, result.stderr
        return json.loads(result.stdout)

    channel = ["--channel", chrome()] if chrome() else []
    ident = cli("add", source, "--provider", "manual", "--preset", "academic",
                "--output", tmp_path / "out", *channel)["id"]
    assert cli("run") == [{"id": ident, "status": "Awaiting User"}]
    cli("supply", ident, answer)
    assert cli("run", code=1) == [{"id": ident, "status": "Failed"}]
    q = Queue(database)
    failed = q.get(ident)
    assert "LAYOUT_CELL_OVERFLOW" in failed["error"]
    assert failed["output_dir"] is None
    assert failed["markdown_hash"]
    cli("rerender", ident, "--width", 2400)
    assert cli("run") == [{"id": ident, "status": "Completed"}]
    assert cli("verify", ident) == {"verified": True}
    assert q.get(ident)["markdown_hash"] == failed["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1
    assert cli("run") == []


def test_offline_export_inert_links_and_local_figure(tmp_path):
    assets = tmp_path / "assets"
    assets.mkdir()
    make_png(assets / "diagram.png", 180, 90)
    md = (
        "# Synthetic security fixture\n\n"
        "[External link](https://example.invalid/a) "
        "[File link](file:///C:/not-a-real-file.txt) "
        "[Script link](javascript:alert%281%29)\n\n"
        '<img src="https://example.invalid/pixel" onerror="alert(1)">\n\n'
        '<script>globalThis.fixtureExecuted = true</script>\n\n'
        "![Local figure](diagram.png)\n\nFigure 1 — Synthetic image.\n\n"
        r"Math $\frac{1}{n}\sum_i x_i$."
    )
    stage, config, names, layout = render(
        tmp_path, md, width=1100, height=1350, asset_root=str(assets))
    actual = inspect_html(stage / "notes.html", """() => ({
        scripts: document.scripts.length,
        active: document.querySelectorAll('a[href],iframe,object,embed,[onerror]').length,
        images: [...document.images].map(i=>({src:i.getAttribute('src'),width:i.naturalWidth})),
        executed: globalThis.fixtureExecuted === true,
        csp: document.querySelector('meta[http-equiv="Content-Security-Policy"]').content,
        text: document.querySelector('#pages').textContent
    })""")
    assert actual["scripts"] == actual["active"] == 0
    assert not actual["executed"]
    assert len(actual["images"]) == 1
    assert actual["images"][0]["src"].startswith("data:image/png;base64,")
    assert actual["images"][0]["width"] == 180
    assert "default-src 'none'" in actual["csp"]
    assert "External link" in actual["text"] and "<script>" in actual["text"]
    assert layout["images"][0]["sha256"] == file_hash(assets / "diagram.png")
    verify_publication(stage, manifest_for(stage, config, names, layout), "a"*32, "b"*32)


def test_mixed_direction_scientific_fragments(tmp_path):
    sentences = [
        f"نمونه {i:03d}: مقدار ۱۲٫۵ و 0.125 (n = 32)، "
        f"با شناسه `model.fit(X, y)` و $x_i$؛ English marker {i:03d}."
        for i in range(35)
    ]
    md = "# تحلیل عددی — Numerical Analysis\n\n" + " ".join(sentences)
    stage, config, names, layout = render(tmp_path, md, width=640, height=480)
    result = inspect_html(stage / "notes.html", """() => ({
        text: [...document.querySelectorAll('.inner > p')].map(p=>p.textContent).join(''),
        markers: [...document.querySelectorAll('.ana-math')].map(n=>n.dataset.atom),
        code: [...document.querySelectorAll('p code')].map(n=>({
            text:n.textContent, direction:getComputedStyle(n).direction,
            bidi:getComputedStyle(n).unicodeBidi
        }))
    })""")
    assert result["markers"] == [str(i) for i in range(1, 36)]
    assert len(result["code"]) == 35
    assert all(c == {"text": "model.fit(X, y)", "direction": "ltr", "bidi": "isolate"}
               for c in result["code"])
    for i in range(35):
        assert result["text"].count(f"نمونه {i:03d}:") == 1
        assert result["text"].count(f"English marker {i:03d}.") == 1
    assert result["text"].count("۱۲٫۵ و 0.125 (n = 32)،") == 35
    assert (stage / "notes.md").read_text(encoding="utf-8") == md
    verify_publication(stage, manifest_for(stage, config, names, layout), "a"*32, "b"*32)
    with pymupdf.open(stage / "notes.pdf") as pdf:
        assert len(pdf) == len(layout["pages"])
        assert all(p.get_text().strip() for p in pdf)


def test_prepared_corruption_preserves_previous_revision(tmp_path):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True)
    supply(q, ident, "### Synthetic model\n\nA model with $x^2$.", versioned=True)
    assert q.run() == [ident] and q.verify(ident)
    original = q.get(ident)
    previous = Path(original["output_dir"])
    before = json.loads(original["artifacts"])
    q.control(ident, "rerender", render_config={"theme": "dark"})
    child = """
import os,sys
from pathlib import Path
from academic_notes_automation.queue import Queue
q=Queue(Path(sys.argv[1]))
q._finish_publication=lambda *args: os._exit(37)
q.run()
"""
    assert run_child(child, str(q.database), timeout=120).returncode == 37
    reopened = Queue(q.database)
    prepared = next(p for p in reopened.publications(ident) if p["status"] == "prepared")
    stage = Path(prepared["root"]) / (".partial-" + ident + "-" + prepared["attempt"])
    (stage / "notes.pdf").write_bytes(b"synthetic corrupted PDF")
    assert reopened.run() == [ident]
    assert reopened.get(ident)["status"] == "Failed"
    assert reopened.verify(ident)
    assert all(file_hash(previous / n) == h for n, h in before.items())
    assert reopened.get(ident)["markdown_hash"] == original["markdown_hash"]
    reopened.control(ident, "retry")
    assert reopened.run() == [ident] and reopened.verify(ident)
    assert reopened.get(ident)["output_dir"] != str(previous)
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    assert reopened.run() == []
    with pytest.raises(ArtifactError):
        verify_publication(stage, json.loads(prepared["hashes"]), ident, prepared["attempt"])
