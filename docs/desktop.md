# Desktop application (M5)

## Install and launch on Windows

Use Python 3.10 or later in a virtual environment:

    python -m venv .venv
    .venv\Scripts\python.exe -m pip install -e ".[desktop,dev]"
    .venv\Scripts\ana.exe desktop --workspace .

For a built wheel, install the wheel with its desktop extra, for example
`pip install "academic_notes_automation-0.9.0-py3-none-any.whl[desktop]"`.
The base CLI does not import Qt; the optional desktop extra installs
PySide6-Essentials and its Shiboken dependency. These are separate upstream
packages with their own licenses (including LGPL/GPL alternatives); ANA does
not bundle a Qt distribution. See the upstream notices before redistribution.
Installed Chrome is the default renderer; select Edge or bundled Chromium in
Preferences if available. To install bundled Chromium explicitly use
`python -m playwright install chromium`. Rendering itself remains offline.

## Workflow

1. Open Preferences. Set absolute local database and output paths, provider,
   template/version, browser, page geometry, theme, typography, output format
   and optional authorized image root. Advanced prompt settings use validated
   JSON. Settings affect newly enqueued chapters, not historical snapshots.
2. In New chapter, enter project/course IDs, chapter number and title. Add
   or drop local PDF, MD or TXT files; specify inclusive page ranges and order
   the source rows. Queue validates sources and creates the persistent task.
3. Use Run queue. The progress bar counts completed chapters, not an estimated
   fraction of rendering work. Active stage labels reflect persisted SQLite
   states refreshed asynchronously about every 1.5 seconds.
4. Manual tasks wait for explicit response import. Prepare/Prompt/Export
   request expose the existing generation plan and completion marker.
   Import a UTF-8 response for each section, review/approve if required, then
   run the queue again. Mock mode is only a deterministic fixture.
5. Inspect Task, History and Revisions. Changing or clearing the selection clears
   the previous inspector. Late read-only results and errors are discarded if
   the selection has changed, even when returning to the same chapter. Only
   the latest explicit Prompt, Review, Verify or Preview / export request can
   open its result dialog. A confirmed mutation retains its original task ID;
   if selection changes while it runs, its task-specific success dialog is
   suppressed, while failures identify the affected task. Chapter arrows reorder chapters within
   their course through the existing queue operation. Rerender accepts JSON
   overrides, preserves cached Markdown and does not request new generation.
   Clearing the selection leaves it empty across periodic refreshes.
6. Preview / export selects a published revision. The preview browser provides
   numeric PNG ordering, previous/next navigation, PDF page selection and
   read-only Markdown, HTML and Manifest source. HTML is deliberately not
   executed in a web view; use verified PNG/PDF for visual rendering.
7. Export copy writes a new file with the same extension. Export entire
   revision writes a new directory containing original artifact names,
   original manifest and export-manifest.json. The latter records task,
   attempt, revision and SHA-256 of every original file. Existing destinations
   and all managed publication directories are protected. Validate the hashes
   before treating an exported directory as trusted.

## Preferences and lifecycle

Default preferences are stored at runtime/desktop-preferences.json inside
the selected workspace. Use --preferences to choose a different file.
Schema 1 settings are validated and saved through an exclusive temporary file,
flush/fsync and replace. An unrelated or invalid existing settings file is
not overwritten. Database changes take effect after reopening; enqueue is
disabled until then or until the database change is reverted.

The UI uses a bounded Qt thread pool for synchronous service calls. The service
has no Qt dependency and uses the same Queue and SQLite database as the CLI.
Each queue/catalog snapshot and each inspector read uses one SQLite transaction
so task state, related rows and history describe one committed database view.
A completed or failed mutation or worker invalidates outstanding older view
reads and requests a fresh snapshot. If the selected task differs between a
snapshot and inspector result, the UI refreshes rather than displaying mixed
states. During reconciliation or after a snapshot failure, operations are
disabled until a fresh snapshot succeeds; Refresh remains available. The
views are still periodically refreshed, not a continuous database subscription.
The existing OS worker lock prevents simultaneous queue workers; mutating GUI
actions are serialized locally. Pause queue stops between chapters; per-task
pause/cancel remains cooperative at pipeline checkpoints. Closing waits for
outstanding jobs without forcefully terminating Python threads. For a stopped
process, reopen the workspace and select Recover (or Run queue) to reconcile
the persisted attempt. A separate live worker may prevent recovery until it exits.

## Integrity and limitations

Previews check published artifact hashes and read bounded snapshots. Text
previews are limited to 8 MiB, image/PDF input to 128 MiB; PDF previews render
one page at a time. Full exports verify the original publication and the copies,
then verify the destination again before creating the completion marker.
If a crash interrupts export, an incomplete directory may remain without
export-manifest.json; choose a fresh destination for a retry. Source publications
are not deleted or rewritten by export. These checks are not a general
filesystem sandbox or cryptographic authentication against coordinated
modification of all trusted data. File limits are not absolute RAM guarantees.

Database, prompts, source files, outputs and preferences are local private
data, not encrypted by ANA. No cloud generation or account automation occurs.
The rendering limits documented in rendering.md continue to apply.
The interface uses English labels, with Unicode document titles and content.
No installer or bundled Qt distribution is provided at M5 or M6.

## Acceptance

Run the Desktop tests with the optional dependency installed:

    python -m pytest -q tests/test_desktop_service.py tests/test_desktop_ui.py tests/test_desktop_acceptance.py tests/test_desktop_selection.py
    python -m ruff check src tests

The independent installed acceptance is tests/accept_installed_m5.py. Copy it
outside the source tree, remove PYTHONPATH and run it using the installed
interpreter with -I and a new synthetic output root. Use
`--expected-version 0.9.0` to repeat the workflow on the M6 wheel. It exercises actual Qt
widgets, PDF ingestion, manual generation, Chromium rendering, state polling,
verified previews, full export, child-worker interruption and restart recovery.
It saves widget screenshots for direct review; offscreen Qt is not a substitute
for a native Windows interactive usability test.

The targeted selection acceptance is tests/accept_desktop_selection.py. Run it
outside the source tree with the independently installed interpreter, using
`-I`, no PYTHONPATH and a fresh workspace. It exercises delayed and reversed
read results across two tasks and multiple revisions, real preview/export,
stable reordering, artifact verification and closing with an outstanding read.

The targeted refresh acceptance is tests/accept_desktop_refresh.py. Run it
the same way with a fresh workspace. It exercises delayed successful and
failed snapshots and inspector reads across committed controls, an independent
database writer, a worker completion, clearing selection, current I/O errors,
retry and close/reopen. The related test_desktop_service.py cases check that
the aggregate views remain consistent when a second writer commits at the
transaction boundary.
