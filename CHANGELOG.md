# Changelog

## 0.9.0

- Clear stale task, history and revision details when selecting another chapter;
  show the installed application version in the desktop title.
- Install and check the optional Qt dependency in Windows CI so desktop
  regression coverage is not silently omitted.
- Add real multi-chapter, mixed-provider CLI/DesktopService integration
  acceptance with manual review, isolated failure, retry, interrupted rename,
  idempotent recovery, historical export, source hashes and SQLite checks.
- Record sampled Windows worker-tree working sets and phase duration without
  adding a monitoring dependency. Retain the native desktop acceptance workflow.
- Preserve the existing queue, generation, rendering and publication contracts.

## 0.6.0

- Add optional PySide6 Essentials desktop UI using the existing persistent queue.
- Add structured durable preferences, document selection/drop, chapter ordering,
  live pipeline state, cooperative controls, history and revision inspection.
- Preview verified Markdown/HTML as inert text and PNG/PDF pages as images.
- Export verified artifacts or complete revisions with a final export manifest,
  no overwrite of existing destinations and protection of publication directories.
- Add synthetic Service/Qt regressions and installed desktop acceptance.

## 0.5.0

- Bind artifact digests to the checked regular-file identity and metadata,
  bound hashing to the observed file size, and reject premature EOF.
- Apply the final inventory and digest guard to recovery of an already
  renamed publication as well as normal publication. Exercise interrupted
  durable manifest writes, mutated prepared recovery and manifest fsync failure.

- Check opened image identity and metadata around bounded reads, reuse the
  first accepted resource snapshot within a render, and enforce PNG/JPEG
  declared pixel budgets before browser decoding.
- Record hashes of Chromium-returned PNG/PDF bytes and trusted reused captures;
  bind the prepared manifest and parsed HTML to their exact byte snapshots.
- Recheck published artifact hashes and inventory after directory rename before
  completing the SQLite transaction. Add controlled provenance regressions and
  installed-CLI missing-resource and interrupted-publication acceptance.

- Enforce the local image byte limit on the actual bounded read, not only
  the initial file size; report inaccessible image reads without private paths.
- Bind engine provenance to the executed JavaScript byte snapshots and
  selective reuse to the trusted previous manifest digest. Verify the same
  manifest bytes that are parsed; add controlled resource-race regressions
  and installed-CLI image replacement acceptance.

- Bound fragment-search probes with exponential bracketing and cache ordered
  list indices without weakening semantic or geometric validation.
- Add repeatable Windows stress/profiling tools, historical rerender acceptance
  and storage failure regressions.

- Validate semantic structure across fragments, including hard breaks and
  nested formatting. Independently reconcile exported HTML, content and
  CSS digests, embedded images, math counts and page references with the
  manifest. Record the validated renderer snapshot in layout schema 2.

- Preserve zero-based list numbering, original continuation direction and
  heading chains before oversized content; reject malformed image paths.
- Use an explicitly offline render context with service workers blocked.
- Add installed-wheel scientific acceptance and partial-capture recovery tests.

- M4 hardening: retain inline formatting and highlighted code across page
  splits; reject table-cell overflow and verify recovery without regeneration.

- Opt-in academic rendering preset with offline KaTeX, mixed-direction
  typography, highlighted code and explicitly authorized local raster assets.
- DOM-measured pagination with safe block fragmentation, coverage and
  overflow diagnostics; static self-contained HTML and numbered PNG/PDF exports.
- Versioned rendering settings, themes, format selection and selective page
  recapture without regenerating validated Markdown.
- Dynamic manifest/PNG/PDF verification integrated with recoverable
  publication and historical artifacts; legacy rendering compatibility.
- Pygments dependency and bundled KaTeX 0.16.22 assets with license.

## 0.4.0

- Opt-in versioned generation with immutable academic/custom prompt snapshots.
- Local provider contract, deterministic Mock and explicitly assisted Manual.
- UTF-8 byte budget planning, sealed ordered source coverage and persistent
  section checkpoints, response hashes, retry diagnostics and structural reports.
- Preparation/preview/export, incremental import, optional review, selective
  correction/regeneration, source replacement and explicit prompt reconfiguration.
- Generation-run provenance in immutable publications, cache verification
  during rendering and recovery, legacy M2 compatibility.
- M3 regression and real headless rendering tests; no new runtime dependencies
  or automatic remote generation.

## 0.3.0

- Persistent SQLite projects, courses, chapters, source ranges, tasks and catalog restoration.
- Sequential queue, explicit transitions and history, manual input, pause/resume,
  cancel/skip, retry, restart and independent rerender.
- OS-level worker exclusion and recovery of interrupted or prepared publications.
- Durable Markdown cache, configurable viewport and padding, immutable output
  revisions, PNG validation, SHA-256 manifests and integrity checks.
- Queue CLI and synthetic regression, subprocess crash and real rendering tests.
- Hardened recovery validation against inconsistent publication records and
  missing cache hashes; added actual process exits at publication boundaries
  and cross-process control regression tests.

## 0.2.0

- Validated PDF, Markdown and text catalog with content hashes, page ranges, chapter grouping and ordering.
- Multi-source CLI and chapter source provenance in manifests.

## 0.1.0

- Initial package, local CLI, PDF extraction, mock/manual Markdown, headless PNG and SQLite proof of concept.
