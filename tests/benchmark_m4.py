"""Repeatable Windows stress acceptance using CLI, synthetic data and process-tree RSS.

Run from a fresh output directory with the selected interpreter:
python tests/benchmark_m4.py runtime/benchmark-before --scale 4
python tests/benchmark_m4.py runtime/benchmark-after --scale 4
No third-party monitoring dependency is required.
"""
import argparse
import ctypes
import json
import os
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path

import pymupdf
from playwright.sync_api import sync_playwright

from academic_notes_automation.documents import file_hash
from academic_notes_automation.queue import Queue
from academic_notes_automation.queue_artifacts import verify_publication


# Toolhelp snapshot and GetProcessMemoryInfo sample only the owned CLI tree.
# Working sets include shared pages, so the sum is not unique physical RAM.
class ProcessEntry(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("usage", wintypes.DWORD),
        ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
        ("module", wintypes.DWORD), ("threads", wintypes.DWORD),
        ("parent", wintypes.DWORD), ("priority", wintypes.LONG),
        ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260),
    ]


class MemoryCounters(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in (
            "peak_working_set", "working_set", "peak_paged", "paged",
            "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile",
        )
    ]


def sample_tree(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi = ctypes.WinDLL("psapi", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
    kernel.Process32NextW.argtypes = kernel.Process32FirstW.argtypes
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    psapi.GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD,
    ]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    parents = {}
    try:
        entry = ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        ok = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while ok:
            parents[entry.pid] = entry.parent
            ok = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    ids = {pid}
    while True:
        expanded = ids | {child for child, parent in parents.items() if parent in ids}
        if expanded == ids:
            break
        ids = expanded
    total = 0
    count = 0
    for ident in ids:
        handle = kernel.OpenProcess(0x410, False, ident)
        if handle:
            try:
                counters = MemoryCounters()
                counters.size = ctypes.sizeof(counters)
                if psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.size):
                    total += counters.working_set
                    count += 1
            finally:
                kernel.CloseHandle(handle)
    return total, count


