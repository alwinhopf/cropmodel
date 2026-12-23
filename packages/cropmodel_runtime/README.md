# cropmodel_runtime

Independent DSSAT execution, gridded runs, parsers, fixed-width parameter writers, APSIM tasks, caching and process management. This package owns its implementation and regression tests;
it requires no `dssatcalibrator`, `dssatengine`, `dssatutils`, or
`cropmodelcalibrator` repository or installed package.

DayCent revision 491 supports management schedules, candidate-specific initialization
chains, native soil parameters, binary report extraction and geographic studies.
Python and R share the implementation. See [DayCent integration](../../DAYCENT_GUIDE.md).

The cropmodel stack has three installable Python packages and three R packages:
`cropmodel_data` / `cropmodeldata`, `cropmodel_runtime` / `cropmodelruntime`, and
`cropmodel_calibration` / `cropmodelcalibration`. They share functionality with
one another. Data has no runtime/calibration dependency; runtime depends on data;
calibration depends on runtime and data. Model binaries, study templates and
observations remain external user inputs.

```python
from cropmodel_runtime import RunSpec, run, run_grid, parse_summary
```

From their parent directory, install with:

```sh
python workflows/scripts/install_local.py --dev
Rscript --vanilla workflows/scripts/install_local.R .
```

A wheel or source install uses ordinary third-party and cropmodel package
requirements; no editable DSSAT sibling is needed. The local installer supports
`--venv`, `--constraints`, `--upgrade` and `--dry-run`.

Read [DSSAT_ENGINE_GUIDE.md](DSSAT_ENGINE_GUIDE.md) for the inherited detailed feature and scientific guidance,
and [MIGRATION.md](../../workflows/MIGRATION.md) for namespace changes.
Run `scripts/pre-push.sh` for the exact offline Python CI gate and
`Rscript --vanilla run_r_tests.R` after installing the native R package.
Live providers and real model binaries are tested in separate scheduled/manual lanes.

The sampling grid parity test needs R's `sf`, `terra` and `jsonlite` packages.
Python-only test runs skip it when R or these optional packages cannot load.
The dedicated R/Python CI jobs set `CROPMODEL_REQUIRE_R_PARITY=1` and run the
sampling suite explicitly on all three platforms; missing dependencies fail
those jobs. Unexpected R startup/probe errors remain failures in every mode.

## R/Python parity note

Boundary cell selection is configurable in both native APIs and owned gridded
drivers: `grid_boundary_selection: centre_inside` preserves the default;
`cell_intersection` includes positive-area boundary-overlap cells. See
[GRID_BOUNDARIES.md](GRID_BOUNDARIES.md) for clipping, nested-master padding,
cache isolation, examples and migration requirements.

The R namespace imports `write_wth` from `cropmodeldata`, excluding the same
name from `DSSAT` to avoid an import replacement warning. This preserves the
existing writer selection and does not change Python behavior.

Native DSSAT/provider/calibration functions retain their R and Python implementations.
Native APSIM calibration is implemented in both languages. RunSpec execution,
task calibration and neutral data conversion use the Python JSON bridge from R;
set `options(cropmodel.python="/absolute/path/to/python")` or `CROPMODEL_PYTHON`.
Stochastic calibration has statistical parity, not identical random draws.
The impact atlas and specialized diagnostic plots retain the inherited documented
Python/bridge differences. EnKF and forcing remain uncoupled prototypes;
use parameter recalibration for coupled in-season assimilation. Windows native
model execution and remote CI require separate validation.

Species values that need more digits grow into the blanks before them; a value that must
be rounded gives a warning. Genotype and species files keep their original bytes outside
the edited fields. IDs that differ only by leading zeros ("1" and "01") stay separate.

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

Native R parity tests now run separately on Linux, Windows and macOS, alongside
the Python platform jobs. CI passes the interpreter's native absolute path from
Python into R (including Windows) and uploads R JUnit XML and logs on failures.
Pytest package gates prioritize their own checkout's source to avoid testing a
different editable installation. Hosted results must be checked after publishing
changes; local macOS validation does not establish hosted Windows/Linux success.

DayCent RunSpec execution stages declared schedules, patches scoped parameter
records, verifies native completion and binary state, and parses declared ASCII
reports. Version, crop entries, report units and initialization remain explicit
caller inputs. R uses the same Python JSON bridge. Offline fixtures test valid
zero yield, failed native completion, calendar dates and successful cache reuse.

## Regional sampling

Native R/Python `build_sampling_grid`, `select_cropland_samples`, and `sampling_grid_identity` support anchor, nearest crop, snapped crop centroid and weighted spatial strata. `audit_cells` and `cell_intersections` audit real polygon support rather than assuming nested grids. Sidecars preserve fixed cells, partitions, crop hectares, mask provenance and coverage. See the sibling Bioenergy study SAMPLING_EXPERIMENT.md for the experimental contract and limitations.

Loading sampling points preserves their eight-digit IDs and copies both
`.cells.gpkg` and `.sampling.json` support sidecars. Incomplete sidecars or
sampling identities that would need regeneration are rejected in both native
R and Python, preventing fallback from losing its intended spatial support.
