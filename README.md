# cropmodel

One repository for independent DSSAT, APSIM and DayCent crop-model data, execution and calibration.
Native R/Python boundary-grid selection supports optional intersecting edge cells;
see [grid boundary configuration](packages/cropmodel_runtime/GRID_BOUNDARIES.md).
Python imports and R package names are unchanged; shared implementations live together.
CI checks out this repository once and installs its local packages. It needs no
cross-repository token, former cropmodel repository or DSSAT-named code repository.

DayCent revision 491 now has native input generation, management and initialization
chains, geographic studies, binary report extraction and shared calibration in
Python and R. See [DAYCENT_GUIDE.md](DAYCENT_GUIDE.md) for setup, scientific choices
and platform-validation limits. Licensed DayCent installations remain external.

```
packages/
  cropmodel_data/          # Python cropmodel_data; R cropmodeldata
  cropmodel_runtime/       # Python cropmodel_runtime; R cropmodelruntime
  cropmodel_calibration/   # Python cropmodel_calibration; R cropmodelcalibration
workflows/                # installers, examples, tests and integration tools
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

For an isolated R library, prepend it while preserving the existing library
search paths: `.libPaths(c(normalizePath(".r-library"), .libPaths()))` after
creating the directory. The installer does this when given a library argument.
On Windows, multiple paths in `R_LIBS_USER` are separated by semicolons;
replacing that variable with only a project path can omit the default user
library containing installed dependencies. R's system library remains separate.

## Testing and CI

Checks run on pushes to every branch, pull requests and manual dispatch.
The required Linux gate runs the exact root pre-push script: deterministic offline
Python tests from all three packages and workflow tools. Separate jobs cover
macOS/Windows and native R/Python contracts. Clean wheels and inherited public API
inventories are checked. All jobs upload logs and JUnit XML even on failure.
Live providers and real APSIM have scheduled/manual integration lanes.

Sampling grid parity checks load R's GIS dependencies before running. An
incidental R installation without those packages does not break Python-only
platform checks. Dedicated language-parity jobs require the dependencies and
execute the sampling suite explicitly on Linux, Windows and macOS.

Model executables, full study inputs and generated caches are external inputs;
they are not bundled with source. Small fixed-width fixtures and default DSSAT
templates are included. Real DSSAT can be verified with validate_dssat.py and
explicit binary/source/data paths. No live weather download is needed for offline
APSIM integration; committed provider responses can be replayed.

See [VALIDATION.md](VALIDATION.md) for completed local checks and limits and
[MIGRATION.md](MIGRATION.md) for ownership and source-history preservation.

## Cloud Compute Engine

The cross-platform Google Cloud batch controller is located in
[`workflows/cloud`](workflows/cloud/README.md). It runs bounded Spot VMs with
RAM-sized working storage, per-point checkpoints and verified local downloads.
Cloud result/log/checkpoint storage is **disabled by default** and requires
`--store-results-in-cloud`. Input staging is temporary. Explicit model sources
are required; guest/controller cleanup and a server-side lifetime bound control
idle costs. The documentation describes recovery, costs and validation limits.

## R/Python parity note

Optional Rosetta/euptfv2 soil estimators share the author backends via the data
bridge. Their [public-data validation and installation guide](packages/cropmodel_data/SOIL_PTF_VALIDATION.md)
reports laboratory measurements and controlled DSSAT comparisons; the evidence
does not justify replacing valid supplied hydraulics or changing the default PTF.

Native data, runtime and calibration APIs retain their mirrored implementations.
APSIM calibration is native in both languages; task/data conveniences use the
Python JSON bridge from R. Stochastic parity is statistical. Documented R/Python
placement and surface differences remain: in Python, the DSSAT fixed-width
writers (`edit_cultivar`, `edit_ecotype`, `edit_filex`, `edit_soil`,
`edit_species`, `edit_weather`, etc.) live in `cropmodel_runtime.genotype`
(re-exported by `cropmodel_calibration.writers`), whereas in R they currently
live in `cropmodelcalibration` (`writers.R`); in `cropmodel_calibration`,
extended diagnostic plots/tables (`viz.py`: 17 helpers) and multi-site impact
helpers (`impact.py`: 11 helpers) are Python-only beyond R's `summary_fit_table`,
`make_report`, and `run_impact_atlas`. Uncoupled EnKF/forcing prototypes also
remain; migration does not change their scientific capabilities. Model
integration uses synthetic observations, not field validation. See each
package's detailed feature guide.

Local MPI scheduler and EnKF/forcing numerical checks are documented in
[MPI_ASSIMILATION_VALIDATION.md](MPI_ASSIMILATION_VALIDATION.md).

Native R parity tests now run separately on Linux, Windows and macOS, alongside
the Python platform jobs. CI passes the interpreter's native absolute path from
Python into R (including Windows) and uploads R JUnit XML and logs on failures.
Pytest package gates prioritize their own checkout's source to avoid testing a
different editable installation. Hosted results must be checked after publishing
changes; local macOS validation does not establish hosted Windows/Linux success.

The October 6 synchronization includes the final data serialization/repair fixes,
the native DayCent execution adapter and its R bridge regressions, and the neutral
missing-output penalty fix. Monorepo EnKF/forcing validation and self-contained
genotype fixtures are retained; older sibling versions do not overwrite them.

See [WEATHER_SOIL_PORTABILITY_VALIDATION.md](WEATHER_SOIL_PORTABILITY_VALIDATION.md)
for the October 6 corrections, local results and hosted-CI limits.

PRISM uses the native ACIS point backend in both data-package languages. Cache
identity includes coordinates and request metadata, and incomplete daily forcing
is rejected before publication. The gridded twins accept `prism_backend: "acis"`
(default) or `"nacse"` for CONUS rasters. See the data package's
[PRISM cache guidance](packages/cropmodel_data/README.md#prism-point-downloads-and-cache-integrity).

R 4.3 macOS CI explicitly installs and checks `RcppParallel` 5.1.10 after
dependency resolution because the archived `dtwclust`
binary used by `sensitivity` requires its TBB ABI. Both R workflows verify that
test dependencies load before installing local packages. Calibration parity
fixtures use a package-local Git attribute to retain their committed bytes on
Windows so provenance hashes agree;
APSIM subprocess tests resolve the actual Rscript interpreter, including `.exe`.

An existing Windows checkout may still hold CRLF fixture bytes from before
that attribute was applied. If the provenance-hash test fails, compare the
working files with the committed bytes and restore only verified line-ending
differences. Do not regenerate expected hashes or format fixed-width fixtures
to make the test pass.

The R CI jobs also run the platform-setting regressions after R setup. See the
[October 7 CI audit](VALIDATION.md#ci-behavior-audit--7-october-2026) for checked
behavior, clean-environment results and hosted validation limits.

The [October 12 CI review](VALIDATION.md#ci-failure-review--12-october-2026)
records the stale scheduled branch and the Windows Rscript regression fix.
R dependency inputs are evaluated as R expressions, so logical values must use
quoted uppercase `'TRUE'`. Multiline R regression code runs from a temporary
script file to avoid Windows command-line parsing failures.

Cloud review follow-up: the optional `cropmodel-cloud` wheel provides the shared
workflow CLI for gridded runs and dependent study validation/MILP/LCA stages.
See [cloud workflow and release boundaries](workflows/cloud/README.md#shared-workflow-contract-and-review-fixes-7-november-2026).
Native scientific R/Python APIs are unchanged; operational cloud workflows and R
launchers intentionally share the Python controller.