def fixture(scale):
    n = 100 * scale
    prose = "  \n".join(
        f"نمونه {i:04d} (n = 32): **Bold_{i:04d} *Inner_{i:04d}*** "
        f"مقدار ۱۲٫۵ و 0.125، $x_i$؛" for i in range(n)
    )
    table = "| Iteration | توضیح | Gradient |\n| --- | --- | --- |\n" + "\n".join(
        f"| ROW_{i:04d} | نمونه {i} (0.125) | $x_{{{i}}}^2$ |" for i in range(n))
    code = "~~~python\ntext = '''\n" + "\n".join(
        f"LITERAL_{i:04d} = synthetic gradient update" for i in range(n)) + "\n'''\n~~~"
    items = "\n".join(f"{i}. ZERO_{i:04d} — Iteration {i}" for i in range(n))
    return ("# Synthetic numerical analysis\n\n" + prose
            + "\n\n## Matrix\n\n"
            + r"$$\begin{aligned} A&=\begin{bmatrix}1&2\\3&4\end{bmatrix}\\J&=\frac{1}{n}\sum_i x_i^2\end{aligned}$$"
            + "\n\n## Experimental table\n\n" + table + "\n\n## Code\n\n" + code
            + "\n\n## Iterations\n\n" + items
            + '\n\n![Synthetic plot](diagram.png)\n\nFigure 1 — Synthetic figure.\n\n'
            + '<img src="https://example.invalid/x" onerror="alert(1)">\n\n'
            + "[Inert link](https://example.invalid/fixture)\n\nFINAL_MARKER: پایان.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--scale", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--channel", default="chrome")
    parser.add_argument("--theme", default="light", choices=["light", "dark", "sepia"])
    parser.add_argument("--width", type=int, default=1100)
    parser.add_argument("--height", type=int, default=1350)
    args = parser.parse_args()
    if sys.platform != "win32":
        parser.error("This benchmark's process-tree sampler requires Windows")
    root = args.root.resolve()
    root.mkdir(parents=True, exist_ok=False)
    database = root / "queue.sqlite3"
    source = root / "source.txt"
    source.write_text("Synthetic academic source.", encoding="utf-8")
    assets = root / "assets"
    assets.mkdir()
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=320, height=160)
        page.draw_line((20, 130), (300, 30))
        page.get_pixmap().save(assets / "diagram.png")
    answer = root / "answer.md"
    md = fixture(args.scale)
    answer.write_text(md, encoding="utf-8", newline="\n")
    env = {**os.environ, "PYTHONUTF8": "1"}
    command = [sys.executable, "-m", "academic_notes_automation.cli", "queue",
               "--database", str(database)]
    def cli(*args):
        p = subprocess.run(command + list(map(str, args)), env=env, cwd=root,
                           capture_output=True, encoding="utf-8", timeout=120, check=False)
        assert p.returncode == 0, (args[0], p.stderr, p.stdout)
        return json.loads(p.stdout)

    task = cli("add", source, "--provider", "manual", "--preset", "academic",
               "--channel", args.channel, "--asset-root", assets, "--output", root / "out",
               "--theme", args.theme, "--width", args.width, "--height", args.height)["id"]
    assert cli("run") == [{"id": task, "status": "Awaiting User"}]
    cli("supply", task, answer)
    start = time.perf_counter()
    peak = samples = max_processes = 0
    with ((root / "worker.log").open("w+", encoding="utf-8") as log,
          subprocess.Popen(command + ["run"], cwd=root, env=env,
                           stdout=log, stderr=subprocess.STDOUT) as worker):
        while worker.poll() is None:
            rss, count = sample_tree(worker.pid)
            peak = max(peak, rss)
            max_processes = max(max_processes, count)
            samples += 1
            if time.perf_counter() - start > 900:
                # Terminate only the owned worker tree, never other Chrome processes.
                subprocess.run(["taskkill", "/PID", str(worker.pid), "/T", "/F"],
                               capture_output=True, check=False)
                raise RuntimeError("Benchmark exceeded 900 seconds")
            time.sleep(.25)
        elapsed = time.perf_counter() - start
        log.seek(0)
        assert worker.returncode == 0, log.read()
    q = Queue(database)
    t = q.get(task)
    assert t["status"] == "Completed" and q.check_integrity()
    assert cli("verify", task) == {"verified": True}
    folder = Path(t["output_dir"])
    hashes = json.loads(t["artifacts"])
    manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
    layout = manifest["layout"]
    verify_publication(folder, hashes, task, manifest["attempt_id"])
    n = args.scale * 100
    assert layout["math_count"] == 2*n+1
    assert file_hash(folder / "notes.md") == file_hash(answer)
    assert sum(e["new"] == "Generating" for e in q.history(task)) == 1
    assert cli("run") == []
    with pymupdf.open(folder / "notes.pdf") as pdf:
        assert len(pdf) == len(layout["pages"])
        assert all(p.get_text().strip() for p in pdf)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel)
        try:
            page = browser.new_page(offline=True, service_workers="block")
            requests = []
            page.on("request", lambda r: requests.append(r.url))
            page.route("**/*", lambda route: route.abort())
            page.set_content((folder / "notes.html").read_text(encoding="utf-8"))
            page.evaluate("document.fonts.ready")
            data = page.evaluate("""() => ({
                rows:[...document.querySelectorAll('tbody tr')].map(n=>n.cells[0].textContent),
                inner:[...document.querySelectorAll('strong em')].map(n=>n.textContent),
                breaks:document.querySelectorAll('p br').length,
                code:[...document.querySelectorAll('pre code')].map(n=>n.textContent).join(''),
                lists:[...document.querySelectorAll('.inner > ol')].map(n=>[n.start,n.children.length]),
                atoms:[...document.querySelectorAll('.ana-math,img')].map(n=>Number(n.dataset.atom)),
                nodes:document.querySelectorAll('*').length,
                unsafe:document.scripts.length + document.querySelectorAll('a[href],[onerror]').length
            })""")
            assert not [r for r in requests if r.startswith(("http:", "https:", "file:"))]
        finally:
            browser.close()
    assert data["rows"] == [f"ROW_{i:04d}" for i in range(n)]
    assert data["inner"] == [f"Inner_{i:04d}" for i in range(n)]
    assert data["breaks"] == n-1
    assert data["code"] == "text = '''\n" + "\n".join(
        f"LITERAL_{i:04d} = synthetic gradient update" for i in range(n)) + "\n'''\n"
    offset = 0
    for first, count in data["lists"]:
        assert first == offset
        offset += count
    assert offset == n and data["atoms"] == list(range(1, 2*n+3))
    assert data["unsafe"] == 0
    metrics = {
        "scale": args.scale, "fixture_sha256": file_hash(answer),
        "geometry": [args.width, args.height, 24], "theme": args.theme,
        "engine": layout["engine_sha256"], "pages": len(layout["pages"]),
        "math": layout["math_count"], "nodes": data["nodes"], "hashes": len(hashes),
        "elapsed_seconds": round(elapsed, 2), "sampled_tree_working_set_mib": round(peak/2**20, 1),
        "samples": samples, "max_processes": max_processes,
        "artifact_bytes": sum(f.stat().st_size for f in folder.iterdir()),
        "content_sha256": layout["content_sha256"], "html_sha256": hashes["notes.html"],
        "folder": str(folder), "page_blocks": layout["pages"],
    }
    assert samples > 0 and peak > 0
    (root / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(json.dumps({k:v for k,v in metrics.items() if k != "page_blocks"}), flush=True)


if __name__ == "__main__":
    main()
