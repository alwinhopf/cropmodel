# Changelog

## Unreleased — December 2026 review fixes

Changes that can alter results are marked **(results)**. Re-run affected studies.

### Rust version of DSSAT
- The Rust version (`dssat-csm`, from dssat_rewrite_accelerated) is found where DSSAT is
  looked for: `find_dssat`, the calibration's executable search and the gridded drivers. When a
  folder has both versions, the Fortran version (`dscsm048`) is still used.
- `run_dssat(..., dssat_root = )` and `run_simulation` (Python and R), both calibration
  backends, the gridded drivers and the MPI runner (`--dssat_root`) give the Rust version its
  DSSAT folder. It stopped with "DSSAT directory not found" when neither the run folder nor
  the folder of the program had a `DSSATPRO` file.
- `dssat_path_issue` no longer warns about long folders for the Rust version, which has no
  such limit.
- The variables that change results of the Rust version (`DSSAT_RELEASE`, `DSSAT_METHANE`,
  `DSSAT_FMOPT`) are part of cache keys and provenance when they are set. Task and evaluation
  caches are rebuilt once, because their keys also cover the package code.
- Cloud payloads can carry the Rust source (`--rust-source-dir`); workers and Colab then build
  and run that version. New Python and R helpers: `is_dssat_rust`, `dssat_environment` and
  `dssat_settings` in `cropmodel_data`.

### Templates
- **(results)** The bundled `CARINATA1984.SQX` (Python and R) is the corrected version of
  7 November 2026 from DSSAT-Gridded-Run-Tutorial: winter fallow no longer gets a tillage
  operation, carinata has its own simulation controls and harvest, and the cotton and peanut
  rotations use their own planting and tillage dates. Re-run studies made with the bundled file.
- New sequence templates: `CARINATA1985`, `CARINATA1986`, `STG0`-`STG2`, `IRSTG0`-`IRSTG2` and
  `RFSTG0`-`RFSTG2`.
- `MZCER048.ECO` gives CDAY as `15` instead of `15.0`. DSSAT 4.8.6.x stops on `15.0`; earlier
  versions could not read it either and used their default of 15, so results do not change.

### Runtime
- Environmentally stratified grids work with affine 2 again (`TypeError: unsupported operand
  type(s) for @`); the package allows it, but only affine 3 was tested.

### Calibration
- **(results)** R calibrations of DSSAT score the simulated values again. The R objective took
  every DSSAT result for a result of another model without output, so all observations counted
  as missing and every parameter set got the same penalty score. Python was not affected.
  Re-run all DSSAT calibrations made with the R package. The evaluation caches are rebuilt.
- **(results)** `objective.obs_autocorr` weights no longer depend on the candidate
  being scored. Python estimated the AR(1) correlation from each candidate's
  residuals, which rewarded smooth systematic errors such as a lagged phenology
  curve; R estimated it from the observed trajectory, shrinking every growth
  series ~200x. Both now use `rho = exp(-median sampling gap / correlation_days)`
  (default 14 days, a placeholder to set per study) or a fixed `{rho: ...}`.
  Re-run calibrations that set `obs_autocorr: true` (e.g. the Germany hemp stages).
- **(results)** Reported RMSE/nRMSE/MBE/d/EF/R² exclude rows whose simulation was
  missing (their `sim` is a synthetic +1000 penalty); `n_missing` counts them.
  Scores and log-likelihoods are unchanged.
- The DSSAT evaluation cache now hashes the whole calibration package (schema 5),
  so existing caches are rebuilt once.

- **(results)** SMC-PF step weights use the same likelihood as `score`, including
  the missing-simulation policy; a missing output previously entered as a
  synthetic residual. Re-run SMC calibrations.
- **(results)** R SMC moves reflect at the parameter bounds, as Python does.
  Clipping piled particles up on the bounds.
- **(results)** ES-MDA treats a missing simulation as missing and applies its
  +10 sigma penalty instead of using `obs + 1000`.
- **(results)** R configs keep parameters named `n` or `y`. YAML 1.1 read those
  keys as FALSE/TRUE, so van Genuchten `n:` was dropped without a message.
- History matching warns when no candidate meets the implausibility cutoff and
  records `n_passed_cutoff` and `cutoff_used`. R now honours `refocus_quantile`
  and `pad_frac`.
- `lhs` is an R `Imports` dependency: the default designs need it.
- **(results)** DE-MC (`dream`) updates one half of the chains from the other, fixed
  half. Moving every chain from the same old population is only approximately valid.
  `method.bayesian.chain_update: snapshot` restores it.
- **(results)** MCMC adapts its step to the acceptance since the last adaptation, not
  to the whole run so far.
- **(results)** SMC-PF particles are all prior draws, and moves are rounded to each
  parameter's `step`. The configured start point is no longer an extra particle.
