"""Synthetic faults at the opened-artifact and prepared-recovery boundaries."""
import errno
import json
import os
from pathlib import Path

import pytest
from test_advanced_render import manifest_for, render
from test_m4_provenance import scientific_task
from test_m4_resources import image

from academic_notes_automation import advanced_render, queue_artifacts, render_markup
from academic_notes_automation import queue as queue_module
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.render_config import RenderError


def test_digest_rejects_different_opened_artifact(tmp_path, monkeypatch):
    directory = tmp_path / "publication"
    directory.mkdir()
    path = directory / "notes.md"
    path.write_bytes(b"synthetic original")
    other = tmp_path / "other.md"
    other.write_bytes(path.read_bytes())
    original = Path.open
    injected = []

    def redirect(file, mode="r", *args, **kwargs):
        if file == path and mode == "rb":
            injected.append(True)
            return original(other, mode, *args, **kwargs)
        return original(file, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", redirect)
    with pytest.raises(queue_artifacts.ArtifactError, match="Artifact changed"):
        queue_artifacts.digest_artifacts(directory, ("notes.md",))
    assert injected == [True]


def test_digest_rejects_incomplete_read(tmp_path, monkeypatch):
    path = tmp_path / "notes.md"
    path.write_bytes(b"synthetic original")
    original = Path.open
    injected = []

    class ShortRead:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.stream.close()

        def fileno(self):
            return self.stream.fileno()

        def read(self, size=-1):
            injected.append(True)
            return b""

    def truncate_read(file, mode="r", *args, **kwargs):
        stream = original(file, mode, *args, **kwargs)
        return ShortRead(stream) if file == path and mode == "rb" else stream

    monkeypatch.setattr(Path, "open", truncate_read)
    with pytest.raises(queue_artifacts.ArtifactError, match="Artifact changed"):
        queue_artifacts.digest_artifacts(tmp_path, ("notes.md",))
    assert injected


def test_image_snapshot_survives_source_change_before_capture(tmp_path, monkeypatch):
    asset = tmp_path / "plot.png"
    image(asset)
    original_digest = file_hash(asset)
    original = advanced_render.platform_fonts
    injected = []

    def replace_before_capture(page):
        result = original(page)
        image(asset, reverse=True)
        injected.append(True)
        return result

    monkeypatch.setattr(advanced_render, "platform_fonts", replace_before_capture)
    stage, config, names, layout = render(
        tmp_path, "# Snapshot\n\n![Plot](plot.png)\n\nModel $x^2$.",
        asset_root=str(tmp_path))
    assert injected == [True] and file_hash(asset) != original_digest
    assert layout["images"][0]["sha256"] == original_digest
    assert layout["capture_sha256"] == {
        n: file_hash(stage / n) for n in names if n not in {"notes.md", "notes.html"}}
    hashes = manifest_for(stage, config, names, layout)
    queue_artifacts.verify_publication(stage, hashes, "a" * 32, "b" * 32)


def test_image_resolution_changes_after_validation(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    asset = assets / "plot.png"
    other = tmp_path / "other.png"
    image(asset)
    image(other, reverse=True)
    original_open = Path.open
    original_resolve = Path.resolve
    redirected = []

    def resolve(file, *args, **kwargs):
        if file == asset and redirected:
            return other
        return original_resolve(file, *args, **kwargs)

    def open_redirected(file, mode="r", *args, **kwargs):
        if file == asset and mode == "rb":
            redirected.append(True)
            return original_open(other, mode, *args, **kwargs)
        return original_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(Path, "open", open_redirected)
    with pytest.raises(RenderError, match="Image changed"):
        render_markup._image("plot.png", str(assets))
    assert redirected == [True]


def test_actual_image_symlink_at_open_is_rejected(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    asset = assets / "plot.png"
    other = tmp_path / "other.png"
    image(asset)
    image(other, reverse=True)
    link = assets / "link.png"
    try:
        link.symlink_to(other)
    except OSError as exc:
        pytest.skip(f"Platform does not permit creating file symlinks: {exc.errno}")
    with pytest.raises(RenderError, match="Missing or redirected image"):
        render_markup._image("link.png", str(assets))
    original = Path.open
    injected = []

    def swap(file, mode="r", *args, **kwargs):
        if file == asset and mode == "rb":
            asset.unlink()
            link.rename(asset)
            injected.append(True)
        return original(file, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", swap)
    with pytest.raises(RenderError, match="Image changed"):
        render_markup._image("plot.png", str(assets))
    assert injected == [True]


def test_manifest_fsync_failure_preserves_previous(tmp_path, monkeypatch):
    q, ident, before, previous, hashes = scientific_task(tmp_path)
    q.control(ident, "rerender", render_config={"theme": "sepia"})
    sync = os.fsync
    injected = []

    def fail_manifest(fd):
        for manifest in Path(before["output_root"]).glob(".partial-*/manifest.json"):
            if os.path.samestat(manifest.stat(), os.fstat(fd)):
                injected.append(True)
                raise OSError(errno.ENOSPC, "Synthetic fsync failure")
        return sync(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", fail_manifest)
        assert q.run() == [ident]
    assert injected == [True]
    assert q.get(ident)["status"] == "Failed"
    assert q.get(ident)["output_dir"] == str(previous) and q.verify(ident)
    assert all(file_hash(previous / n) == h for n, h in hashes.items())
    reopened = Queue(q.database)
    assert reopened.run() == []
    reopened.control(ident, "retry")
    assert reopened.run() == [ident] and reopened.verify(ident)
    assert reopened.get(ident)["markdown_hash"] == before["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    assert reopened.check_integrity() and reopened.run() == []


def test_recovery_rechecks_renamed_publication_after_verification(tmp_path, monkeypatch):
    q, ident, before, previous, hashes = scientific_task(tmp_path)
    q.control(ident, "rerender", render_config={"theme": "dark"})
    move = q._move

    class Interrupted(BaseException):
        pass

    def interrupt(db, task, target, reason, expected=None):
        if target == "Completed":
            raise Interrupted
        return move(db, task, target, reason, expected)

    with monkeypatch.context() as patch:
        patch.setattr(q, "_move", interrupt)
        with pytest.raises(Interrupted):
            q.run()
    pending = q.get(ident)
    assert pending["status"] == "Exporting"
    record = next(p for p in q.publications(ident) if p["attempt"] == pending["attempt"])
    final = Path(record["root"]) / (ident + "-" + record["attempt"])
    assert record["status"] == "prepared" and final.is_dir()
    assert q.verify(ident)
    verify = queue_module.verify_publication
    injected = []

    def change(directory, *args, **kwargs):
        verify(directory, *args, **kwargs)
        if directory == final:
            target = final / "2.png"
            original = file_hash(target)
            target.write_bytes((final / "1.png").read_bytes())
            assert file_hash(target) != original
            injected.append(True)

    reopened = Queue(q.database)
    with monkeypatch.context() as patch:
        patch.setattr(queue_module, "verify_publication", change)
        assert reopened.run() == [ident]
    assert injected == [True]
    failed = reopened.get(ident)
    assert failed["status"] == "Failed"
    assert failed["output_dir"] == str(previous) and reopened.verify(ident)
    assert all(file_hash(previous / n) == h for n, h in hashes.items())
    assert next(p for p in reopened.publications(ident)
                if p["attempt"] == record["attempt"])["status"] == "abandoned"
    assert reopened.run() == []
    reopened.control(ident, "retry")
    assert reopened.run() == [ident] and reopened.verify(ident)
    assert reopened.get(ident)["markdown_hash"] == before["markdown_hash"]
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    assert reopened.check_integrity() and reopened.run() == []
    for publication in reopened.publications(ident):
        if publication["status"] == "published":
            folder = Path(publication["root"]) / (ident + "-" + publication["attempt"])
            queue_artifacts.verify_publication(folder, json.loads(publication["hashes"]),
                                               ident, publication["attempt"])
