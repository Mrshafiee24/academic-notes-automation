# Integration and stabilization (M6)

M6 validates the complete local application before installer work. The queue,
generation and rendering contracts, SQLite schema and publication format remain
unchanged. No network provider, installer or new runtime dependency is introduced.

## Regression and acceptance on Windows

Use Python 3.10+ with existing browser and optional desktop dependencies:

    .venv\Scripts\python.exe -m pip install -e ".[dev,desktop]"
    .venv\Scripts\python.exe -m ruff check .
    .venv\Scripts\python.exe -m pytest -q

Windows CI installs Qt Essentials and explicitly initializes the offscreen Qt
platform before the full suite. Install Playwright Chromium when an installed
Chrome or Edge channel is unavailable. The native Windows acceptance is separate
from offscreen tests.

Build a wheel in an isolated source snapshot and install it in an independent
environment. From outside the source tree, remove PYTHONPATH and run the
installed interpreter with -I. Use new, disposable output directories:

    python -I PATH_TO_TESTS/accept_installed_m5.py NEW_GUI_ROOT --expected-version 0.9.0
    python -I PATH_TO_TESTS/accept_installed_m6.py NEW_INTEGRATION_ROOT --channel chrome
    python -m pip check

Keep benchmark_m4.py beside accept_installed_m6.py; it supplies the Windows
process-tree working-set sampler. Use --channel chromium for Playwright's
installed Chromium. The GUI workflow uses the native platform when
QT_QPA_PLATFORM is not set and uses installed Chrome by default.

## Multi-chapter acceptance

The M6 script uses four synthetic chapters across two courses, with PDF ranges,
Markdown and TXT inputs. It combines DesktopService and subprocess CLI tasks,
including versioned manual generation and legacy mock generation. It checks:

- Stable identities, duplicate enqueue, persistent preferences and chapter order.
- Global pause, per-task pause, later-chapter processing after a source failure,
  restored-source retry and manual section validation with explicit review.
- Real Chromium PNG/PDF publication, PDF page counts, source provenance and
  SHA-256 verification; no generation on render-only recovery.
- A controlled worker exit after publication rename, reopening the workspace,
  explicit recovery and idempotence; previous revisions remain intact.
- Export of the original revisions, completion manifest and destination hashes;
  full SQLite integrity_check and foreign_key_check.

Each worker writes a log and metrics.json records phase duration, sampled
working-set peak, sampled process count, output bytes and verified hash counts.
On Windows the process-tree sampler includes Chromium and Playwright child
processes, not unrelated system processes. Sampling at roughly 200 ms intervals
can miss short peaks; shared pages can be counted more than once. Measurements
are observations, not hard memory limits or a machine-independent performance
guarantee. The 240-second deadline applies to each owned test worker, not to
normal application work. Compare repeated runs with the same fixture, browser,
hardware and background load before claiming an improvement or regression.

The intentional failure and crash return codes are 1 and 37. The script itself
must finish with code 0 after verification. Do not treat a partially generated
directory, worker log or screenshot as successful acceptance.

## Boundaries

These are synthetic local integration tests, not an academic accuracy evaluation,
power-loss guarantee, hostile filesystem sandbox or broad human usability study.
The existing documented offline, cooperative control, artifact and storage
limitations remain applicable. Keep all generated databases, notes, metrics,
screenshots and export directories out of Git. Packaging and distribution of
the Windows installer belong to M7.
