# Complete spatial DSSAT workflow

Each generated FileX field row uses the grid point�s longitude in XCRD and latitude in YCRD, including templates with existing numeric coordinates.

Soil cache reuse always checks full fixed-width layers and hydraulic limits,
even with `check_soil_downloads: false`. Invalid derived profiles are removed
and fetched again; valid profiles and raw rasters remain available. SoilGrids
retry batches validate their outputs before declaring a point ready.

DayCent studies are routed through the shared package by setting `model: daycent`
and `daycent_study_config` in the config overlay. Both drivers dispatch before
DSSAT setup. The DayCent study supports provider inputs, geographic grids and
cropland masks, initialization, neutral reports/maps and preparation for the
DayCent MPI runner. See [the DayCent guide](../../DAYCENT_GUIDE.md).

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

Set `grid_boundary_selection: cell_intersection` to include edge cells whose
centres are outside the boundary; the default is `centre_inside`. For nested
grids set `master_grid_coverage_spacing_m` to the largest target width. Clipping
and cropland sampling are separate settings. See the runtime
[boundary-grid guide](../../packages/cropmodel_runtime/GRID_BOUNDARIES.md) for
native R/Python examples, cache identities and CRS requirements.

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

Soil and weather caches belong to one set of points. The first set uses the plain
cache name, and its point IDs and coordinates are recorded in `<cache>.points`. Another
set under the same project name gets a name ending in a hash of its IDs and coordinates,
and the old cache is kept. A set that only adds or drops points can share a cache: all
files there for its points must state the requested coordinates to about 0.0005 degrees
(55 m), and none of its points may be recorded further away. The record includes points
without a file, such as excluded ones.

Older caches have no record and are reused by the same check of their files. Points
without a file cannot be checked there, so the driver prints how many there are; if the
grid has changed since that cache was made, set a new `cache_identity`. Older caches whose
files state a station, relocated or source-profile position (DWD, spatial fallback,
SOILGRIDS_10K, AGMIP, WOSIS) are built again once.

If the download step is off, a cache for another location stops the run. The driver
prints the names it uses. Set `cache_identity` to name caches yourself.

The pipeline prepares points, obtains/caches soils and weather, stages isolated
DSSAT run folders, executes treatments or sequences, combines results and writes
maps. Set run_dssat_execution: false to prepare folders for an HPC run. The MPI
runner and editable SLURM example are under hpc/. Install mpi4py against the
cluster's MPI implementation and configure resources and model paths for that
cluster. The runner resolves the model executable before launching subprocesses.

### Settings that change results

| Setting | Default | Meaning |
| --- | --- | --- |
| `initial_soil_water` (config.yml) | `template` | `template` keeps the FileX's SH2O for every soil, so a layer can start below one soil's wilting point and above another's field capacity. `soil_fraction` starts each layer at LL + `initial_soil_water_fraction` * (DUL - LL) of the point's own soil. |
| `initial_soil_water_fraction` | `1.0` | One value, or one per initial-condition level of the template. |
| `cropland_nodata` | `noncrop` | Raster gaps and the part of a cell beyond the raster count as not cropland. `exclude` leaves them out of the fraction, as before December 2026. |
| `ANOVA_METHOD` (environment) | `typeII` | Variance shares that do not depend on factor order, with a site term. `sequential` restores the former split. |
| `VALIDATE_INITIAL_WATER` (environment) | relative | `validate_against_observed.R` starts every soil source at the available-water fraction that the experiment's own soil had. `template` keeps the FileX's SH2O. |
| `VALIDATE_SOIL_ANALYSIS` (environment) | off | The FileX's soil analysis describes the experiment's soil, so it is not applied to other soils. `keep` applies it to all. Initial soil nitrogen still comes from the FileX. |

With `reuse_cropland_grid` or `reuse_master_grid`, a saved grid is reused only while its
settings, boundary and cropland raster are unchanged. `<grid>.grid-provenance.json` records them.
Each language keeps its own record, so switching between R and Python rebuilds the grid.
With `cropland_relocate_anchor: true`, points can move in a rebuild. If a point has moved by more
than about 0.0005 degrees (55 m), the grid gets new soil and weather caches and the old ones are
kept. Points recorded as having no soil or weather data are then tried again. Smaller moves keep the
old files; set a new `cache_identity` to build all inputs again.

Defaults use packaged templates. template_dir or DSSAT_TEMPLATE_DIR selects
study-specific templates; relative template paths resolve against this directory.
carinata_my_25km.yml is a historical study example requiring its own template and
cropland shapefile. It is not a runnable fixture by itself.

## Tests

The root pre-push gate runs the offline gridded checks separately from the
other suites. R contracts run when the required R packages are installed. Live
provider and binary smoke tests are marked integration and excluded from this gate.
The language-parity CI job repeats gridded checks after installing native R packages.
The cache-path parity checks skip when R or its jsonlite package is unavailable;
the Python cache-path assertions still execute before that optional R check.
Plotting regressions cover multi-point maps and single-point map suppression in
both languages. PRISM dispatch checks cover default and overridden radiation and
chunk-size settings. Multiline R test programs run from script files for Windows
compatibility; cache paths are compared by filesystem identity across languages.

