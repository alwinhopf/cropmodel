# Run a study with automatic sampling-grid generation

Install this repository's Python or native R packages. Supply a study boundary,
categorical cropland raster in a projected CRS, DSSAT installation and crop template. No existing
point grid is required. Set `DSSAT_CONFIG_FILE` to your absolute config-overlay
path and run either `python workflows/gridded/dssat_main_pipeline.py` or the
native `workflows/gridded/dssat_main_pipeline.R` with your R installation.

The driver generates or reuses the grid, prepares soil/weather, builds model
folders, runs DSSAT and writes combined results and the completion audit.

```yaml
project_name: regional_potential
output_root_dir: /absolute/path/to/study/output
shapefile_dir: /absolute/path/to/boundaries
boundary_shapefile_name: study.shp
enable_boundary_filter: false
use_existing_point_shapefile: false
grid_spacing_meters: 300000
master_grid_crs: EPSG:5070       # CONUS example; choose an equal-area CRS for your domain
grid_boundary_selection: cell_intersection
use_cropland_mask: true
cropland_raster_file: /absolute/path/to/cropland.tif
cropland_classes: [82]          # NLCD cultivated crops; adapt to your raster legend
cropland_filter_basis: cell_fraction
cropland_clip_to_boundary: true
cropland_relocate_anchor: false
sampling_strategy: cropland_centroid_snap
sampling_strata: 5
sampling_mask_year: 2024         # must match the actual input raster
input_fallback_enabled: false
run_step_1_soils: true
run_step_2_weather: true
download_only: false
run_dssat_execution: true
```

Set weather/soil sources, years, crop template, executable, treatments and worker
counts for your study using the remaining options in `config.yml`. This example
does not download the boundary, land mask or DSSAT installation.

| `sampling_strategy` | Selection inside each eligible parent |
|---|---|
| `grid_anchor` | Original lattice centre, even if that point is not cropland |
| `nearest_cropland` | Eligible pixel centre nearest the lattice centre |
| `cropland_centroid_snap` | Mean position of eligible pixel centres, snapped to an eligible pixel |
| `cropland_stratified` | Up to `sampling_strata` spatial partitions, each represented by its snapped cropland centre |

The last option is deterministic spatial sampling, **not stratified random
sampling**. Parent eligibility and weights use the same raster and boundary for
all methods. Unknown raster area is not extrapolated. Explicit sampling requires
`cell_fraction` filtering and a valid mask; it fails rather than falling back to
an unmasked run. Do not combine it with `cropland_relocate_anchor: true`.
`sampling_strategy: null` preserves legacy mask behavior.

Explicit sampling generates square parents on a fixed-origin equal-area lattice
even when `use_master_grid: false`. `sampling_cell_crs` defaults to
`master_grid_crs`; with a master grid they must match. The origin options apply
to either lattice. `cell_intersection` retains positive-area boundary cells even
when their centres lie outside the domain. Choosing a method changes point
placement, not parent geometry or eligible land support.

Grid, provider-input and scenario names include a content identity covering the
sampling method, strata, mask, boundary and grid settings. A matching generated
grid is reused automatically. Missing sampling sidecars trigger regeneration.
Each generated grid includes `.cells.gpkg` (parents and sample supports) and
`.sampling.json` (mask/method/area provenance). Preserve these when moving a grid.
With `use_existing_point_shapefile: true`, an explicitly requested strategy must
match the supplied grid's method and both sidecars must exist; otherwise generate
a new grid instead. Prebuilt grids are not silently relocated or resampled.

Combined results retain `cell_id`, `samp_meth`, `stratum`, `sample_n`, `weight_ha`,
`cell_crop` and `known_frac`. For stratified sampling, `crop_ha`/`cropland_ha` is
the **sample's** represented area, not the whole parent area repeated five times.
Production columns multiply each yield by that sample area. Aggregate separately
for each crop season and treatment; report missing samples/land explicitly,
without normalizing their area into successful samples. Input recovery is a
separate, opt-in policy and can change source coordinates without changing the
planned sampling weights.
