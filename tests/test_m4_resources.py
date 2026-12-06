"""Resource snapshot and selective publication consistency."""
import json
import shutil
from hashlib import sha256
from pathlib import Path

import pymupdf
import pytest
from test_advanced_render import enqueue, manifest_for, render, supply

from academic_notes_automation import advanced_render, queue_artifacts, render_markup
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.render_config import RenderError


def image(path, reverse=False):
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=320, height=160)
        page.draw_line((20, 20 if reverse else 140), (300, 140 if reverse else 20))
        page.get_pixmap().save(path)


def test_image_growth_after_stat_is_rejected(tmp_path, monkeypatch):
    asset = tmp_path / "plot.png"
    image(asset)
    monkeypatch.setattr(render_markup, "MAX_IMAGE", asset.stat().st_size)
    original = Path.open
    injected = []

    def open_file(path, mode="r", *args, **kwargs):
        if path == asset and mode == "rb" and not injected:
            with original(asset, "ab") as stream:
                stream.write(b"synthetic growth")
            injected.append(True)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_file)
    with pytest.raises(RenderError, match="Image exceeds resource limit"):
        render_markup._image("plot.png", str(tmp_path))
    assert injected == [True]


def test_image_exact_byte_limit_and_read_failure(tmp_path, monkeypatch):
    asset = tmp_path / "plot.png"
    image(asset)
    original = asset.read_bytes()
    monkeypatch.setattr(render_markup, "MAX_IMAGE", len(original))
    uri, digest = render_markup._image("plot.png", str(tmp_path))
    assert uri.startswith("data:image/png;base64,")
    assert digest == sha256(original).hexdigest()
    monkeypatch.setattr(render_markup, "MAX_IMAGE", len(original) - 1)
    with pytest.raises(RenderError, match="Image exceeds resource limit"):
        render_markup._image("plot.png", str(tmp_path))
    monkeypatch.setattr(render_markup, "MAX_IMAGE", len(original))
    open_file = Path.open

    def deny_read(path, mode="r", *args, **kwargs):
        if path == asset and mode == "rb":
            raise PermissionError("Synthetic read failure")
        return open_file(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", deny_read)
    with pytest.raises(RenderError, match="Unable to read local image"):
        render_markup._image("plot.png", str(tmp_path))


def test_engine_digest_describes_executed_snapshot(tmp_path, monkeypatch):
    assets = tmp_path / "engine"
    assets.mkdir()
    katex = assets / "katex"
    katex.mkdir()
    for source, target in [
        (advanced_render.ASSETS / "paginate.js", assets / "paginate.js"),
        (advanced_render.KATEX / "katex.min.js", katex / "katex.min.js"),
    ]:
        shutil.copyfile(source, target)
    expected = {"pagination": file_hash(assets / "paginate.js"),
                "katex": file_hash(katex / "katex.min.js")}
    monkeypatch.setattr(advanced_render, "ASSETS", assets)
    monkeypatch.setattr(advanced_render, "KATEX", katex)
    original = advanced_render.platform_fonts

    def change_after_execution(page):
        result = original(page)
        for script in [assets / "paginate.js", katex / "katex.min.js"]:
            with script.open("ab") as stream:
                stream.write(b"\n/* synthetic replacement after execution */\n")
        return result

    monkeypatch.setattr(advanced_render, "platform_fonts", change_after_execution)
    _, _, _, layout = render(tmp_path, "# Snapshot\n\nA model $x^2$.", format="png")
    assert file_hash(assets / "paginate.js") != expected["pagination"]
    assert file_hash(katex / "katex.min.js") != expected["katex"]
    assert all(layout["engine_sha256"][k] == v for k, v in expected.items())


def test_image_replacement_requires_full_rerender(tmp_path):
    asset = tmp_path / "plot.png"
    image(asset)
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True, config={
        "preset": "academic", "width": 640, "height": 480, "asset_root": str(tmp_path),
    })
    md = "### Synthetic experiment\n\n" + "\n\n".join(
        f"Observation {i:03d}: " + "مقدار ۱۲٫۵ و $x_i^2$ (n = 32). " * 4
        for i in range(10)
    ) + "\n\n![Plot](plot.png)\n\nFINAL_MARKER"
    supply(q, ident, md, versioned=True)
    assert q.run() == [ident] and q.verify(ident)
    previous = q.get(ident)
    folder = Path(previous["output_dir"])
    hashes = json.loads(previous["artifacts"])
    old = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert len(old["layout"]["pages"]) > 1
    assert old["layout"]["images"][0]["sha256"] == file_hash(asset)
    image(asset, reverse=True)
    assert old["layout"]["images"][0]["sha256"] != file_hash(asset)
    q.control(ident, "rerender", render_config={"selected_pages": [1]})
    assert q.run() == [ident]
    assert q.get(ident)["status"] == "Failed"
    assert "Layout changed; rerender the entire chapter" in q.get(ident)["error"]
    assert q.get(ident)["output_dir"] == str(folder) and q.verify(ident)
    q.control(ident, "rerender")
    assert q.run() == [ident] and q.verify(ident)
    full = q.get(ident)
    full_folder = Path(full["output_dir"])
    new = json.loads((full_folder / "manifest.json").read_text(encoding="utf-8"))
    assert new["layout"]["images"][0]["sha256"] == file_hash(asset)
    assert new["generation"] == old["generation"]
    assert full["markdown_hash"] == previous["markdown_hash"]
    assert all(file_hash(folder / name) == digest for name, digest in hashes.items())
    q.control(ident, "rerender", render_config={"selected_pages": [1]})
    assert q.run() == [ident] and q.verify(ident)
    selected = q.get(ident)
    selected_hashes = json.loads(selected["artifacts"])
    assert all(selected_hashes[n] == h for n, h in json.loads(full["artifacts"]).items()
               if n not in {"1.png", "manifest.json"})
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1
    assert q.check_integrity() and q.run() == []


