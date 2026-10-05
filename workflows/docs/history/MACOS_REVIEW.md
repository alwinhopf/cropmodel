# Local migration review — 6 September 2026

**7 September follow-up:** the SQLite blocker below has been reproduced and a
shared-runtime fix applied. This document preserves the original review; see
[MACOS_SQLITE_FIX.md](MACOS_SQLITE_FIX.md) for the fix and subsequent validation.

The four extracted folders are `cropmodel_runtime`, `cropmodel_calibration`,
`cropmodel_data`, and `cropmodel_workflows`. They are intact against the supplied
validation manifest: all 228 source checksums match. The three supplied wheat
example checksums also match. No original ZIP was available for an independent
archive-to-folder comparison. These folders have no `.git` histories locally.

## Findings

1. **Mac execution blocker in the preview:**
   `cropmodel_runtime/python/cropmodel_runtime/adapters.py:186` opens APSIM SQLite
   output with `mode=ro`. On this Mac's Python 3.11.15 / SQLite 3.51.0, the native
   APSIM baseline produces a valid WAL-mode database but this connection fails
   with `unable to open database file`. On a separate copy, opening read-write
   succeeds and returns 366 Daily rows; a subsequent read-only open succeeds.
   Database initialization/recovery handling needs a targeted fix and regression
   coverage before claiming full macOS support. The complete suite stops at its
   first baseline check; grid, crash, holdout and R bridge integration were not
   rerun on macOS. See `runs/macos-review/baseline.log` and `suite.json`.
2. **Linux-specific validation setup:** the supplied installer and launcher expect
   `command.json`, `opt/apsim`, and `usr/share/dotnet`. Setting
   `CROPMODELCAL_APSIM_EXE` alone does not configure this preview. This review used
   an ignored local descriptor under `runtime_cache/macos` pointing to the native
   app, with directory links for the launcher's runtime fingerprints. No Linux
   executable or container was used. Native install discovery is still needed
   for a straightforward cross-platform workflow.
3. **Separate architectures:** existing `cropmodelcalibrator` is not the new
   `cropmodel_calibration`. The preview retains legacy `dssatengine` and
   `dssatcalibrator` Python namespaces and its new R interfaces call Python.
   Use an isolated environment; do not replace existing packages or assume the
   preview's R interface is a second independent APSIM implementation.

## Local verification

| Component | Result |
| --- | --- |
| Preview runtime offline Python | 51 passed |
| Preview calibration offline Python | 156 passed, 13 skipped, 3 slow deselected |
| Preview shared contracts | 40 passed |
| Preview legacy R runtime/calibration | Both passed; calibration had 2 documented skips |
| Existing cropmodelcalibrator offline Python | 167 passed, 13 skipped, 5 slow deselected |
| Existing cropmodelcalibrator R | Passed; 2 documented skips |
| Existing cropmodelcalibrator real APSIM, Python | Passed |
| Existing cropmodelcalibrator real APSIM, R | Passed; synthetic best population 120 |
| Preview complete native macOS suite | Failed at SQLite collection in baseline |

All logs from this review are under `runs/macos-review/`. The isolated environment
is `venv/`, with Python 3.11.15 and editable local packages plus the declared
SALib/scikit-learn extras. R tests used `Rscript --vanilla` because this machine's
normal startup tries to source a missing `renv/activate.R`. Differences from the
historical Linux test counts reflect available optional dependencies/platform
skips; they are not a rerun of that exact environment. No native DSSAT executable
was rerun. The existing Linux reports remain unchanged.

## Applied macOS configuration

Added the following to `/Users/alwinhopf/.zshrc` for new interactive shells:

```bash
export CROPMODELCAL_APSIM_EXE="/Applications/APSIM2026.9.8108.0.app/Contents/Resources/bin/Models"
```

Both Python and R discovery in the separate `cropmodelcalibrator` now include
`APSIM*.app/Contents/Resources/bin/Models`; the example configuration no longer
sets a placeholder executable over automatic discovery. README instructions and
matching R/Python regression tests were added. Both languages resolve the exact
installed executable, which reports APSIM 2026.9.8108.0. Existing native integration
tests passed using the app's official Wheat.apsimx and AU_Dalby.met fixtures.

Changes are uncommitted; nothing was pushed. The four preview packages' source
files were left unchanged for review. Synthetic recovery tests establish software
operation, not field accuracy; Windows and APSIM Classic remain unvalidated.
