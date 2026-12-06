"""Safe academic Markdown conversion, local math assets, and image embedding."""
from __future__ import annotations

import base64
import html
import re
from hashlib import sha256
from pathlib import Path
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from pygments import highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import get_lexer_by_name
from pygments.util import ClassNotFound

from .render_config import FONTS, THEMES, RenderError

ASSETS = Path(__file__).with_name("assets")
KATEX = ASSETS / "katex"
MAX_IMAGE = 8 * 1024 * 1024
MAX_IMAGE_TOTAL = 32 * 1024 * 1024


def math_rule(state, silent):
    pos = state.pos
    src = state.src
    if src.startswith(r"\(", pos):
        left, right, display = r"\(", r"\)", False
    elif src.startswith(r"\[", pos):
        left, right, display = r"\[", r"\]", True
    elif src.startswith("$$", pos):
        left, right, display = "$$", "$$", True
    elif src.startswith("$", pos):
        left, right, display = "$", "$", False
    elif src.startswith((r"\)", r"\]"), pos):
        raise RenderError("Unexpected closing math delimiter")
    else:
        return False
    end = pos + len(left)
    while True:
        end = src.find(right, end, state.posMax)
        if end < 0:
            raise RenderError("Unclosed mathematical delimiter (escape literal dollar signs)")
        # Backslash delimiters themselves begin with a slash; only preceding slashes count.
        prefix = end - 1
        while prefix >= pos and src[prefix] == "\\":
            prefix -= 1
        if (end - 1 - prefix) % 2 == 0:
            break
        end += len(right)
    body = src[pos + len(left):end]
    if not body.strip() or (not display and "\n" in body):
        raise RenderError("Empty or multiline inline math")
    if not silent:
        token = state.push("ana_math", "span", 0)
        token.content = body
        token.meta = {"display": display}
    state.pos = end + len(right)
    return True


def math_block(state, start, end, silent):
    first = state.src[state.bMarks[start] + state.tShift[start]:state.eMarks[start]]
    left = next((value for value in ("$$", r"\[") if first.startswith(value)), None)
    if left is None or state.sCount[start] - state.blkIndent >= 4:
        return False
    right = "$$" if left == "$$" else r"\]"
    if silent:
        return True
    body = first[len(left):]
    line = start
    while right not in body:
        line += 1
        if line >= end:
            raise RenderError("Unclosed display math")
        body += "\n" + state.src[state.bMarks[line] + state.tShift[line]:state.eMarks[line]]
    content, remainder = body.split(right, 1)
    if remainder.strip() or not content.strip():
        raise RenderError("Invalid display math boundary; place display equations on separate lines")
    token = state.push("ana_math_block", "div", 0)
    token.content = content
    token.block = True
    token.map = [start, line + 1]
    token.meta = {"display": True}
    state.line = line + 1
    return True


def render_math(tokens, idx, options, env):
    token = tokens[idx]
    tag = "div" if token.type == "ana_math_block" else "span"
    mode = "display" if token.meta["display"] else "inline"
    return (f'<{tag} class="ana-math" dir="ltr" data-mode="{mode}">'
            + html.escape(token.content) + f"</{tag}>")


def _image(src: str, root: str | None) -> tuple[str, str]:
    if not root or not Path(root).is_dir():
        raise RenderError("Images require an explicitly configured local asset root")
    try:
        parsed = urlsplit(src)
        name = unquote(parsed.path, errors="strict")
    except ValueError:
        raise RenderError("Invalid image URL or path encoding") from None
    if (parsed.scheme or parsed.netloc or parsed.query or parsed.fragment
            or "\\" in name or ":" in name or name.startswith("/")
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or any(part in {"", ".", ".."} for part in name.split("/"))):
        raise RenderError("Only relative image paths inside the asset root are allowed")
    base = Path(root)
    path = base.joinpath(*name.split("/"))
    try:
        valid = (not path.is_reserved() and path.resolve() == path
                 and path.is_file() and path.is_relative_to(base))
    except (OSError, ValueError, RuntimeError):
        raise RenderError("Invalid or inaccessible image path") from None
    if not valid:
        raise RenderError("Missing or redirected image")
    try:
        if path.stat().st_size > MAX_IMAGE:
            raise RenderError("Image exceeds resource limit")
        with path.open("rb") as stream:
            payload = stream.read(MAX_IMAGE + 1)
    except OSError:
        raise RenderError("Unable to read local image") from None
    if len(payload) > MAX_IMAGE:
        raise RenderError("Image exceeds resource limit")
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif payload.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    else:
        raise RenderError("Only PNG and JPEG image assets are supported")
    return f"data:{mime};base64," + base64.b64encode(payload).decode("ascii"), sha256(payload).hexdigest()


