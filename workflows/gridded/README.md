# Complete spatial DSSAT workflow

The R/Python gridded pipelines, land-cover helpers, MPI runner and R experiment
analysis tools from DSSAT_Gridded_Run_Tutorial are now owned here. They use the
installed cropmodel_data/cropmodeldata and cropmodel_runtime/cropmodelruntime
packages. Original source revisions and hashes are in SOURCE_INVENTORY.json.

Install the monorepo from its root using workflows/scripts/install_local.py --dev
and workflows/scripts/install_local.R. For the complete R driver, install its
third-party dependencies before running; it reports missing packages at startup.
Model binaries, geographic boundaries, licensed providers and study inputs remain
explicit external inputs. The standard templates and carinata management workbook
are bundled with cropmodel_runtime in both languages.

## Run a study

Edit config.yml or supply a partial overlay through DSSAT_CONFIG_FILE. Set
DSSAT_EXE to the absolute model executable and output_root_dir to the study's
output folder. Configure a boundary shapefile for a regular grid, or set
use_existing_point_shapefile and existing_point_shapefile_path for supplied points.
Cropland masks support boundary clipping and optional anchor relocation.

From this directory, run either twin:

```sh
python dssat_main_pipeline.py
Rscript --vanilla dssat_main_pipeline.R
```

The pipeline prepares points, obtains/caches soils and weather, stages isolated
DSSAT run folders, executes treatments or sequences, combines results and writes
maps. Set run_dssat_execution: false to prepare folders for an HPC run. The MPI
runner and editable SLURM example are under hpc/. Install mpi4py against the
cluster's MPI implementation and configure resources and model paths for that
cluster. The runner resolves the model executable before launching subprocesses.

Defaults use packaged templates. template_dir or DSSAT_TEMPLATE_DIR selects
study-specific templates; relative template paths resolve against this directory.
carinata_my_25km.yml is a historical study example requiring its own template and
cropland shapefile. It is not a runnable fixture by itself.

## Tests

The root pre-push gate runs the 33 offline gridded checks separately from the
other suites. R contracts run when the required R packages are installed. Live
provider and binary smoke tests are marked integration and excluded from this gate.
The language-parity CI job repeats gridded checks after installing native R packages.
The cache-path parity checks skip when R or its jsonlite package is unavailable;
the Python cache-path assertions still execute before that optional R check.

A complete, network-free one-point test of both pipeline twins is available from
the monorepo root, using an existing DSSAT installation:

```sh
python workflows/scripts/validate_gridded.py /absolute/path/to/dscsm048 /tmp/new-grid-check --rscript /absolute/path/to/Rscript
```

Use a new, short output path because DSSAT has fixed-length path buffers. This
validator rebuilds a committed soil mapping and repairs one missing SRAD day in a
derived weather copy using the bounded-gap routine. Original fixtures remain
byte-identical. It compares all 38 result columns and checks that both maps exist.
The run is synthetic software validation, not a scientific benchmark.

## R/Python parity note

Both complete DSSAT pipelines are retained, including configuration, source
selection, input preflight, caches, folder generation, execution and maps. Exact
output agreement was verified for the committed one-point scenario. Plot file
layout differs between twins. The inherited weather-by-soil sweep, analysis and
observed-data validation launchers (run_experiment.R, analyze_experiment.R,
validate_against_observed.R and run_all.R) remain R-only. The MPI runner is Python.
Local one-rank and three-rank MPI execution is verified with real DSSAT.
Multi-node networking and SLURM scheduling still require a cluster.

This directory is DSSAT-specific. APSIM grids use the model-neutral RunSpec/run_grid
API and the owned APSIM adapters, demonstrated and tested in ../scripts/validate_all_apsim.py.

## Local MPI verification

Install the optional local MPI environment with
`python -m pip install -r workflows/requirements-mpi-local.txt` from the monorepo
root (macOS/Linux). Production clusters should use their supported MPI runtime.
The installation method follows the [MPI for Python guidance](https://mpi4py.readthedocs.io/en/stable/install.html).

Run `workflows/scripts/validate_mpi.py` with a validated one-point input folder,
the absolute DSSAT executable path and a new short output folder. Supply
`--mpiexec /absolute/path/to/mpiexec` when needed. It checks serial/parallel result
agreement, scratch staging, separate worker files, stale files, invalid points,
empty workloads, timeouts and successful-run cleanup. Original input folders are
only read; all runs use copies. The timeout check uses a deliberately slow fixture.

The MPI runner now writes `run_status_<run-folder>.json` beside its summary,
returns a nonzero status when any point/treatment fails, and retains successful
rows for diagnosis. Old worker parts are removed before each invocation. Use
`--timeout SECONDS` to bound individual treatments; the default remains unlimited.
Use distinct output/scratch directories for concurrent MPI jobs.

## PRISM backend

Set `weather_source: "PRISM"` and `prism_backend: "acis"` (default) for native
ACIS point-history downloads in both R and Python. `prism_backend: "nacse"`
selects the legacy whole-CONUS raster reader. `prism_cache_dir` controls the
cache destination. ACIS requires complete daily temperature and precipitation
through the requested endpoint, capped at today minus two days, before publishing
weather files. Legacy ID-only caches are not reused; see the
[data-package cache guidance](../../packages/cropmodel_data/README.md#prism-point-downloads-and-cache-integrity).
