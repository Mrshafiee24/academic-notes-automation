# Academic rendering and export (M4)

## Architecture and compatibility

Enable the academic preset with --preset academic on queue add/rerender.
Without a preset, legacy tasks retain the full-page PNG behavior. Rendering
consumes canonical Markdown, never calls a generation provider, and preserves
the M3 generation run and content hash on rerender.

Pipeline: MarkdownIt (escaped raw HTML and inert links) -> structured HTML
and Pygments highlighting -> local raster assets and KaTeX 0.16.22 ->
loaded fonts and image decoding -> Chromium DOM measurement and pagination ->
static HTML and PNG/PDF capture -> M2 staged publication and verification.
One isolated browser per chapter is closed in finally. No browser profile,
active tab, ChatGPT account, network generation or CDN is required.

## Preset and configuration

Version 1 defaults: 1100 x 1350 CSS pixels, padding 24 px, body font 18 px,
line height 1.65, code 15 px, math scale 1, system font, light theme, default
background, semantic segmentation, both output formats, no image root and
no selected pages. Width 320–4000, height 320–6000, padding 0 to one quarter
of the smaller dimension. Body font 12–32, code size 10–28, line height
1.2–2.4, math scale 0.75–1.5. Themes: light, sepia, dark. Fonts: system
(Segoe UI, Tahoma, Arial, sans-serif) or serif (Times New Roman, Segoe UI,
Tahoma, serif). Background: default or six-digit hex color. Formats: png,
pdf, both. Segmentation: semantic (pack measured blocks) or section
(new page at H1/H2 boundaries where possible).

Settings are validated, persisted as JSON and recorded in manifests. Each
page, including the last, has fixed geometry. Manifest provenance includes
browser and KaTeX versions, sampled actual fonts, math/CSS/pagination hashes.
System fonts and browser versions vary; bit-identical cross-host pixels
are not promised.

## Mathematical typesetting and RTL/LTR

Inline math supports dollar and backslash-parenthesis delimiters; display
math supports double dollars and backslash-bracket delimiters. Place display
equations on separate lines. Common LaTeX fractions, sums, matrices, aligned
environments and symbols are supported, not full TeX. Invalid/unsupported
math or oversized indivisible equations fail explicitly. Escape literal
dollar signs. In Markdown tables escape separator pipes or use lvert/rvert
for absolute values. Code spans and fences are not interpreted as math.
Pygments highlights recognized languages, with escaped plain text fallback.

Bundled KaTeX JavaScript, CSS and WOFF2 assets originate from katex@0.16.22
and retain the accompanying MIT license; unused WOFF/TTF CSS alternatives
are omitted. Font data is embedded in CSS. The render page blocks network
requests. KaTeX trust is disabled, with bounded expansion and size.
The static exported HTML has a restrictive CSP, embedded assets and no
application scripts. Source HTML is escaped and links are inert text.

Paragraphs, headings, lists, table cells and captions use automatic direction
and plaintext bidi layout. Inline code and math use LTR isolation. List
markers stay inside items to avoid mixed-direction marker overflow.
Chromium CDP samples actual visible fonts. Canonical text is unchanged.
Unicode shaping and glyph availability depend on local system fonts.
Neutral punctuation at the boundary of long LTR sentences within RTL
paragraphs follows Chromium's Unicode bidi algorithm and can be visually
ambiguous. For clearer authoring, use separate English definition paragraphs
or explicit inline code for identifiers; the renderer never rewrites source
text to infer intended punctuation direction.

## Local images

Explicitly set --asset-root to a local directory. Only relative PNG/JPEG
references within its canonical root are supported. Absolute paths, schemes,
traversal, redirected paths, SVG and remote images are rejected. Limits:
8 MiB per image and 32 MiB total encoded image data. The per-image limit
applies both to the initial file size and to the actual payload; the binary
read requests at most the limit plus one byte and rejects a larger payload.
Read failures are reported without exposing local paths. The opened regular
file's identity and size/timestamp metadata are compared with the checked
path before and after the read. Observable replacements or modifications
are rejected. Within one render, repeated references to the same normalized
path reuse the first accepted byte snapshot; a later render reads it again.
The accepted bytes are the same bytes embedded and hashed.

PNG IHDR and JPEG frame dimensions are checked before browser decoding:
at most 16,777,216 declared pixels per image and 33,554,432 per chapter,
counting every image occurrence. These are conservative input budgets, not
guarantees of peak decoded memory: compression, animation, decoder overhead
and browser caches can increase resource use. Actual Chromium decoding is
still required. File identity and metadata checks do not constitute OS-level
filesystem isolation or prevent every hostile race.
Adjacent image-only paragraphs and conventional Figure/Fig.
or Persian caption paragraphs are grouped. Images scale within page bounds;
oversized indivisible figures fail rather than clip. Image bytes are hashed
and embedded. Preserve original image files for reproducible full rerenders.

