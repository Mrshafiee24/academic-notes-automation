# Persistent task queue (M2)

## Data model

SQLite uses foreign keys, explicit transactions (BEGIN IMMEDIATE), FULL
synchronous commits, and a 30-second connection timeout. The local database
is the source of truth. No new runtime dependency is needed.

| Table | Identity and responsibility |
| --- | --- |
| projects | Caller-provided stable ID, display title |
| courses | Stable ID, parent project, display title |
| chapters | UUID, course, positive chapter number, title; number unique per course |
| documents | SHA-256 identity, canonical local path, size, format, title, pages and blank pages |
| chapter_sources | Chapter ID, ordinal, document hash, inclusive one-based range |
| queue_tasks | UUID, one task per chapter, status, provider, prompt version/configuration, render configuration, timestamps, retry count, error class, cached Markdown/hash, manual input, latest artifact references, revision and active attempt |
| transitions | Ordered sequence, task ID, old/new state, UTC time and reason |
| publications | Attempt UUID, task ID, revision, canonical root, phase, artifact hashes and timestamps |
| queue_settings | Singleton persistent queue-pause flag |

The API is in queue.py: Queue(database), create_project, create_course,
register_source, add, catalog, reorder, get, list, history, control, supply,
run, recover, publications, verify and check_integrity. Documents remain at
their local paths. Re-register an identical file if the old path is missing;
changed content must not silently replace the stored hash. Catalog restoration
uses the M1 Document, SourceRange and Chapter classes. An exact repeated
enqueue returns the existing task ID; differing settings or sources for an
existing chapter number are rejected. Reordering requires every chapter ID
in the course exactly once and preserves chapter identity. Recover interrupted
tasks before reordering their course; previously published manifests retain
their original chapter numbers as historical provenance.

## State machine

| From | Normal next states |
| --- | --- |
| Pending | Preparing, Paused, Cancelled |
| Preparing | Generating, Validating (cached), Awaiting User |
| Generating | Validating, Awaiting User (M3 review) |
| Awaiting User | Pending (manual supply/review/source recovery), Paused, Cancelled |
| Validating | Rendering |
| Rendering | Exporting |
| Exporting | Completed |
| Paused | Pending, Cancelled |
| Failed | Pending (retry/restart/rerender), Cancelled (internal) |
| Cancelled | Pending (restart) |
| Completed | Pending (explicit restart/rerender) |

Active states also permit Failed on pipeline failure, Paused or Cancelled
at cooperative checkpoints, and Pending during recovery. The control API
restricts actions further than the raw transition graph. History records all
committed state transitions; skipped tasks are Cancelled with reason skip.
Retry increments the retry count and reuses intact cached content, including
accepted M3 sections. Restart increments the revision and clears the generation
cache and manual input; M3 creates a new run and preserves prior run records.
Rerender increments the revision and retains the cached Markdown. Earlier
published output references are retained until a new successful publication.
The publication table retains all previous published attempts.

The queue processes pending tasks in course-ID and chapter-number order.
Awaiting User, Paused, Failed and Cancelled tasks do not block later pending
tasks. A queue-wide pause stops new claims, not the current task. Per-task
pause/cancel are cooperative: a running browser or provider call may finish,
but its result cannot advance past a conflicting state transition. Resume
requeues a paused task. Use run to process pending tasks; resume-queue only
clears the persisted queue-wide pause flag.

## Recovery and publication

Only one worker or recovery operation can hold the per-database OS lock
(msvcrt on Windows; flock on POSIX). A dead process releases the lock
automatically. Do not delete the lock file during use. SQLite transactions
serialize state updates from control clients.

1. Extract the selected source ranges and check source hashes.
2. Generate or import nonempty UTF-8 Markdown without NUL characters;
   commit text and SHA-256 before rendering. Reopening an existing database
   does not silently regenerate a missing cache hash.
3. Register a staging publication attempt and enter Rendering.
4. Write Markdown/HTML and render PNG inside a unique .partial-TASK-ATTEMPT
   directory. The M4 academic preset may produce multiple numbered PNGs,
   PDF or both, with layout metadata. Validate artifacts and compute SHA-256.
5. Write manifest.json with task/attempt/chapter identity, sources, provider,
   prompt version, rendering configuration and relative artifact hashes.
6. Commit the prepared publication and Exporting state with all artifact hashes,
   including the manifest itself.
