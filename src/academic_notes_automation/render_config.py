"""Versioned, validated rendering configuration; legacy M2 settings remain intact."""
from __future__ import annotations

import re
from pathlib import Path

LEGACY = {"width": 1100, "height": 1350, "padding": 24}
ACADEMIC = LEGACY | {
    "preset": "academic", "render_version": 1, "theme": "light",
    "font_size": 18, "line_height": 1.65, "code_size": 15, "math_scale": 1.0,
    "font": "system", "background": "default", "segmentation": "semantic",
    "format": "both", "asset_root": None, "selected_pages": [],
}
THEMES = {
    "light": {"paper": "#ffffff", "ink": "#182332", "muted": "#526276",
              "line": "#ced8e2", "accent": "#154a72", "code": "#f0f4f8"},
    "sepia": {"paper": "#fff9ec", "ink": "#30291f", "muted": "#665946",
              "line": "#d8cbb5", "accent": "#784921", "code": "#f5ead7"},
    "dark": {"paper": "#19212d", "ink": "#edf2f7", "muted": "#b9c5d1",
             "line": "#566579", "accent": "#9ed5ff", "code": "#273445"},
}
FONTS = {
    "system": '"Segoe UI", Tahoma, Arial, sans-serif',
    "serif": '"Times New Roman", "Segoe UI", Tahoma, serif',
}


class RenderError(ValueError):
    """Rendering could not preserve the requested content/layout."""


def settings(values: dict | None = None) -> dict:
    if values is not None and not isinstance(values, dict):
        raise RenderError("Rendering configuration must be an object")
    values = values or {}
    advanced = values.get("preset") == "academic"
    config = (ACADEMIC if advanced else LEGACY) | values
    if set(config) != set(ACADEMIC if advanced else LEGACY):
        raise RenderError("Unknown render settings; select preset academic for advanced options")
    for key in LEGACY:
        if type(config[key]) is not int:
            raise RenderError("Rendering dimensions must be integers")
    w, h, p = (config[key] for key in ("width", "height", "padding"))
    if not (320 <= w <= 4000 and 320 <= h <= 6000 and 0 <= p <= min(w, h) // 4):
        raise RenderError("Rendering dimensions or padding outside supported bounds")
    if advanced:
        if type(config["render_version"]) is not int or config["render_version"] != 1:
            raise RenderError("Unsupported rendering version")
        for key, low, high in (("font_size", 12, 32), ("code_size", 10, 28),
                               ("line_height", 1.2, 2.4), ("math_scale", 0.75, 1.5)):
            if type(config[key]) not in (int, float) or not low <= config[key] <= high:
                raise RenderError("Rendering typography setting outside supported bounds: " + key)
        for key, choices in (("theme", THEMES), ("font", FONTS),
                             ("segmentation", ("semantic", "section")),
                             ("format", ("png", "pdf", "both"))):
            if not isinstance(config[key], str) or config[key] not in choices:
                raise RenderError("Invalid rendering option: " + key)
        bg = config["background"]
        if not isinstance(bg, str) or (bg != "default" and not re.fullmatch(r"#[a-fA-F0-9]{6}", bg)):
            raise RenderError("Background must be default or a six-digit hex color")
        root = config["asset_root"]
        if root is not None:
            if not isinstance(root, str) or not Path(root).is_absolute():
                raise RenderError("Asset root must be an explicit absolute local directory")
            if Path(root).resolve() != Path(root):
                raise RenderError("Asset root must be canonical")
        pages = config["selected_pages"]
        if (not isinstance(pages, list) or len(pages) > 500
                or any(type(n) is not int or not 1 <= n <= 500 for n in pages)
                or len(set(pages)) != len(pages)):
            raise RenderError("Selected pages must be unique positive page numbers")
        config["selected_pages"] = sorted(pages)
        if pages and config["format"] == "pdf":
            raise RenderError("Page selection requires PNG output")
    return config
