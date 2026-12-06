"""Immutable publication directories and artifact integrity checks."""

import base64
import codecs
import json
import os
import re
import stat
import struct
import zlib
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path

import pymupdf

from .render_config import settings

NAMES = ("notes.md", "notes.html", "1.png")
ALL_NAMES = (*NAMES, "manifest.json")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class ArtifactError(ValueError):
    """An artifact is missing, malformed, or outside its assigned directory."""


def publication_paths(root: Path, task_id: str, attempt: str) -> tuple[Path, Path]:
    if any(not re.fullmatch(r"[a-f0-9]{32}", value) for value in (task_id, attempt)):
        raise ArtifactError("Invalid publication identity")
    if not root.is_absolute() or root.resolve() != root:
        raise ArtifactError("Output root is no longer canonical")
    stage = root / (".partial-" + task_id + "-" + attempt)
    final = root / (task_id + "-" + attempt)
    for path in (stage, final):
        if path.resolve() != path or path.is_symlink():
            raise ArtifactError("Publication path must not redirect")
    return stage, final


def validate_png(path: Path) -> tuple[int, int]:
    """Validate the non-interlaced RGB/RGBA PNG produced by Chromium."""
    with path.open("rb") as stream:
        if stream.read(8) != PNG_SIGNATURE:
            raise ArtifactError("Invalid PNG signature")
        dimensions = None
        has_data = False
        data_ended = False
        has_palette = False
        decoder = zlib.decompressobj()
        decoded = 0
        stride = 0
        expected = 0
        while True:
            header = stream.read(8)
            if len(header) != 8:
                raise ArtifactError("Truncated PNG")
            length, kind = struct.unpack(">I4s", header)
            if not re.fullmatch(rb"[A-Za-z]{2}[A-Z][A-Za-z]", kind):
                raise ArtifactError("Invalid PNG chunk type")
            if kind[0] < 97 and kind not in {b"IHDR", b"PLTE", b"IDAT", b"IEND"}:
                raise ArtifactError("Unsupported critical PNG chunk")
            if length > 128 * 1024 * 1024:
                raise ArtifactError("Oversized PNG chunk")
            data = stream.read(length)
            crc = stream.read(4)
            if len(data) != length or len(crc) != 4:
                raise ArtifactError("Truncated PNG chunk")
            if zlib.crc32(kind + data) != int.from_bytes(crc, "big"):
                raise ArtifactError("Invalid PNG checksum")
            if dimensions is None:
                if kind != b"IHDR" or length != 13:
                    raise ArtifactError("Missing PNG header")
                dimensions = struct.unpack(">II", data[:8])
                depth, color, compression, filtering, interlace = data[8:]
                if (min(dimensions) <= 0 or depth != 8 or color not in (2, 6)
                        or any((compression, filtering, interlace))):
                    raise ArtifactError("Invalid PNG dimensions")
                stride = dimensions[0] * (3 if color == 2 else 4) + 1
                expected = stride * dimensions[1]
                if expected > 400 * 1024 * 1024:
                    raise ArtifactError("PNG exceeds the validation resource limit")
            elif kind == b"IHDR":
                raise ArtifactError("Duplicate PNG header")
            if kind == b"PLTE":
                if has_data or has_palette or not 0 < length <= 768 or length % 3:
                    raise ArtifactError("Invalid PNG palette")
                has_palette = True
            if has_data and kind != b"IDAT":
                data_ended = True
            if kind == b"IDAT":
                if data_ended:
                    raise ArtifactError("Nonconsecutive PNG data chunks")
                has_data = True
                try:
                    pending = data
                    while pending:
                        chunk = decoder.decompress(pending, 65536)
                        if any(value > 4 for value in chunk[(-decoded) % stride::stride]):
                            raise ArtifactError("Invalid PNG row filter")
                        decoded += len(chunk)
                        if decoded > expected or decoder.unused_data:
                            raise ArtifactError("Invalid PNG pixel stream")
                        pending = decoder.unconsumed_tail
                except zlib.error as exc:
                    raise ArtifactError("Invalid PNG compression") from exc
            if kind == b"IEND":
                if (length or not has_data or not decoder.eof or decoded != expected
                        or stream.read(1)):
                    raise ArtifactError("Invalid PNG ending")
                return dimensions


