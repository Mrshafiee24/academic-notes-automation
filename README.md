# Academic Notes Automation (ANA)

Local-first academic notes workflow for Python 3.10+ and Windows. Version 0.9.0 focuses on integration and stabilization of the optional PySide6 desktop application and the existing local queue, generation and offline academic rendering pipeline. Independent of ChatGPT Notes Capture.

## Desktop application (M5)

    .venv\Scripts\python.exe -m pip install -e ".[desktop,dev]"
    .venv\Scripts\ana.exe desktop --workspace .

Use the Preferences dialog to select the database, output directory, provider,
browser and rendering defaults. The default browser channel is installed Chrome.
The desktop supports local document selection/drop, chapter ordering, manual
response import, queue controls, history, verified previews and revision export.
See the [desktop guide](docs/desktop.md) for workflow, recovery and limitations.

See the [integration and stabilization guide](docs/stabilization.md) for
multi-chapter acceptance, recovery checks and resource measurement.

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
    ana queue add inputs/lecture.pdf inputs/supplement.txt --pages 1:3 --pages all --project university --course ml --number 1 --template academic --preset academic --channel chrome
    ana queue add inputs/lecture.pdf --pages 4:6 --project university --course ml --number 2 --template academic --provider manual --preset academic --channel chrome
    ana queue list
    ana queue run
    ana queue verify TASK_ID

Replace TASK_ID with the returned ID. Each chapter has one durable task; repeating
an identical add returns its ID. Completed tasks are not run again unless explicitly
restarted or rerendered. Use `ana queue --help` for all commands.

## Versioned generation and assisted notes (M3)

Select `--template academic --prompt-version 1` on new tasks to use the M3
engine. The legacy M2 workflow remains available when no template is selected.
The default academic template requests graduate-level notes in Persian, with
English technical terms, notation and code. It does not guarantee scientific accuracy.

    ana queue providers
    ana queue templates
    ana queue prepare TASK_ID
    ana queue sections TASK_ID
    ana queue manual-export TASK_ID 1 runtime/section-1.ana-request.json
    ana queue run
    ana queue supply TASK_ID inputs/answer-1.md --section 1
    ana queue validation TASK_ID
    ana queue run

For manual tasks, copy the exported prompt into the service or model of your
choice yourself, and save the Markdown answer with its exact completion marker.
Repeat for each outstanding section. No data is sent automatically. Use
`--prompt-config-file inputs/settings.json` for JSON settings, including
`"require_review": true`, context limits, course and chapter instructions.
Use `review-content` and `approve` when review is required. The mock provider
is a deterministic test fixture, not an LLM or a summarizer.

## Academic rendering (M4)

Select `--preset academic` on add or rerender. The preset defaults to 1100 x
1350 CSS pixels, 24 px padding, light theme, semantic pagination and both PNG
and PDF. The legacy full-page PNG path remains the default without a preset.
Existing tasks can be upgraded without generating content again.

    ana queue render-presets
    ana queue render-preview --theme sepia --width 1100 --height 1350
    ana queue rerender TASK_ID --preset academic --theme sepia --format both
    ana queue run
    ana queue layout TASK_ID
    ana queue verify TASK_ID
    ana queue rerender TASK_ID --selected-pages 2
    ana queue run

The last command sequence requires an existing verified academic publication
with page 2 and unchanged layout settings. It recaptures only that PNG page
while preserving the complete chapter and previous publication. Use a full
rerender for changed dimensions, theme, format or content. All rendering
uses local assets, no CDN. Use `--asset-root inputs/figures` to explicitly
allow relative PNG/JPEG image references. See [rendering guide](docs/rendering.md)
for supported math, layout rules, limitations and diagnostics.

See the [generation guide](docs/generation.md) and [queue guide](docs/queue.md)
for all operations, settings, validation and recovery semantics.

The database stores local paths, private prompts, extracted source sections and
Markdown. Keep it, source files, exported request packages and output directories
private; SQLite is not encrypted. No remote generation is performed.

## Verification

    .venv\Scripts\python.exe -m pytest
    .venv\Scripts\python.exe -m ruff check .

See [architecture](docs/architecture.md), [queue guide](docs/queue.md) and
[roadmap](ROADMAP.md). The academic preset provides paginated output; the
desktop UI remains a future milestone. Automatic remote/local
LLM providers are not included and require separate authorization or evaluation.
