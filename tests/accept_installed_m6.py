"""M6 multi-chapter acceptance, using real local CLI and DesktopService.

Run on an independently installed candidate with python -I and a new root.
The benchmark helper in this directory samples only the owned Windows worker tree.
"""
import argparse
import json
import os
import runpy
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pymupdf

import academic_notes_automation as ana
from academic_notes_automation.desktop_service import (
    DesktopService,
    Preferences,
    load_preferences,
    save_preferences,
)
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue_artifacts import verify_publication

CRASH = """
import os
import sys
from pathlib import Path
from academic_notes_automation.queue import Queue
rename = Path.rename
def interrupt(path, target):
    result = rename(path, target)
    if path.name.startswith(".partial-"):
        os._exit(37)
    return result
Path.rename = interrupt
Queue(Path(sys.argv[1])).run()
"""


def exercise(root, *, channel, installed=False):
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    prefix = [sys.executable] + (["-I"] if installed else [])
    env = {**os.environ, "PYTHONUTF8": "1"}
    if installed:
        env.pop("PYTHONPATH", None)
    else:
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
    pref = Preferences.validated(Preferences.defaults(root).json() | {
        "channel": channel,
        "prompt": {"require_review": True},
        "render": {"preset": "academic", "width": 900, "height": 1100},
    })
    pref_path = root / "preferences.json"
    save_preferences(pref_path, pref)
    service = DesktopService(load_preferences(pref_path, root))
    q = service.queue
    command = prefix + ["-m", "academic_notes_automation.cli", "queue",
                        "--database", pref.database]
    samples = []
    sampler = (runpy.run_path(str(Path(__file__).with_name("benchmark_m4.py")))["sample_tree"]
               if sys.platform == "win32" else None)

    def cli(*args, code=0):
        result = subprocess.run(command + list(map(str, args)), cwd=root, env=env,
                                capture_output=True, encoding="utf-8", timeout=120, check=False)
        assert result.returncode == code, (args, result.stderr, result.stdout)
        return json.loads(result.stdout)

    def worker(label, code=0, crash=False):
        # File-backed output avoids pipe saturation during process-tree sampling.
        cmd = prefix + ["-c", CRASH, pref.database] if crash else command + ["run"]
        start = time.monotonic()
        peak = count = observations = 0
        log_path = root / (label + ".log")
        with (log_path.open("w+", encoding="utf-8") as log,
              subprocess.Popen(cmd, cwd=root, env=env, stdout=log,
                               stderr=subprocess.STDOUT) as proc):
            try:
                while proc.poll() is None:
                    if sampler:
                        rss, processes = sampler(proc.pid)
                        peak = max(peak, rss)
                        count = max(count, processes)
                        observations += int(processes > 0)
                    if time.monotonic() - start > 240:
                        raise TimeoutError("Owned acceptance worker exceeded 240 seconds")
                    time.sleep(.2)
            finally:
                if proc.poll() is None:
                    if sys.platform == "win32":
                        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                       capture_output=True, check=False)
                    else:
                        proc.kill()
                    proc.wait(timeout=15)
            assert proc.returncode == code, (label, proc.returncode, log_path)
        if sampler:
            assert observations and peak > 0, label
        samples.append({"phase": label, "seconds": round(time.monotonic() - start, 2),
                        "peak_tree_working_set_mib": round(peak / 2**20, 1) if sampler else None,
                        "max_processes": count if sampler else None, "samples": observations,
                        "exit_code": code})
        print("WORKER", json.dumps(samples[-1]), flush=True)

    pdf_path = root / "lecture.pdf"
    with pymupdf.open() as pdf:
        for title in ("Linear regression", "Classification"):
            pdf.new_page().insert_text((40, 50), "Synthetic lecture: " + title)
        pdf.save(pdf_path)
    text = root / "supplement.txt"
    text.write_text("Synthetic supplementary example.", encoding="utf-8")
    md = root / "summary.md"
    md.write_text("# Classification\n\nSynthetic notes.", encoding="utf-8")
    damaged = root / "recoverable.txt"
    original = b"Original synthetic source for retry."
    damaged.write_bytes(original)

    def legacy(path, course, number, title, pages="all"):
        args = ["add", path, "--pages", pages, "--project", "p", "--course", course,
                "--number", number, "--title", title, "--output", pref.output,
                "--preset", "academic", "--width", 900, "--height", 1100]
        if channel:
            args += ["--channel", channel]
        return cli(*args)["id"]

    # Insert out of order across courses, and mix versioned and legacy generation.
    second = legacy(md, "a", 2, "Classification")
    manual = service.enqueue([(str(pdf_path), "1:1"), (str(text), "all")],
                             project="p", course="a", number=1, title="Linear regression")
    broken = legacy(damaged, "b", 1, "Recoverable failure")
    last = legacy(pdf_path, "b", 2, "Second course", "2:2")
    ids = [manual, second, broken, last]
    assert [row["id"] for row in q.list()] == ids
    assert service.enqueue([(str(pdf_path), "1:1"), (str(text), "all")],
                           project="p", course="a", number=1, title="Linear regression") == manual
    cli("pause-queue")
    assert service.snapshot()["paused"] and cli("run") == []
    cli("resume-queue")
    cli("pause", second)
    damaged.write_bytes(b"Changed synthetic source")
    # One failure must not stop subsequent chapters; paused and manual tasks wait.
    worker("mixed-states", code=1)
    service = DesktopService(load_preferences(pref_path, root))
    q = service.queue
    assert [row["status"] for row in q.list()] == [
        "Awaiting User", "Paused", "Failed", "Completed"]
    assert service.snapshot()["progress"]["completed"] == 1
    assert not q.publications(broken)
    assert q.verify(last)
    assert len(q.generation.sections(manual)) == 2
    for ordinal in (1, 2):
        marker = q.generation.preview(manual, ordinal)["completion_marker"]
        response = root / f"response-{ordinal}.md"
        response.write_text("### Synthetic explanation\n\n" + "\n\n".join(
            f"Section {ordinal}, observation {i}: مقدار مدل $x_i^2$ (n = 32)."
            for i in range(24)) + "\n\n" + marker, encoding="utf-8")
        if ordinal == 1:
            bad = root / "incomplete.md"
            bad.write_text("Incomplete synthetic response.", encoding="utf-8")
            assert any(issue["severity"] == "error"
                       for issue in service.import_response(manual, bad, ordinal))
        assert not any(issue["severity"] == "error"
                       for issue in service.import_response(manual, response, ordinal))
        service = DesktopService(load_preferences(pref_path, root))
        q = service.queue
    cli("resume", second)
    damaged.write_bytes(original)
    cli("retry", broken)
    worker("resume-and-retry")
    assert q.get(manual)["status"] == "Awaiting User"
    assert q.generation.state(manual)["review"] == "waiting"
    assert all(q.get(ident)["status"] == "Completed" for ident in ids[1:])
    cli("approve", manual)
    worker("approved-render")
    assert service.snapshot()["progress"]["completed"] == 4
    first = {}
    for ident in ids:
        task = q.get(ident)
        folder, hashes = service.publication(ident)
        attempt = q.publications(ident)[0]["attempt"]
        first[ident] = (folder, hashes, attempt, task["markdown_hash"])
        assert cli("verify", ident) == {"verified": True}
        assert hashes["notes.md"] == task["markdown_hash"]
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["sources"] == q.chapter(ident).references()
        with pymupdf.open(folder / "notes.pdf") as pdf:
            assert len(pdf) == service.publication_summary(ident, attempt)["pages"]
            assert all(page.get_text().strip() for page in pdf)
    generation_counts = {ident: sum(e["new"] == "Generating" for e in q.history(ident))
                         for ident in ids}
    cli("rerender", manual, "--theme", "dark")
    worker("interrupted-rename", code=37, crash=True)
    assert q.get(manual)["status"] == "Exporting"
    service = DesktopService(load_preferences(pref_path, root))
    q = service.queue
    assert cli("recover") == {"recovered": 1}
    assert cli("recover") == {"recovered": 0}
    assert cli("run") == []
    assert service.snapshot()["progress"]["completed"] == 4
    assert len(q.publications(manual)) == 2
    assert all(sum(e["new"] == "Generating" for e in q.history(ident))
               == generation_counts[ident] for ident in ids)
    # Reordering must not rewrite earlier chapter numbers or any historical bytes.
    service.move_chapter(second, -1)
    service = DesktopService(load_preferences(pref_path, root))
    q = service.queue
    assert [row["id"] for row in q.list()] == [second, manual, broken, last]
    verified = exported = pages = artifact_bytes = 0
    for ident in ids:
        folder, hashes, attempt, markdown_hash = first[ident]
        assert q.get(ident)["markdown_hash"] == markdown_hash
        verify_publication(folder, hashes, ident, attempt)
        for record in q.publications(ident):
            assert record["status"] == "published"
            current, expected = service.publication(ident, record["attempt"])
            verified += len(expected)
            pages += service.publication_summary(ident, record["attempt"])["pages"]
            artifact_bytes += sum((current / name).stat().st_size for name in expected)
        destination = service.export_publication(ident, root / ("export-" + ident), attempt)
        marker = json.loads((destination / "export-manifest.json").read_text(encoding="utf-8"))
        assert marker["task_id"] == ident and marker["attempt_id"] == attempt
        assert marker["artifacts"] == hashes
        assert {p.name for p in destination.iterdir()} == set(hashes) | {"export-manifest.json"}
        assert all(file_hash(destination / name) == digest for name, digest in hashes.items())
        exported += len(hashes)
    assert cli("check") == {"integrity": True}
    with sqlite3.connect(pref.database) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
    metrics = {"version": ana.__version__, "chapters": 4, "courses": 2,
               "published_revisions": 5, "verified_hashes": verified,
               "exported_hashes": exported, "pages": pages, "artifact_bytes": artifact_bytes,
               "generation_counts_before_rerender": list(generation_counts.values()),
               "extra_generation_on_recovery": 0, "workers": samples}
    (root / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print("M6 ACCEPTANCE PASS", json.dumps(metrics), flush=True)
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--channel", choices=("chrome", "msedge", "chromium"), default="chrome")
    args = parser.parse_args()
    assert ana.__version__ == "0.9.0"
    assert Path(ana.__file__).is_relative_to(Path(sys.prefix))
    assert "PYTHONPATH" not in os.environ
    exercise(args.root, channel=None if args.channel == "chromium" else args.channel,
             installed=True)


if __name__ == "__main__":
    main()