- **(results)** GLUE gives the configured start point no posterior weight and leaves it
  out of the behavioural set. It can still be the best run. R now honours
  `method.sample.include_start`. Chunked (`--design-csv`) and combined (`--combine`)
  runs follow the same rule when a design file begins with the start point.
- **(results)** R `calibrate_fixed_design` reads parameters by column name. Extra or
  reordered columns, such as the `design_id` that `--generate-design` writes, used to
  shift the values to other parameters.
- **(results)** `objective.weighting: user` is the weighted sum of normalised RMSE, as
  documented. It was identical to `unified`; `score_metric: mse` restores that.
- **(results)** R flags missing DSSAT simulations, as Python does. R scored them as an
  ordinary residual of +1000, so the standardized penalty, `missing_simulation_policy:
  reject`, `n_missing` and the SMC-PF and ES-MDA rules above had no effect on DSSAT runs.
- **(results)** R follows `objective.timeseries_after_simulation_policy` for DSSAT runs. The
  default, `missing`, penalises observations after the last simulated date; R always carried
  the last value forward. `carry_forward` restores that. R also rejects unknown values of
  this setting and of `missing_simulation_policy`.
- **(results)** `agmip_wls` leaves rows without a simulated value out of its weights (Python
  and R). One observation after harvest could reduce the weight of a variable to almost zero.
- `objective.missing_simulation_penalty` applies to scalar outputs too (it was fixed at
  1000 there).
- `obs_autocorr: true` warns that its 14-day decorrelation time is a placeholder.
- `objective.targets: {LAI: 0.5, biomass: 0.5}` fits several variables with chosen shares,
  independent of how many observations each has (Python and R, DSSAT and APSIM).
- **(results)** `nowcast` gives the best-fitting curve and the range of the next best ones as
  far as the observed weather goes, also when the observations stopped earlier, for DSSAT and
  APSIM. `forecast.n_ensemble` defaults to 30 (was 0); curves can be weighted by their error
  (`forecast.curve_weighting: inverse_error`). It reports each curve's error, the fit of each
  objective, and observations that no tested curve can reach. `weather.gap_fill` and
  `weather.horizon` are ignored there. `last_obs` is now keyed by variable.
- **(results)** Every forecast variable is anchored to its own last observation. Biomass and
  other variables were shifted towards the last *LAI* value, so their `_adj` columns were
  wrong. Failed runs no longer enter the range, and R no longer counts the best parameter set
  twice.
- **(results)** DSSAT repeats the last simulated day once when its weather file ends. That
  extra day is no longer read as a simulated value. Cached runs are repeated once (schema 6).
- APSIM reports accept `optional: true` for tables that a run may leave empty.
- `acquire_wth` (Python) ends the `.WTH` on the last complete day when `gap_fill` is `none`; the
  days that the provider had not published yet were written as -99.

### Gridded workflow
- **(results)** The cropland mask keeps cropland, other land and "no data" apart
  (Python nodata is now 255, not 0; R masks cells outside the boundary). Coarse
  cells previously got cropland fractions near 1.0 in Python and too low at state
  borders in R. Delete saved cropland rasters and grids, then rebuild them.
- **(results)** `validate_against_observed.R` prepares weather through the year after
  planting (and from the simulation start year), so seasons that cross a year end
  are complete. Observed yields of zero count as crop failures, not missing data.
- Result files that cannot be read are reported instead of skipped silently.
- `initial_soil_water: soil_fraction` starts each point at a fraction
  (`initial_soil_water_fraction`) of its own soil's available water. The default,
  `template`, keeps the FileX's SH2O for every soil.
- **(results)** `validate_against_observed.R` starts every soil source as wet, relative
  to its own limits, as the experiment's own soil, and no longer applies the FileX's
  soil analysis to other soils. `VALIDATE_INITIAL_WATER=template` and
  `VALIDATE_SOIL_ANALYSIS=keep` restore the former runs. Templates already in
  `dssat_templates/` keep their soil analysis: they are used as they are.
- **(results)** `analyze_experiment.R` and `run_experiment.R` report order-independent
  (type II) ANOVA shares with a site term. `ANOVA_METHOD=sequential` restores the
  former split.
- **(results)** Raster gaps inside a grid cell count as not cropland.
  `cropland_nodata: exclude` leaves them out of the fraction, as before.
- **(results)** The R cropland mask counts pixels whose centre lies in the cell, as Python
  does. It also counted pixels that only touch the edge: with 30 m pixels, `crop_frac` and
  `crop_ha` were about 13% too high for 500 m cells, 6% for 1 km and 1% for 5 km.
- **(results)** R rebuilds a saved grid when its settings, boundary or cropland raster
  changed, as Python does, and rebuilds grids saved by earlier versions once. The record is
  `<grid>.grid-provenance.json`. A driver also rebuilds a grid that the other language saved.
