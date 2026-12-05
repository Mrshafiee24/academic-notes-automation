# Academic Notes Automation (ANA)

Local-first academic notes workflow for Python 3.10+ and Windows. Version 0.3.0 adds a persistent chapter queue, independent of ChatGPT Notes Capture.

## Setup

    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -e ".[dev]"
    .venv\Scripts\python.exe -m playwright install chromium

Use installed Chrome instead of downloading Chromium by passing `--channel chrome`.

    .venv\Scripts\python.exe -m academic_notes_automation.cli path/to/source.pdf --channel chrome

Optionally use `--markdown path/to/notes.md` to supply manually generated notes. Mock mode copies extracted text into Markdown; it does not generate academic summaries. Outputs default to ignored output/ and runtime/. Each run creates a unique directory. Do not put private documents anywhere tracked by Git.

Combine sources and select inclusive one-based PDF page ranges:

    ana lecture.pdf supplement.txt --pages 2:5 --pages all --title Regression --chapter-number 2 --channel chrome

Use `--inspect` to validate and display source metadata without rendering. Text files use UTF-8 and are treated as one logical page. Blank PDF pages require explicit review or a different page range.

## Persistent queue (recommended)

Run these commands from an activated virtual environment. Store inputs under the
ignored `inputs/` directory, or outside the repository.

    ana queue project-add university "University"
    ana queue course-add ml university "Machine Learning"
    ana queue add inputs/lecture.pdf inputs/supplement.txt --pages 1:3 --pages all --project university --course ml --number 1 --channel chrome
    ana queue add inputs/lecture.pdf --pages 4:6 --project university --course ml --number 2 --channel chrome
    ana queue list
    ana queue run
    ana queue verify TASK_ID

Replace TASK_ID with the returned ID. Each chapter has one durable task; repeating
an identical add returns its ID. Completed tasks are not run again unless explicitly
restarted or rerendered. Use `ana queue --help` for all commands.

For manual notes, add a chapter with `--provider manual`, run the queue, then use
`ana queue supply TASK_ID inputs/notes.md` followed by `ana queue run`.
To change image dimensions without regenerating Markdown, use
`ana queue rerender TASK_ID --width 1200 --height 1400` and run again.
See the [queue guide](docs/queue.md) for all operations and recovery semantics.

The database stores local paths and private Markdown. Keep it, source files and
output directories private; SQLite is not encrypted. The mock provider does not
produce academic summaries. No remote generation is performed.

## Verification

    .venv\Scripts\python.exe -m pytest
    .venv\Scripts\python.exe -m ruff check .

See [architecture](docs/architecture.md), [queue guide](docs/queue.md) and
[roadmap](ROADMAP.md). M2 uses full-page screenshots; semantic pagination,
math rendering, production providers and desktop UI remain future milestones.
