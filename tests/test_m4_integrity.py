"""Independent semantic and publication integrity regressions for M4."""
import json
from pathlib import Path

import pytest
from playwright.sync_api import Page
from test_advanced_render import enqueue, manifest_for, render, supply
from test_render_hardening import inspect_html

from academic_notes_automation import queue as queue_module
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_artifacts import ArtifactError, verify_publication
from academic_notes_automation.render_config import RenderError


@pytest.mark.parametrize("mutation", ["break", "emphasis"])
def test_fragment_guard_rejects_nontext_structure_loss(tmp_path, monkeypatch, mutation):
    original = Page.evaluate
    script = """
        () => {
            const clone = Range.prototype.cloneContents;
            Range.prototype.cloneContents = function() {
                const fragment = clone.call(this);
                for (const n of fragment.querySelectorAll(SELECTOR)) {
                    ACTION
                }
                return fragment;
            };
        }
    """.replace("SELECTOR", "'br'" if mutation == "break" else "'strong'").replace(
        "ACTION", "n.remove();" if mutation == "break" else "n.replaceWith(...n.childNodes);")

    def evaluate(page, expression, *args, **kwargs):
        if isinstance(expression, str) and "const rangeParts = el" in expression:
            original(page, script)
        return original(page, expression, *args, **kwargs)

    monkeypatch.setattr(Page, "evaluate", evaluate)
    md = "**" + "  \n".join(f"Scientific line {i:03d} with *nested emphasis*." for i in range(90))
    md += "**\n"
    with pytest.raises(RenderError, match="LAYOUT_STRUCTURE"):
        render(tmp_path, md, width=1100, height=1350)


@pytest.mark.parametrize("mutation", ["math_count", "engine_hash", "page_bool", "fragment_bool",
                                     "html_reference", "image_digest", "text", "content_digest",
                                     "css", "unsafe_resource", "unsafe_event", "missing_csp"])
def test_manifest_rejects_consistently_hashed_invalid_metadata(tmp_path, mutation):
    from test_queue import make_png

    assets = tmp_path / "assets"
    assets.mkdir()
    make_png(assets / "diagram.png", 180, 90)
    md = "# Synthetic model\n\nAn equation $x^2$.\n\n![Plot](diagram.png)"
    stage, config, names, layout = render(tmp_path, md, width=1100, height=1350,
                                         asset_root=str(assets), format="png")
    expected = manifest_for(stage, config, names, layout)
    path = stage / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    data = manifest["layout"]
    if mutation == "math_count":
        data["math_count"] += 1
    elif mutation == "engine_hash":
        data["engine_sha256"]["pagination"] = "not-a-digest"
    elif mutation == "page_bool":
        data["pages"][0]["number"] = True
    elif mutation == "fragment_bool":
        data["pages"][0]["blocks"][0]["fragment"] = True
    elif mutation == "html_reference":
        html = stage / "notes.html"
        html.write_text(html.read_text(encoding="utf-8").replace(
            'data-fragment="1"', 'data-fragment="2"', 1), encoding="utf-8")
        expected["notes.html"] = manifest["artifacts"]["notes.html"] = file_hash(html)
        data["rendered_html_sha256"] = expected["notes.html"]
    elif mutation == "image_digest":
        data["images"][0]["sha256"] = "0" * 64
    elif mutation == "content_digest":
        data["content_sha256"] = "0" * 64
    else:
        html = stage / "notes.html"
        original = html.read_text(encoding="utf-8")
        replacements = {
            "text": ("An equation", "A different equation"),
            "css": ("</style>", "p {visibility:hidden}</style>"),
            "unsafe_resource": ("</head>", '<link rel="stylesheet" href="https://example.invalid/x"></head>'),
            "unsafe_event": ('id="pages"', 'id="pages" onclick="alert(1)"'),
            "missing_csp": ('http-equiv="Content-Security-Policy"', 'name="disabled-policy"'),
        }
        old, new = replacements[mutation]
        assert old in original
        html.write_text(original.replace(old, new, 1), encoding="utf-8")
        expected["notes.html"] = manifest["artifacts"]["notes.html"] = file_hash(html)
        # Deliberately refresh the snapshot digest too: exercise the independent
        # parser's metadata, content, and security checks rather than just hashes.
        data["rendered_html_sha256"] = expected["notes.html"]
    path.write_text(json.dumps(manifest), encoding="utf-8")
    expected["manifest.json"] = file_hash(path)
    with pytest.raises(ArtifactError):
        verify_publication(stage, expected, "a" * 32, "b" * 32)