- Both drivers identify a cropland raster given relative to `input_root_dir` by its contents.
  They looked for it in the code folder, so a changed raster could go unnoticed.

### Gridded input caches
- **(results)** Soil and weather caches belong to one set of points. Before, a
  second area under the same project name and spacing reused the first area's
  files; now it gets caches named with a hash of its point IDs and coordinates.
  The same applies when a changed raster moves relocated cropland anchors. The
  points of a cache are recorded in `<cache>.points`, so a moved point also counts
  when it has no file, for example because it was excluded. Existing caches stay in
  use while their files state the requested coordinates to about 0.0005 degrees
  (55 m); their points without a file cannot be checked and are reported. With the
  download step off, a cache for another location is an error. An explicit
  `cache_identity` keeps its name and only warns. Check earlier studies that reused
  a project name for another area.

### Weather inputs
- **(results)** TAV/AMP in every DSSAT `.WTH` writer (Python and R) use one
  definition that ignores partial first/last years. Previously a series from
  1 Dec 2019 to 31 Jan 2021 gave AMP 6.6 °C instead of ~19.8 °C. This affects
  DSSAT soil temperature. Regenerate weather files to pick it up.
- **(results)** `extend_weather_repeat_single_ignore_partial` (Python) wrote
  missing values as a 5-column `-99`, shifting every later field by one column.
- **(results)** Open-Meteo daily values use local days at the point instead of UTC days,
  which shifted daily rain and extremes by up to half a day. Existing files are fetched
  again. `weather.openmeteo.timezone: UTC` restores the former days.
- **(results)** AgERA5 RH2M is a daily mean from the dew point and mean temperature. It
  was the 15:00 value, close to the daily minimum. `weather.agera5.rh2m: 15h` restores
  it. Regenerate existing files.
- **(results)** Daymet TDEW and RH2M use one set of Magnus constants (TDEW changes by
  less than 0.3 °C).
- Daymet, NASA POWER, POWER+CHIRPS and AgERA5 station lines use the shared
  `format_wth_station` writer; missing TAV/AMP become `-99`, not `nan`.
- **(results)** Weather repair is stricter in Python and R. Neighbours are calendar
  days instead of the nearest rows. Negative radiation counts as missing. Impossible
  values are no longer used as neighbours. `max_gap_days` also limits the `swap`
  method and `repair_input_quality`, so a long `TMIN > TMAX` run stays visible
  instead of being swapped day by day.
- Weather repair reads every DSSAT daily layout. It skipped files whose header was
  not exactly the one this package writes, without a message. The engine now prints
  `WARNING` when values stay unrepaired or a file cannot be read.
- `audit_weather_quality` reports zero radiation (`srad_zero`) as an error.

### Soil inputs
- **(results)** Estimated saturation cannot exceed the pore space of the layer's own
  bulk density (Python and R; SSURGO, gNATSGO, SoilGrids, HWSD and raster sources).
  Organic-rich Iowa layers had SSAT 0.798 where the density leaves 0.532, with
  conductivity to match. Cached `.SOL` files keep their old values. The engine warns
  about them; `repair_soil_profiles: true` corrects them without a download.
- The engine's soil repair also updates the `.hydraulics.json` record, which named the
  hash of the file before the repair.
- `audit_input_quality` findings of severity `warning` do not make a file invalid.

### Runtime
- Model execution works on python-build-standalone interpreters (what `uv`
  installs), which lack `posix_spawn(setsid=True)`.
- `run_dssat` raises `FileNotFoundError` for a missing executable instead of
  `NameError`.
- `dssat_path_issue(exe, run_dir)` (Python and R) finds DSSAT folders that are too long
  or contain a space. DSSAT cuts long folders and crop model names off, and builds that
  check array bounds, such as its own CMake build, stop with an unrelated Fortran error.
  An install folder of up to 51 characters is safe. The gridded engine warns before it
  downloads anything, and a failed run names the folder.
- `load_existing_points` keeps user IDs: integral numbers stay as they are
  (Python renumbered `105.0`, R renumbered `1e5`), and the original value is
  kept in `ORIG_ID` whenever IDs are padded or remapped.

### Cloud
- VMs use `storage-rw,compute-rw` scopes instead of `cloud-platform`, with an
  optional dedicated `CROPMODEL_VM_SERVICE_ACCOUNT`.
- `active_orchestrators.json` is git-ignored (the campaign launchers were removed on
  `main`).

### Packaging
- Python ≥ 3.10 for all packages. CI tests 3.10, 3.11 and 3.13 plus a uv-managed
  interpreter. Root MIT `LICENSE`; DSSAT-CSM template inputs stay under DSSAT's
  terms (`templates/NOTICE`); `SOURCES.md` cites the hemp source papers by DOI.
