# DayCent revision 491

DayCent uses the same RunSpec execution, cache, calibration and validation APIs as the other models. Native inputs and reports are revision specific. Install DayCent externally; neither its executables nor its licensed parameter library are distributed with cropmodel.

## Input preparation

Python `cropmodel_data` and R `cropmodeldata` expose matching functions:

* `validate_daycent_weather`, `read_daycent_weather`, `write_daycent_weather`
* `validate_daycent_soil`, `read_daycent_soil`, `write_daycent_soil`
* `daycent_soil_from_profile`, `refine_daycent_soil`
* `update_daycent_site`, `stage_daycent_inputs`

The R functions use the independent data-package Python bridge. Set `CROPMODEL_PYTHON` to an absolute interpreter containing the local packages. Install all three Python and R packages using the root README instructions.

Base weather columns in neutral data are `date`, `tmax_c`, `tmin_c`, `rain_mm`. Radiation is optional for base DayCent forcing. Dates must cover consecutive complete years, including leap days; missing data is rejected rather than converted to zero rainfall. The writer produces DayCent day/month/year/day-of-year/temperature/rainfall, with precipitation converted to cm. Driver 1 adds radiation (neutral MJ/m²/day to native langleys/day), relative humidity (%) and wind (neutral m/s to native mph). Driver 4 accepts explicit mean daytime radiation W/m² and EVI. Driver selection updates `sitepar.in` and is retained in provenance.

Soil columns are `top_mm`, `bottom_mm`, `bulk_density_g_cm3`, `dul`, `ll15`, `evaporation_fraction`, `root_fraction`, `sand_fraction`, `clay_fraction`, `organic_matter_fraction`, `minimum_water_adjustment`, `ksat_cm_s`, `ph`. Native depths are written in cm. `daycent_soil_from_profile` takes scalar or per-layer study properties and optionally an explicit SOC-to-organic-matter factor. There is no assumed universal carbon fraction or root distribution. `read_dssat_soil` retains available texture, pH and conductivity properties, with cm/hour conductivity converted to cm/second. Missing provider fields remain missing and require study inputs.

`refine_daycent_soil` subdivides layers at explicit mm boundaries. It preserves all source boundaries and total depth, and divides root/evaporation fractions in proportion to thickness. This uniform-within-parent assumption is recorded. It does not merge horizons or extrapolate below the supplied profile.

`stage_daycent_inputs` copies a user template to a fresh directory, writes native weather and soil, updates monthly site climate statistics and coordinates, and retargets existing schedule filenames. Nutrient/carbon initialization remains in the user-owned site template. Supply the longitude convention (`east_positive` or `west_positive`) explicitly when a study requires it. The installation example uses west-positive longitude.

## Management and initialization

`write_daycent_schedule` creates a block from an explicit native schedule-header template. Events use calendar dates or one-based rotation year and day-of-year. Supported operations are crop, plant, first, last, fertilize, irrigate, till, harvest, organic amendment, graze and fire. Options are codes from the corresponding installed `.100` files or explicit native inline options. Quantities in inline options are native DayCent units; the builder does not interpret a DSSAT fertilizer or cultivar code.

Parameter targets identify `file`, `field` and optional `code` (crop/library record). For soil-layer parameters, add a one-based `layer` and use a neutral DayCent soil property name. Crop report labels can differ from library records: the Wooster schedule/report code `C620` refers to the `C6` record. Use the library record in parameter targets. Bounded parameters are applied before initialization, so every candidate regenerates its complete history. Restart states, input files, model and report-extraction executables, implementation and options are included in cache identity.

`clone_daycent_crop` copies an explicit source record to a new crop code in a staged
library. It preserves the source coefficients for deliberate subsequent editing;
cloning does not establish a scientifically validated parameterization for a new crop.

```python
from cropmodel_runtime import RunSpec, run

spec = RunSpec(
    model='daycent', task_id='site1', template_dir='/study/site1',
    entrypoint='experiment.sch', command=['/models/DDcentEVI_rev491'],
    mappings=[dict(kind='event', variable='grain_carbon', table='harvest.csv',
                   column='cgrain', unit='g C/m2', date_column='date', cycle_column='year')],
    options=dict(continuous=True, output_prefix='experiment', restart='history',
                 initialization=[dict(schedule='equilibrium.sch', output_prefix='equilibrium', outfiles='no_outfiles.in'),
                                 dict(schedule='history.sch', output_prefix='history', restart='equilibrium', outfiles='no_outfiles.in')],
                 outfiles='few_outfiles.in'))
result = run(spec, '/study/cache')
```

Every stage must report native success and produce fresh binary state. Failed stages do not fall through to stale restart files. Logs are retained per stage. A stage's timeout applies to that stage, rather than the entire initialization chain. Long-term studies must establish their own equilibrium criterion, historical management and initial nutrient pools; a short integration test does not establish equilibrium.

## Reports and scientific units

Native CSV, whitespace `.out`, and `DDlist100` `.lis` reports are supported. Binary extraction is enabled through `list_executable` and `list_reports`, each with `output_prefix` and `variables_file`. The extractor is run on the final binary; extraction logs are kept separately from the model completion log.

