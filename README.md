# cropmodel

One repository for independent DSSAT and APSIM crop-model data, execution and calibration.
Python imports and R package names are unchanged; shared implementations live together.
CI checks out this repository once and installs its local packages. It needs no
cross-repository token, former cropmodel repository or DSSAT-named code repository.

```
packages/
  cropmodel_data/          # Python cropmodel_data; R cropmodeldata
  cropmodel_runtime/       # Python cropmodel_runtime; R cropmodelruntime
  cropmodel_calibration/   # Python cropmodel_calibration; R cropmodelcalibration
workflows/                # installers, examples, tests and integration tools
  gridded/                # full R/Python spatial drivers, land cover, MPI and analyses
.github/workflows/        # unified CI
scripts/pre-push.sh        # exact offline CI gate
```

From this repository root, install into a native Python environment:

```sh
python3 workflows/scripts/install_local.py --dev
```

The default environment is `.venv`; use `--venv`, `--constraints`, `--upgrade`
or `--dry-run` as needed. Activate it before running `bash scripts/pre-push.sh`.
CI uses Python 3.11 and installs `requirements.txt`, which declares the local
packages and their test extras. Third-party requirements remain in each pyproject.toml.
The data package is independent; runtime uses data; calibration uses both.

Install the native R packages in dependency order:

```sh
Rscript --vanilla workflows/scripts/install_local.R .
```

For R/Python bridges, set `CROPMODEL_PYTHON` to the absolute `.venv` interpreter.
Native suites run with `Rscript --vanilla run_r_tests.R` from each package directory.
The combined installed bridge is tested by workflows/scripts/validate_r_contracts.R.

## Testing and CI

Checks run on pushes to every branch, pull requests and manual dispatch.
The required Linux gate runs the exact root pre-push script: deterministic offline
Python tests from all three packages and workflow tools. Separate jobs cover
macOS/Windows and native R/Python contracts. Clean wheels and inherited public API
inventories are checked. All jobs upload logs and JUnit XML even on failure.
Live providers and real APSIM have scheduled/manual integration lanes.
The live-provider lane explicitly enables CHIRPS downloads; its Earth Engine check
can skip when credentials are unavailable. Integration artifacts include the detailed
validation logs as well as JSON reports.

Model executables, full study inputs and generated caches are external inputs;
they are not bundled with source. Small fixed-width fixtures and default DSSAT
templates are included. Real DSSAT can be verified with validate_dssat.py and
explicit binary/source/data paths. No live weather download is needed for offline
APSIM integration; committed provider responses can be replayed.

See [VALIDATION.md](VALIDATION.md) for completed local checks and limits and
[MIGRATION.md](MIGRATION.md) for ownership and source-history preservation.

The complete [gridded workflow](workflows/gridded/README.md) is included, alongside
the model-neutral APSIM/DSSAT task API. See [FEATURE_AUDIT.md](FEATURE_AUDIT.md)
for the direct comparison with the original repositories and model-specific limits.

## R/Python parity note

Native data, runtime and calibration APIs retain their mirrored implementations.
APSIM calibration is native in both languages; task/data conveniences use the
Python JSON bridge from R. Stochastic parity is statistical. Existing documented
plot differences and uncoupled EnKF/forcing prototypes remain; migration does not
change their scientific capabilities. Model integration uses synthetic observations,
not field validation. See each package's detailed feature guide.

Local MPI scheduler and EnKF/forcing numerical checks are documented in
[MPI_ASSIMILATION_VALIDATION.md](MPI_ASSIMILATION_VALIDATION.md).
