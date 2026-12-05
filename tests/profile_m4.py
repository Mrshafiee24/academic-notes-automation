"""Profile the actual paginator on the same synthetic scientific fixture.

Usage: python tests/profile_m4.py --scale 4
Measurements are diagnostic, not a production timing guarantee.
"""
import argparse
import json
import time

from benchmark_m4 import fixture
from playwright.sync_api import sync_playwright

from academic_notes_automation.advanced_render import MATH_SCRIPT
from academic_notes_automation.render_config import settings
from academic_notes_automation.render_markup import ASSETS, KATEX, document, structured, stylesheet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--channel", default="chrome")
    args = parser.parse_args()
    # Omit the local image from this CPU-only profile; the full benchmark
    # verifies it independently. The mathematical/text fixture is unchanged.
    md = fixture(args.scale).replace("![Synthetic plot](diagram.png)", "")
    config = settings({"preset": "academic"})
    body, _ = structured(md, config)
    html = document('<main id="source">' + body + '</main><main id="pages"></main>',
                    stylesheet(config))
    script = (ASSETS / "paginate.js").read_text(encoding="utf-8")
    # Instrument the actual implementation in memory, not the package asset.
    replacements = {
        "const records = new Map();": "const stats = {probes:0, probeMs:0, markMs:0, "
        "markNodes:0, probeNodes:0}; const records = new Map();",
        "const mark = el => {": "const mark = el => { stats.markNodes++;",
        "blocks.forEach(mark);": "const markStart = performance.now(); blocks.forEach(mark); "
        "stats.markMs = performance.now()-markStart;",
        "const probe = nodes => {": "const probe = nodes => { const started = performance.now(); "
        "stats.probes++; stats.probeNodes += nodes.reduce((s,n)=>s+n.querySelectorAll('*').length+1,0);",
        "nodes.forEach(el => el.remove());": "nodes.forEach(el => el.remove()); "
        "stats.probeMs += performance.now()-started;",
        "signatures: originals, html: pages.outerHTML": "signatures: originals, "
        "html: pages.outerHTML, stats",
    }
    for old, new in replacements.items():
        assert script.count(old) == 1, old
        script = script.replace(old, new)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel)
        try:
            page = browser.new_page(offline=True, service_workers="block", bypass_csp=True,
                                    viewport={"width": 1100, "height": 1350})
            page.route("**/*", lambda route: route.abort())
            page.set_content(html)
            page.add_script_tag(content=(KATEX / "katex.min.js").read_text(encoding="utf-8"))
            count = page.evaluate(MATH_SCRIPT)
            page.evaluate("document.fonts.ready")
            start = time.perf_counter()
            result = page.evaluate(script, "semantic")
            elapsed = time.perf_counter() - start
            print(json.dumps({"scale": args.scale, "math": count,
                              "pages": len(result["pages"]), "coverage": result["coverage"],
                              "elapsed_ms": round(elapsed*1000), **result["stats"]}), flush=True)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