def test_complex_hard_breaks_and_nested_markup(tmp_path):
    lines = [
        f"نمونه {i:03d} (n = 32): **Bold_{i:03d} *Italic_{i:03d}*** "
        f"with CODE_{i:03d} and $x_{{{i}}}$."
        for i in range(120)
    ]
    md = "# Scientific sequence\n\n" + "  \n".join(lines)
    stage, config, names, layout = render(tmp_path, md, width=1100, height=1350,
                                         theme="sepia")
    assert len(layout["pages"]) > 2
    data = inspect_html(stage / "notes.html", """() => ({
        breaks: document.querySelectorAll('.inner p br').length,
        bold: [...document.querySelectorAll('.inner p strong')].map(n=>n.textContent),
        italic: [...document.querySelectorAll('.inner p strong em')].map(n=>n.textContent),
        math: [...document.querySelectorAll('.ana-math')].map(n=>Number(n.dataset.atom)),
        text: [...document.querySelectorAll('.inner > p')].map(n=>n.textContent).join('')
    })""")
    assert data["breaks"] == 119
    assert [t for t in data["bold"] if t] == [
        f"Bold_{i:03d} Italic_{i:03d}" for i in range(120)]
    assert [t for t in data["italic"] if t] == [f"Italic_{i:03d}" for i in range(120)]
    assert data["math"] == list(range(1, 121))
    assert all(data["text"].count(f"CODE_{i:03d}") == 1 for i in range(120))
    assert (stage / "notes.md").read_text(encoding="utf-8") == md
    verify_publication(stage, manifest_for(stage, config, names, layout), "a"*32, "b"*32)


@pytest.mark.parametrize("old,new", [
    ("<strong>Bold</strong>", "Bold"),
    ("<br>", ""),
    ('<strong>', '<strong style="visibility:hidden">'),
])
def test_snapshot_detects_rehashed_same_text_structure(tmp_path, old, new):
    md = "# Synthetic model\n\n**Bold**  \nNext line $x^2$."
    stage, config, names, layout = render(tmp_path, md, width=1100, height=1350)
    expected = manifest_for(stage, config, names, layout)
    path = stage / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    html = stage / "notes.html"
    original = html.read_text(encoding="utf-8")
    assert old in original
    html.write_text(original.replace(old, new, 1), encoding="utf-8")
    expected["notes.html"] = manifest["artifacts"]["notes.html"] = file_hash(html)
    path.write_text(json.dumps(manifest), encoding="utf-8")
    expected["manifest.json"] = file_hash(path)
    with pytest.raises(ArtifactError, match="validated renderer snapshot"):
        verify_publication(stage, expected, "a"*32, "b"*32)


def test_invalid_html_publication_rejected_and_retry_preserves_history(tmp_path, monkeypatch):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True, config={
        "preset": "academic", "width": 1100, "height": 1350,
    })
    supply(q, ident, "### Synthetic model\n\n" + "Gradient update $x_i$. " * 250,
           versioned=True)
    assert q.run() == [ident] and q.verify(ident)
    previous = q.get(ident)
    folder = Path(previous["output_dir"])
    hashes = json.loads(previous["artifacts"])
    q.control(ident, "rerender", render_config={"theme": "dark"})
    original = queue_module.render_advanced

    def corrupt(markdown, directory, config, *args, **kwargs):
        names, layout = original(markdown, directory, config, *args, **kwargs)
        html = directory / "notes.html"
        html.write_text(html.read_text(encoding="utf-8").replace(
            'data-fragment="1"', 'data-fragment="2"', 1), encoding="utf-8")
        return names, layout

    monkeypatch.setattr(queue_module, "render_advanced", corrupt)
    assert q.run() == [ident]
    assert q.get(ident)["status"] == "Failed"
    assert q.verify(ident)
    assert all(file_hash(folder / name) == digest for name, digest in hashes.items())
    assert q.get(ident)["markdown_hash"] == previous["markdown_hash"]
    assert [p["status"] for p in q.publications(ident)] == ["published", "abandoned"]
    monkeypatch.setattr(queue_module, "render_advanced", original)
    q.control(ident, "retry")
    assert q.run() == [ident] and q.verify(ident)
    assert q.get(ident)["markdown_hash"] == previous["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1
    assert q.run() == []