## Semantic pagination

After fonts, math and image decoding, Chromium measures DOM geometry rather
than character counts. Intact blocks are preferred. Heading chains move
with following content where possible. Oversized paragraphs may use remaining
space and split at text-range boundaries; long words have grapheme-aware
boundaries. Math, inline code and images are indivisible. Code blocks split
at newlines, lists between items with continuous numbering, tables between
rows with the header kept with the first data row, and blockquotes between
child blocks. Table headers are not repeated. Oversized rows, nested list
items or equations may fail with LAYOUT_UNSPLITTABLE.

Range-based paragraph and code fragments retain their common inline ancestor
wrappers, including emphasis, strong text, code elements and syntax-highlight
spans. An indivisible equation that extends beyond its table cell fails with
LAYOUT_CELL_OVERFLOW rather than overlapping adjacent scientific data.

FORCED_SPLIT records the original block and fragment count; HEADING_ORPHAN
reports exceptional separation. Each page must contain ordered blocks.
Original blocks are compared with concatenated fragments, including exact
text (except structural wrapper whitespace) and ordered math/image atom IDs.
Final geometry checks visible elements and text ranges against page bounds.
KaTeX accessibility MathML and internal oversized SVG paths are intentionally
excluded, but visible SVG viewports remain checked. Layout failures prevent
publication; no truncation is used to fit a page. Manifest records page
numbers, used height, block/fragment references, coverage digest and warnings.
The layout is greedy, not a global optimizer. Some whitespace and orphan
warnings are possible. Bounds: 4 MiB Markdown and up to 500 pages.

## Export and recovery

Academic publications include notes.md, static notes.html, manifest.json,
numbered PNGs 1.png through N.png if enabled, and notes.pdf if enabled.
PNG dimensions equal CSS page dimensions at device scale 1. PDF uses
0.75 points per CSS pixel. Before publication the queue verifies artifact
names and hashes, PNG structure/geometry, PDF count/geometry and manifest
page-block ordering. New academic publications record `capture_sha256` in
layout schema 2: freshly captured PNG/PDF hashes describe the bytes returned
by Chromium, and reused artifacts retain their verified previous digests.
The queue requires these records for new renders and compares them against
independently hashed files. Historical schema 1/2 publications without the
new field remain verifiable; capture records are not layout-identity fields.
The HTML parser hashes the raw bytes it actually decodes. The queue binds
the prepared manifest to its own serialized text and original artifact hashes.
Artifact hashing checks the opened regular-file identity and size/timestamp
metadata against the checked path. It reads at most the observed size plus
one byte, rejects premature EOF or observable mutation, and rechecks the
path after reading. This preserves streaming hashing and does not provide
an operating-system sandbox or protection against every possible race.
Before setting Completed, both normal publication and recovery of an
already renamed directory recheck the final inventory and artifact hashes.
Recovery now performs the same final guard as the normal rename path,
adding one linear artifact digest pass to that recovery path only, not a
second Chromium render. Existing M2 staged/prepared publication recovers
interruptions before or after directory rename. Old published revisions
remain immutable; failed attempts retain cached Markdown. Abandoned
directories (including a renamed but rejected attempt) are retained for
diagnosis; the database publication state is authoritative. Pause/Cancel are cooperative
at safe boundaries. Physical power loss and hostile concurrent modification
of the filesystem/database are not covered by these guarantees.

Selected-page recapture requires a verified previous academic publication,
unchanged Markdown, settings (apart from selection), layout, static HTML
and engine provenance. The whole chapter is measured again, then selected
PNGs are recaptured and unselected PNGs and any PDF copied and hash-checked.
The renderer checks the exact previous manifest byte snapshot against the
trusted digest stored in the queue before parsing it, so replacement of the
manifest after verification cannot authorize different reused page hashes.
The publication verifier also checks the bytes it parses against the trusted
manifest digest. Engine hashes describe the same UTF-8 byte snapshots supplied
to Chromium, rather than a subsequent read of the script files.
This creates a new complete publication, not a subset PDF. If settings,
assets or layout change, use full rerender. Even a same-dimension image
replacement requires full rerender before subsequent selective recapture.
Old publications retain their embedded images and remain verifiable.
These checks do not provide general filesystem race isolation or defend
against replacement of the entire trusted database and package. New generation
clears selection.