A complete, network-free one-point test of both pipeline twins is available from
the monorepo root, using an existing DSSAT installation:

```sh
python workflows/scripts/validate_gridded.py /absolute/path/to/dscsm048 /tmp/new-grid-check --rscript /absolute/path/to/Rscript
```

The Rust version of DSSAT (`dssat-csm`) works in the same way. When it is not in the DSSAT
folder itself, name that folder with `DSSAT_BASE`, or `--dssat_root` in the MPI runner.

Use a new, short output path because DSSAT has fixed-length path buffers. This
validator rebuilds a committed soil mapping and repairs one missing SRAD day in a
derived weather copy using the bounded-gap routine. Original fixtures remain
byte-identical. It compares all 38 result columns; maps are skipped for a single point.
The run is synthetic software validation, not a scientific benchmark.

The land-cover helper averages the valid pixels of each block in both languages,
including incomplete blocks at the right and bottom edges.

## R/Python parity note

Both complete DSSAT pipelines are retained, including configuration, source
selection, input preflight, caches, folder generation, execution and maps. Exact
output agreement was verified for the committed one-point scenario. Plot file
layout differs between twins. The inherited weather-by-soil sweep, analysis and
observed-data validation launchers (run_experiment.R, analyze_experiment.R,
validate_against_observed.R and run_all.R) remain R-only. The MPI runner is Python.
Local one-rank and three-rank MPI execution is verified with real DSSAT.
On 30 December 2026 the MPI runner also passed on a cloud VM with the Fortran and the Rust version:
five ranks on two simulated nodes gave the same results as one process.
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


Provider repair (8 October 2026): see the owned data package's
[repair record](../../packages/cropmodel_data/PROVIDER_AUDIT_FIXES.md) and
[provider guide](../../packages/cropmodel_data/PROVIDERS_GUIDE.md). Regenerate
legacy converted inputs into new output directories/mapping CSVs; reuse raw
provider caches. The workflow exposes `prism_srad_method` (`bristow_campbell`,
`prism` for native soltotal, or `none`), `prism_point_chunk_size` (32 by default)
and `eobs_version` (explicit CDS release pin). Full forcing coverage is required;
local rainfall hybrids require complete replacement. R/Python behavior is mirrored.


Download recovery: transient provider requests use five bounded attempts with
5/10/20/40-second default waits (configurable helper cap: 60 seconds). The R and
Python weather drivers catch exhausted connectivity errors, recheck completed
files, and retry only missing or invalid points within the configured batch
budget. Non-transient configuration errors remain fatal. Exhausted weather
points stay retryable; download-only runs report partial coverage with exit 2.
SoilGrids batch retries preserve existing profiles and do not treat historical
SKIPPED log entries as permanent geographic exclusions. Required raster layers
must succeed before any new profiles are published. The Bioenergy scheduler
continues independent source/resolution tasks after a child failure and reports
all failures in its final summary.

Single-point runs skip yield-map generation in both R and Python; results CSVs are still written.

AgERA5 time-series caches allow fully masked cells alongside complete cells in a coastal tile. Partial missing data and incomplete calendars still fail validation; each site keeps its nearest cell and requires complete forcing.


## Optional bounded land sampling

When disabled, extraction uses the configured point. Both R and Python can
optionally retry a missing soil or weather input at land-mask pixel centres,
ordered by geodesic distance. Every accepted candidate must produce one complete,
validated soil profile or the entire requested weather period at the same location.
The model point and ID remain unchanged. Values from different locations are never
mixed. Transport, authentication and corrupt-raster errors remain retryable errors;
they do not justify a geographic substitution.

```yaml
input_fallback_enabled: false
input_fallback_land_mask: ""
input_fallback_land_values: []
input_fallback_max_distance_m: 500
input_fallback_max_candidates: 10000
input_fallback_within_cell: true
input_fallback_cell_crs: "EPSG:5070"
```

To enable land mode, provide a readable categorical raster and its explicit valid land
classes. For example, NLCD class 82 means cultivated crops; codes from another
land-cover product must be chosen from that product's legend. The search is
bounded by distance, candidate count and, by default, the original square study
cell. A count limit can stop the search before the full radius is exhausted.
Candidates are centres of the supplied mask, rather than necessarily centres of
the source raster. Station and prebuilt-profile sources retain their native
matching rules. This feature therefore finds the nearest *tested mask location*
that returns a valid input; it does not establish equivalent soil or climate.

The policy creates distinct input-cache directories. Shifts and failures are
written to run logs; no soil/weather provenance sidecars are added. Changing the
contents of a mask at the same path requires clearing the affected input cache.
NoData alone does not establish that the original point is water or a quarry.
A cropland centroid can also fall outside cultivated land.

SOILGRIDS_ONLINE samples the native product. SOILGRIDS_10K selects prebuilt source
profiles; it does not calculate an area-weighted mean over the current study grid
cell. Optional relocation preserves these source-specific extraction rules.


