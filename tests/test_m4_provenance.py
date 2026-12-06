"""Controlled resource and publication boundary faults, using synthetic data."""
import json
import os
from pathlib import Path

import pymupdf
import pytest
from test_advanced_render import enqueue, manifest_for, render, supply
from test_m4_resources import image

from academic_notes_automation import queue as queue_module
from academic_notes_automation import queue_artifacts, render_markup
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.render_config import RenderError


def test_image_open_must_match_checked_file(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    asset = assets / "plot.png"
    other = tmp_path / "other.png"
    image(asset)
    image(other, reverse=True)
    original = Path.open
    injected = []

    def redirect(path, mode="r", *args, **kwargs):
        if path == asset and mode == "rb":
            injected.append(True)
            return original(other, mode, *args, **kwargs)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", redirect)
    with pytest.raises(RenderError, match="Image changed"):
        render_markup._image("plot.png", str(assets))
    assert injected == [True]


def test_image_changed_in_place_during_open(tmp_path, monkeypatch):
    asset = tmp_path / "plot.png"
    image(asset)
    original = Path.open
    data = asset.read_bytes()
    before = asset.stat()
    injected = []

    def change(path, mode="r", *args, **kwargs):
        if path == asset and mode == "rb" and not injected:
            with original(asset, "wb") as stream:
                stream.write(data[:-1] + bytes([data[-1] ^ 1]))
            os.utime(asset, ns=(before.st_atime_ns, before.st_mtime_ns + 2_000_000_000))
            injected.append(True)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", change)
    with pytest.raises(RenderError, match="Image changed"):
        render_markup._image("plot.png", str(tmp_path))
    assert injected == [True]


def test_repeated_resource_uses_first_snapshot(tmp_path, monkeypatch):
    asset = tmp_path / "plot.png"
    image(asset)
    replacement = tmp_path / "replacement.png"
    image(replacement, reverse=True)
    expected = file_hash(asset)
    changed = replacement.read_bytes()
    original = Path.open
    opens = []

    def change_on_second_read(path, mode="r", *args, **kwargs):
        if path == asset and mode == "rb":
            opens.append(True)
            if len(opens) == 2:
                with original(asset, "wb") as stream:
                    stream.write(changed)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", change_on_second_read)
    _, images = render_markup.structured(
        "![First](plot.png)\n\n![Second](plot%2Epng)", {"asset_root": str(tmp_path)})
    assert [item["sha256"] for item in images] == [expected, expected]
    assert len(opens) == 1


@pytest.mark.parametrize("extension", ["png", "jpg"])
def test_decoded_image_pixel_budget(tmp_path, monkeypatch, extension):
    asset = tmp_path / ("plot." + extension)
    image(asset)
    # The fixture has only 51,200 pixels. No large image or decode bomb is used.
    monkeypatch.setattr(render_markup, "MAX_IMAGE_PIXELS", 320 * 160, raising=False)
    render_markup._image(asset.name, str(tmp_path))
    monkeypatch.setattr(render_markup, "MAX_IMAGE_PIXELS", 320 * 160 - 1)
    with pytest.raises(RenderError, match="Image exceeds pixel limit"):
        render_markup._image(asset.name, str(tmp_path))


def test_total_declared_pixels_count_each_occurrence(tmp_path, monkeypatch):
    image(tmp_path / "plot.png")
    markdown = "![First](plot.png)\n\n![Second](plot.png)"
    config = {"asset_root": str(tmp_path)}
    monkeypatch.setattr(render_markup, "MAX_IMAGE_PIXELS_TOTAL", 2 * 320 * 160, raising=False)
    assert len(render_markup.structured(markdown, config)[1]) == 2
    monkeypatch.setattr(render_markup, "MAX_IMAGE_PIXELS_TOTAL", 2 * 320 * 160 - 1)
    with pytest.raises(RenderError, match="Total image assets exceed pixel limit"):
        render_markup.structured(markdown, config)


def test_html_verification_binds_parsed_bytes(tmp_path, monkeypatch):
    stage, config, names, layout = render(tmp_path, "# Snapshot\n\n**A model** $x^2$.")
    hashes = manifest_for(stage, config, names, layout)
    path = stage / "notes.html"
    original = path.read_bytes()
    digest = queue_artifacts.digest_artifacts
    injected = []

    def change(directory, names):
        result = digest(directory, names)
        # A comment has no effect on the independently parsed semantic data.
        path.write_bytes(original + b"\n<!-- synthetic mutation -->")
        injected.append(True)
        return result

    try:
        with monkeypatch.context() as patch:
            patch.setattr(queue_artifacts, "digest_artifacts", change)
            with pytest.raises(queue_artifacts.ArtifactError, match="HTML.*digest"):
                queue_artifacts.verify_publication(stage, hashes, "a" * 32, "b" * 32)
        assert injected == [True]
    finally:
        path.write_bytes(original)
    queue_artifacts.verify_publication(stage, hashes, "a" * 32, "b" * 32)


def scientific_task(tmp_path):
    asset = tmp_path / "plot.png"
    image(asset)
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True, config={
        "preset": "academic", "width": 640, "height": 480,
        "asset_root": str(tmp_path),
    })
    md = "### Synthetic model\n\n" + "\n\n".join(
        f"Observation {i:02d}: مقدار ۱۲٫۵ و $x_i^2$ (n = 32). " * 3
        for i in range(8)
    ) + "\n\n| Model | Loss |\n| --- | --- |\n| A | $x^2$ |\n\n![Plot](plot.png)\n\nFINAL_MARKER"
    supply(q, ident, md, versioned=True)
    assert q.run() == [ident] and q.verify(ident)
    before = q.get(ident)
    folder = Path(before["output_dir"])
    hashes = json.loads(before["artifacts"])
    assert "2.png" in hashes
    return q, ident, before, folder, hashes