def test_selective_reuse_rejects_replaced_verified_manifest(tmp_path, monkeypatch):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True)
    supply(q, ident, "### Experiment\n\n" + "A model $x^2$. " * 120, versioned=True)
    assert q.run() == [ident] and q.verify(ident)
    previous = q.get(ident)
    folder = Path(previous["output_dir"])
    manifest_path = folder / "manifest.json"
    original_manifest = manifest_path.read_bytes()
    target = folder / "2.png"
    original_page = target.read_bytes()
    replacement = (folder / "1.png").read_bytes()
    assert original_page != replacement
    verify = q.verify
    injected = []

    def replace_after_verification(task):
        result = verify(task)
        target.write_bytes(replacement)
        manifest = json.loads(original_manifest)
        manifest["artifacts"]["2.png"] = file_hash(target)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        injected.append(True)
        return result

    q.control(ident, "rerender", render_config={"selected_pages": [1]})
    try:
        with monkeypatch.context() as patch:
            patch.setattr(q, "verify", replace_after_verification)
            assert q.run() == [ident]
        assert injected == [True]
        assert q.get(ident)["status"] == "Failed"
        assert "manifest" in q.get(ident)["error"].lower()
        assert q.get(ident)["output_dir"] == str(folder)
    finally:
        target.write_bytes(original_page)
        manifest_path.write_bytes(original_manifest)
    assert q.verify(ident)
    q.control(ident, "rerender", render_config={"selected_pages": [1]})
    assert q.run() == [ident] and q.verify(ident)
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1
    assert q.check_integrity() and q.run() == []


def test_publication_verifies_manifest_bytes_it_parses(tmp_path, monkeypatch):
    stage, config, names, layout = render(tmp_path, "# Snapshot\n\nA model $x^2$.", format="png")
    hashes = manifest_for(stage, config, names, layout)
    path = stage / "manifest.json"
    original = path.read_bytes()
    digest = queue_artifacts.digest_artifacts
    injected = []

    def replace_after_digest(directory, names):
        result = digest(directory, names)
        path.write_bytes(original + b"\n")
        injected.append(True)
        return result

    try:
        with monkeypatch.context() as patch:
            patch.setattr(queue_artifacts, "digest_artifacts", replace_after_digest)
            with pytest.raises(queue_artifacts.ArtifactError, match="Manifest digest mismatch"):
                queue_artifacts.verify_publication(stage, hashes, "a" * 32, "b" * 32)
        assert injected == [True]
    finally:
        path.write_bytes(original)
    queue_artifacts.verify_publication(stage, hashes, "a" * 32, "b" * 32)
