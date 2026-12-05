"""Command-line interface for persistent tasks; no GUI or remote provider required."""

import argparse
import json
import sqlite3
from dataclasses import asdict
from pathlib import Path

from .documents import chapter_from_paths
from .providers import provider_for
from .queue import Queue
from .queue_lock import WorkerBusyError
from .render_config import ACADEMIC, LEGACY, THEMES, settings


def _render_options(parser: argparse.ArgumentParser) -> None:
    for name in ("width", "height", "padding"):
        parser.add_argument("--" + name, type=int)
    parser.add_argument("--preset", choices=("academic",))
    parser.add_argument("--theme", choices=tuple(THEMES))
    parser.add_argument("--format", choices=("png", "pdf", "both"))
    parser.add_argument("--font", choices=("system", "serif"))
    parser.add_argument("--font-size", type=int)
    parser.add_argument("--code-size", type=int)
    parser.add_argument("--line-height", type=float)
    parser.add_argument("--math-scale", type=float)
    parser.add_argument("--background")
    parser.add_argument("--asset-root", type=Path)
    parser.add_argument("--segmentation", choices=("semantic", "section"))


def _render_config(args: argparse.Namespace) -> dict:
    config = {key: value for key in ACADEMIC
              if (value := getattr(args, key, None)) is not None}
    if "asset_root" in config:
        config["asset_root"] = str(config["asset_root"].resolve())
    return config


def _prompt_options(parser: argparse.ArgumentParser) -> None:
    options = parser.add_mutually_exclusive_group()
    options.add_argument("--prompt-config", default="{}", help="JSON object")
    options.add_argument("--prompt-config-file", type=Path, help="UTF-8 JSON settings file")


def _prompt_config(args: argparse.Namespace) -> dict:
    raw = (args.prompt_config_file.read_text(encoding="utf-8-sig")
           if args.prompt_config_file else args.prompt_config)
    config = json.loads(raw)
    if not isinstance(config, dict):
        raise TypeError("Prompt configuration must be a JSON object")
    return config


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
    add.add_argument("--template", help="Enable versioned generation with this template")
    _prompt_options(add)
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
    rerender.add_argument("--selected-pages", nargs="+", type=int)
    commands.add_parser("render-presets")
    render_preview = commands.add_parser("render-preview")
    _render_options(render_preview)
    diagnostics = commands.add_parser("layout")
    diagnostics.add_argument("id")
    supply = commands.add_parser("supply")
    supply.add_argument("id")
    supply.add_argument("markdown", type=Path)
    supply.add_argument("--section", type=int)
    commands.add_parser("templates")
    commands.add_parser("providers")
    template_add = commands.add_parser("template-add")
    template_add.add_argument("name")
    template_add.add_argument("version")
    template_add.add_argument("file", type=Path)
    template_show = commands.add_parser("template-show")
    template_show.add_argument("name")
    template_show.add_argument("version")
    for name in ("prepare", "sections", "validation", "approve", "retry-source",
                 "generation-history"):
        command = commands.add_parser(name)
        command.add_argument("id")
    review_content = commands.add_parser("review-content")
    review_content.add_argument("id")
    review_content.add_argument("--run-id")
    for name in ("preview", "manual-export", "retry-section", "correct-section"):
        command = commands.add_parser(name)
        command.add_argument("id")
        command.add_argument("section", type=int)
        if name == "manual-export":
            command.add_argument("destination", type=Path)
        if name == "correct-section":
            command.add_argument("markdown", type=Path)
    reconfigure = commands.add_parser("reconfigure")
    reconfigure.add_argument("id")
    reconfigure.add_argument("template")
    reconfigure.add_argument("version")
    reconfigure.add_argument("--provider", choices=("mock", "manual"))
    _prompt_options(reconfigure)
    replace = commands.add_parser("replace-sources")
    replace.add_argument("id")
    replace.add_argument("sources", nargs="+", type=Path)
    replace.add_argument("--pages", action="append", default=[])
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
    run = queue.generation.state(ident)
    if run:
        task["generation"] = {"run_id": run["id"], "template": run["snapshot"]["template"],
                              "snapshot_sha256": run["sha256"], "planned": bool(run["planned"]),
                              "review": run["review"]}
    return task


