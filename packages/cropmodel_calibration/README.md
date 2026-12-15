# cropmodel_calibration

Independent calibration algorithms, observation sources, diagnostics, DSSAT and APSIM calibration, and task-based calibration. This package owns its implementation and regression tests;
it requires no `dssatcalibrator`, `dssatengine`, `dssatutils`, or
`cropmodelcalibrator` repository or installed package.

DayCent calibration uses `calibrate_specs` and the shared runtime adapter, including
candidate-specific initialization and dated harvest matching. Python/R task APIs
share sampling, Bayesian, optimization, surrogate and multiobjective engines.
See [DayCent integration](../../DAYCENT_GUIDE.md) for study setup and validation limits.

The cropmodel stack has three installable Python packages and three R packages:
`cropmodel_data` / `cropmodeldata`, `cropmodel_runtime` / `cropmodelruntime`, and
`cropmodel_calibration` / `cropmodelcalibration`. They share functionality with
one another. Data has no runtime/calibration dependency; runtime depends on data;
calibration depends on runtime and data. Model binaries, study templates and
observations remain external user inputs.

```python
from cropmodel_calibration import calibrate, calibrate_specs, validate_loeo
```

From their parent directory, install with:

```sh
python workflows/scripts/install_local.py --dev
Rscript --vanilla workflows/scripts/install_local.R .
```

A wheel or source install uses ordinary third-party and cropmodel package
requirements; no editable DSSAT sibling is needed. The local installer supports
`--venv`, `--constraints`, `--upgrade` and `--dry-run`.

Read [CALIBRATION_GUIDE.md](CALIBRATION_GUIDE.md) for the inherited detailed feature and scientific guidance,
and [MIGRATION.md](../../workflows/MIGRATION.md) for namespace changes.
Run `scripts/pre-push.sh` for the exact offline Python CI gate and
`Rscript --vanilla run_r_tests.R` after installing the native R package.
Live providers and real model binaries are tested in separate scheduled/manual lanes.

Use `run_r_tests.R` for the native R suite: it provides the installed package's
private regression helpers to the tests. Calling `testthat::test_file()` with
only `library(cropmodelcalibration)` does not provide that setup.
When runtime and calibration are both attached, qualify overlapping function
names (for example, `cropmodelcalibration::write_dssbatch` versus
`cropmodelruntime::write_dssbatch`); their argument lists can differ. The
attachment masking message does not indicate a failed namespace import.

## R/Python parity note

Native DSSAT/provider/calibration functions retain their R and Python implementations.
Native APSIM calibration is implemented in both languages. RunSpec execution,
task calibration and neutral data conversion use the Python JSON bridge from R;
set `options(cropmodel.python="/absolute/path/to/python")` or `CROPMODEL_PYTHON`.
Stochastic calibration has statistical parity, not identical random draws.
The impact atlas and specialized diagnostic plots retain the inherited documented
Python/bridge differences. EnKF and forcing remain uncoupled prototypes;
use parameter recalibration for coupled in-season assimilation. Windows native
model execution and remote CI require separate validation.

## Implementation ownership

The DSSAT implementations were migrated under cropmodel names on 5 October 2026,
with their licenses, tests and fixtures preserved. The original repositories
remain unchanged. Future fixes belong to this package; no automatic forwarding
or synchronization with the DSSAT repositories occurs. Packaged API inventories
and offline behavioral tests protect the inherited feature coverage.

Small DSSAT templates are bundled with cropmodel_runtime in both Python and R;
configuration and DSSAT_TEMPLATE_DIR can override them. The tutorial repository
is not required. Study-specific observations and model installations remain inputs.

## Monorepo layout and CI

This package lives under packages/ in the cropmodel repository. Install and run
checks from the repository root using workflows/scripts/install_local.py and
scripts/pre-push.sh. Root .github/workflows uses one checkout and local packages;
no cross-repository read token is needed. The source-history/migration record is
../../MIGRATION.md. Package public APIs and detailed feature guides are retained.

EnKF/forcing numerical and orchestration checks are documented in the
[local MPI/assimilation validation](../../docs/validation/MPI_ASSIMILATION_VALIDATION.md).
They remain uncoupled prototypes for both DSSAT and APSIM.

Native R parity tests now run separately on Linux, Windows and macOS, alongside
the Python platform jobs. CI passes the interpreter's native absolute path from
Python into R (including Windows) and uploads R JUnit XML and logs on failures.
Pytest package gates prioritize their own checkout's source to avoid testing a
different editable installation. Hosted results must be checked after publishing
changes; local macOS validation does not establish hosted Windows/Linux success.
