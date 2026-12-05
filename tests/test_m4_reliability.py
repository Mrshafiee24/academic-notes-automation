"""Storage and commit failure recovery using disposable scientific publications."""
import errno
import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

import pytest
from test_advanced_render import enqueue, render, supply
from test_render_hardening import inspect_html

from academic_notes_automation import queue as queue_module
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_artifacts import verify_publication
from academic_notes_automation.render_config import RenderError


@pytest.mark.parametrize("failure", ["disk_full", "rename_denied", "commit_failure"])
def test_storage_failure_preserves_previous_revision(tmp_path, monkeypatch, failure):
    q = Queue(tmp_path / "db.sqlite3")
    ident = enqueue(q, tmp_path, versioned=True, config={
        "preset": "academic", "width": 900, "height": 1100, "theme": "sepia",
    })
    md = "### Synthetic model\n\n" + "\n\n".join(
        f"Scientific observation {i:03d}: " + "gradient update $x_i$. " * 8
        for i in range(20))
    supply(q, ident, md, versioned=True)
    assert q.run() == [ident] and q.verify(ident)
    previous = q.get(ident)
    folder = Path(previous["output_dir"])
    hashes = json.loads(previous["artifacts"])
    q.control(ident, "rerender", render_config={"theme": "dark"})
    fault = []
    original_write = queue_module.write_durable
    original_rename = Path.rename
    original_transaction = Queue.transaction

    def write(path, content):
        if path.name == "manifest.json":
            # Simulate a short write followed by ENOSPC, on a private staging file.
            path.write_bytes(b'{"partial":')
            fault.append("disk_full")
            raise OSError(errno.ENOSPC, "Synthetic disk full")
        return original_write(path, content)

    def rename(path, target):
        if path.name.startswith(".partial-") and Path(target).parent == path.parent:
            fault.append("rename_denied")
            raise PermissionError(errno.EACCES, "Synthetic rename denied")
        return original_rename(path, target)

    @contextmanager
    def transaction(queue):
        with original_transaction(queue) as db:
            yield db
            if fault:
                return
            row = db.execute(
                "SELECT output_dir,status FROM queue_tasks WHERE id=?", (ident,)).fetchone()
            if row and row["status"] == "Completed" and row["output_dir"] != str(folder):
                # Roll back the actual SQLite transaction after filesystem rename.
                fault.append("commit_failure")
                raise sqlite3.OperationalError("Synthetic commit failure")

    with monkeypatch.context() as patch:
        if failure == "disk_full":
            patch.setattr(queue_module, "write_durable", write)
        elif failure == "rename_denied":
            patch.setattr(Path, "rename", rename)
        else:
            patch.setattr(Queue, "transaction", transaction)
        if failure == "commit_failure":
            with pytest.raises(sqlite3.OperationalError, match="Synthetic commit failure"):
                q.run()
        else:
            assert q.run() == [ident]
    assert fault == [failure]
    reopened = Queue(q.database)
    current = reopened.get(ident)
    assert current["output_dir"] == str(folder)
    assert current["markdown_hash"] == previous["markdown_hash"]
    assert reopened.verify(ident)
    assert all(file_hash(folder / n) == h for n,h in hashes.items())
    records = reopened.publications(ident)
    assert len(records) == 2 and records[0]["status"] == "published"
    if failure == "commit_failure":
        assert current["status"] == "Exporting" and records[1]["status"] == "prepared"
        prepared = Path(records[1]["root"]) / (ident + "-" + records[1]["attempt"])
        assert prepared.is_dir()
        assert reopened.run() == [ident]
        assert reopened.get(ident)["output_dir"] == str(prepared)
        assert len(reopened.publications(ident)) == 2
    else:
        assert current["status"] == "Failed" and records[1]["status"] == "abandoned"
        reopened.control(ident, "retry")
        assert reopened.run() == [ident]
        assert len(reopened.publications(ident)) == 3
    assert reopened.verify(ident) and reopened.check_integrity()
    assert reopened.get(ident)["status"] == "Completed"
    assert sum(e["new"] == "Generating" for e in reopened.history(ident)) == 1
    assert reopened.get(ident)["markdown_hash"] == previous["markdown_hash"]
    assert reopened.run() == []
    for record in reopened.publications(ident):
        if record["status"] == "published":
            publication = Path(record["root"]) / (ident + "-" + record["attempt"])
            verify_publication(publication, json.loads(record["hashes"]), ident, record["attempt"])


def test_large_nested_ordered_lists_keep_every_number(tmp_path):
    # Different nested start values must not share a cached parent index.
    lines = []
    for i in range(160):
        prefix = f"{i}. "
        indent = " " * len(prefix)
        lines.extend([prefix + f"Outer_{i:03d} — نمونه {i}", "",
                      indent + f"7. Inner_{i:03d}_A",
                      indent + f"8. Inner_{i:03d}_B"])
    md = "# Nested algorithm\n\n" + "\n".join(lines)
    stage, _, _, layout = render(tmp_path, md, width=900, height=1100,
                                 theme="dark", format="png")
    data = inspect_html(stage / "notes.html", """() =>
        [...document.querySelectorAll('.inner > ol')].map(ol=>({
            start:ol.start, children:[...ol.children].map(li=>({
                text:li.querySelector(':scope > p').textContent.trim(),
                nested:[...li.querySelectorAll(':scope > ol')].map(n=>({
                    start:n.start, items:[...n.children].map(c=>c.textContent.trim())
                }))
            }))
        }))""")
    offset = 0
    for part in data:
        assert part["start"] == offset
        for item in part["children"]:
            assert item["text"] == f"Outer_{offset:03d} — نمونه {offset}"
            assert item["nested"] == [{"start": 7, "items": [
                f"Inner_{offset:03d}_A", f"Inner_{offset:03d}_B"]}]
            offset += 1
    assert offset == 160
    assert len(layout["pages"]) > 5 and layout["coverage"] == "verified"


def test_late_indivisible_math_in_large_table_is_rejected(tmp_path):
    rows = [f"| ROW_{i:03d} | $x_{{{i}}}^2$ | 42 |" for i in range(100)]
    formula = r"\frac{" + "+".join(f"x_{{{i}}}" for i in range(25)) + "}{n}"
    rows.append(f"| FINAL_ROW | ${formula}$ | NEXT_CELL |")
    md = "| Iteration | Equation | Result |\n| --- | --- | --- |\n" + "\n".join(rows)
    with pytest.raises(RenderError, match="LAYOUT_(CELL_OVERFLOW|UNSPLITTABLE|COMMIT_OVERFLOW)"):
        render(tmp_path, md, width=1100, height=1350, format="png")
    assert not list((tmp_path / "stage").glob("*.png"))
    assert (tmp_path / "stage" / "notes.md").read_text(encoding="utf-8") == md
