# Versioned generation and assisted notes (M3)

## Scope and compatibility

M3 is enabled on a new queue task with --template academic (or another named
template) and --prompt-version. Without a template, legacy M2 tasks and
commands retain their previous behavior, including whole-Markdown manual import.
No network provider, credential, session access, paid request or local LLM is
included. M3 builds on the same M1 catalog, M2 SQLite queue, OS worker lock,
Markdown cache and recoverable publication. No existing M2 task or publication
is migrated to a generation run automatically.

## Provider contract

providers.py defines Capabilities, Request, Result and the synchronous Provider
protocol. Request holds the composed prompt, JSON-encoded source fragment,
completion marker, UTF-8 byte budget, output reserve and deadline. check_budget
rejects invalid limits or oversized requests. A result includes Markdown and
provider metadata. ProviderError is retryable, ProviderTimeout is retryable,
ProviderContextError and ProviderInputRequired are nonretryable.
Unexpected execution exceptions are classified as ProviderExecutionError;
their original messages are not persisted in the queue logs or reports.

| Provider | Behavior and cost |
| --- | --- |
| Mock | Deterministic local fixture: reproduces each source fragment as an indented code block. No model, network or usage fee; no scientific summarization. |
| Manual | Exports a local request and waits for a human-supplied response. No application-side service access or fee. The external service chosen by the user may have its own costs, quotas and data policies. |
| Official API (not implemented) | A future explicit, authorized adapter could enforce provider token limits and network deadlines, classify errors, and meter requests. API billing is separate from ChatGPT subscriptions; verify the service's current terms and pricing before enabling. |
| Other cloud (not implemented) | Evaluate API access, pricing, context, privacy, rate limits, output quality, availability and reproducibility first. |
| Local LLM (not implemented) | Evaluate quality in Persian and mathematics, model licensing, context/KV cache, quantization and memory. A 6 GB laptop GPU and 16 GB RAM may require smaller models or CPU offload. No benchmark or model download has been performed. |

The Mock deadline is checked after its bounded synchronous computation; the
engine also checks elapsed time after a provider returns. This is not a
hard interrupt of a hung third-party call. Manual waiting is intentionally
unbounded. Future network adapters must implement transport timeouts and
appropriate cancellation; no generic kill mechanism is supplied here.
An automatic attempt budget applies per section per worker pass; attempts are
cumulative in SQLite, and explicit retry allows another pass. A process crash
can repeat an uncommitted attempt, never an accepted intact section.

Assisted use of ChatGPT is strictly through normal user interaction. Copy a
request or upload only authorized materials yourself, then save the answer.
A subscription is not an API entitlement. ANA does not control the ChatGPT
website or access cookies, sessions, tokens or private account data. Check
current service rules, privacy settings and API pricing before any future
integration. Source text is treated as data by the prompt, not trusted
instructions; a prompt is not a security sandbox for an external model.

## Prompt management

Templates have immutable (name, version) identities and SHA-256 hashes.
template-add with an identical body is idempotent; differing content requires
a new version. The built-in academic/1 template requests relevant foundational
concepts, formal definitions, mathematics and derivations, algorithms,
worked examples, practice, assumptions, limitations, comparisons, common
mistakes, exam preparation and concise summaries. It asks for source coverage,
uncertainty, accurate notation and separation of source claims from supplemental
explanation; no fabricated references. These are instructions, not guarantees.

Composition order is Master template, academic settings, course identity and
instructions, chapter title and instructions, fixed response contract, section
provenance and completion marker, then JSON-encoded source data. Custom template
text is literal, not executable code or a placeholder expression. The effective
settings and fully composed prompt are snapshotted at enqueue. Existing tasks
do not follow subsequent template additions. Explicit reconfigure creates
a new run, clears only the current cache, increments the task revision and
retains previous run and artifact records. Existing M2 tasks remain legacy.

Default settings (JSON, use a UTF-8 settings file on Windows):

    {
      "detail": "comprehensive",
      "language": "fa",
      "terminology": "en",
      "mathematics": "step-by-step",
      "exam_preparation": true,
      "formatting": "Structured Markdown; English code and notation; mixed RTL/LTR text.",
      "course_prompt": "",
      "chapter_instructions": "",
      "context_bytes": 32000,
      "output_reserve_bytes": 8000,
      "timeout_seconds": 30,
      "max_attempts": 2,
      "require_review": false
    }

Unknown settings and invalid types/bounds are rejected. Context range is
4096–1000000 bytes, reserve 256–500000 bytes and smaller than context, timeout
1–600 seconds, automatic attempts 1–5. Strings are UTF-8 and must not contain
NUL. Text language, mathematical explanations, exam emphasis and formatting
are prompt instructions only. The optional M4 academic rendering preset
provides mathematical typesetting and bidirectional layout independently
of generation (see [rendering guide](rendering.md)).

