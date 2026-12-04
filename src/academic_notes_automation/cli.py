"""Command-line entry point for the foundation slice."""

import argparse
from pathlib import Path

from .foundation import run_slice


def main() -> None:
    parser = argparse.ArgumentParser(description="ANA foundation demo")
    parser.add_argument("source", type=Path)
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--output", type=Path, default=Path("output"))
    parser.add_argument("--database", type=Path, default=Path("runtime/ana.sqlite3"))
    parser.add_argument("--channel", choices=["chrome", "msedge"])
    args = parser.parse_args()
    print(run_slice(args.source, args.output, args.database,
                    manual_markdown=args.markdown, channel=args.channel))


if __name__ == "__main__":
    main()
