"""Compare publication/recovery digest costs using two isolated ANA installations.

Run sequentially with each installed interpreter and no PYTHONPATH:
python -I benchmark_m4_durable.py NEW_ROOT --repeat 3
Timing includes identical instrumentation in both candidates. Digest bytes
count requested file sizes, not physical storage reads or OS cache misses.
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

import pymupdf

import academic_notes_automation as ana
from academic_notes_automation import queue as queue_module
from academic_notes_automation import queue_artifacts
from academic_notes_automation.documents import chapter_from_paths, file_hash
from academic_notes_automation.queue import Queue


def fixture():
    prose = "\n\n".join(
        f"Observation {i:02d}: مقدار ۱۲٫۵ و $x_i^2$ (n = 32). " * 3
        for i in range(12))
    table = "| Model | Loss |\n| --- | --- |\n" + "\n".join(
        f"| ROW_{i:02d} | $x_{{{i}}}^2$ |" for i in range(20))
    return ("### Synthetic model\n\n" + prose + "\n\n" + table
            + "\n\n![Plot](plot.png)\n\nFINAL_MARKER")


def measure(root):
    root.mkdir()
    asset = root / "plot.png"
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=320, height=160)
        page.draw_line((20, 140), (300, 20))
        page.get_pixmap().save(asset)
    source = root / "source.txt"
    source.write_text("Synthetic academic source.", encoding="utf-8")
    q = Queue(root / "queue.sqlite3")
    ident = q.add(chapter_from_paths([source], number=1, title="Synthetic"),
                  root / "out", provider="manual", channel="chrome",
                  render_config={"preset": "academic", "width": 640, "height": 480,
                                 "asset_root": str(root), "theme": "light"})
    assert q.run() == [ident] and q.get(ident)["status"] == "Awaiting User"
    q.supply(ident, fixture())
    digest = queue_artifacts.digest_artifacts
    counts = {}

    def tracked(directory, names):
        counts["digest_calls"] += 1
        counts["digest_files"] += len(names)
        counts["digest_bytes"] += sum((directory / n).stat().st_size for n in names)
        start = time.perf_counter()
        try:
            return digest(directory, names)
        finally:
            counts["digest_seconds"] += time.perf_counter() - start

    def timed(action):
        counts.update(digest_calls=0, digest_files=0, digest_bytes=0, digest_seconds=0.0)
        queue_module.digest_artifacts = queue_artifacts.digest_artifacts = tracked
        start = time.perf_counter()
        try:
            action()
        finally:
            counts["wall_seconds"] = time.perf_counter() - start
            queue_module.digest_artifacts = queue_artifacts.digest_artifacts = digest
        return dict(counts)

    normal = timed(q.run)
    before = q.get(ident)
    assert before["status"] == "Completed" and q.verify(ident)
    folder = Path(before["output_dir"])
    hashes = json.loads(before["artifacts"])
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    assert len(manifest["layout"]["pages"]) > 1
    q.control(ident, "rerender")
    move = q._move

    class Interrupted(BaseException):
        pass

    def interrupt(db, task, target, reason, expected=None):
        if target == "Completed":
            raise Interrupted
        return move(db, task, target, reason, expected)

    q._move = interrupt
    try:
        q.run()
    except Interrupted:
        pass
    else:
        raise AssertionError("Expected controlled pre-commit interruption")
    finally:
        q._move = move
    prepared = q.get(ident)
    assert prepared["status"] == "Exporting"
    record = next(p for p in q.publications(ident) if p["attempt"] == prepared["attempt"])
    final = Path(record["root"]) / (ident + "-" + record["attempt"])
    assert record["status"] == "prepared" and final.is_dir()
    prepared_hashes = json.loads(record["hashes"])
    prepared_bytes = sum((final / n).stat().st_size for n in prepared_hashes)
    reopened = Queue(q.database)
    recovery = timed(reopened.run)
    assert reopened.get(ident)["output_dir"] == str(final)
    assert json.loads(reopened.get(ident)["artifacts"]) == prepared_hashes
    assert reopened.verify(ident) and reopened.check_integrity() and reopened.run() == []
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    assert all(file_hash(folder / n) == h for n, h in hashes.items())
    return {
        "markdown_sha256": hashes["notes.md"], "html_sha256": hashes["notes.html"],
        "image_sha256": file_hash(asset), "engine": manifest["layout"]["engine_sha256"],
        "pages": len(manifest["layout"]["pages"]), "files": len(hashes),
        "normal_artifact_bytes": sum((folder / n).stat().st_size for n in hashes),
        "prepared_artifact_bytes": prepared_bytes, "normal": normal, "recovery": recovery,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--repeat", type=int, default=3, choices=range(1, 6))
    args = parser.parse_args()
    assert Path(ana.__file__).is_relative_to(Path(sys.prefix))
    assert ana.__version__ == "0.5.0" and "PYTHONPATH" not in os.environ
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    results = []
    for i in range(args.repeat):
        results.append(measure(root / f"run-{i + 1}"))
        print(json.dumps(results[-1]), flush=True)
    (root / "metrics.json").write_text(json.dumps(results, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
