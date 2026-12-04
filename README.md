# Academic Notes Automation (ANA)

Local-first academic notes workflow for Python 3.10+ and Windows. Version 0.2.0 adds document and chapter management, independent of ChatGPT Notes Capture.

## Setup

    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -e ".[dev]"
    .venv\Scripts\python.exe -m playwright install chromium

Use installed Chrome instead of downloading Chromium by passing `--channel chrome`.

    .venv\Scripts\python.exe -m academic_notes_automation.cli path/to/source.pdf --channel chrome

Optionally use `--markdown path/to/notes.md` to supply manually generated notes. Mock mode copies extracted text into Markdown; it does not generate academic summaries. Outputs default to ignored output/ and runtime/. Each run creates a unique directory. Do not put private documents anywhere tracked by Git.

Combine sources and select inclusive one-based PDF page ranges:

    ana lecture.pdf supplement.txt --pages 2:5 --pages all --title Regression --chapter-number 2 --channel chrome

Use `--inspect` to validate and display source metadata without rendering. Text files use UTF-8 and are treated as one logical page. Blank PDF pages require explicit review or a different page range. The Python document catalog supports split chapters, duplicate detection and reordering; durable catalog storage and GUI import arrive in later milestones.

## Verification

    .venv\Scripts\python.exe -m pytest
    .venv\Scripts\python.exe -m ruff check .

See [architecture](docs/architecture.md) and [roadmap](ROADMAP.md). M0 uses full-page screenshots; semantic pagination, math rendering, task recovery and desktop UI are future milestones.