def replace_pdf(path):
    with pymupdf.open(path) as original:
        geometry = [(p.rect.width, p.rect.height) for p in original]
    with pymupdf.open() as replacement:
        for width, height in geometry:
            page = replacement.new_page(width=width, height=height)
            page.insert_text((25, 30), "WRONG SYNTHETIC PAGE")
        payload = replacement.tobytes()
    path.write_bytes(payload)


@pytest.mark.parametrize("kind", ["png", "pdf"])
def test_capture_cannot_be_replaced_before_queue_hashing(tmp_path, monkeypatch, kind):
    q, ident, before, folder, hashes = scientific_task(tmp_path)
    original = queue_module.render_advanced
    injected = []

    def replace(markdown, directory, config, *args, **kwargs):
        names, layout = original(markdown, directory, config, *args, **kwargs)
        target = directory / ("2.png" if kind == "png" else "notes.pdf")
        previous = file_hash(target)
        if kind == "png":
            target.write_bytes((directory / "1.png").read_bytes())
        else:
            replace_pdf(target)
        assert file_hash(target) != previous
        injected.append(kind)
        return names, layout

    q.control(ident, "rerender", render_config={"theme": "dark"})
    with monkeypatch.context() as patch:
        patch.setattr(queue_module, "render_advanced", replace)
        assert q.run() == [ident]
    assert injected == [kind]
    assert q.get(ident)["status"] == "Failed"
    assert q.get(ident)["output_dir"] == str(folder) and q.verify(ident)
    assert all(file_hash(folder / n) == h for n, h in hashes.items())
    q.control(ident, "retry")
    assert q.run() == [ident] and q.verify(ident)
    assert q.get(ident)["markdown_hash"] == before["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1
    assert q.check_integrity() and q.run() == []


def test_rename_boundary_rejects_changed_publication(tmp_path, monkeypatch):
    q, ident, before, folder, hashes = scientific_task(tmp_path)
    original = Path.rename
    injected = []

    def change_at_rename(path, target):
        if path.name.startswith(".partial-"):
            (path / "2.png").write_bytes((path / "1.png").read_bytes())
            injected.append(True)
        return original(path, target)

    q.control(ident, "rerender", render_config={"theme": "sepia"})
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", change_at_rename)
        assert q.run() == [ident]
    assert injected == [True]
    assert q.get(ident)["status"] == "Failed"
    assert q.get(ident)["output_dir"] == str(folder) and q.verify(ident)
    assert all(file_hash(folder / n) == h for n, h in hashes.items())
    reopened = Queue(q.database)
    assert reopened.run() == []
    reopened.control(ident, "retry")
    assert reopened.run() == [ident] and reopened.verify(ident)
    assert reopened.get(ident)["markdown_hash"] == before["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    assert reopened.check_integrity() and reopened.run() == []


def test_manifest_write_cannot_replace_capture_provenance(tmp_path, monkeypatch):
    q, ident, before, folder, hashes = scientific_task(tmp_path)
    original = queue_module.write_durable
    injected = []

    def replace(path, content):
        original(path, content)
        if path.name == "manifest.json":
            manifest = json.loads(content)
            target = path.parent / "2.png"
            previous = file_hash(target)
            target.write_bytes((path.parent / "1.png").read_bytes())
            digest = file_hash(target)
            assert digest != previous
            manifest["artifacts"]["2.png"] = digest
            manifest["layout"]["capture_sha256"]["2.png"] = digest
            path.write_text(json.dumps(manifest), encoding="utf-8")
            injected.append(True)

    q.control(ident, "rerender", render_config={"theme": "dark"})
    with monkeypatch.context() as patch:
        patch.setattr(queue_module, "write_durable", replace)
        assert q.run() == [ident]
    assert injected == [True]
    assert q.get(ident)["status"] == "Failed"
    assert q.get(ident)["output_dir"] == str(folder) and q.verify(ident)
    assert all(file_hash(folder / n) == h for n, h in hashes.items())
    q.control(ident, "retry")
    assert q.run() == [ident] and q.verify(ident)
    assert q.get(ident)["markdown_hash"] == before["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1


def test_legacy_schema2_capture_record_is_optional_for_verified_reuse(tmp_path):
    q, ident, before, folder, hashes = scientific_task(tmp_path)
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["layout"]["schema"] == 2
    # Emulate an older Schema 2 publication, before the capture record existed.
    # All mutations are confined to this synthetic test fixture.
    manifest["layout"].pop("capture_sha256")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    hashes["manifest.json"] = file_hash(manifest_path)
    with q.transaction() as db:
        db.execute("UPDATE queue_tasks SET artifacts=? WHERE id=?", (json.dumps(hashes), ident))
        db.execute("UPDATE publications SET hashes=? WHERE attempt=?",
                   (json.dumps(hashes), manifest["attempt_id"]))
    assert q.verify(ident)
    q.control(ident, "rerender", render_config={"selected_pages": [1]})
    assert q.run() == [ident] and q.verify(ident)
    selected = q.get(ident)
    new = json.loads((Path(selected["output_dir"]) / "manifest.json").read_text(encoding="utf-8"))
    assert new["layout"]["selection"]["source_attempt"] == manifest["attempt_id"]
    assert new["layout"]["capture_sha256"] == {
        n: h for n, h in json.loads(selected["artifacts"]).items()
        if n not in {"notes.md", "notes.html", "manifest.json"}}
    assert all(file_hash(folder / n) == h for n, h in hashes.items())
    assert selected["markdown_hash"] == before["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == 1
