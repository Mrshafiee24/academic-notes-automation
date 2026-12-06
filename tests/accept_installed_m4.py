"""Run with the installed ANA wheel and no checkout on PYTHONPATH.

This explicit acceptance harness creates only synthetic local artifacts.
Usage: python -I accept_installed_m4.py NEW_OUTPUT_DIRECTORY
"""
import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pymupdf
from playwright.sync_api import sync_playwright

import academic_notes_automation as ana
from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_artifacts import validate_png, verify_publication


def fixture():
    prose = "  \n".join(
        f"نمونه {i:03d}: مقدار ۱۲٫۵ و 0.125 (n = 32)، "
        f"***nested_{i:03d}*** با شناسه `CODE_TOKEN_{i:03d}` و $x_i$؛"
        for i in range(100)
    )
    table = "| Iteration | توضیح | Gradient |\n| --- | --- | --- |\n" + "\n".join(
        f"| ROW_{i:03d} | نمونه {i}، مقدار ۱۲٫۵ | $x_{{{i}}}^2$ |" for i in range(85))
    code = "~~~python\ntext = '''\n" + "\n".join(
        f"LITERAL_{i:03d} = synthetic gradient update" for i in range(95)) + "\n'''\n~~~"
    items = "\n".join(f"{i}. ZERO_{i:03d} — Iteration {i}" for i in range(80))
    return (
        "### تحلیل عددی — Numerical Analysis\n\n" + prose
        + "\n\n### Scientific matrix\n\n"
        + r"$$A=\begin{bmatrix}1&2\\3&4\end{bmatrix},\quad J=\frac{1}{n}\sum_i x_i^2$$"
        + "\n\n### Experimental table\n\n" + table
        + "\n\n### Algorithm\n\n" + code
        + "\n\n### Iterations\n\n" + items
        + "\n\n![Synthetic plot](diagram.png)\n\nFigure 1 — Synthetic figure.\n\n"
        + '<script>globalThis.unsafeFixture = true</script>\n\n'
        + "[Inert link](https://example.invalid/fixture)\n\n"
        + "### Conclusion\n\nFINAL_MARKER: پایان فصل علمی."
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--channel", default="chrome")
    args = parser.parse_args()
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    assert Path(ana.__file__).is_relative_to(Path(sys.prefix))
    assert ana.__version__ == "0.5.0"
    assert "PYTHONPATH" not in os.environ
    pkg = Path(ana.__file__).parent
    assert (pkg / "assets/paginate.js").is_file()
    assert len(list((pkg / "assets/katex/fonts").glob("*.woff2"))) == 20
    assert not list(pkg.glob("desktop_*.py"))
    database = root / "queue.sqlite3"
    executable = Path(sys.executable).with_name("ana.exe" if sys.platform == "win32" else "ana")

    def cli(*command, code=0):
        result = subprocess.run(
            [str(executable), "queue", "--database", str(database), *map(str, command)],
            cwd=root, env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True,
            encoding="utf-8", timeout=600, check=False,
        )
        assert result.returncode == code, (command[0], result.stdout, result.stderr)
        return json.loads(result.stdout)

    def verify(task):
        assert cli("verify", task) == {"verified": True}
        record = Queue(database).get(task)
        assert record["status"] == "Completed"
        folder = Path(record["output_dir"])
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        hashes = json.loads(record["artifacts"])
        layout = manifest["layout"]
        cfg = manifest["render_config"]
        pages = layout["pages"]
        assert layout["coverage"] == "verified"
        assert layout["schema"] == 2
        assert layout["rendered_html_sha256"] == hashes["notes.html"]
        assert layout["capture_sha256"] == {
            n: h for n, h in hashes.items()
            if n not in {"notes.md", "notes.html", "manifest.json"}}
        assert layout["engine_sha256"]["pagination"] == file_hash(pkg / "assets/paginate.js")
        assert layout["engine_sha256"]["katex"] == file_hash(pkg / "assets/katex/katex.min.js")
        assert set(hashes) == {p.name for p in folder.iterdir()}
        assert all(file_hash(folder / name) == digest for name, digest in hashes.items())
        assert [p["number"] for p in pages] == list(range(1, len(pages) + 1))
        assert all(0 < p["used_height"] <= cfg["height"] - 2*cfg["padding"] + 1 for p in pages)
        for page in pages:
            assert validate_png(folder / f'{page["number"]}.png') == (cfg["width"], cfg["height"])
        with pymupdf.open(folder / "notes.pdf") as pdf:
            assert len(pdf) == len(pages)
            assert all(p.get_text().strip() for p in pdf)
        print(json.dumps({"folder": str(folder), "theme": cfg["theme"],
                          "geometry": [cfg["width"], cfg["height"], cfg["padding"]],
                          "pages": len(pages), "math": layout["math_count"],
                          "hashes": len(hashes), "warnings": layout["warnings"]}),
              flush=True)
        return folder, manifest, hashes

    assets = root / "assets"
    assets.mkdir()
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=320, height=160)
        page.draw_line((20, 130), (300, 130))
        page.draw_line((20, 130), (20, 20))
        page.draw_line((20, 120), (280, 35), color=(0.1, 0.4, 0.7), width=3)
        page.insert_text((40, 20), "Synthetic gradient", fontsize=12)
        page.get_pixmap().save(assets / "diagram.png")
    source = root / "source.txt"
    source.write_text("Synthetic numerical analysis lecture.", encoding="utf-8")
    config = root / "prompt.json"
    config.write_text(json.dumps({"context_bytes": 64000, "output_reserve_bytes": 48000}))
    task = cli("add", source, "--provider", "manual", "--template", "academic",
               "--prompt-config-file", config, "--preset", "academic", "--channel", args.channel,
               "--asset-root", assets, "--output", root / "output")["id"]
    assert cli("run") == [{"id": task, "status": "Awaiting User"}]
    marker = cli("preview", task, 1)["completion_marker"]
    answer = root / "answer.md"
    answer.write_text(fixture() + "\n\n" + marker, encoding="utf-8")
    issues = cli("supply", task, answer)["issues"]
    assert not any(i["severity"] == "error" for i in issues), issues
    cli("run")
    original, manifest, hashes = verify(task)
    assert len(manifest["layout"]["pages"]) >= 5
    assert [b["block"] for b in manifest["layout"]["pages"][0]["blocks"]][:4] == [1, 2, 3, 4]
    assert manifest["layout"]["math_count"] == 186
    assert manifest["layout"]["images"][0]["sha256"] == file_hash(assets / "diagram.png")

    def inspect(folder, expected):
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel=args.channel)
            try:
                page = browser.new_page(offline=True, service_workers="block")
                requests = []
                page.on("request", lambda r: requests.append(r.url))
                page.route("**/*", lambda route: route.abort())
                page.set_content((folder / "notes.html").read_text(encoding="utf-8"))
                page.evaluate("document.fonts.ready")
                actual = page.evaluate("""() => ({
                    rows: [...document.querySelectorAll('tbody tr')].map(n=>n.cells[0].textContent),
                    nested: [...document.querySelectorAll('strong em,em strong')].map(n=>n.textContent),
                    identifiers: [...document.querySelectorAll('p code')].map(n=>n.textContent),
                    breaks: document.querySelectorAll('.inner p br').length,
                    lists: [...document.querySelectorAll('.inner > ol')].map(n=>[n.start,n.children.length]),
                    code: [...document.querySelectorAll('.inner > pre code')].map(n=>n.textContent).join(''),
                    atoms: [...document.querySelectorAll('.ana-math,img')].map(n=>Number(n.dataset.atom)),
                    entries: [...document.querySelectorAll('.sheet')].map(s=>({
                        number:Number(s.dataset.page),
                        blocks:[...s.firstElementChild.children].map(n=>({
                            block:Number(n.dataset.block), fragment:Number(n.dataset.fragment)
                        }))
                    })),
                    unsafe: document.scripts.length + document.querySelectorAll('a[href],[onerror]').length,
                    image: document.images[0].naturalWidth,
                    image_page: Number(document.images[0].closest('.sheet').dataset.page),
                    final: document.querySelector('#pages').textContent.includes('FINAL_MARKER')
                })""")
                assert not [r for r in requests if r.startswith(("http:", "https:", "file:"))]
            finally:
                browser.close()
        assert actual["rows"] == [f"ROW_{i:03d}" for i in range(85)]
        assert actual["nested"] == [f"nested_{i:03d}" for i in range(100)]
        assert actual["identifiers"] == [f"CODE_TOKEN_{i:03d}" for i in range(100)]
        assert actual["breaks"] == 99
        assert actual["code"] == "text = '''\n" + "\n".join(
            f"LITERAL_{i:03d} = synthetic gradient update" for i in range(95)) + "\n'''\n"
        offset = 0
        for start, count in actual["lists"]:
            assert start == offset
            offset += count
        assert offset == 80
        assert actual["atoms"] == list(range(1, 188))
        assert actual["entries"] == [
            {k: p[k] for k in ("number", "blocks")} for p in expected["layout"]["pages"]]
        assert actual["unsafe"] == 0 and actual["image"] == 320 and actual["final"]
        return actual["image_page"]

    inspect(original, manifest)
    cli("rerender", task, "--theme", "dark", "--width", 900, "--height", 1100)
    cli("run")
    dark, updated, dark_hashes = verify(task)
    inspect(dark, updated)
    assert dark_hashes["notes.md"] == hashes["notes.md"]
    assert updated["generation"] == manifest["generation"]
    assert all(file_hash(original / name) == digest for name, digest in hashes.items())
    cli("rerender", task, "--selected-pages", 2)
    cli("run")
    selected_folder, selected, selected_hashes = verify(task)
    assert selected["layout"]["selection"]["pages"] == [2]
    assert all(selected_hashes[n] == h for n,h in dark_hashes.items()
               if n not in {"2.png", "manifest.json"})
    q = Queue(database)
    # Exercise the installed CLI's rejection of a consistently rehashed
    # artifact set. Only this disposable synthetic acceptance database is
    # altered; restore its original records and files even on failure.
    html = selected_folder / "notes.html"
    manifest_path = selected_folder / "manifest.json"
    original_html = html.read_bytes()
    original_manifest = manifest_path.read_bytes()
    assert b"<br>" in original_html
    try:
        html.write_bytes(original_html.replace(b"<br>", b"", 1))
        damaged = json.loads(original_manifest)
        damaged["artifacts"]["notes.html"] = file_hash(html)
        manifest_path.write_text(json.dumps(damaged), encoding="utf-8")
        damaged_hashes = damaged["artifacts"] | {"manifest.json": file_hash(manifest_path)}
        with q.transaction() as db:
            db.execute("UPDATE queue_tasks SET artifacts=? WHERE id=?",
                       (json.dumps(damaged_hashes), task))
            db.execute("UPDATE publications SET hashes=? WHERE attempt=?",
                       (json.dumps(damaged_hashes), selected["attempt_id"]))
        result = subprocess.run(
            [str(executable), "queue", "--database", str(database), "verify", task],
            cwd=root, env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True,
            encoding="utf-8", timeout=120, check=False,
        )
        assert result.returncode == 2 and "validated renderer snapshot" in result.stderr
        print("INSTALLED CLI REJECTED REHASHED STRUCTURAL CORRUPTION", flush=True)
    finally:
        html.write_bytes(original_html)
        manifest_path.write_bytes(original_manifest)
        with q.transaction() as db:
            db.execute("UPDATE queue_tasks SET artifacts=? WHERE id=?",
                       (json.dumps(selected_hashes), task))
            db.execute("UPDATE publications SET hashes=? WHERE attempt=?",
                       (json.dumps(selected_hashes), selected["attempt_id"]))
    assert cli("verify", task) == {"verified": True}
    # A structurally valid but wrong page must not become trusted merely by
    # refreshing ordinary artifact hashes. Preserve the renderer capture record.
    wrong_page = selected_folder / "2.png"
    original_page = wrong_page.read_bytes()
    replacement = (selected_folder / "1.png").read_bytes()
    assert replacement != original_page
    try:
        wrong_page.write_bytes(replacement)
        damaged = json.loads(original_manifest)
        damaged["artifacts"]["2.png"] = file_hash(wrong_page)
        manifest_path.write_text(json.dumps(damaged), encoding="utf-8")
        damaged_hashes = damaged["artifacts"] | {"manifest.json": file_hash(manifest_path)}
        with q.transaction() as db:
            db.execute("UPDATE queue_tasks SET artifacts=? WHERE id=?",
                       (json.dumps(damaged_hashes), task))
            db.execute("UPDATE publications SET hashes=? WHERE attempt=?",
                       (json.dumps(damaged_hashes), selected["attempt_id"]))
        result = subprocess.run(
            [str(executable), "queue", "--database", str(database), "verify", task],
            cwd=root, env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True,
            encoding="utf-8", timeout=120, check=False)
        assert result.returncode == 2 and "Capture differs from renderer snapshot" in result.stderr
        print("INSTALLED CLI REJECTED REHASHED CAPTURE CORRUPTION", flush=True)
    finally:
        wrong_page.write_bytes(original_page)
        manifest_path.write_bytes(original_manifest)
        with q.transaction() as db:
            db.execute("UPDATE queue_tasks SET artifacts=? WHERE id=?",
                       (json.dumps(selected_hashes), task))
            db.execute("UPDATE publications SET hashes=? WHERE attempt=?",
                       (json.dumps(selected_hashes), selected["attempt_id"]))
    assert cli("verify", task) == {"verified": True}
    # Replace the authorized image with another valid image of the same
    # dimensions. The old publication embeds its own immutable image bytes.
    asset = assets / "diagram.png"
    old_image = selected["layout"]["images"][0]["sha256"]
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=320, height=160)
        page.draw_line((20, 130), (300, 130))
        page.draw_line((20, 130), (20, 20))
        page.draw_line((20, 35), (280, 120), color=(0.7, 0.2, 0.1), width=3)
        page.insert_text((40, 20), "Updated synthetic gradient", fontsize=12)
        page.get_pixmap().save(asset)
    assert file_hash(asset) != old_image
    cli("rerender", task, "--selected-pages", 2)
    assert cli("run", code=1) == [{"id": task, "status": "Failed"}]
    assert "Layout changed; rerender the entire chapter" in q.get(task)["error"]
    assert q.get(task)["output_dir"] == str(selected_folder)
    assert cli("verify", task) == {"verified": True}
    assert all(file_hash(selected_folder / n) == h for n, h in selected_hashes.items())
    cli("rerender", task)
    cli("run")
    fresh_folder, fresh, fresh_hashes = verify(task)
    assert fresh["layout"]["images"][0]["sha256"] == file_hash(asset)
    assert fresh["generation"] == manifest["generation"]
    assert fresh_hashes["notes.md"] == hashes["notes.md"]
    image_page = inspect(fresh_folder, fresh)
    cli("rerender", task, "--selected-pages", image_page)
    cli("run")
    recaptured_folder, recaptured, recaptured_hashes = verify(task)
    assert recaptured["layout"]["selection"] == {
        "pages": [image_page], "source_attempt": fresh["attempt_id"]}
    assert all(recaptured_hashes[n] == h for n, h in fresh_hashes.items()
               if n not in {f"{image_page}.png", "manifest.json"})
    assert inspect(recaptured_folder, recaptured) == image_page
    # Fail on a missing resource without invalidating the current publication.
    saved_asset = asset.with_suffix(".saved")
    asset.rename(saved_asset)
    try:
        cli("rerender", task, "--theme", "sepia")
        assert cli("run", code=1) == [{"id": task, "status": "Failed"}]
        assert "Missing or redirected image" in q.get(task)["error"]
        assert q.get(task)["output_dir"] == str(recaptured_folder)
        assert cli("verify", task) == {"verified": True}
    finally:
        saved_asset.rename(asset)
    # Retry with the installed package in a separate process. Interrupt both
    # after the actual durable manifest write and after publication rename.
    cli("retry", task)
    child = """
import os
import sys
from pathlib import Path
from academic_notes_automation import queue as queue_module
from academic_notes_automation.queue import Queue
rename = Path.rename
write = queue_module.write_durable
phase = sys.argv[2]
def interrupt_write(path, text):
    write(path, text)
    if path.name == "manifest.json":
        os._exit(38)
def interrupt(path, target):
    result = rename(path, target)
    if path.name.startswith(".partial-"):
        os._exit(37)
    return result
if phase == "flush":
    queue_module.write_durable = interrupt_write
else:
    Path.rename = interrupt
Queue(Path(sys.argv[1])).run()
"""
    def run_child(code, phase, expected):
        result = subprocess.run(
            [sys.executable, "-I", "-c", code, str(database), phase], cwd=root,
            env={**os.environ, "PYTHONUTF8": "1"}, capture_output=True,
            encoding="utf-8", timeout=600, check=False)
        assert result.returncode == expected, (phase, result.stderr, result.stdout)

    run_child(child, "flush", 38)
    flushed = q.get(task)
    assert flushed["status"] == "Rendering" and flushed["output_dir"] == str(recaptured_folder)
    staged = next(p for p in q.publications(task) if p["attempt"] == flushed["attempt"])
    assert staged["status"] == "staging" and staged["hashes"] is None
    staging = Path(staged["root"]) / (".partial-" + task + "-" + staged["attempt"])
    assert (staging / "manifest.json").is_file()
    assert not (Path(staged["root"]) / (task + "-" + staged["attempt"])).exists()
    assert cli("verify", task) == {"verified": True}
    run_child(child, "rename", 37)
    assert next(p for p in q.publications(task) if p["attempt"] == staged["attempt"])["status"] == "abandoned"
    interrupted = q.get(task)
    assert interrupted["status"] == "Exporting"
    assert interrupted["output_dir"] == str(recaptured_folder)
    corrupted = next(p for p in q.publications(task) if p["attempt"] == interrupted["attempt"])
    assert corrupted["status"] == "prepared"
    # Fault injection at the newly protected recovery-only boundary: mutate
    # the prepared directory after its structural verification returns.
    corrupt_recovery = """
import sys
from pathlib import Path
from academic_notes_automation import queue as queue_module
from academic_notes_automation.queue import Queue
q = Queue(Path(sys.argv[1]))
ident = sys.argv[2]
task = q.get(ident)
final = Path(task["output_root"]) / (ident + "-" + task["attempt"])
verify = queue_module.verify_publication
injected = []
def mutate(directory, *args, **kwargs):
    verify(directory, *args, **kwargs)
    if directory == final:
        target = directory / "2.png"
        previous = target.read_bytes()
        replacement = (directory / "1.png").read_bytes()
        assert previous != replacement
        target.write_bytes(replacement)
        injected.append(True)
queue_module.verify_publication = mutate
assert q.run() == [ident] and injected == [True]
assert q.get(ident)["status"] == "Failed"
"""
    run_child(corrupt_recovery, task, 0)
    assert q.get(task)["status"] == "Failed"
    assert q.get(task)["error"] == "ArtifactRecoveryError"
    assert q.get(task)["output_dir"] == str(recaptured_folder)
    assert next(p for p in q.publications(task) if p["attempt"] == corrupted["attempt"])["status"] == "abandoned"
    assert cli("verify", task) == {"verified": True}
    assert cli("run") == []
    assert all(file_hash(recaptured_folder / n) == h for n, h in recaptured_hashes.items())
    print("INSTALLED CLI REJECTED MUTATED PREPARED RECOVERY AFTER EXIT 38/37", flush=True)
    cli("retry", task)
    run_child(child, "rename", 37)
    pending = q.get(task)
    assert pending["status"] == "Exporting"
    assert pending["output_dir"] == str(recaptured_folder)
    prepared = next(p for p in q.publications(task) if p["attempt"] == pending["attempt"])
    assert prepared["status"] == "prepared"
    final = Path(prepared["root"]) / (task + "-" + prepared["attempt"])
    prepared_hashes = json.loads(prepared["hashes"])
    assert final.is_dir()
    verify_publication(final, prepared_hashes, task, prepared["attempt"])
    count = len(q.publications(task))
    assert cli("run") == [{"id": task, "status": "Completed"}]
    recovered_folder, recovered, recovered_hashes = verify(task)
    assert recovered_folder == final and recovered_hashes == prepared_hashes
    assert len(q.publications(task)) == count
    assert recovered["layout"]["images"][0]["sha256"] == file_hash(asset)
    assert recovered["generation"] == manifest["generation"]
    assert recovered_hashes["notes.md"] == hashes["notes.md"]
    assert inspect(recovered_folder, recovered) >= 1
    assert all(file_hash(recaptured_folder / n) == h for n, h in recaptured_hashes.items())
    print("INSTALLED CLI RECOVERED EXACT PREPARED CAPTURES AFTER EXIT 37", flush=True)
    published = [p for p in q.publications(task) if p["status"] == "published"]
    assert len(published) == 6
    for record in published:
        folder = Path(record["root"]) / (task + "-" + record["attempt"])
        verify_publication(folder, json.loads(record["hashes"]), task, record["attempt"])
    print(json.dumps({"resource_replacement": "verified", "image_page": image_page,
                      "previous_image": old_image, "updated_image": file_hash(asset),
                      "published_revisions": len(published),
                      "verified_hashes": sum(len(json.loads(p["hashes"])) for p in published)}),
          flush=True)
    assert sum(e["new"] == "Generating" for e in q.history(task)) == 1
    assert q.check_integrity() and cli("run") == []
    print("INSTALLED M4 COMPLEX ACCEPTANCE PASS", flush=True)


if __name__ == "__main__":
    main()
