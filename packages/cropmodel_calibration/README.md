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

Known differences between the twins:

- `step` (rounding a parameter to the writer's grid) is applied in Python only.
- `fixed_parameters()` lists non-calibrated cultivars in Python only.
- `obs_autocorr` uses residuals in Python and observations in R.
- Weather gap filling (`weather.fill_gap`, `NasaPowerProvider`) is Python only. With
  `gap_fill: none`, Python's `acquire_wth` ends the file on the last complete day; R's
  stops with an error when a requested day is missing.
- Python warns about observed variables that no configured output provides. In R, call
  `unmatched_variables()`.
- The command line is Python only. In R, call `nowcast()`, which returns the same tables.

## Calibration behavior (December 2026)

These rules hold in both languages unless listed above.

- **Frozen parameters.** A parameter that selection or staging leaves out stays at its
  start value; it no longer falls back to the value in the genotype file. Warm starts
  reach scoped parameters through `start_by_cultivar` and `start_by_experiment`.
- **In-season runs.** Recalibration, nowcasts and assimilation use only the observations
  they are given. Undated end-of-season values and `Evaluate.OUT` measurements are left out.
- **Several objectives.** `objective.targets: {LAI: 0.5, biomass: 0.5}` fits these variables
  only, with the given shares, however many observations each has. The score is the sum of
  share x normalised RMSE. Shares are rescaled to sum to 1, and again when a target has no
  observations. A list means equal shares. Targets replace `objective.weights` and work with
  `weighting: unified` or `user`, but not with `method.staged`.
- **Best curve and range.** `nowcast` simulates many parameter sets, scores them against the
  dated observations up to the date, and reports the best curve (`best`) with the P10-P90
  range of the `forecast.n_ensemble` best ones. It works with DSSAT and APSIM. See
  [`WALKTHROUGH.md`](WALKTHROUGH.md) section 15.
- **Observed weather only.** Curves go as far as the weather file does, also when the last LAI
  observation is much older. `nowcast` ignores `weather.gap_fill` and `weather.horizon`, with
  a warning. DSSAT stops by itself; for APSIM the clock's end date is set to the last day with
  weather. Adapters for other platforms have no such limit.
- **Phenology.** Dated events are scored once. A sigma supplied by the source is used; a
  relative error on a date variable is replaced by 3 days, with a warning.
- **Minimum error.** `objective.error_model.<variable>.min`, in the variable's own unit, is
  the smallest error an observation can have. Set it when observations can be zero: a
  percentage of zero is no error, and such rows then decide the score (a warning says so).
- **`agmip_wls`.** Weights come from sigma-standardised residuals, so they do not depend
  on units. Rows without a simulated value do not count; a variable with only such rows
  keeps its configured weight, with a warning.
- **Missing simulations.** An observation without a simulated value adds a penalty
  (`missing_simulation_policy: penalize`) or rejects the parameter set (`reject`). That
  includes observations after the last simulated date, unless
  `timeseries_after_simulation_policy: carry_forward` compares them with the last value.
- **ABC-SMC.** Particles carry importance weights, and `ess` is computed from them. The
  posterior differs from earlier versions, which widened with every wave.
- **Failed runs.** They are not cached and never become the best result. An optimizer
  without a single valid run raises an error. Equal scores go to the lowest sample id.
- **Grid design.** `method.sample.engine: grid` returns at most `n` rows (the largest full grid that
  fits), and every parameter reaches both bounds.
- **Cross-validation.** Year folds use four-digit years and the first four characters name
  the site. A perfect calibration fit gives an overfit ratio of `"Inf"` in JSON; an
  undefined ratio is reported as `insufficient_data`.
- **Forecasts.** Percentiles are computed per treatment. `nowcast` returns `last_obs` as
  `{variable: {experiment: {treatment: (date, value)}}}`, so each variable starts from its own
  last observation. `forecast_lai` also accepts it without the variable level, and a single
  pair for one treatment.
- **Observation design.** `recommend_observations` needs
  `diagnostics.keep_all_objectives: true`; otherwise utilities are missing, with a warning.
- **Configuration spelling.** A key that closely resembles a known one is an error; other
  unknown keys give a warning.

Tests against a real DSSAT install need `DSSAT_TEST_HEMP_DIR`, `DSSATCAL_HEMP_DIR`,
`DSSATCAL_DSSAT_DIR` and `DSSATCAL_DSSAT_EXE`. The folders named in the install's
`DSSATPRO` file must exist. Keep the install folder at 51 characters or fewer, because
DSSAT cuts long paths off; `cropmodel_data.dssat_path_issue(exe)` checks an installation.

`calibrator.dssat_exe` can name the Rust version of DSSAT (`dssat-csm`). Without a name the
Fortran version is used first, then the Rust version. `calibrator.dssat_dir` is passed on as
its DSSAT folder, and the length limit does not apply. Cached runs are not shared between the
two versions, or between values of `DSSAT_RELEASE`.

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
