# Owned feature coverage

The cropmodel packages own the migrated implementations and committed regression
fixtures. They require no dssatutils, dssatengine, dssatcalibrator or
cropmodelcalibrator Python/R packages or repositories.

| Package | Owned features |
| --- | --- |
| cropmodel_data | Weather and soil providers, download recovery, caching, fixed-width weather/soil output, neutral forcing/layer conversion and APSIM staging |
| cropmodel_runtime | DSSAT grids, FileX/batches, genotype editing, execution and parsers; DSSAT/ APSIM RunSpec adapters, process cleanup, task isolation and caching |
| cropmodel_calibration | All inherited estimators and optimizers, sensitivity/selection, observation sources/fusion, objectives, staged and scoped fitting, validation, forecasts, impact analysis and APSIM native calibration |
| workflows | Local installers, independent package checks, wheel verification, R/Python contracts, provider and real-model validation; complete gridded drivers, land-cover helpers, MPI runner and R analysis/sweep tools |

The old cropmodelcalibrator package is retired. Its APSIM implementation and study
assets are owned by cropmodel_calibration. Python package manifests
record the inherited public functions; verification imports and checks those
functions from installed packages. Native R suites exercise the corresponding
behavioral contracts.

Model-specific parameters, templates and physical state inputs remain explicit.
EnKF and forcing assimilation remain uncoupled prototypes inherited from the
calibration framework; their limitations are preserved in CALIBRATION_GUIDE.md.
Offline checks do not establish scientific validity against field observations.

See [the current audit](../docs/history/FEATURE_AUDIT.md), [migration](../docs/history/MIGRATION.md),
[SOURCE_PROVENANCE.json](SOURCE_PROVENANCE.json) and [historical verification](docs/history/INDEPENDENCE_VALIDATION.md) for scope and origins. Windows and Linux execution are
configured in CI but are not validated by the local macOS run.
