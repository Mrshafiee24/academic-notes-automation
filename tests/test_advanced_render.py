"""M4 offline renderer, geometric pagination, publication and recovery."""
import json
from pathlib import Path

import pymupdf
import pytest
from test_queue import make_png, make_text, run_child

from academic_notes_automation import queue as queue_module
from academic_notes_automation.advanced_render import render_advanced
from academic_notes_automation.documents import chapter_from_paths, file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_artifacts import (
    ArtifactError,
    digest_artifacts,
    validate_png,
    verify_publication,
    write_durable,
)
from academic_notes_automation.render_config import RenderError, settings
from academic_notes_automation.render_markup import structured

SAMPLE = r"""# رگرسیون خطی — Linear Regression

در این فصل، مدل Linear Regression را با بردار ویژگی $x\in\mathbb{R}^d$ و پارامترهای $w,b$ بررسی می‌کنیم. عبارت `model.fit(X, y)` یک شناسه انگلیسی است.

**Definition.** A linear model maps inputs to a real-valued prediction.

$$
\begin{aligned}
\hat y &= w^Tx+b\\
J(w)&=\frac{1}{n}\sum_{i=1}^n(y_i-\hat y_i)^2\\
\nabla J(w)&=\frac{2}{n}X^T(Xw-y)
\end{aligned}
$$

## مثال ماتریسی

\[
A=\begin{bmatrix}1&2\\3&4\end{bmatrix},\quad
\lambda=\frac{5+\sqrt{33}}{2}
\]

| Method | توضیح | Loss |
| --- | --- | --- |
| MSE | خطای میانگین مربعات | $J(w)$ |
| MAE | خطای قدر مطلق | $\lvert e\rvert$ |

## Algorithm

1. مقداردهی اولیه پارامترها
   - Initialize weights.
   - Choose a learning rate.
2. محاسبه Gradient و به‌روزرسانی.

~~~python
def step(w, grad, lr):
    return w - lr * grad
~~~

## نکته امتحانی

شرط مشتق‌پذیری و نقش Learning Rate را توضیح دهید. نسبت $\alpha / n$ و نماد \(x_i\) را مقایسه کنید.
"""


def chrome():
    path = Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe")
    return "chrome" if path.exists() else None


def render(root, markdown, **overrides):
    stage = root / "stage"
    stage.mkdir()
    config = settings({"preset": "academic", "width": 640, "height": 480} | overrides)
    write_durable(stage / "notes.md", markdown)
    names, layout = render_advanced(markdown, stage, config, chrome())
    return stage, config, names, layout


def manifest_for(stage, config, names, layout):
    data = {"task_id": "a" * 32, "attempt_id": "b" * 32, "status": "completed",
            "render_config": config, "artifacts": digest_artifacts(stage, names), "layout": layout}
    write_durable(stage / "manifest.json", json.dumps(data))
    return digest_artifacts(stage, (*names, "manifest.json"))


def enqueue(q, root, *, number=1, config=None, versioned=False):
    source = make_text(root / f"source-{number}.txt", "Synthetic academic source.")
    chapter = chapter_from_paths([source], number=number, title=f"Chapter {number}")
    return q.add(chapter, root / "out", provider="manual", channel=chrome(),
                 template="academic" if versioned else None,
                 render_config=config or {"preset": "academic", "width": 640, "height": 480})


def supply(q, ident, markdown, versioned=False):
    q.run()
    assert q.get(ident)["status"] == "Awaiting User"
    if versioned:
        marker = q.generation.preview(ident, 1)["completion_marker"]
        assert not any(i["severity"] == "error" for i in q.supply(
            ident, markdown + "\n\n" + marker))
    else:
        q.supply(ident, markdown)


@pytest.mark.parametrize("override", [
    {"width": 100}, {"height": True}, {"padding": 500}, {"font_size": 0},
    {"line_height": float("nan")}, {"theme": "url(https://example.com)"},
    {"background": "red;display:none"}, {"format": "svg"}, {"render_version": 2},
    {"asset_root": "relative"}, {"selected_pages": [1, 1]},
    {"format": "pdf", "selected_pages": [1]}, {"segmentation": "unknown"},
])
def test_invalid_settings(override):
    with pytest.raises(RenderError):
        settings({"preset": "academic"} | override)


def test_preset_and_markup():
    config = settings({"preset": "academic"})
    assert (config["width"], config["height"], config["padding"]) == (1100, 1350, 24)
    assert config["format"] == "both"
    md = r"Math $x^2$ and \(y\). Literal \$5. " + "\n\n" + SAMPLE
    body, images = structured(md, config)
    assert 'data-mode="inline"' in body and 'data-mode="display"' in body
    assert "Literal $5" in body
    assert 'class="k"' in body  # Pygments keyword
    assert "<table>" in body and "<ol>" in body
    assert images == []
    raw, _ = structured('<script>alert(1)</script>\n\n[link](https://example.com)', config)
    assert "<script>" not in raw and 'href="https:' not in raw
    assert "&lt;script&gt;" in raw


