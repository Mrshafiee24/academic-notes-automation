"""Immutable publication directories and artifact integrity checks."""

import json
import os
import re
import struct
import zlib
from pathlib import Path

import pymupdf

from .documents import file_hash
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


def digest_artifacts(directory: Path, names: tuple[str, ...]) -> dict[str, str]:
    if directory.resolve() != directory or not directory.is_dir():
        raise ArtifactError("Invalid artifact directory")
    result = {}
    for name in names:
        if name not in (*ALL_NAMES, "notes.pdf") and not re.fullmatch(r"[1-9][0-9]{0,2}\.png", name):
            raise ArtifactError("Unexpected artifact name")
        path = directory / name
        if path.resolve() != path or not path.is_file() or path.stat().st_size == 0:
            raise ArtifactError("Missing or redirected artifact")
        result[name] = file_hash(path)
    return result


def verify_publication(directory: Path, expected: dict[str, str],
                       task_id: str, attempt: str, *,
                       metadata: dict | None = None) -> None:
    if (not isinstance(expected, dict) or not {"notes.md", "notes.html", "manifest.json"} <= set(expected)
            or len(expected) > 504
            or digest_artifacts(directory, tuple(expected)) != expected):
        raise ArtifactError("Artifact digest mismatch")
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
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


def verify_layout(directory: Path, expected: dict[str, str], manifest: dict) -> None:
    config = settings(manifest["render_config"])
    layout = manifest.get("layout")
    if not isinstance(layout, dict) or layout.get("schema") != 1 or layout.get("coverage") != "verified":
        raise ArtifactError("Invalid layout metadata")
    if (not isinstance(layout.get("content_sha256"), str)
            or not re.fullmatch(r"[a-f0-9]{64}", layout["content_sha256"])
            or type(layout.get("math_count")) is not int or layout["math_count"] < 0
            or not isinstance(layout.get("warnings"), list)
            or not isinstance(layout.get("images"), list)):
        raise ArtifactError("Invalid layout provenance")
    pages = layout.get("pages")
    if not isinstance(pages, list) or not 1 <= len(pages) <= 500:
        raise ArtifactError("Invalid page count")
    if type(layout.get("block_count")) is not int or layout["block_count"] < 1:
        raise ArtifactError("Invalid block count")
    previous, fragment = 0, 0
    names = {"notes.md", "notes.html", "manifest.json"}
    for n, page in enumerate(pages, 1):
        if (not isinstance(page, dict) or page.get("number") != n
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
            if item.get("fragment") != fragment:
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