def write_durable(path: Path, text: str) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())


def sync_file(path: Path) -> None:
    if path.resolve() != path or not path.is_file():
        raise ArtifactError("Missing or redirected artifact")
    with path.open("r+b") as stream:
        os.fsync(stream.fileno())


def _same_artifact(before, after) -> bool:
    return (stat.S_ISREG(after.st_mode) and os.path.samestat(before, after)
            and (before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns))


def _artifact_digest(path: Path) -> str:
    """Hash a bounded, observable stable file snapshot, not an unchecked path."""
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or not before.st_size:
        raise ArtifactError("Missing or redirected artifact")
    digest = sha256()
    remaining = before.st_size
    with path.open("rb") as stream:
        if not _same_artifact(before, os.fstat(stream.fileno())):
            raise ArtifactError("Artifact changed before read")
        while remaining:
            block = stream.read(min(remaining, 1024 * 1024))
            if not block:
                raise ArtifactError("Artifact changed or incomplete read")
            digest.update(block)
            remaining -= len(block)
        if stream.read(1) or not _same_artifact(before, os.fstat(stream.fileno())):
            raise ArtifactError("Artifact changed during read")
    if path.resolve() != path or not _same_artifact(before, path.stat()):
        raise ArtifactError("Artifact changed after read")
    return digest.hexdigest()


def digest_artifacts(directory: Path, names: tuple[str, ...]) -> dict[str, str]:
    if directory.resolve() != directory or not directory.is_dir():
        raise ArtifactError("Invalid artifact directory")
    result = {}
    for name in names:
        if name not in (*ALL_NAMES, "notes.pdf") and not re.fullmatch(r"[1-9][0-9]{0,2}\.png", name):
            raise ArtifactError("Unexpected artifact name")
        path = directory / name
        if path.resolve() != path:
            raise ArtifactError("Missing or redirected artifact")
        result[name] = _artifact_digest(path)
    return result