@pytest.mark.parametrize("markdown", ["Missing $x", r"Unexpected \)", "$$\nx", "$$\n$$"])
def test_unclosed_math(markdown):
    with pytest.raises(RenderError):
        structured(markdown, settings({"preset": "academic"}))


@pytest.mark.parametrize("url", [
    "../private.png", "%2e%2e/private.png", "https://example.com/a.png",
    "file:///C:/test.png", "/a.png", "data:image/png;base64,abc", "nested%5ca.png",
])
def test_image_traversal(tmp_path, url):
    root = tmp_path / "assets"
    root.mkdir()
    with pytest.raises(RenderError):
        structured(f"![image]({url})", settings({"preset": "academic", "asset_root": str(root)}))


def test_real_bilingual_math_image_pdf(tmp_path):
    root = tmp_path / "assets"
    root.mkdir()
    make_png(root / "figure.png", 240, 100)
    md = SAMPLE + "\n\n![Synthetic diagram](figure.png)\n\nFigure 1 — Synthetic diagram."
    stage, config, names, layout = render(tmp_path, md, asset_root=str(root))
    assert len(layout["pages"]) >= 2
    assert layout["math_count"] >= 8
    assert layout["images"][0]["sha256"] == file_hash(root / "figure.png")
    assert layout["coverage"] == "verified"
    assert layout["fonts_sample"]
    assert any(font["bundled"] for font in layout["fonts_sample"])
    html = (stage / "notes.html").read_text(encoding="utf-8")
    assert '<math' in html and 'class="katex"' in html
    assert "<figure" in html and "<figcaption" in html
    assert "<script" not in html and "data:image/png;base64," in html
    assert "dir=\"auto\"" in html
    expected = manifest_for(stage, config, names, layout)
    verify_publication(stage, expected, "a" * 32, "b" * 32)
    with pymupdf.open(stage / "notes.pdf") as pdf:
        assert len(pdf) == len(layout["pages"])
        text = "\n".join(p.get_text() for p in pdf)
        assert "Linear Regression" in text and "Synthetic diagram" in text
        for p in pdf:
            assert p.get_pixmap().width == 480
            assert p.get_text().strip() or p.get_images()
    for entry in layout["pages"]:
        assert validate_png(stage / f'{entry["number"]}.png') == (640, 480)
        assert entry["used_height"] <= 432
    # Integrity detects corruption even when the file is a valid PNG.
    make_png(stage / "1.png", 640, 480)
    with pytest.raises(ArtifactError):
        verify_publication(stage, expected, "a" * 32, "b" * 32)


def test_forced_semantic_splits(tmp_path):
    paragraph = " ".join(f"paragraph_word_{i} **bold** $x_i$." for i in range(120))
    table = "| Name | Value |\n| --- | --- |\n" + "\n".join(
        f"| row_{i} | Data {i} |" for i in range(45))
    code = "~~~python\n" + "\n".join(f"variable_{i} = {i}" for i in range(55)) + "\n~~~"
    items = "\n".join(f"{i+1}. List item {i} with data." for i in range(45))
    md = "# Large chapter\n\n" + paragraph + "\n\n## Table\n\n" + table + \
        "\n\n## Code\n\n" + code + "\n\n## List\n\n" + items
    stage, config, names, layout = render(tmp_path, md, format="png")
    warnings = {w.get("element") for w in layout["warnings"] if w["code"] == "FORCED_SPLIT"}
    assert {"P", "TABLE", "PRE", "OL"} <= warnings
    assert not any(w["code"] == "HEADING_ORPHAN" for w in layout["warnings"])
    html = (stage / "notes.html").read_text(encoding="utf-8")
    for marker in ("paragraph_word_119", "row_44", "variable_54", "List item 44"):
        assert html.count(marker) == 1
    assert layout["coverage"] == "verified"
    verify_publication(stage, manifest_for(stage, config, names, layout), "a" * 32, "b" * 32)


def test_section_segmentation_pdf_only(tmp_path):
    stage, config, names, layout = render(
        tmp_path, "# First\n\nText.\n\n## Second\n\nSecond text.", segmentation="section",
        format="pdf", theme="sepia")
    assert len(layout["pages"]) == 2
    assert "notes.pdf" in names and not (stage / "1.png").exists()
    verify_publication(stage, manifest_for(stage, config, names, layout), "a" * 32, "b" * 32)


@pytest.mark.parametrize("markdown,code", [
    (r"Invalid $\unknowncommand{x}$", "MATH_INVALID"),
    ("$$\n" + "x+" * 300 + "x\n$$", "LAYOUT_UNSPLITTABLE"),
])
def test_real_render_errors(tmp_path, markdown, code):
    with pytest.raises(RenderError, match=code):
        render(tmp_path, markdown, format="png")


def test_corrupt_image(tmp_path):
    root = tmp_path / "assets"
    root.mkdir()
    (root / "broken.png").write_bytes(b"\x89PNG\r\n\x1a\nnot a real image")
    with pytest.raises(RenderError, match="IMAGE_DECODE"):
        render(tmp_path, "![Broken](broken.png)", asset_root=str(root))


