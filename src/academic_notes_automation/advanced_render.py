"""Advanced offline academic rendering using one headless Chromium session."""
from __future__ import annotations

import json
import re
import shutil
from hashlib import sha256
from pathlib import Path

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import sync_playwright

from .documents import file_hash
from .queue_artifacts import sync_file, validate_png, write_durable
from .render_config import RenderError, settings
from .render_markup import ASSETS, KATEX, document, structured, stylesheet

MATH_SCRIPT = """
() => {
    const nodes = [...document.querySelectorAll('.ana-math')];
    for (const [i, node] of nodes.entries()) {
        try {
            katex.render(node.textContent, node, {
                displayMode: node.dataset.mode === 'display',
                throwOnError: true, trust: false, strict: 'error',
                maxExpand: 1000, maxSize: 20, output: 'htmlAndMathml'
            });
        } catch (_) {
            throw Error('MATH_INVALID:' + (i + 1));
        }
    }
    return nodes.length;
}
"""


def platform_fonts(page) -> list[dict]:
    """Record actual Chromium font families used in representative visible blocks."""
    session = page.context.new_cdp_session(page)
    try:
        session.send("DOM.enable")
        session.send("CSS.enable")
        root = session.send("DOM.getDocument")["root"]["nodeId"]
        nodes = session.send("DOM.querySelectorAll", {
            "nodeId": root, "selector": ".inner h1,.inner h2,.inner p,.inner td,.inner code,.katex-html span:not(:has(*))"
        })["nodeIds"]
        families = set()
        for node in nodes[:64]:
            for font in session.send("CSS.getPlatformFontsForNode", {"nodeId": node})["fonts"]:
                if font["glyphCount"]:
                    families.add((font["familyName"], font["isCustomFont"]))
        return [{"family": family, "bundled": custom} for family, custom in sorted(families)]
    finally:
        session.detach()