## Windows CLI

    ana queue render-presets
    ana queue render-preview --theme dark --width 1100 --height 1350
    ana queue add inputs/lecture.pdf --template academic --provider manual --preset academic --channel chrome
    ana queue run
    ana queue rerender TASK_ID --preset academic --theme sepia --format both
    ana queue run
    ana queue layout TASK_ID
    ana queue verify TASK_ID
    ana queue rerender TASK_ID --selected-pages 2
    ana queue run
    ana queue recover

Supply manual responses as described in generation.md. All queue commands
accept --database PATH before the command. Add/rerender support --preset,
--theme, --width, --height, --padding, --font, --font-size, --code-size,
--line-height, --math-scale, --background, --segmentation, --format and
--asset-root. Only rerender accepts --selected-pages. Advanced settings
require the academic preset. layout reports diagnostics from the latest
verified publication plus current status/error; without a publication it
returns null layout. run executes rendering/export; rerender does not need
a generation call. Invalid operations return nonzero; task errors persist.

## Verification scope

Run python -m pytest and python -m ruff check . in the development environment.
Tests use synthetic bilingual scientific content, real Chromium, math,
images, table/list/code fragmentation, geometry, manifest integrity,
selected-page rerender, process exits at publication boundaries and
cooperative control. A clean wheel must include the vendored math/font and
pagination assets. Browser installation remains an explicit setup step or
use installed Chrome. No guarantee of arbitrary LaTeX compatibility,
optimal pagination, scientific correctness, OCR or exceptionally large
chapter resource consumption. Desktop UI and installation packaging are
later milestones. No automatic external provider is added by M4.

Focused hardening regressions in test_render_hardening.py exercise nested
inline formatting across pages, highlighted multiline code, cell-local
overflow, mixed Persian/English numbers and punctuation, inert HTML and links
in offline exported HTML, embedded raster assets, and recovery from corrupted
prepared output while retaining the previous verified revision. The bidi
punctuation limitation above still applies. These tests use synthetic sources.
The CLI regression also verifies that a cell-overflow failure can be resolved
by widening the page and rerendering the unchanged canonical Markdown.

Further acceptance covers zero-based ordered lists, explicit continuation
direction, heading chains before oversized paragraphs, malformed image URLs,
and interruption after the first PNG capture. Original text is not rewritten;
plaintext Unicode bidi behavior may still affect visual punctuation and runs.
The rendering browser context is explicitly offline with service workers
blocked, in addition to request routing. This is page-context isolation, not
an operating-system network sandbox for the browser process.

For installed-package acceptance, run tests/accept_installed_m4.py with the
Python interpreter of a fresh wheel installation, without PYTHONPATH and with
a new output directory. The harness uses the installed CLI, synthetic sources,
186 math expressions, 85 table rows, 100 nested emphasis/identifier pairs,
95 multiline string entries, 80 numbered items and a generated raster figure.
It checks complete default, dark-theme and selected-page publications,
including 99 hard line breaks, and exercises installed-CLI rejection of
rehashed structural and capture corruption in a disposable synthetic database. It then
replaces the authorized raster image without changing its dimensions, rejects
selective reuse, verifies the previous publication, performs full rerender and
recaptures the image-bearing page, removes/restores the source image, and
interrupts an actual child process after the durable manifest write but
before preparation, and after publication rename but before database commit.
Recovery abandons the unprepared attempt, rejects a controlled mutation of
the renamed prepared files after verification, and retains the preceding
publication. A fresh CLI invocation then recovers an intact prepared attempt.
All six published revisions are verified and no additional generation is
performed.

Run `python -m pytest -q tests/test_m4_resources.py` for focused regressions
covering image growth during the read boundary, exact byte limits, read errors,
engine assets replaced after execution, and manifest replacement at verification
and reuse boundaries. The fault injections only modify temporary synthetic
resources; they do not simulate OS-level isolation or hostile filesystem access.
Run `python -m pytest -q tests/test_m4_provenance.py` for opened-file identity,
in-place mutation, repeated-resource snapshots, small PNG/JPEG pixel-budget
fixtures, same-byte HTML parsing, PNG/PDF capture replacement, coordinated
manifest replacement, rename-boundary mutation and older schema 2 reuse.
Run `python -m pytest -q -rs tests/test_m4_durable.py` for opened-artifact
identity, premature EOF, resource mutation before capture, manifest fsync
failure and mutation of a renamed publication during recovery. The actual
file symlink case skips on platforms that do not grant creation privileges.
A portable injected resolution/open mismatch also exercises the opened-image
identity guard without requiring symlink privileges; it is not an OS symlink test.
The installed-only `tests/benchmark_m4_durable.py` measures normal publication
and renamed-prepared recovery wall time, digest calls, files and logical
bytes. Compare runs using identical fixtures, separate output roots and
isolated installations; logical bytes are not measured physical disk I/O.

