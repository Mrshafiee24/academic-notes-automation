"""Command-line entry point for the foundation slice."""

import argparse
import json
import sys
from pathlib import Path

from .documents import chapter_from_paths
from .foundation import run_slice


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == "desktop":
        from .desktop_entry import main as desktop_main

        raise SystemExit(desktop_main(sys.argv[2:]))
    if len(sys.argv) > 1 and sys.argv[1] == "queue":
        from .queue_cli import main as queue_main

        raise SystemExit(queue_main(sys.argv[2:]))
    parser = argparse.ArgumentParser(
        description="ANA single-chapter workflow. Use 'ana queue --help' for persistent tasks."
    )
    parser.add_argument("source", type=Path, nargs="+")
    parser.add_argument("--pages", action="append", default=[],
                        help="One-based START:END for each source, or all")
    parser.add_argument("--title")
    parser.add_argument("--chapter-number", type=int)
    parser.add_argument("--inspect", action="store_true")
    parser.add_argument("--markdown", type=Path)
    parser.add_argument("--output", type=Path, default=Path("output"))
    parser.add_argument("--database", type=Path, default=Path("runtime/ana.sqlite3"))
    parser.add_argument("--channel", choices=["chrome", "msedge"])
    args = parser.parse_args()
    try:
        chapter = chapter_from_paths(args.source, args.pages, number=args.chapter_number,
                                     title=args.title)
        if args.inspect:
            print(json.dumps({"chapter_number": chapter.number, "sources": chapter.references(),
                              "documents": [{"pages": doc.page_count, "size": doc.size,
                                             "blank_pages": doc.blank_pages}
                                            for doc in (s.document for s in chapter.sources)]},
                             indent=2))
            return
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(run_slice(chapter, args.output, args.database,
                    manual_markdown=args.markdown, channel=args.channel))


if __name__ == "__main__":
    main()
