# Download interruption recovery — 2026-10-10

The pasted review correctly identified unhandled exhausted NASA POWER network
errors in both gridded weather drivers and source/resolution suppression in the
Bioenergy parallel downloader. Its SoilGrids extraction diagnosis described the
older implementation: required-layer guards, bounded GDAL reads and partial-value
merging already existed in both data-package languages.

Additional confirmed gap: the R driver re-imported historical SKIPPED log rows
into its in-memory soil exclusion set, suppressing recovery even when persistent
records were retryable. It also broke out immediately after a batch extraction
error; the Python SoilGrids branch had no batch retry. These are now corrected.

## Changes

- R/Python weather drivers catch connectivity conditions, including wrapped worker
  errors, recheck completed files and retry only pending points. Fatal configuration
  errors still propagate. Exhaustion persists retryable IDs; the existing download-only
  coverage path reports exit 2.
- Shared request backoff defaults to five attempts, with 5/10/20/40-second waits and
  a configurable 60-second cap. Python NASA now uses that shared helper.
- R/Python SoilGrids driver batches retry missing profiles within the configured
  budget; historical SKIPPED entries do not become permanent exclusions. Existing
  profiles survive failed batches. Required-layer extraction guards remain intact.
- The scheduler continues later source/resolution tasks after child exit 1, preserves
  child exit 2 as partial_success, and returns an overall failure if any task failed.
- R central YAML loaders read UTF-8 explicitly, fixing a reproduced Windows config
  failure in the baseline suite. Tutorial and monorepo workflow twins both updated.
- Updated cropmodeldata installed under the study's .download-runtime/recovery-library.
  Future parallel-download launches prioritize it, with the previous library as a
  dependency fallback. No user caches or production results deleted; no new input
  provenance mechanism added. Alderman field-capacity fallback unchanged.

## Verification

| Check | Result |
|---|---|
| Full data Python offline suite | 238 passed, 1 skipped, 3 deselected |
| Full data R testthat suite | Passed; dependency build-version warnings only |
| Full Bioenergy Python suite | 125 passed, 3 skipped |
| Gridded-driver offline suite | 59 passed, 14 integration/live tests deselected |
| Expanded weather-interruption regressions | 8 passed: R/Python recovery, wrapped worker errors, exhaustion, fatal errors |
| Actual SoilGrids branch recovery regressions | Both languages passed; stale log, batch failure, existing profile reuse |
| Scheduler R suite, real fake-engine subprocesses | Passed; failed remote source, successful local source, partial weather coverage, global concurrency |
| Python compilation / all changed R syntax | Passed |
| Installed R package | Loaded from recovery-library; five-attempt helper verified |
| Live NASA R | Valid 365-day year 2001; OpenSSL; recovered from a connection failure |
| Live NASA Python | Valid same 365-day year; recovered from connection failures |
| Live NASA language comparison | All daily weather values agree within 0.11 printed units |

Live tests used one inland point (31.131, -99.156) in isolated diagnostic output
folders. This validates the NASA path, not universal external-provider availability
or completion of a full-resolution download. The broad live-provider matrix is
not claimed as passed. Regression tests use mocked provider interruptions and
exercise actual driver branches, rather than copied implementations.

Test artifacts are in C:/Users/alwin/Documents/GitHub/.weather-soil-review-20261008/:
`data-python-tests.log`, `data-r-tests.log`, `bioenergy-python-tests.log`,
`tutorial-python-tests.log`, `downloader-recovery-tests.log`,
`recovery-package-install.log`, `live-nasa-r.log`, `live-nasa-python.log`.

The study's separately declared pdfplumber test dependency was absent from the
local Python environment; it was installed only into the isolated test dependency
folder for the full study suite. Subprocess lock tests now explicitly use the
checked-out Python source and terminate their own R child process tree on Windows.
