# Review fixes and verification — 4 October 2026

This report records the 4 October implementation status. The later
[5 October local validation report](LOCAL_VALIDATION_20261005.md) resolves native
Apple Silicon APSIM validation and records additional defects found and fixed. Earlier dated
reports remain historical evidence. All edits are local; no commits, pushes,
remote repositories, credentials, or system emulators were created.

## Confirmed defects addressed

- Restored the R front end's native three-argument scoring API while retaining
  task scoring as `score_specs` and the two-argument convenience call. Added
  named `cfg`/`config` calibration dispatch and regression tests.
- Restored canonical adapter factory/platform exports and normalized RunSpec
  platform aliases before fingerprinting.
- Matched native R/Python APSIM boolean/numeric validation, nonfinite report
  handling, and replacement of per-experiment override specifications. Integer
  rendering rejects nonfinite values; R no longer overflows at 32-bit limits.
- Added native R/Python `apsim.command` support for interpreter/assembly launches.
  Command arguments and existing argument-file contents participate in cache
  fingerprints. Portable subprocess fixtures now use explicit interpreters.
- Added matching ES-MDA checks for invalid ensemble/iteration sizes, observations,
  and uncertainty. Numerical warning reproduction identified the local Accelerate
  NumPy backend: same-version OpenBLAS replacement passes strict warning checks.
  The opt-in repair script neither suppresses warnings nor changes algorithms.
- Added behavioral public API coverage for original-to-cropmodel modules, seven
  isolated wheel builds/import checks, and a nine-repository local gate runner.
- Included the data development extra in local installation, added coordinated
  CI sibling-ref dispatch, Linux R geospatial prerequisites, and the API/wheel
  checks. Tutorial live-provider checks are isolated from PR gates; cache action
  references are immutable.
- Replaced hardcoded hemp-data paths with `DSSAT_TEST_HEMP_DIR` plus a documented
  fixture fallback. Missing study data is reported separately from executable
  availability.
- Initialized Git metadata for the four underscore repositories. Publication now
  requires reviewed, committed, clean checkouts rather than automatically staging
  everything. Generated outputs remain ignored. New source files still need to be
  included in a future user-authorized commit.

## Review corrections

`cropmodelcalibrator` already had Git metadata; only the four underscore folders
needed initialization. DSSAT is installed and runnable; the skipped hemp tests
need separate experiment data. Native shared R exports plus Python bridges are
an intentional documented architecture, not an obligation to duplicate the
runtime. Compatibility wrappers already forward updates to existing modules;
the new checker catches newly added module/export coverage gaps. Removal of
tracked generated `dssatengine/build/lib` files is retained as cleanup, and clean
wheel verification demonstrates packaging without those files.

## Fresh evidence

Environment: Apple Silicon macOS, Python 3.11.15, R 4.5.3, NumPy 2.2.6 OpenBLAS.
CI is configured for Python 3.11/R 4.3; that R version was not run locally.

| Check | Result |
| --- | --- |
| Nine exact Python offline gates | All pass; individual results below |
| dssatutils / dssatengine / dssatcalibrator | 153 / 69 / 187 passed |
| cropmodelcalibrator | 45 passed after final integer regressions |
| cropmodel_runtime / cropmodel_calibration / cropmodel_data | 55 / 159 / 4 passed |
| cropmodel_workflows / tutorial | 71 / 14 passed |
| Strict RuntimeWarning estimator/value tests | 27 passed |
| Original-to-cropmodel API coverage | 165 module-pair checks passed |
| Clean wheel builds and installed API checks | All seven packages passed |
| R original engine and data suites | Passed; live POLARIS deliberately skipped |
| R dssatcalibrator | 560 assertions passed; one Windows-only skip |
| R cropmodelcalibrator | 45 assertions passed |
| R runtime / calibration / data front ends | 3 / 8 / 71 assertions passed |
| Real DSSAT direct/adapter comparison | All 1,566 records identical; cache replay passed |
| R bridge against real DSSAT baseline | All 1,566 records identical; cached replay passed |
| Dependency consistency, workflow YAML parsing, tracked diff whitespace | Passed |

Workspace gate logs and Git snapshots are in `/tmp/cropmodel-fixes-final`;
R logs are `/tmp/<repository>-final-R.log`; strict numeric JUnit is
`/tmp/cropmodel-fixes-numeric.xml`; wheel output is
`/tmp/cropmodel-wheel-review-fix.log`. Real DSSAT evidence is in
`/tmp/cmr10-validation`. These are temporary local artifacts, not committed data.

Python skip counts include 13 missing/optional tests in each calibration suite
and one runtime platform skip. Slow/live tests are excluded from offline gates.
Non-failing dependency deprecation and optimizer convergence warnings remain;
strict numerical tests pass without runtime-warning suppression.

## Remaining validation limits

The installed APSIM application is Intel-only and fails to launch on this ARM Mac
with `bad CPU type in executable`. Deterministic subprocess tests verify adapter
contracts, not native APSIM model behavior. A compatible native installation or
the supplied Linux integration lane must rerun current full-model validation.
Windows native execution and filesystem crash/restart behavior also need their
own host. No current native APSIM/Windows certification is claimed.

Remote CI requires publication of the local changes and private sibling access.
The four newly initialized repositories still have no initial commit or remote.
Old tutorial study pins deliberately remain intact; local validation checks
current sources, and `sibling_refs` enables coordinated remote verification after
publication. No immutable release or remote green status is claimed.

The software tests do not establish field accuracy, identifiability, or scientific
interchangeability of APSIM and DSSAT parameters. Site-specific inputs, mappings,
and independent holdouts remain required for scientific use.
