**5 October update:** this report preserves earlier implementation evidence.
Native Apple Silicon APSIM validation now passes using a pinned source build;
see [the current local report](LOCAL_VALIDATION_20261005.md) for fresh tests and
additional fixes. Remote CI and Windows native validation remain unexecuted.

# Implementation and verification — 1 October 2026

The cropmodel packages now depend on and expose the current canonical DSSAT
libraries, rather than maintaining older copies. The private APSIM extension and
the RunSpec front ends use the same calibration registry. The original tutorial
continues to drive the canonical engine. All changes remain local and uncommitted.

## Implemented

- Removed vendored DSSAT engine/calibrator Python and native R implementations
  from the preview packages. Forwarded all current public modules/functions and
  added native R exports by reference. Removed obsolete build/source artifacts.
- Routed RunSpec calibration through the shared estimator registry, keeping the
  task API and standardized RMSE return contract. Simulation, treatment and cycle
  identities remain distinct; bounds, units, missing outputs and duplicate
  predictions are checked.
- Added APSIM observation-source ingestion, shared forecast curves, adapter-aware
  impact atlases, R SQLite report fallback, strict residual alignment/unit checks,
  explicit late-series behavior, and process-tree timeout cleanup.
- Centralized Python process execution in dssatengine. A fresh POSIX worker avoids
  the macOS subprocess crashes seen after numerical libraries load; inherited
  locks protect active model workspaces. Windows uses Job Objects.
- Exposed every shared provider through cropmodel_data, plus WTH-to-MET and selected
  SOL-layer conversion. Native R utilities retain their owners; neutral input
  conversion/staging use the same Python implementation through an R front end.
  Initial states and crop extraction parameters stay explicit scientific inputs.
- Updated combined Python/R installers, compatibility checks, canonical CLI
  forwarding, action pins, isolated CI lanes, exact pre-push gates, logs/JUnit
  artifacts, scheduled provider/model workflows, documentation and parity notes.
- Fixed the tutorial's minimal R jsonlite dependency and stale utility reference.

## Executed verification

Python 3.11.15 and R 4.5.3 on macOS ARM. CI declares Python 3.11 and R 4.3;
the local run does not claim execution on the CI machines.

| Repository | Offline Python result |
| --- | --- |
| DSSAT_Gridded_Run_Tutorial | 46 passed, 43 warnings in 38.76s |
| dssatutils | 149 passed, 3 deselected, 236 warnings in 7.64s |
| dssatengine | 69 passed in 5.10s |
| dssatcalibrator | 179 passed, 13 skipped, 3 deselected, 72 warnings in 13.98s |
| cropmodelcalibrator | 35 passed, 1 deselected, 4 warnings in 19.05s |
| cropmodel_runtime | 55 passed, 1 skipped in 7.63s |
| cropmodel_calibration | 159 passed, 13 skipped, 3 deselected, 72 warnings in 12.17s |
| cropmodel_data | 4 passed in 1.23s |
| cropmodel_workflows | 62 passed in 24.14s |

The native R suites for the original libraries, APSIM extension and three front
ends passed. Installed R bridge checks passed execution, scoring, calibration,
cache replay and failure handling. R data conversion/writing and the installed R
impact-atlas wrapper also passed.

Every shared Bayesian estimator (GLUE, SMC-PF, MCMC, DREAM, ES-MDA, Bayesian
optimization, ABC-SMC and history matching), three optimizers, surrogate fitting
and NSGA-II ran through the APSIM subprocess fixture. Forecast, impact, source
fusion, SQLite, units and late-series regressions passed. Task-adapter tests cover
additional shared estimators and verify returned RMSE against independent scoring.

Six clean wheels built with exactly one declared namespace each. The installed
wheel APSIM suite passed 35 tests, with the opt-in live model test skipped.
The combined editable Python installer passed pip check and updated the workspace
Python environment. The native R installer also updated the default local library successfully;
installed bridge checks passed in that library and in an isolated test library.

Real DSSAT direct execution and the shared adapter matched exactly across 1,566
records and six treatments, including cache replay. Test model outputs and logs
are under /tmp/cropmodel-repo-audit; generated simulations are not repository source.

## Limits

The installed APSIM 2026.9.8108.0 application and its managed assembly are Intel
only. They cannot run on this ARM host. A temporary verified ARM .NET runtime also
could not load the Intel assembly, so the full native APSIM suite was not completed
in this run. The executable and shared estimator fixtures passed; this is not a
claim of native APSIM or independent field validation. Previous Linux/macOS
operational reports remain historical evidence.

Windows native model execution and the authored GitHub workflows were not run
locally. Private sibling checkout requires CROPMODEL_READ_TOKEN. No repositories
were published, and no changes were committed or pushed.

Biological parameters and model file formats differ. APSIM uses bounded model
paths and complete study templates; DSSAT genotype-file discovery remains specific
to DSSAT. EnKF/forcing remain guarded uncoupled prototypes for both models.
Independent observations, physiological bounds and held-out validation remain
necessary for scientific use. See FEATURE_PARITY.md for the capability contract.