def test_real_browser_launch_error(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    write_durable(stage / "notes.md", "Example")
    with pytest.raises(RenderError, match="Browser launch failed"):
        render_advanced("Example", stage, settings({"preset": "academic"}), "not-a-browser")


def test_selective_rerender_m3_preserves_generation(tmp_path, monkeypatch):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True)
    body = "### Definition\n\n" + "A synthetic explanation with $x^2$. " * 120
    supply(q, ident, body, versioned=True)
    q.run()
    assert q.get(ident)["status"] == "Completed" and q.verify(ident)
    original = q.get(ident)
    folder = Path(original["output_dir"])
    before = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert len(before["layout"]["pages"]) > 1
    run_id = q.generation.state(ident)["id"]

    def no_generate(*_args):
        pytest.fail("Rerender must not call generation")

    monkeypatch.setattr(q.generation, "generate", no_generate)
    q.control(ident, "rerender", render_config={"selected_pages": [2]})
    q.run()
    assert q.get(ident)["status"] == "Completed" and q.verify(ident)
    after = q.get(ident)
    assert after["markdown_hash"] == original["markdown_hash"]
    assert q.generation.state(ident)["id"] == run_id
    new_folder = Path(after["output_dir"])
    new = json.loads((new_folder / "manifest.json").read_text(encoding="utf-8"))
    assert new["layout"]["selection"]["pages"] == [2]
    assert new["layout"]["selection"]["source_attempt"] == before["attempt_id"]
    assert new["artifacts"]["1.png"] == before["artifacts"]["1.png"]
    assert new["artifacts"]["notes.pdf"] == before["artifacts"]["notes.pdf"]
    assert file_hash(folder / "manifest.json") == json.loads(original["artifacts"])["manifest.json"]
    # A changed layout cannot reuse prior pages.
    q.control(ident, "rerender", render_config={"selected_pages": [1], "width": 800})
    q.run()
    assert q.get(ident)["status"] == "Failed"
    assert "unchanged layout" in q.get(ident)["error"]
    assert q.verify(ident)
    q.control(ident, "rerender", render_config={"width": 800, "theme": "dark"})
    q.run()
    assert q.verify(ident)
    assert q.get(ident)["markdown_hash"] == original["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1


@pytest.mark.parametrize("phase", ["staging", "prepared", "renamed"])
def test_m4_crash_recovery(tmp_path, phase):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path)
    supply(q, ident, SAMPLE)
    code = """
import os,sys
from pathlib import Path
from academic_notes_automation import queue
q=queue.Queue(Path(sys.argv[1]))
phase=sys.argv[2]
if phase == 'staging':
    original=queue.render_advanced
    def crash(*args,**kwargs):
        original(*args,**kwargs)
        os._exit(37)
    queue.render_advanced=crash
elif phase == 'prepared':
    q._finish_publication=lambda *args: os._exit(37)
else:
    move=q._move
    def crash(db,ident,target,reason,expected=None):
        move(db,ident,target,reason,expected)
        if target=='Completed': os._exit(37)
    q._move=crash
q.run()
"""
    result = run_child(code, str(q.database), phase, timeout=120)
    assert result.returncode == 37, result.stderr
    reopened = Queue(q.database)
    old = reopened.get(ident)
    assert old["status"] == ("Rendering" if phase == "staging" else "Exporting")
    assert old["markdown_hash"]
    assert reopened.run() == [ident]
    assert reopened.verify(ident)
    assert reopened.get(ident)["markdown_hash"] == old["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    pubs = reopened.publications(ident)
    assert [p["status"] for p in pubs] == (
        ["abandoned", "published"] if phase == "staging" else ["published"])
    assert reopened.run() == []


@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_m4_control_during_render(tmp_path, monkeypatch, action):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path)
    supply(q, ident, "## Topic\n\nText $x^2$.")
    original = queue_module.render_advanced

    def interrupt(*args, **kwargs):
        result = original(*args, **kwargs)
        Queue(q.database).control(ident, action)
        return result

    monkeypatch.setattr(queue_module, "render_advanced", interrupt)
    q.run()
    assert q.get(ident)["status"] == ("Paused" if action == "pause" else "Cancelled")
    assert q.get(ident)["output_dir"] is None
    assert q.get(ident)["markdown_hash"]
    assert q.publications(ident)[0]["status"] == "abandoned"
    monkeypatch.setattr(queue_module, "render_advanced", original)
    if action == "pause":
        q.control(ident, "resume")
        q.run()
        assert q.verify(ident)
        assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1


def test_dynamic_manifest_rejects_missing_block_and_path(tmp_path):
    stage, config, names, layout = render(tmp_path, "# Topic\n\nText.", format="png")
    expected = manifest_for(stage, config, names, layout)
    with pytest.raises(ArtifactError):
        digest_artifacts(stage, ("../private.txt",))
    path = stage / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["layout"]["block_count"] += 1
    path.write_text(json.dumps(manifest), encoding="utf-8")
    expected["manifest.json"] = file_hash(path)
    with pytest.raises(ArtifactError, match="coverage"):
        verify_publication(stage, expected, "a" * 32, "b" * 32)