7. Validate the prepared artifacts, including cached Markdown, task/revision,
   source provenance, rendering configuration and PNG viewport; rename the directory to TASK-ATTEMPT
   on the same filesystem, then commit the Completed state and references.

On run or explicit recover, interrupted active tasks without a prepared
publication return to Pending and keep any valid cached Markdown. Prepared
exports are verified and either published from staging or reconciled with
the already renamed directory. Missing or corrupt prepared exports fail
explicitly. Retry creates a new attempt; completed tasks are not reprocessed
by recovery. Abandoned staging directories are retained for diagnosis, never
treated as successful outputs; remove them manually only after the worker
has stopped and the publication record confirms abandonment.

The rename and database commit are not a single filesystem transaction.
The prepared-record protocol handles a process interruption between them.
Sudden power loss, disk failure, concurrent hostile filesystem modification
and network filesystem lock semantics are outside the verified guarantees.
Use a trusted local filesystem. Do not manually edit the database, lock or
publication directories. The PNG validator targets Chromium's noninterlaced
8-bit RGB/RGBA screenshots, not arbitrary PNG variants. Full-page capture may
exceed browser/validator resource limits for very large chapters. Use the
M4 academic preset for measured semantic pagination. No OCR, remote
generation, or encrypted storage is provided.

## CLI (Windows PowerShell)

Activate the virtual environment or invoke .venv\Scripts\ana.exe directly.
Every queue command accepts a database option before the subcommand:

    ana queue --database runtime/ana.sqlite3 list

| Command | Purpose |
| --- | --- |
| project-add ID TITLE | Register a project |
| course-add ID PROJECT TITLE | Register a course |
| projects / courses / sources | List registered entities |
| source-add PATH | Validate and register a source |
| add PATH [PATH ...] | Register chapter and enqueue atomically |
| catalog COURSE | Show ordered chapter IDs and source ranges |
| reorder COURSE CHAPTER_ID [CHAPTER_ID ...] | Change chapter order |
| list / show TASK_ID | Inspect task metadata |
| history TASK_ID | Inspect transition history |
| run | Recover and process pending tasks sequentially |
| pause-queue / resume-queue | Set/clear global pause |
| pause TASK_ID / resume TASK_ID | Pause or requeue a chapter |
| cancel TASK_ID / skip TASK_ID | Cancel or skip a chapter |
| retry TASK_ID | Retry a failed task |
| restart TASK_ID | Explicitly regenerate a terminal task |
| rerender TASK_ID | Reuse saved Markdown; optional preset, theme, dimensions, formats and page selection |
| supply TASK_ID MARKDOWN_PATH | Import UTF-8 notes for Awaiting User |
| recover | Reconcile interrupted tasks without running pending tasks |
| publications TASK_ID | List all publication attempts |
| verify TASK_ID | Verify latest published output and manifest hashes |
| check | Check SQLite integrity and foreign keys |

Add options: --project, --course, --number, --title, repeatable --pages
(one per source, START:END or all), --provider mock/manual, --prompt-version,
--prompt-config (JSON object) or --prompt-config-file (UTF-8 JSON), --template
(opt into M3), --output, --channel chrome/msedge, --width,
--height and --padding. Width is 320-4000 pixels, height 320-6000 pixels
(viewport minimum; full-page PNG can be taller), padding at most one quarter
of the shorter viewport dimension. Default 1100 x 1350 with 24 px padding.

Commands return JSON. Run reports recovered terminal outcomes as well as
processed pending tasks and returns nonzero if one fails;
invalid operations and unavailable worker locks return nonzero. Inspect list
and history for individual outcomes; Awaiting User is not an error. Source
paths and configuration are local/private; CLI show and list omit cached note
text. With no template, legacy mock copies extracted text under a heading,
and manual input is explicitly supplied. With a template, M3 plans bounded
sections, stores versioned prompts and validates responses before publication.
See [generation guide](generation.md) for additional commands and states.
See [rendering guide](rendering.md) for M4 settings, page diagnostics,
selective rendering and export.

## Verification

Run the full suite with python -m pytest and python -m ruff check .
Tests cover persistent catalog restoration, state transitions and cross-process
controls during generation/rendering, process-level worker exclusion and abrupt
process exit during generation/rendering and before/after rename and commit,
inconsistent publication records, missing Markdown hashes, malformed PNG
and artifact tampering, retry and rerender,
CLI subprocess commands, and actual two-chapter headless rendering with PDF,
TXT and Markdown. Use synthetic fixtures only. The test suite also retains
the original M0/M1 coverage.