def _execute(queue: Queue, args: argparse.Namespace) -> tuple[object, int]:
    command = args.command
    if command == "render-presets":
        return {"legacy": LEGACY, "academic": ACADEMIC, "themes": list(THEMES)}, 0
    if command == "render-preview":
        return settings({"preset": "academic"} | _render_config(args)), 0
    if command == "layout":
        task = queue.get(args.id)
        if not task["output_dir"]:
            return {"status": task["status"], "error": task["error"], "layout": None}, 0
        queue.verify(args.id)
        manifest = json.loads((Path(task["output_dir"]) / "manifest.json").read_text(
            encoding="utf-8"))
        return {"status": task["status"], "error": task["error"],
                "render_config": manifest["render_config"], "layout": manifest.get("layout")}, 0
    if command == "add":
        chapter = chapter_from_paths(args.sources, args.pages, number=args.number,
                                     title=args.title)
        ident = queue.add(chapter, args.output, project=args.project, course=args.course,
                          provider=args.provider, prompt_version=args.prompt_version,
                          prompt_config=_prompt_config(args), channel=args.channel,
                          render_config=_render_config(args), template=args.template)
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
        report = queue.supply(args.id, args.markdown.read_text(encoding="utf-8-sig"),
                              args.section)
        if report is not None:
            return {"issues": report}, int(any(i["severity"] == "error" for i in report))
    elif command == "templates":
        return queue.generation.templates(), 0
    elif command == "providers":
        return [asdict(provider_for(name).capabilities) for name in ("mock", "manual")], 0
    elif command == "template-add":
        queue.generation.add_template(args.name, args.version,
                                      args.file.read_text(encoding="utf-8-sig"))
    elif command == "template-show":
        return queue.generation.template(args.name, args.version), 0
    elif command == "sections":
        return queue.generation.sections(args.id), 0
    elif command == "prepare":
        sections = queue.generation.prepare(args.id)
        return {"sections": sections, "status": queue.get(args.id)["status"]}, 0
    elif command == "preview":
        return queue.generation.preview(args.id, args.section), 0
    elif command == "manual-export":
        return {"path": str(queue.generation.export(args.id, args.section, args.destination))}, 0
    elif command == "validation":
        run = queue.generation.state(args.id)
        if run is None:
            raise ValueError("Task has no versioned generation plan")
        return {"issues": json.loads(run["report"]), "review": run["review"],
                "academic_correctness": "not_assessed",
                "sections": queue.generation.sections(args.id)}, 0
    elif command == "approve":
        queue.generation.approve(args.id)
    elif command == "review-content":
        return queue.generation.review_content(args.id, args.run_id), 0
    elif command == "generation-history":
        return queue.generation.history(args.id), 0
    elif command == "retry-source":
        queue.generation.resume_source(args.id)
    elif command == "retry-section":
        queue.generation.retry_section(args.id, args.section)
    elif command == "correct-section":
        queue.generation.retry_section(args.id, args.section,
                                       args.markdown.read_text(encoding="utf-8-sig"))
    elif command == "reconfigure":
        queue.generation.reconfigure(args.id, args.template, args.version,
                                     _prompt_config(args), args.provider)
    elif command == "replace-sources":
        replacement = chapter_from_paths(args.sources, args.pages)
        queue.generation.replace_sources(args.id, replacement)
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
    except (ValueError, TypeError, OSError, sqlite3.Error, WorkerBusyError) as exc:
        parser.exit(2, f"ana queue: {exc}\n")
    print(json.dumps(result, indent=2, default=str, ensure_ascii=True))
    return code
