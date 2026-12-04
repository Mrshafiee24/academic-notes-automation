"""Command-line entry point for the foundation slice."""

import argparse
import json
from pathlib import Path

from .documents import Chapter, DocumentCatalog, SourceRange, filename_chapter
from .foundation import run_slice


def main() -> None:
    parser = argparse.ArgumentParser(description="ANA foundation demo")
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
    catalog = DocumentCatalog()
    try:
        documents = [catalog.import_file(path) for path in args.source]
        if args.pages and len(args.pages) != len(documents):
            parser.error("Provide one --pages value per source")
        ranges = []
        for doc, spec in zip(documents, args.pages or ["all"] * len(documents)):
            if spec == "all":
                ranges.append(SourceRange(doc))
            else:
                start, end = map(int, spec.split(":"))
                ranges.append(SourceRange(doc, start, end))
        number, title = filename_chapter(args.source[0])
        chapter = Chapter(args.chapter_number if args.chapter_number is not None
                          else number or 1, args.title or title, tuple(ranges))
        catalog.add_chapter(chapter)
        if args.inspect:
            print(json.dumps({"chapter_number": chapter.number, "sources": chapter.references(),
                              "documents": [{"pages": doc.page_count, "size": doc.size,
                                             "blank_pages": doc.blank_pages}
                                            for doc in documents]}, indent=2))
            return
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(run_slice(chapter, args.output, args.database,
                    manual_markdown=args.markdown, channel=args.channel))


if __name__ == "__main__":
    main()
