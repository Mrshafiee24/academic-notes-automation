# Local-first architecture

The minimal vertical slice extracts PDF text with PyMuPDF, obtains deterministic mock Markdown or manually supplied Markdown, renders sanitized-by-construction HTML with raw HTML disabled in markdown-it-py, blocks page network requests, captures PNG in headless Chromium and records task state in SQLite. Separate functions provide seams for later modules. Manifest entries are relative filenames and hashes. The output directory is unique for each run. Failure records contain exception class only.

## Provider feasibility

- Mock: zero cost, reproducible; validates plumbing only.
- Manual import: existing ChatGPT account can be used through normal user interaction; requires copying notes and explicit user-controlled uploads.
- OpenAI API: supported programmable workflow, separately billed; defer until configured and authorized.
- Website automation: no supported interface established here; do not assume subscription allows unattended automation. No session extraction or browser automation for generation.
- Local LLM: offline option; 6 GB VRAM limits model size and context, quality must be benchmarked before adoption.

## Tradeoffs

SQLite is bundled with Python; transactions provide persistent checkpoints. PyMuPDF detects empty text, but does not perform OCR. Playwright permits independent browser rendering without foreground tab access; installed Chrome or bundled Chromium can be used. M4 uses no GUI or GPU inference. The academic preset measures and paginates actual DOM content; legacy full-page rendering retains its original behavior.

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

## M3 generation engine

`prompts.py` composes immutable template versions and effective academic
settings. `providers.py` defines a synchronous, local-only request/result
contract; the supported implementations are deterministic Mock and Assisted
Manual. `generation.py` stores a versioned generation snapshot, prepares a
sealed ordered plan over M1 source ranges, and persists each section response
and its validation report before proceeding. `content_validation.py` provides
structural diagnostics, not academic fact verification.

Generation is independent of the renderer. The M2 worker lock and transactions
protect generation checkpoints. Manual tasks wait for explicit import;
optional review waits for a separate approval. Reconfiguration or selective
regeneration creates a new run, retaining previous generation records.
Every M3 publication is linked to its immutable run and the generation
metadata is verified again during M2 publication/recovery. Render-only revisions
reuse the same validated Markdown and generation run.

The M3 path is explicitly selected with a template; existing M2 tasks and
legacy CLI calls keep their original behavior. See [generation internals and
operations](generation.md) for the schema, provider limits and privacy contract.

## M4 academic rendering

`render_config.py` validates the versioned preset and independent typography,
theme, dimensions, image root, output format and segmentation settings.
`render_markup.py` builds safe structured HTML using MarkdownIt and Pygments,
embeds authorized local raster images and bundles KaTeX fonts as data URLs.
`advanced_render.py` launches one isolated headless Chromium session, renders
math using local KaTeX with trust disabled, waits for fonts/images, and
executes `assets/paginate.js`. The latter measures real layout, preserves
indivisible math/figures, splits oversized blocks at supported boundaries,
and verifies fragment order, text and atomic-element coverage and geometry.
The exported HTML is static and self-contained, not executable application code.

Capture produces numbered PNGs, a PDF or both. The existing queue stages the
entire set in an attempt-specific directory; the manifest adds layout,
engine hashes, font sample and page metadata. Dynamic artifact verification
checks filenames, hashes, PNG dimensions, PDF count/geometry and page-block
sequence during normal publication and recovery. No provider is needed when
rerendering intact cached Markdown. Selected-page recapture requires the
same complete measured layout and static HTML as a verified previous output.
See [rendering internals and CLI](rendering.md).

## M5 desktop

The optional desktop entry point loads Qt lazily. desktop_service.py adapts
the existing Queue and generation contracts without a second task database.
desktop_ui.py schedules local service operations in a bounded thread pool;
desktop_preferences.py and desktop_preview.py isolate configuration and
verified artifact navigation. GUI actions use the same persistent state machine
and publication records as CLI actions. See [desktop guide](desktop.md).