def structured(markdown: str, config: dict) -> tuple[str, list[dict]]:
    if not isinstance(markdown, str) or not markdown.strip() or "\x00" in markdown:
        raise RenderError("Empty or invalid Markdown")
    if len(markdown.encode("utf-8")) > 4 * 1024 * 1024:
        raise RenderError("Markdown exceeds rendering resource limit; split the chapter")
    md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
    # Parse blocked URLs into inert tokens as well. Links are always emitted
    # as text, and image targets go through the stricter local-path validator.
    # Otherwise MarkdownIt silently treats file: images as literal text.
    md.validateLink = lambda _url: True
    md.inline.ruler.before("escape", "ana_math", math_rule)
    md.block.ruler.before("fence", "ana_math_block", math_block,
                         {"alt": ["paragraph", "reference", "blockquote", "list"]})
    md.renderer.rules["ana_math"] = render_math
    md.renderer.rules["ana_math_block"] = render_math
    images: list[dict] = []
    total = 0

    def image(tokens, idx, options, env):
        nonlocal total
        token = tokens[idx]
        src = token.attrGet("src") or ""
        uri, digest = _image(src, config["asset_root"])
        total += len(uri)
        if total > MAX_IMAGE_TOTAL:
            raise RenderError("Total image assets exceed resource limit")
        ident = str(len(images) + 1)
        images.append({"id": ident, "sha256": digest})
        alt = html.escape(token.content, quote=True)
        return f'<img src="{uri}" alt="{alt}" data-asset="{ident}">'

    def fence(tokens, idx, options, env):
        token = tokens[idx]
        language = token.info.strip().split(maxsplit=1)[0] if token.info.strip() else ""
        try:
            lexer = get_lexer_by_name(language, stripnl=False, ensurenl=False)
            code = highlight(token.content, lexer, HtmlFormatter(nowrap=True))
            if html.unescape(re.sub(r"<[^>]*>", "", code)) != token.content:
                code = html.escape(token.content)
        except ClassNotFound:
            code = html.escape(token.content)
        return f'<pre dir="ltr"><code>{code}</code></pre>'

    md.renderer.rules["image"] = image
    md.renderer.rules["fence"] = fence
    # Links are shown as inert text; no active navigation in exported documents.
    md.renderer.rules["link_open"] = lambda *_: '<span class="ana-link">'
    md.renderer.rules["link_close"] = lambda *_: "</span>"
    result = md.render(markdown)
    if not result.strip():
        raise RenderError("Markdown has no renderable blocks")
    return result, images


def katex_css() -> str:
    css = (KATEX / "katex.min.css").read_text(encoding="utf-8")

    def embed(match):
        path = KATEX / "fonts" / match[1]
        return "url(data:font/woff2;base64," + base64.b64encode(path.read_bytes()).decode() + ")"

    css = re.sub(r"url\(fonts/([A-Za-z0-9_-]+\.woff2)\)", embed, css)
    if re.search(r"url\(fonts/", css):
        raise RenderError("Unresolved KaTeX font resource")
    return css


def stylesheet(config: dict) -> str:
    theme = THEMES[config["theme"]]
    paper = theme["paper"] if config["background"] == "default" else config["background"]
    w, h, p = (config[key] for key in ("width", "height", "padding"))
    style = f"""
@page {{size:{w}px {h}px;margin:0}}
* {{box-sizing:border-box}}
html,body {{margin:0;padding:0;background:{paper};color:{theme['ink']};}}
body {{font:{config['font_size']}px/{config['line_height']} {FONTS[config['font']]};}}
.sheet {{width:{w}px;height:{h}px;padding:{p}px;background:{paper};overflow:visible;
 break-after:page;position:relative;}}
.sheet:last-child {{break-after:auto}}
.inner {{display:flow-root;width:100%;height:100%;}}
.inner > * {{margin:0 0 .65em;}}
.inner > :last-child {{margin-bottom:0}}
p,h1,h2,h3,h4,h5,h6,li,td,th,blockquote {{unicode-bidi:plaintext;text-align:start;
 overflow-wrap:anywhere;}}
h1,h2,h3,h4,h5,h6 {{color:{theme['accent']};line-height:1.35;}}
h1 {{font-size:1.55em;border-bottom:1px solid {theme['line']};padding-bottom:.25em}}
h2 {{font-size:1.3em}} h3 {{font-size:1.12em}}
ul,ol {{padding-inline-start:1.25em;list-style-position:inside}}
li {{margin:.18em 0}}
li>p {{margin:.2em 0}} blockquote {{padding-inline-start:.8em;border-inline-start:3px solid {theme['line']}}}
pre {{font:{config['code_size']}px/1.45 Consolas,"Courier New",monospace;
 background:{theme['code']};padding:.65em;border-radius:5px;white-space:pre-wrap;
 overflow-wrap:anywhere;direction:ltr;unicode-bidi:isolate;text-align:left;tab-size:4;}}
code {{font-family:Consolas,"Courier New",monospace;direction:ltr;unicode-bidi:isolate;
 background:{theme['code']};overflow-wrap:anywhere}}
pre code {{background:transparent}}
table {{border-collapse:collapse;table-layout:fixed;width:100%;font-size:.92em;}}
td,th {{padding:.32em;border:1px solid {theme['line']};overflow-wrap:anywhere}}
th {{background:{theme['code']};font-weight:600}}
img {{max-width:100%;max-height:{h - 2*p - 16}px;object-fit:contain;vertical-align:middle}}
figure {{margin:0;text-align:center}} figure p {{margin:0 0 .25em}}
figure img {{max-height:{max(40, h - 2*p - 110)}px}}
figcaption {{font-size:.9em;color:{theme['muted']};text-align:center;unicode-bidi:plaintext}}
.ana-math {{direction:ltr;unicode-bidi:isolate;font-size:{config['math_scale']}em;}}
.ana-math[data-mode=display] {{display:block;text-align:center;}}
.katex-display {{margin:.2em 0!important}}
.ana-link {{color:{theme['accent']};text-decoration:underline}}
@media print {{.sheet {{margin:0}} html,body {{print-color-adjust:exact;-webkit-print-color-adjust:exact}}}}
"""
    pygments = HtmlFormatter(style="monokai" if config["theme"] == "dark" else "friendly")
    return katex_css() + "\n" + pygments.get_style_defs("pre") + style


def document(body: str, css: str) -> str:
    policy = ("default-src 'none'; style-src 'unsafe-inline'; font-src data:; "
              "img-src data:; base-uri 'none'; form-action 'none'")
    return ('<!doctype html><html lang="fa"><head><meta charset="utf-8">'
            f'<meta http-equiv="Content-Security-Policy" content="{policy}"><style>'
            + css + '</style></head><body dir="auto">' + body + "</body></html>")