## Source assembly and context

The ordered chapter source ranges come from M1. Each range is extracted with
source hash validation. PDF pages are one-based inclusive; TXT and Markdown
are one logical page. M1 normalizes surrounding whitespace and PDF page
separators during extraction. M3 preserves all characters of that extracted
text, not all original PDF layout, figures, glyphs or raw file bytes.

The planner computes the complete serialized UTF-8 request size, including
prompt, marker, source reference, JSON escaping and reserved response bytes.
It splits long ranges by size, preferring whitespace boundaries; no silent
truncation. Mock also bounds source expansion into code blocks. Each section
has an ordered ordinal, source index, document hash, page range, character
offsets and fragment hash. The full ordered plan is sealed with SHA-256 and
persisted atomically. Before assembly, the seal, contiguous offsets, source
references, fragment hashes, accepted content hashes and section order are
checked. A missing terminal section cannot silently be treated as complete.

Byte budgets are application envelopes, not actual LLM token counts or a
guarantee that a manual service can fit the request. Actual service context
depends on its tokenizer, conversation history and overhead. Use a fresh
conversation for each request if appropriate. Reconfigure with a smaller
context or larger output reserve if needed. If the prompt itself cannot fit,
the task fails with CONTEXT_BUDGET rather than dropping input. Section planning
is size-based, not semantic; a split can occur inside an equation or topic.
Cross-section scientific coherence, deduplication and semantic coverage
require human review. Extraction currently loads the selected range text
into memory; huge-source resource benchmarks are not supplied.

Entirely textless PDFs are rejected during M1 ingestion, before a task exists.
A selected textless page, missing or changed source during preparation moves
an M3 task to Awaiting User with SOURCE_UNAVAILABLE. Restore/re-register an
identical source and use retry-source, or explicitly replace-sources with a
validated text/OCR version while the task is unplanned and blocked. ANA does
not perform OCR or infer missing content. Replacement preserves chapter
identity and prior run snapshots/publications. Old source documents remain
in the catalog.

## Persistence and state

The additional SQLite tables are created idempotently; M2 tables are preserved.

| Table | Responsibility |
| --- | --- |
| prompt_templates | Immutable name/version, template body and hash |
| generation_runs | Run UUID, task ID, effective prompt snapshot/hash, plan flag, chapter validation report and review state |
| generation_current | Current run reference per task |
| generation_coverage | Sealed ordered plan hash |
| generation_sections | Ordered source, reference, source/body hashes, accepted body, attempts, report and provider metadata |
| generation_responses | Append-only response and failure-attempt records with hash, diagnostics and metadata |
| generation_publications | Publication attempt linked to its historical generation run |

prepare creates and seals a plan without calling a provider, returning the
task to Pending on success. A normal run prepares automatically if needed.
The worker owns the OS lock through preparation, generation and publication.
Every plan/section commit checks the current run ID and expected task state
within the same SQLite transaction. Control commands are cooperative, as
in M2. A pause/cancel may allow a synchronous call to finish, but stale
results cannot advance the pipeline. An accepted section committed before a
crash is reused; a call interrupted before commit may be repeated.
A manual task with missing sections moves to Awaiting User; imports validate
and commit individual sections while it remains waiting. The final accepted
section returns it to Pending. A resumed worker assembles accepted sections
without calling ManualProvider.generate.

The fixed marker ANA-END:<run-id>:<ordinal> must be the final line, exactly
once, for an imported response. The marker is removed from canonical Markdown.
Use one response file per section; a single-section plan permits supply without
--section. The marker proves the response is addressed to that request and
contains a terminal sentinel, not that every source concept was discussed.
Invalid responses are not accepted; reports and bounded response history
remain available. Oversized responses are rejected without retaining their
full text. Review-required tasks wait again in Awaiting User after structural
validation; review-content explicitly exposes the private section bodies.
approve is allowed only for a complete, intact plan with no structural errors.
A subsequent run rechecks the content before committing canonical Markdown.

retry-section clones the current run, retains other accepted bodies and their
origin metadata, and clears only the selected section. correct-section does
the same but imports an explicit corrected section body without a marker;
a failed correction rolls back the new run. These operations require a
non-active task and reset review approval. Manual tasks require explicit
import for missing sections. restart creates a new run with the same prompt
snapshot and regenerates all sections; reconfigure explicitly changes the
snapshot; ordinary retry preserves accepted sections. Previously published
outputs are retained. Rerender uses the validated Markdown and its generation
run without a provider call.

Before rendering and prepared publication recovery, the canonical Markdown
is reconstructed from the sealed plan and compared with its stored SHA-256.
The manifest stores run identity, template/version, snapshot and plan hashes,
review and structural validation report, section references, hashes and
provider metadata. The publication link is committed with its staging record.
M2 recovery verifies the generation linkage and manifest provenance before
publishing. Historical verification uses the linked run, even after prompt or
source changes, not mutable current task settings. Files and records remain
private and local.

