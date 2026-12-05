# Local-first architecture

The minimal vertical slice extracts PDF text with PyMuPDF, obtains deterministic mock Markdown or manually supplied Markdown, renders sanitized-by-construction HTML with raw HTML disabled in markdown-it-py, blocks page network requests, captures PNG in headless Chromium and records task state in SQLite. Separate functions provide seams for later modules. Manifest entries are relative filenames and hashes. The output directory is unique for each run. Failure records contain exception class only.

## Provider feasibility

- Mock: zero cost, reproducible; validates plumbing only.
- Manual import: existing ChatGPT account can be used through normal user interaction; requires copying notes and explicit user-controlled uploads.
- OpenAI API: supported programmable workflow, separately billed; defer until configured and authorized.
- Website automation: no supported interface established here; do not assume subscription allows unattended automation. No session extraction or browser automation for generation.
- Local LLM: offline option; 6 GB VRAM limits model size and context, quality must be benchmarked before adoption.

## Tradeoffs

SQLite is bundled with Python; transactions provide persistent checkpoints. PyMuPDF detects empty text, but does not perform OCR. Playwright permits independent browser rendering without foreground tab access; installed Chrome or bundled Chromium can be used. M2 uses no GUI or GPU inference. Math, semantic page bounds and production prompt management are deferred. Large documents may yield very tall screenshots; use bounded chapters.

## Acceptance

Synthetic PDF with text -> persistent task -> mock/manual Markdown -> HTML -> actual PNG -> manifest hashes -> completed database row. Empty PDFs and empty Markdown fail explicitly. No network generation, no private artifacts in Git.

## M1 document domain

The local catalog identifies sources by SHA-256, records file metadata and reports pages without text. SourceRange represents inclusive one-based PDF pages; TXT and Markdown use a single logical page. Chapters can combine multiple ranges, split documents across chapters, and be reordered without changing their IDs. Extraction checks source hashes again and rejects ranges with textless pages. The existing renderer consumes the chapter text and records source hashes and ranges in its manifest without absolute paths. M2 restores the same domain objects from SQLite; GUI selection and drag-and-drop are planned for M5.

## M2 persistent queue

`documents.py` validates inputs and constructs domain objects. `queue.py` owns
the normalized SQLite catalog, task state machine, checkpoints and sequential
orchestration. `queue_lock.py` acquires an OS-level exclusive worker lock;
control commands use independent short SQLite transactions. `foundation.py`
provides generation and rendering functions shared with the legacy single-run CLI.
`queue_artifacts.py` checks output paths, PNG structure, manifest identity and
SHA-256 hashes. `queue_cli.py` exposes the internal queue API.

Generation stores Markdown and its hash before rendering. Rendering settings
are independent of generation. Publication records identify each attempt before
files are written. A prepared record is committed before the directory rename;
recovery can reconcile that record against the staged or final directory.
Successful outputs are never intentionally replaced. Earlier published revisions
remain available even if a later retry fails.

The original single-run `tasks` table is separate from `queue_tasks`; legacy
results are not automatically imported into the new queue. The two workflows
can share a database without rewriting prior results. See [queue internals and
operations](queue.md) for schema, transitions, recovery and limitations.
