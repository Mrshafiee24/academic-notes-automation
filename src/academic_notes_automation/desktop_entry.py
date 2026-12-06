"""Optional desktop entry point. The base CLI does not import Qt."""

import argparse
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ana desktop", description="Local ANA desktop")
    parser.add_argument("--workspace", type=Path, default=Path.cwd())
    parser.add_argument("--preferences", type=Path)
    args = parser.parse_args(argv)
    try:
        from .desktop_ui import launch
    except ModuleNotFoundError as exc:
        if exc.name not in {"PySide6", "shiboken6"}:
            raise
        parser.exit(2, 'Desktop dependency missing. Install: pip install ".[desktop]"\n')
    return launch(args.workspace.resolve(), args.preferences)