On Windows/Python 3.10.9, three alternating runs per installed candidate
(640 x 480, light, five pages, nine artifacts) preserved the input, HTML,
image and engine hashes. Compared with 24c5d39, median normal worker time
was 4.144 s versus 5.208 s; median digest time was 174.41 ms versus
189.77 ms, with four passes and 35 file hashes in both cases. Renamed
prepared recovery took 304.83 ms versus 359.46 ms (median), with one
versus two digest passes and nine versus 18 file hashes. Logical recovery
read volume was 653,657 versus 1,307,312 bytes. The sample is too small
to attribute the full worker-time difference to the changes; artifact
sizes may vary slightly between captures.

## Semantic structure and publication verification

The paginator checks ordered semantic leaves, ancestor identities, formatting
attributes, list numbering, hard breaks and indivisible atoms against the
original DOM. Temporary identities are removed from the exported document.
An independent streaming HTML parser reconciles block text and atom order,
page/fragment references, math counts, image digests, CSS and CSP with the
manifest. Layout schema 2 also preserves the validated HTML digest before
capture and independent artifact hashing. Schema 1 historical publications
remain verifiable; full rerender is required before selective recapture when
layout provenance changes. The independent checks detect inconsistent
metadata and post-render mutations even when artifact hashes are refreshed.
They do not authenticate a coordinated rewrite of all trusted database and
renderer provenance, prove arbitrary HTML safe, establish mathematical
correctness, or independently prove pixel-level equivalence of PNG/PDF to
Markdown. Preserve the trusted database and historical artifacts.

## Performance and reliability

The paginator brackets a fitting prefix with exponentially growing local
probes, then binary-searches the bracket. This avoids repeatedly cloning a
large fraction of the remaining document. Ordered-list parent indices are
cached during the immutable marking and verification passes. The greedy
prefix-fit assumption and all final geometry, atom and semantic checks
remain in place; this is not a globally optimal pagination algorithm.

Run the following from the development environment on Windows with Chrome:

```powershell
python tests/profile_m4.py --scale 4
python tests/profile_m4.py --scale 8
python tests/benchmark_m4.py runtime/benchmark-new --scale 4
```

Use fresh output directories. The synthetic fixture has 100 prose lines,
table rows, code entries and list items per scale unit, with 200 math
expressions per unit plus a display equation. The profiler excludes the
local image and instruments the actual JS asset in memory. Its probe time
includes diagnostic instrumentation. Compare only identical fixture and
layout settings, preferably over repeated independent runs.

Observed single-run results on Windows/Python 3.10.9:

| Scale | Pagination before/after (s) | Probe nodes before/after | Pages |
| --- | --- | --- | --- |
| 4 | 16.833 / 6.857 | 375298 / 315667 | 39 |
| 8 | 31.289 / 17.398 | 1067357 / 644452 | 78 |

The full scale-4 CLI benchmark took 29.49 / 29.59 s before/after, with
identical HTML and content digests and 40 pages. Sampled process-tree
working set was 1291.0 / 1216.5 MiB. The scale-8 full run completed 78
pages and 1601 math expressions in 101.67 s, with 1415.2 MiB sampled
working set. A scale-2 sepia run at 900 x 1100 produced 25 pages in
17.30 s with 997.1 MiB. These are observations, not performance promises
or statistical evidence of an end-to-end speedup. Summed working sets may
double-count shared memory and periodic sampling can miss transient peaks.
The benchmark excludes setup and independent post-render inspection from
the measured worker interval. No GPU or new monitoring dependency is needed.

The storage tests inject ENOSPC after a partial manifest write, rename
denial, and a real transaction rollback after directory rename. They use
disposable synthetic data, not a physically full disk or hardware failure.
Earlier interruption tests exercise browser closure and process exit at
capture and publication boundaries. Retry and recovery must retain the
previous verified revision and cached Markdown. This does not guarantee
durability against arbitrary hardware failure or physical power loss.

Use `tests/accept_historical_m4.py OLD_SYNTHETIC_DB NEW_DIRECTORY TASK_ID`
with an installed interpreter to check a historical completed synthetic
database. The harness copies the database and immutable publications,
rejects selective recapture when engine provenance differs, performs full
then selective rerender and verifies original hashes and generation history.
Historical input sources and allowed image assets must remain available.