## Sampling mode selection (11 October 2026)

`input_fallback_enabled: false` disables geographic fallback. When enabled,
`input_fallback_mode` selects one of:

- `nearest_valid`: no land mask required. Test locations on a local metric lattice
  (`input_fallback_search_step_m: 50`) in increasing distance order, bounded by
  radius, candidate cap and study cell. This finds the nearest valid *tested
  location*, not necessarily the exact nearest source pixel. It does not establish
  that the replacement is land or cropland.
- `nearest_valid_land`: require `input_fallback_land_mask` and explicit
  `input_fallback_land_values`; test eligible mask pixel centres as previously.

Both modes require complete validated inputs at one replacement location and
retain the same network/error safeguards. The Bioenergy study configuration now
activates `nearest_valid` with a 500 m radius and 50 m step. Change the mode to
`nearest_valid_land` and supply mask/classes to enable filtering; set enabled to
false to disable. Policy keys separate caches for the modes and search spacing.
Existing files remain untouched; running processes need a relaunch to adopt it.


Completion accounting now loads stored soil/weather exclusions even when their
processing steps are disabled. Cached-input runs publish complete or partial
status without depending on variables created by a download step. Missing inputs
without a verified permanent exclusion remain failed points. Successful point
results remain available for resume.


Soil provider selection is independent of point-based SOL naming. SoilGrids
Online, SoilGrids 10K and POLARIS use their own extraction branches in both R and
Python, even when their profiles are named by point ID. LUCAS is selected only
when the configured soil source is LUCAS.


### Input recovery and independent relocation switches

Regional input preparation and sweeps use the top-level `input_fallback_enabled`
setting. Set it to `false` to download at the configured original grid points
without searching nearby coordinates. Point validation independently uses
`validation_pipeline.input_fallback_enabled`; set that to `false` for direct
site/selected-point downloads or `true` for the configured nearest-valid mode.
An explicit `INPUT_FALLBACK_ENABLED` environment override takes precedence.
Disabling relocation does not request entire provider raster archives: the
configured sources, points, years and provider cache mechanisms still apply.
Relocated and direct-point inputs use separate cache identities.

Configured weather repairs are applied before deciding to search for another
coordinate. DAYMET multi-year HTTP 5xx failures are retried as individual years
at the same coordinate. POLARIS no-data and Alderman query failures retain
distinct missing-data versus retryable outcomes. The Alderman field-capacity
fallback is unchanged. R and Python use a shared operating-system file lock
per input directory while preparing inputs; it is released when the process
exits. All concurrent processes must use the updated package and drivers.

With `check_provenance: false`, both sweep languages skip post-run input manifests, and the engine skips soil/weather content fingerprints (including per-point resume fingerprints). Model/grid identities and completion records remain active. Changing input contents will not invalidate saved results in this mode; remove obsolete results explicitly when needed. The study forwards this setting to regional and point-validation engines; `CHECK_PROVENANCE` overrides the configuration.


## Shared SoilGrids raster cache

The R/Python soil stages accept `soilgrids_cache_dir`, `soilgrids_cache_download`,
`soilgrids_cache_scope` (region/world), `soilgrids_cache_bbox`, and
`soilgrids_cache_buffer_degrees`. Blank directory keeps remote access; a relative
directory resolves under `provider_cache_root` (default `input_root_dir`). Use `soilgrids_raster_cache` beside the weather caches. Region acquisition uses the full prepared grid's WGS84 bounds with a
configurable margin; world acquisition is explicitly opt-in. Both use the shared
`cropmodel_data` tile downloader; R acquisition uses its Python bridge, while
R/Python extraction stays native. Failed acquisition is an explicit resumable
soil-task error. Local tile reads never silently fall back to the network.
The updated shared packages must be installed; historical remote pins do not yet
include this unreleased feature. Existing caches and generated profiles are preserved.


Resolution-relative fallback: `input_fallback_resolution_fraction: 0.10` sets the maximum distance to 10% of the grid width (300 km → 30 km; 200 → 20; 100 → 10; 50 → 5; 25 → 2.5; 10 → 1; 5 → 0.5 km). Zero retains `input_fallback_max_distance_m`. `input_fallback_enabled` independently enables relocation. Exact-site validation uses the fixed metre limit; regional validation supplies its actual resolution through `input_fallback_resolution_m` and preserves the original grid-cell centre. Keep `input_fallback_within_cell: true` to constrain candidates to that cell.

Relative nearest-valid searches retain the configured fine spacing in the first 20 steps and double the spacing in successive outward bands, keeping large searches bounded. Candidates are globally ordered by distance and limited by `input_fallback_max_candidates`; the first valid tested coordinate wins. This does not guarantee the nearest valid native source pixel. Network/server failures remain retryable and do not trigger relocation. The radius policy and resolution are part of the fallback cache key.


## Automatic sampling grids

See [SAMPLING.md](SAMPLING.md) for the complete config-driven path from boundary and cropland raster through grid generation, input preparation, simulation and weighted result metadata in both Python and R.
