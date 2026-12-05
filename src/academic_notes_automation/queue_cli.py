"""Command-line interface for persistent tasks; no GUI or remote provider required."""

import argparse
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from .documents import chapter_from_paths
from .queue import Queue
from .queue_lock import WorkerBusyError


def _render_options(parser: argparse.ArgumentParser) -> None:
    for name in ("width", "height", "padding"):
        parser.add_argument("--" + name, type=int)


def _render_config(args: argparse.Namespace) -> dict[str, int]:
    return {key: value for key in ("width", "height", "padding")
            if (value := getattr(args, key, None)) is not None}


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ana queue", description="Persistent local chapter queue")
    parser.add_argument("--database", type=Path, default=Path("runtime/ana.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)
    project = commands.add_parser("project-add")
    project.add_argument("id")
    project.add_argument("title")
    course = commands.add_parser("course-add")
    course.add_argument("id")
    course.add_argument("project")
    course.add_argument("title")
    source = commands.add_parser("source-add")
    source.add_argument("path", type=Path)
    add = commands.add_parser("add", help="Register sources and chapter and enqueue it atomically")
    add.add_argument("sources", nargs="+", type=Path)
    add.add_argument("--pages", action="append", default=[])
    add.add_argument("--number", "--chapter-number", type=int)
    add.add_argument("--title")
    add.add_argument("--project", default="default")
    add.add_argument("--course", default="default")
    add.add_argument("--provider", choices=("mock", "manual"), default="mock")
    add.add_argument("--prompt-version", default="1")
    add.add_argument("--prompt-config", default="{}", help="JSON object")
    add.add_argument("--output", type=Path, default=Path("output"))
    add.add_argument("--channel", choices=("chrome", "msedge"))
    _render_options(add)
    for name in ("list", "projects", "courses", "sources", "run", "recover",
                 "pause-queue", "resume-queue", "check"):
        commands.add_parser(name)
    for name in ("show", "history", "publications", "verify", "pause", "resume",
                 "cancel", "skip", "retry", "restart"):
        command = commands.add_parser(name)
        command.add_argument("id")
    rerender = commands.add_parser("rerender")
    rerender.add_argument("id")
    _render_options(rerender)
    supply = commands.add_parser("supply")
    supply.add_argument("id")
    supply.add_argument("markdown", type=Path)
    reorder = commands.add_parser("reorder")
    reorder.add_argument("course")
    reorder.add_argument("chapter_ids", nargs="+")
    catalog = commands.add_parser("catalog")
    catalog.add_argument("course")
    return parser


def _show_task(queue: Queue, ident: str) -> dict:
    task = queue.get(ident)
    # Avoid dumping private notes into logs or terminal history.
    task.pop("markdown")
    task.pop("manual")
    task["sources"] = queue.chapter(ident).references()
    return task


def _execute(queue: Queue, args: argparse.Namespace) -> tuple[object, int]:
    command = args.command
    if command == "add":
        chapter = chapter_from_paths(args.sources, args.pages, number=args.number,
                                     title=args.title)
        ident = queue.add(chapter, args.output, project=args.project, course=args.course,
                          provider=args.provider, prompt_version=args.prompt_version,
                          prompt_config=json.loads(args.prompt_config), channel=args.channel,
                          render_config=_render_config(args))
        return {"id": ident}, 0
    if command == "project-add":
        queue.create_project(args.id, args.title)
    elif command == "course-add":
        queue.create_course(args.id, args.project, args.title)
    elif command == "source-add":
        return asdict(queue.register_source(args.path)), 0
    elif command == "list":
        return {"paused": queue.is_paused(), "tasks": queue.list()}, 0
    elif command == "projects":
        return queue.projects(), 0
    elif command == "courses":
        return queue.courses(), 0
    elif command == "sources":
        return [asdict(document) for document in queue.documents()], 0
    elif command == "show":
        return _show_task(queue, args.id), 0
    elif command == "history":
        return queue.history(args.id), 0
    elif command == "publications":
        queue.get(args.id)
        return queue.publications(args.id), 0
    elif command == "verify":
        return {"verified": queue.verify(args.id)}, 0
    elif command == "check":
        return {"integrity": queue.check_integrity()}, 0
    elif command == "run":
        processed = [{"id": ident, "status": queue.get(ident)["status"]}
                     for ident in queue.run()]
        return processed, int(any(row["status"] == "Failed" for row in processed))
    elif command == "recover":
        return {"recovered": queue.recover()}, 0
    elif command in {"pause-queue", "resume-queue"}:
        queue.set_paused(command == "pause-queue")
        return {"paused": queue.is_paused()}, 0
    elif command == "supply":
        queue.supply(args.id, args.markdown.read_text(encoding="utf-8-sig"))
    elif command == "reorder":
        queue.reorder(args.course, args.chapter_ids)
    elif command == "catalog":
        return [{"id": chapter.id, "number": chapter.number, "title": chapter.title,
                 "sources": chapter.references()}
                for chapter in queue.catalog(args.course).chapters], 0
    else:
        queue.control(args.id, command, render_config=_render_config(args) or None)
    return {"ok": True}, 0


def main(argv: list[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        result, code = _execute(Queue(args.database), args)
    except (ValueError, OSError, sqlite3.Error, WorkerBusyError) as exc:
        parser.exit(2, f"ana queue: {exc}\n")
    print(json.dumps(result, indent=2, default=str, ensure_ascii=True))
    return code
