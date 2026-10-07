# Weather, soil and portability validation — 6 October 2026

The corrections are present in the owned monorepo data package, standalone
cropmodel_data and the legacy dssatutils library. No runtime dependency on a
DSSAT-named repository was introduced. All source changes remain uncommitted.

## Corrected behavior

- Daily numeric fields reserve the separator skipped by DSSAT's header reader.
  Precision falls back only when necessary, including the 999.96 rounding
  boundary; negative temperatures remain valid. Values are never silently clipped.
- Native weather writers convert provider wind from m/s to km/day exactly once,
  preserving missing values and matching wind-height metadata. Common gridded
  conversions retain m/s internally. ERA5-Land declares its 10 m wind height.
- Repairs recover legacy adjacent fixed-width fields without dropping dates.
  Rewritten large values have integer precision so the native reader sees them.
- iSDAsoil, LUCAS, SSURGO, gNATSGO and Alderman conductivity writers preserve
  the native columns across rounding boundaries and character-valued responses.
- R soil adapters avoid fork on macOS, retain Windows socket workers and keep
  Linux's existing parallel path. Policy and socket serialization have offline tests.
- Monorepo synchronization also carries the final DayCent adapter/R bridge,
  neutral weather calendar regression and missing-output residual penalty fix.
  Existing monorepo EnKF/forcing fixes and self-contained fixtures are retained.

## Local results

Completed on macOS ARM64 using Python 3.11.15 and installed native R packages
(R 4.5.3 locally; workflows specify R 4.3). No live downloads or real model runs
were required for these checks.

| Gate | Passing results | Optional skips |
|---|---:|---:|
| Monorepo Python data | 174 | 1 |
| Monorepo Python runtime | 75 | 0 |
| Monorepo Python calibration | 257 | 13 |
| Monorepo workflow tools | 75 | 0 |
| Monorepo gridded workflow | 33 | 0 |
| **Exact monorepo offline gate** | **714** | **14** |
| Standalone Python data | 174 | 1 |
| Standalone Python runtime | 75 | 0 |
| Standalone Python calibration | 240 | 13 |
| Standalone workflow tools | 78 | 0 |
| Legacy dssatutils Python | 170 | 0 |
| Installed monorepo R data | 434 assertions | 1 |
| Installed monorepo R runtime | 175 assertions | 0 |
| Installed monorepo R calibration | 637 assertions | 2 |
| Installed standalone R data | 434 assertions | 1 |
| Installed standalone R runtime | 175 assertions | 0 |
| Installed standalone R calibration | 605 assertions | 2 |

Legacy dssatutils's complete R suite passed with its optional live POLARIS skip.
The installed R/Python execution, scoring, calibration, cache and failure
contracts passed. Three clean wheels built, installed and passed public API
checks with retired namespaces blocked. Dependency consistency, Python/R source
parsing and diff whitespace checks passed. Third-party GIS deprecation and
Gaussian-process convergence warnings remain; there were no test failures.

The Bioenergy_Model_Input_Comparison study's selected `.download-runtime/library`
was refreshed with dssatutils 0.5.1 and checked in a fresh R process. Its older
locked renv library was not replaced. Existing weather files were not rescaled:
verify writer provenance before regenerating cached output to avoid double
conversion. A legacy adjacent-field file must be rewritten before DSSAT uses it;
the repaired parser alone does not change the native model input.

## CI checks and limits

Actionlint 1.7.11 accepted all 19 workflows in the 15 workspace repositories.
This checks workflow syntax, expressions and action inputs; optional shellcheck
and pyflakes integrations were disabled. The invalid unquoted colon in
dssat_lca_tea's platform job name was corrected; its 10 Python tests and R core
smoke passed.

The six affected library/stack repositories now have native R parity matrices
for Linux, Windows and macOS as well as their existing Python platform lanes.
Windows R bridges receive `sys.executable`, rather than an MSYS `/c/...` path.
R runners produce JUnit XML at the repository root; uploads run even on failure.
Fast gates exclude live providers and package pytest configuration prioritizes
the checkout being tested.

These are local checks, not hosted success claims. Hosted Linux/Windows/macOS
jobs have not run against these unpushed changes. The GitHub CLI lacks an
authenticated session here. Standalone runtime/calibration/workflow jobs still
require their existing CROPMODEL_READ_TOKEN for private sibling checkouts;
workflow validation cannot prove that those secrets are configured. The monorepo
uses a single checkout and requires no private sibling token. No commits,
pushes, remote settings changes or workflow dispatches were performed.