## Structural validation

Each issue has severity, code, detail and suggested action. Empty,
invalid UTF-8/NUL, missing or wrong completion markers, wrapped whole-response
fences, unclosed fenced code blocks, invalid section headings, missing body,
whole HTML documents, mismatched math delimiters and output budget excess
are errors that block acceptance. Heading jumps and exact repeated long
paragraphs are warnings. Math checks are heuristic, ignore code blocks/spans,
and may flag currency or unusual LaTeX; escape literal dollar signs.
Plan integrity and final section coverage are separate checks. Markdown
parsing is deliberately permissive in some cases, and not every malformed
construct can be detected. Structural validation does not assess academic
accuracy, completeness of scientific coverage, citations, formula correctness
or coherence. All provider metadata labels academic correctness not_assessed.
Human approval records a workflow decision, not a scientific certification.

## CLI (Windows PowerShell)

Use ana from the activated environment or .venv\Scripts\ana.exe. All queue
commands accept --database PATH before the subcommand. Example:

    ana queue add inputs/lecture.pdf inputs/supplement.md --pages 2:5 --pages all --course ml --number 1 --provider manual --template academic --prompt-version 1 --prompt-config-file inputs/settings.json --channel chrome
    ana queue prepare TASK_ID
    ana queue sections TASK_ID
    ana queue manual-export TASK_ID 1 runtime/section-1.ana-request.json
    ana queue run
    ana queue supply TASK_ID inputs/answer-1.md --section 1
    ana queue validation TASK_ID
    ana queue run

Use the task ID returned by add, repeat export/import for each section, and
if require_review is true use review-content, approve and run. The exported
JSON contains the complete prompt string and marker; copy the prompt value
into your chosen service yourself. It is local and exclusive-create:
existing packages are never overwritten. The package is flushed to a unique
temporary sibling and published without replacement (rename on Windows,
hard link on supported POSIX filesystems). Keep packages under runtime or
private; .ana-request.json files are ignored by Git.

| Command | Purpose |
| --- | --- |
| providers | List supported provider capabilities |
| templates | List template names, versions and hashes |
| template-add NAME VERSION FILE | Add immutable UTF-8 template version |
| template-show NAME VERSION | View template body and hash |
| add ... --template NAME --prompt-version VERSION | Create versioned task |
| prepare TASK_ID | Plan before generation |
| sections TASK_ID | Inspect section progress, source offsets, hashes and diagnostics |
| preview TASK_ID SECTION | Explicitly view full prompt and byte limits |
| manual-export TASK_ID SECTION FILE.json | Export private request without overwrite |
| supply TASK_ID FILE.md --section N | Import and validate one answer |
| validation TASK_ID | Inspect chapter and per-section reports |
| review-content TASK_ID [--run-id RUN_ID] | Explicitly view current or historical bodies |
| approve TASK_ID | Approve complete, structurally valid review |
| retry-section TASK_ID N | Create a run with selected section pending |
| correct-section TASK_ID N FILE.md | Replace a section with a validated human correction |
| retry-source TASK_ID | Retry unavailable source preparation |
| replace-sources TASK_ID PATH [PATH ...] [--pages RANGE ...] | Explicit source replacement of blocked unplanned task |
| reconfigure TASK_ID TEMPLATE VERSION [--provider ...] [--prompt-config-file FILE] | Create new prompt/provider/settings snapshot |
| generation-history TASK_ID | Inspect immutable run identities and versions |
| rerender TASK_ID --width N --height N | Reuse canonical Markdown |
| run / recover / verify / history / check | M2 lifecycle and artifact checks |

Invalid import returns a nonzero exit code and JSON issues without advancing
the task. Other invalid commands return nonzero with actionable errors.
Awaiting User is not itself a failed task. Preview, export, review-content,
and template-show intentionally expose private content on explicit request.
Normal list/show omit note bodies, but configuration and local paths are
private. Use JSON config files to avoid Windows shell escaping issues.

## Validation scope

Run python -m pytest and python -m ruff check . in the development environment.
Synthetic tests cover legacy behavior, prompt snapshots, exact extracted-text
coverage, budget overflow, malformed response markers and math, incremental
import/review/correction, missing source and replacement, provider failure and
retry, real process exit after a committed section and before publication,
worker exclusion, cache reuse, old publication preservation, and actual
headless Chrome/Chromium multi-chapter output. The M2 filesystem and SQLite
limitations still apply. The schema is not encrypted or authenticated against
an adversary who can modify the database and all stored hashes. No current
LLM quality evaluation, service token counting, OCR or desktop GUI is
claimed. PDF export, advanced math rendering and semantic pagination
are available via the M4 academic preset.