def render_advanced(markdown: str, directory: Path, config: dict,
                    channel: str | None = None, *,
                    previous: Path | None = None,
                    previous_manifest_sha256: str | None = None) -> tuple[tuple[str, ...], dict]:
    config = settings(config)
    if config.get("preset") != "academic":
        raise RenderError("Academic preset required")
    if directory.resolve() != directory or not directory.is_dir():
        raise RenderError("Invalid render directory")
    # Require a fresh staging directory, with only canonical Markdown allowed.
    if any(p.name != "notes.md" for p in directory.iterdir()):
        raise RenderError("Render destination is not empty")
    selected = config["selected_pages"]
    prior = None
    if selected:
        if previous is None or previous.resolve() != previous or not previous.is_dir():
            raise RenderError("Selective rendering requires a verified previous publication")
        manifest_path = previous / "manifest.json"
        if manifest_path.resolve() != manifest_path or not manifest_path.is_file():
            raise RenderError("Missing or redirected previous manifest")
        snapshot = manifest_path.read_bytes()
        if sha256(snapshot).hexdigest() != previous_manifest_sha256:
            raise RenderError("Previous manifest digest mismatch")
        prior = json.loads(snapshot.decode("utf-8"))
        prior_config = settings(prior["render_config"])
        if (prior_config | {"selected_pages": []}) != (config | {"selected_pages": []}):
            raise RenderError("Selective rendering requires unchanged layout settings")
        if prior["artifacts"]["notes.md"] != sha256(markdown.encode("utf-8")).hexdigest():
            raise RenderError("Selective rendering requires unchanged Markdown")
        if max(selected) > len(prior["layout"]["pages"]):
            raise RenderError("Selected page does not exist")
    body, images = structured(markdown, config)
    css = stylesheet(config)
    # Hash the very same byte snapshots supplied to Chromium.
    katex_script = (KATEX / "katex.min.js").read_bytes()
    pagination_script = (ASSETS / "paginate.js").read_bytes()
    w, h = config["width"], config["height"]
    html = document('<main id="source">' + body + '</main><main id="pages"></main>', css)
    names = ["notes.md", "notes.html"]
    with sync_playwright() as playwright:
        options = {"headless": True}
        if channel:
            options["channel"] = channel
        try:
            browser = playwright.chromium.launch(**options)
        except BrowserError:
            raise RenderError("Browser launch failed; install Chromium or select installed Chrome") from None
        try:
            page = browser.new_page(viewport={"width": w, "height": h},
                                    device_scale_factor=1, bypass_csp=True,
                                    offline=True, service_workers="block")
            page.set_default_timeout(30000)
            page.route("**/*", lambda route: route.abort())
            page.set_content(html, wait_until="load")
            page.add_script_tag(content=katex_script.decode("utf-8"))
            math_count = page.evaluate(MATH_SCRIPT)
            page.evaluate("""async () => {
                await document.fonts.ready;
                for (const image of document.images) {
                    try { await image.decode(); } catch (_) { throw Error('IMAGE_DECODE'); }
                    if (!image.naturalWidth) throw Error('IMAGE_DECODE');
                }
                if ([...document.fonts].some(font => font.status === 'error'))
                    throw Error('FONT_LOAD');
            }""")
            layout = page.evaluate(pagination_script.decode("utf-8"),
                                   config["segmentation"])
            # The exported HTML contains the rendered DOM, not executable scripts.
            final_html = document(layout.pop("html"), css)
            write_durable(directory / "notes.html", final_html)
            signature = layout.pop("signatures")
            layout["content_sha256"] = sha256(json.dumps(signature, ensure_ascii=False,
                                                  sort_keys=True).encode()).hexdigest()
            # Preserve the validated DOM serialization before capture and
            # before the queue independently digests files for publication.
            layout.update({"schema": 2, "math_count": math_count, "images": images,
                           "rendered_html_sha256": sha256(final_html.encode("utf-8")).hexdigest(),
                           "katex_version": "0.16.22", "browser_version": browser.version,
                           "fonts_sample": platform_fonts(page),
                           "engine_sha256": {
                               "katex": sha256(katex_script).hexdigest(),
                               "pagination": sha256(pagination_script).hexdigest(),
                               "css": sha256(css.encode("utf-8")).hexdigest(),
                           }})
            if prior is not None:
                # Reuse only if the entire newly measured layout and static HTML
                # match the verified historical publication exactly.
                prior_layout = {k: v for k, v in prior["layout"].items()
                                if k not in {"selection", "capture_sha256"}}
                if (prior_layout != layout or sha256(final_html.encode("utf-8")).hexdigest()
                        != prior["artifacts"]["notes.html"]):
                    raise RenderError("Layout changed; rerender the entire chapter")
                layout["selection"] = {"pages": selected, "source_attempt": prior["attempt_id"]}
            captures = {}
            if config["format"] in ("png", "both"):
                for entry in layout["pages"]:
                    n = entry["number"]
                    name = f"{n}.png"
                    target = directory / name
                    if target.exists():
                        raise RenderError("PNG destination already exists")
                    if prior is not None and n not in selected:
                        with (previous / name).open("rb") as source, target.open("xb") as dest:
                            shutil.copyfileobj(source, dest)
                        if file_hash(target) != prior["artifacts"][name]:
                            raise RenderError("Reused page integrity mismatch")
                        captures[name] = prior["artifacts"][name]
                    else:
                        captured = page.locator(f'.sheet[data-page="{n}"]').screenshot(
                            path=str(target), animations="disabled")
                        captures[name] = sha256(captured).hexdigest()
                        del captured
                    sync_file(target)
                    if validate_png(target) != (w, h):
                        raise RenderError("Unexpected paginated PNG dimensions")
                    names.append(name)
            if config["format"] in ("pdf", "both"):
                target = directory / "notes.pdf"
                if target.exists():
                    raise RenderError("PDF destination already exists")
                if prior is not None:
                    with (previous / "notes.pdf").open("rb") as source, target.open("xb") as dest:
                        shutil.copyfileobj(source, dest)
                    if file_hash(target) != prior["artifacts"]["notes.pdf"]:
                        raise RenderError("Reused PDF integrity mismatch")
                    captures["notes.pdf"] = prior["artifacts"]["notes.pdf"]
                else:
                    captured = page.pdf(path=str(target), prefer_css_page_size=True, print_background=True)
                    captures["notes.pdf"] = sha256(captured).hexdigest()
                    del captured
                sync_file(target)
                names.append("notes.pdf")
            layout["capture_sha256"] = captures
        except BrowserError as exc:
            # Browser exceptions can contain private text/paths; retain only our
            # stable diagnostic code and never the complete browser error string.
            code = re.search(r"(?:LAYOUT_[A-Z_]+(?::\d+(?::[A-Za-z0-9]+)?)?"
                             r"|MATH_INVALID:\d+|IMAGE_DECODE|FONT_LOAD)", str(exc))
            raise RenderError(code[0] if code else "Browser rendering failed") from None
        finally:
            browser.close()
    return tuple(names), layout