`daycent_mapping` provides explicit conversions for dry yield/biomass (requires study carbon fraction), biomass carbon, SOC (requires declared depth), N₂O-N versus N₂O, and water. Source units, carbon fraction and SOC depth are retained in records. Prefer an explicit `period_basis` such as `calendar_year` or `crop_cycle`. Annual `year_summary.out` N₂Oflux is g N/m²/year; daily `nflux.out` N₂Oflux is g N/ha/day. Select the matching source unit and temporal basis; their scales differ by 10,000.

Mappings may specify `aggregate={method: 'sum', group_by: ['year'], require_full_year: true}` for daily annual flux totals. Supported methods are sum, mean, min, max, first and last. Incomplete years and missing numeric values cannot silently contribute to annual totals. Stocks should use an explicit endpoint/stock convention, not a flux sum. Binary reports can contain earlier initialization years; filter the intended experiment years or supply appropriate output settings.

Declare cycle identities for continuous runs. Calendar year works for one crop cycle per year; multiple crops need a suitable native cycle column or explicit preprocessing. Dated harvest matching retains the date within a cycle, so two dated harvests are not collapsed. Undated seasonal scalars still require a unique cycle.

## Geographic studies, masks and HPC

`run_daycent_study(config)` accepts a JSON/YAML filename or a configuration object. Paths in files resolve against that file. The required study fields are:

* `output_dir`, `template_dir`, `executable`, `site_file`
* `points` (site_id/latitude/longitude records), `points_file` (CSV or geospatial points), or `boundary_file` plus `spacing_m`
* `weather`, `soil`, `mappings`, and either `entrypoint` or `schedules`

Weather/soil descriptors select `format: csv`, `daycent`, `dssat` or `provider`. Shared point providers `nasa_power` and `soilgrids` return neutral data. Every exported legacy `process_weather_*` / `process_soils_*` provider can also be invoked with its explicit native `arguments`, `output_path` and `output_format`; its download and cache behavior remains owned by cropmodel_data. Provider arguments can use `{site_id}`, `{latitude}`, `{longitude}` and additional point-column substitutions. For batch-provider arguments, provide the provider's normal explicit point table/path; do not send neutral provider argument names to legacy batch functions.

Optional `soil_properties`, `soc_to_organic_matter_factor`, `soil_boundaries_mm`, `site_values`, `parameters`, `theta`, `options`, `workers`, `driver`, `scenario_id` and `timeout` control preparation. Missing cells get explicit error records. Each site receives a separate input bundle and run directory. Boundary grids require a projected CRS in metres (`grid_crs`, default EPSG:6933); provider coordinates use EPSG:4326. `mask_file`, `mask_classes` and `mask_year` select cells from a local cropland raster and record the mask year.

Each generated schedule has `file`, `header_template`, `start_year`, `end_year`, `repeat_years`, `events`, `output_prefix`, and optional `outfiles`, `weather_choice`, `output_interval`, `output_start_year` and `restart`. Stages are chained in their declared order; the last is the experiment. Existing native schedules can instead be selected through `entrypoint` and `options.initialization`.

Results contain status CSV, neutral records CSV/JSON, sites GeoJSON, and separate GeoJSON/PNG maps per variable, unit, year/cycle and date. The map index preserves the complete identity. Large studies should map annual/seasonal outputs rather than thousands of daily fields. Cropland masks and boundary files require installed geospatial libraries and explicit local input files.

The existing Python/R gridded drivers route `model: daycent` through `daycent_study_config`. Set those two fields in the overlay selected by `DSSAT_CONFIG_FILE`. DayCent dispatch occurs before DSSAT-specific setup. For HPC, set `prepare_only: true`, transfer the manifest and inputs using shared absolute paths, then call `execute_daycent_manifest` or the MPI runner at `workflows/gridded/hpc/daycent_mpi_runner.py`. A cluster requires its own installed model binary, Python dependencies and MPI. Failure status is preserved; MPI rank 0 combines records/maps.

## Calibration and verification

`calibrate_specs` and `leave_one_site_out` use the shared engine. R calls the same implementation through the bridge. Do not select the native DSSAT calibration config with platform `daycent`; use RunSpecs or the runtime adapter configuration. Preserve observation simulation/treatment/cycle/date identity, explicit units and uncertainties. Site holdout needs independent sites; test-site copies are software fixtures, not empirical validation.

Run the root offline gate and native R suites. To verify a real installed revision 491 on the calling platform:

```sh
python workflows/scripts/validate_daycent.py /models/DayCent_Version_491 /study/new-check --methods lhs de --workers 1 --rscript /absolute/path/to/Rscript
```

The validator uses the installation's Wooster input files, generates a short initialization/history/experiment chain for two test cells, checks native soil/weather, reports, binary extraction, caching, maps, calibration and site holdout, and optionally checks actual R execution/calibration. It writes a reusable `study.json`. Supplied Windows, Linux and macOS executable paths are selected by the calling OS. Tests cover all shared calibration method families with deterministic external-process fixtures; scientific convergence remains study specific. Coupled DayCent EnKF/forcing state injection is not implemented by this integration. Those features retain the package's existing prototype status.
