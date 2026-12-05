"""Verify migration of a historical synthetic M4 acceptance database.

Usage: python -I accept_historical_m4.py OLD_SYNTHETIC_DB NEW_DIRECTORY TASK_ID
Use only completed, synthetic test fixtures. The original DB and artifacts
are read-only inputs; the copied database's output paths are relocated.
"""
import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_artifacts import verify_publication
from academic_notes_automation.render_markup import ASSETS


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("task")
    args = parser.parse_args()
    source = args.database.resolve(strict=True)
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    database = root / "queue.sqlite3"
    output = root / "out"
    output.mkdir()
    with (closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src,
          closing(sqlite3.connect(database)) as dst):
        src.backup(dst)
    q = Queue(database)
    t = q.get(args.task)
    assert t["status"] == "Completed"
    assert all(x["status"] == "Completed" for x in q.list())
    # Relocate published revisions for every task in the copied database.
    originals = []
    with q.transaction() as db:
        for record in db.execute("SELECT * FROM publications").fetchall():
            assert record["status"] == "published"
            old = Path(record["root"]) / (record["task_id"] + "-" + record["attempt"])
            hashes = json.loads(record["hashes"])
            verify_publication(old, hashes, record["task_id"], record["attempt"])
            new = output / old.name
            shutil.copytree(old, new)
            originals.append((old, new, hashes))
            db.execute("UPDATE publications SET root=? WHERE attempt=?",
                       (str(output), record["attempt"]))
            db.execute("UPDATE queue_tasks SET output_dir=? WHERE output_dir=?",
                       (str(new), str(old)))
        db.execute("UPDATE queue_tasks SET output_root=?", (str(output),))
    for task in q.list():
        assert q.verify(task["id"])
    ident = args.task
    old_folder = Path(q.get(ident)["output_dir"])
    old_manifest = json.loads((old_folder / "manifest.json").read_text(encoding="utf-8"))
    old_layout = old_manifest["layout"]
    schema = old_layout["schema"]
    assert schema in (1, 2)
    assert old_layout["engine_sha256"]["pagination"] != file_hash(ASSETS / "paginate.js")
    assert len(old_layout["pages"]) >= 2
    markdown_hash = t["markdown_hash"]
    generation = sum(e["new"] == "Generating" for e in q.history(ident))
    count = len(q.publications(ident))
    executable = Path(sys.executable).with_name("ana.exe" if sys.platform == "win32" else "ana")

    def cli(*command, code=0):
        result = subprocess.run(
            [str(executable), "queue", "--database", str(database), *map(str, command)],
            cwd=root, env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True,
            encoding="utf-8", timeout=600, check=False,
        )
        assert result.returncode == code, (command[0], result.stderr, result.stdout)
        return json.loads(result.stdout)

    cli("rerender", ident, "--selected-pages", 2)
    assert cli("run", code=1) == [{"id": ident, "status": "Failed"}]
    assert "Layout changed; rerender the entire chapter" in q.get(ident)["error"]
    assert q.get(ident)["output_dir"] == str(old_folder)
    assert cli("verify", ident) == {"verified": True}
    cli("rerender", ident)
    assert cli("run") == [{"id": ident, "status": "Completed"}]
    assert cli("verify", ident) == {"verified": True}
    full = q.get(ident)
    full_folder = Path(full["output_dir"])
    full_manifest = json.loads((full_folder / "manifest.json").read_text(encoding="utf-8"))
    assert full_manifest["layout"]["schema"] == 2
    assert full_manifest["layout"]["engine_sha256"]["pagination"] == file_hash(ASSETS / "paginate.js")
    assert full_manifest["layout"]["content_sha256"] == old_layout["content_sha256"]
    assert full_manifest.get("generation") == old_manifest.get("generation")
    cli("rerender", ident, "--selected-pages", 2)
    assert cli("run") == [{"id": ident, "status": "Completed"}]
    assert cli("verify", ident) == {"verified": True}
    last = q.get(ident)
    last_folder = Path(last["output_dir"])
    last_manifest = json.loads((last_folder / "manifest.json").read_text(encoding="utf-8"))
    assert last_manifest["layout"]["selection"]["source_attempt"] == full_manifest["attempt_id"]
    assert last_manifest["layout"]["selection"]["pages"] == [2]
    full_hashes, selected_hashes = json.loads(full["artifacts"]), json.loads(last["artifacts"])
    assert all(selected_hashes[n] == h for n,h in full_hashes.items()
               if n not in {"2.png", "manifest.json"})
    assert last["markdown_hash"] == markdown_hash
    assert sum(e["new"] == "Generating" for e in q.history(ident)) == generation
    assert len(q.publications(ident)) == count + 3
    assert q.check_integrity() and cli("run") == []
    for old, new, hashes in originals:
        assert all(file_hash(old / n) == file_hash(new / n) == h for n,h in hashes.items())
    print(json.dumps({"historical_schema": schema, "pages_before": len(old_layout["pages"]),
                      "pages_after": len(full_manifest["layout"]["pages"]),
                      "historical_publications_preserved": len(originals),
                      "generations": generation, "new_generations": 0,
                      "old_selection_rejected": True, "full_and_selected_verified": True}),
          flush=True)


if __name__ == "__main__":
    main()