def verify_publication(directory: Path, expected: dict[str, str],
                       task_id: str, attempt: str, *,
                       metadata: dict | None = None) -> None:
    if (not isinstance(expected, dict) or not {"notes.md", "notes.html", "manifest.json"} <= set(expected)
            or len(expected) > 504
            or digest_artifacts(directory, tuple(expected)) != expected):
        raise ArtifactError("Artifact digest mismatch")
    snapshot = (directory / "manifest.json").read_bytes()
    if sha256(snapshot).hexdigest() != expected["manifest.json"]:
        raise ArtifactError("Manifest digest mismatch")
    manifest = json.loads(snapshot.decode("utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("task_id") != task_id
            or manifest.get("attempt_id") != attempt or manifest.get("status") != "completed"
            or manifest.get("artifacts") != {name: digest for name, digest in expected.items()
                                             if name != "manifest.json"}):
        raise ArtifactError("Invalid manifest identity or hashes")
    if metadata is not None and any(manifest.get(key) != value
                                    for key, value in metadata.items()):
        raise ArtifactError("Manifest provenance mismatch")
    config = manifest.get("render_config")
    if isinstance(config, dict) and config.get("preset") == "academic":
        verify_layout(directory, expected, manifest)
        return
    if set(expected) != set(ALL_NAMES) or manifest.get("layout") is not None:
        raise ArtifactError("Unexpected legacy artifact set")
    width, height = validate_png(directory / "1.png")
    if (not isinstance(config, dict) or type(config.get("width")) is not int
            or type(config.get("height")) is not int or config["width"] != width
            or not 0 < config["height"] <= height):
        raise ArtifactError("Manifest viewport does not match PNG")


class _LayoutHTML(HTMLParser):
    """Cross-check the serialized Chromium layout without launching a browser.

    This verifies the renderer's output contract, not arbitrary HTML sanitization.
    """

    VOID = frozenset(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"])
    STRUCTURAL = frozenset(["table", "thead", "tbody", "tfoot", "tr", "ul", "ol", "blockquote"])
    # Match the whitespace used by JavaScript String.trim() in paginate.js.
    JS_SPACE = "\u0009\u000a\u000b\u000c\u000d\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
    CSP = ("default-src 'none'; style-src 'unsafe-inline'; font-src data:; "
           "img-src data:; base-uri 'none'; form-action 'none'")

    def __init__(self):
        super().__init__()
        self.stack: list[str] = []
        self.root_depth: int | None = None
        self.roots = 0
        self.pages: list[dict] = []
        self.inner_count = 0
        self.math = 0
        self.atoms = 0
        self.images: list[dict] = []
        self.content: list[dict] = []
        self.block: dict | None = None
        self.css = sha256()
        self.styles = 0
        self.policies = 0

    @staticmethod
    def number(value: str | None) -> int:
        if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,9}", value):
            raise ArtifactError("Invalid HTML layout reference")
        return int(value)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        depth = len(self.stack)
        classes = (values.get("class") or "").split()
        if (len(values) != len(attrs)
                or tag in {"script", "iframe", "object", "embed", "base", "form"}
                or any(name.startswith("on") for name in values)):
            raise ArtifactError("Unexpected active or ambiguous HTML element")
        if any(name in values for name in ("href", "xlink:href", "srcset", "action", "poster")):
            raise ArtifactError("Unexpected HTML resource reference")
        if "src" in values and (tag != "img" or self.root_depth is None):
            raise ArtifactError("Unexpected HTML source reference")
        if tag == "meta" and "http-equiv" in values:
            if (self.stack != ["html", "head"] or self.policies
                    or values["http-equiv"] != "Content-Security-Policy"
                    or values.get("content") != self.CSP):
                raise ArtifactError("Invalid HTML content security policy")
            self.policies += 1
        if tag == "style":
            if self.stack != ["html", "head"] or self.styles:
                raise ArtifactError("Unexpected stylesheet")
            self.styles += 1
        if values.get("id") == "pages":
            if tag != "main" or self.roots:
                raise ArtifactError("Invalid HTML layout root")
            self.roots += 1
            self.root_depth = depth
        elif self.root_depth is not None:
            relative = depth - self.root_depth
            if relative == 1:
                if tag != "section" or "sheet" not in classes:
                    raise ArtifactError("Invalid HTML page container")
                self.pages.append({"number": self.number(values.get("data-page")), "blocks": []})
                self.inner_count = 0
            elif relative == 2:
                if tag != "div" or "inner" not in classes or self.inner_count:
                    raise ArtifactError("Invalid HTML page body")
                self.inner_count += 1
            elif relative == 3:
                block = self.number(values.get("data-block"))
                self.pages[-1]["blocks"].append({
                    "block": block,
                    "fragment": self.number(values.get("data-fragment")),
                })
                if block == len(self.content) + 1:
                    self.content.append({"text": [], "ids": []})
                if block != len(self.content):
                    raise ArtifactError("Invalid HTML block order")
                self.block = self.content[-1]
            if "ana-math" in classes or tag == "img":
                self.atoms += 1
                if self.block is None or self.number(values.get("data-atom")) != self.atoms:
                    raise ArtifactError("Invalid HTML atom order")
                self.block["ids"].append(str(self.atoms))
                if tag == "img":
                    src = values.get("src") or ""
                    match = re.fullmatch(r"data:image/(png|jpeg);base64,(.+)", src)
                    if not match or len(match[2]) > 12 * 1024 * 1024:
                        raise ArtifactError("Invalid embedded image")
                    try:
                        payload = base64.b64decode(match[2], validate=True)
                    except ValueError as exc:
                        raise ArtifactError("Invalid embedded image encoding") from exc
                    magic = PNG_SIGNATURE if match[1] == "png" else b"\xff\xd8\xff"
                    if not payload.startswith(magic):
                        raise ArtifactError("Invalid embedded image signature")
                    ident = str(len(self.images) + 1)
                    if values.get("data-asset") != ident:
                        raise ArtifactError("Invalid embedded image order")
                    self.images.append({"id": ident, "sha256": sha256(payload).hexdigest()})
                else:
                    self.math += 1
        if tag not in self.VOID:
            self.stack.append(tag)
        elif self.root_depth is not None and depth - self.root_depth == 3:
            self.block = None

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            raise ArtifactError("Malformed serialized HTML layout")
        if self.root_depth is not None:
            relative = len(self.stack) - self.root_depth
            if relative == 3:
                self.block = None
            if relative == 1 and self.inner_count != 1:
                raise ArtifactError("Missing HTML page body")
            if relative == 0:
                self.root_depth = None

    def handle_data(self, data):
        if self.stack == ["html", "head", "style"]:
            self.css.update(data.encode("utf-8"))
        if self.block is not None and not (
                self.stack[-1] in self.STRUCTURAL and not data.strip(self.JS_SPACE)):
            self.block["text"].append(data)
        if (self.root_depth is not None and len(self.stack) - self.root_depth <= 3
                and data.strip()):
            raise ArtifactError("Unexpected text outside an HTML layout block")


def verify_html_layout(path: Path, layout: dict, expected_hash: str) -> None:
    parser = _LayoutHTML()
    digest_bytes = sha256()
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest_bytes.update(chunk)
                parser.feed(decoder.decode(chunk))
        parser.feed(decoder.decode(b"", final=True))
        parser.close()
    except (UnicodeError, RecursionError) as exc:
        raise ArtifactError("Invalid serialized HTML layout") from exc
    if digest_bytes.hexdigest() != expected_hash:
        raise ArtifactError("HTML parsed bytes digest mismatch")
    content = [{"text": "".join(block["text"]), "ids": block["ids"]} for block in parser.content]
    digest = sha256(json.dumps(content, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    if (parser.stack or parser.roots != 1 or parser.root_depth is not None
            or parser.styles != 1 or parser.policies != 1
            or parser.css.hexdigest() != layout["engine_sha256"]["css"]
            or digest != layout["content_sha256"]
            or parser.pages != [{k: p[k] for k in ("number", "blocks")} for p in layout["pages"]]
            or parser.math != layout["math_count"] or parser.images != layout["images"]):
        raise ArtifactError("HTML layout does not match manifest")


def _sha256_string(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value) is not None


def verify_capture_hashes(layout: dict, expected: dict[str, str], *,
                          required: bool = False) -> None:
    # Older layout schemas do not have a renderer capture record.
    if not required and "capture_sha256" not in layout:
        return
    captures = {name: digest for name, digest in expected.items()
                if name not in {"notes.md", "notes.html", "manifest.json"}}
    if layout.get("capture_sha256") != captures:
        raise ArtifactError("Capture differs from renderer snapshot")


def verify_layout(directory: Path, expected: dict[str, str], manifest: dict) -> None:
    config = settings(manifest["render_config"])
    if config != manifest["render_config"]:
        raise ArtifactError("Incomplete render configuration")
    layout = manifest.get("layout")
    if (not isinstance(layout, dict) or type(layout.get("schema")) is not int
            or layout["schema"] not in (1, 2) or layout.get("coverage") != "verified"):
        raise ArtifactError("Invalid layout metadata")
    if layout["schema"] == 2 and (
            not _sha256_string(layout.get("rendered_html_sha256"))
            or layout["rendered_html_sha256"] != expected["notes.html"]):
        raise ArtifactError("HTML differs from validated renderer snapshot")
    if (not _sha256_string(layout.get("content_sha256"))
            or type(layout.get("math_count")) is not int or layout["math_count"] < 0
            or not isinstance(layout.get("warnings"), list)
            or not isinstance(layout.get("images"), list)):
        raise ArtifactError("Invalid layout provenance")
    engine = layout.get("engine_sha256")
    if (not isinstance(engine, dict) or set(engine) != {"katex", "pagination", "css"}
            or not all(_sha256_string(digest) for digest in engine.values())
            or any(not isinstance(layout.get(key), str) or not layout[key]
                   for key in ("katex_version", "browser_version"))
            or not isinstance(layout.get("fonts_sample"), list)):
        raise ArtifactError("Invalid rendering engine provenance")
    pages = layout.get("pages")
    if not isinstance(pages, list) or not 1 <= len(pages) <= 500:
        raise ArtifactError("Invalid page count")
    if type(layout.get("block_count")) is not int or layout["block_count"] < 1:
        raise ArtifactError("Invalid block count")
    previous, fragment = 0, 0
    names = {"notes.md", "notes.html", "manifest.json"}
    for n, page in enumerate(pages, 1):
        if (not isinstance(page, dict) or type(page.get("number")) is not int
                or page["number"] != n
                or type(page.get("used_height")) is not int
                or not 0 < page["used_height"] <= config["height"] - 2*config["padding"] + 1
                or not isinstance(page.get("blocks"), list) or not page["blocks"]):
            raise ArtifactError("Invalid page layout")
        for item in page["blocks"]:
            if not isinstance(item, dict) or type(item.get("block")) is not int:
                raise ArtifactError("Invalid block reference")
            block = item["block"]
            if block == previous + 1:
                fragment = 1
            elif block == previous and previous > 0:
                fragment += 1
            else:
                raise ArtifactError("Missing or reordered layout block")
            if type(item.get("fragment")) is not int or item["fragment"] != fragment:
                raise ArtifactError("Invalid fragment sequence")
            previous = block
        if config["format"] in ("png", "both"):
            name = f"{n}.png"
            names.add(name)
            if name not in expected or validate_png(directory / name) != (config["width"], config["height"]):
                raise ArtifactError("Invalid page PNG")
    if previous != layout["block_count"]:
        raise ArtifactError("Incomplete layout block coverage")
    selection = layout.get("selection")
    if config["selected_pages"]:
        if (not isinstance(selection, dict) or selection.get("pages") != config["selected_pages"]
                or not isinstance(selection.get("source_attempt"), str)
                or not re.fullmatch(r"[a-f0-9]{32}", selection["source_attempt"])
                or max(config["selected_pages"]) > len(pages)):
            raise ArtifactError("Invalid selective render metadata")
    elif selection is not None:
        raise ArtifactError("Unexpected selective render metadata")
    if config["format"] in ("pdf", "both"):
        names.add("notes.pdf")
        if "notes.pdf" not in expected:
            raise ArtifactError("Missing PDF")
        try:
            with pymupdf.open(directory / "notes.pdf") as pdf:
                if (not pdf.is_pdf or pdf.is_repaired or pdf.needs_pass or len(pdf) != len(pages)
                        or any(abs(page.rect.width - config["width"] * .75) > 1
                               or abs(page.rect.height - config["height"] * .75) > 1 for page in pdf)):
                    raise ArtifactError("Invalid PDF page geometry")
        except pymupdf.FileDataError as exc:
            raise ArtifactError("Invalid PDF data") from exc
    if names != set(expected) or names != {path.name for path in directory.iterdir()}:
        raise ArtifactError("Unexpected paginated artifact set")
    verify_capture_hashes(layout, expected)
    verify_html_layout(directory / "notes.html", layout, expected["notes.html"])
