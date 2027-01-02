# Changelog

## Unreleased — December 2026 review fixes

Changes that can alter results are marked **(results)**. Re-run affected studies.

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
- **(results)** SSURGO and gNATSGO no longer write a 200 cm profile when the bedrock query
  fails (Python and R). The point is reported as a `network:` failure and retried on the next
  run. Existing `.SOL` files are kept on resume and do not show whether their bedrock query
  failed: delete and rebuild 200 cm profiles from runs with SDA errors.
- R SSURGO and gNATSGO no longer stop at the first map unit with unusable soil data, such as
  missing sand. The point is logged as `invalid_data:` and the run carries on, as in Python.
  Unexpected errors, such as a full disk, are logged as `worker_error:` and can be retried.
- **(results)** With `input_fallback_enabled`, a short SDA outage no longer moves an SSURGO
  point to a neighbouring location (Python and R). SSURGO now records failures beside the
  `.SOL` files, as gNATSGO did. In gNATSGO, unexpected errors no longer move a point either.
- SSURGO, gNATSGO and SSURGO_ALDERMAN fetch Soil Data Access answers in batches: about 15
  requests per 1,000 points instead of 3,000. The layer averages use arrays instead of data frames. Results do not change.
- The Python SSURGO_ALDERMAN mapping CSV has one row per point. Runs over 1,000 points appended
  the whole grid once per 1,000 points, and keeping the first row per ID lost the component
  details. Python and R now also keep the details of points finished in an earlier run.
  Re-running repairs an existing file.

### Downloads
Python and R unless stated. See "Provider downloads" in `packages/cropmodel_data/README.md`.

- **(results)** An outage no longer looks like "no data". These cases stop the run or mark the
  point `retryable`; before, other data took their place or the point could be moved:
  - CHIRPS v2 and v3: a failed download left NASA POWER rain in the file. Rebuild hybrids
    whose header names fewer CHIRPS days than expected or "CHIRPS unavailable here".
  - CHIRPS v3 `prelim`: the file name was wrong, so every file had NASA POWER rain only.
    Rebuild them all.
  - POLARIS: unreadable layers were replaced by defaults or estimates. iSDAsoil (R) did the
    same for carbon, bulk density and pH. Rebuild profiles from runs with read errors.
  - GHCN and DWD: a neighbouring station was used when the nearest could not be downloaded.
  - AgERA5, E-OBS, PRISM, SoilGrids REST and OpenLandMap.
- **(results)** CHIRPS v2 stops for years after 2026: the provider ended it with December 2026.
  Use CHIRPS v3 (`NASA_POWER_CHIRPS_V3`), or end the period in 2026.
- **(results)** `STATSGO = TRUE` finds soils again. It queried the SSURGO polygons and found
  almost none.
- **(results)** Python SSURGO and gNATSGO treat a recorded bedrock depth of 0 as unknown
  (200 cm), as R does. They gave no profile.
- **(results)** R no longer lets PROJ fetch datum grids from `cdn.proj.org`, as Python never did
  (`PROJ_NETWORK=ON` keeps it). NAD83 positions (gNATSGO, PRISM grids) shift by up to about
  1 m; where the server could not be reached, they were lost without an error.
- Periods that reach into the current year work for gridMET, GHCN, DWD and Daymet. A file that
  has not been published yet is told apart from a failed download, and cached files of the
  current year are refreshed, at most once a day.
- One bad point no longer stops SLGA, OpenLandMap, HiHydroSoil, WoSIS/FEBR, iSDAsoil, LUCAS or
  CMFD runs. Points of a killed R worker are reported as `worker_error:`.
- Less is downloaded. Points in one NASA POWER or ERA5-Land cell share a request, gNATSGO
  points in a 60 km tile share one, and stations are fetched once. gridMET fetches only the
  area of the points, and CHIRPS v3 `remote_cog` opens each day once for all points. POLARIS
  reads up to `POLARIS_CONNECTIONS` (4) layers at a time. Examples with identical values:
  gridMET, 40 points, one year: 60 MB instead of 1 GB; gNATSGO, 65 points: 1 s instead of 20 s.
- Runs stop soon after a service stops answering (POLARIS after three tiles, PRISM and
  SoilGrids REST after three points) or Open-Meteo's daily limit is reached. Finished files
  stay, so a later run continues.
- A download replaces a cached file only when it is complete and readable.
- R CHIRPS v3 in Google Earth Engine mode called a package that does not exist (fixed, not
  tested against Earth Engine).
- Finished TAMSAT, MSWEP and APHRODITE files are skipped on a rerun. Delete them after
  replacing the local rain files.
- R SoilGrids `.SOL` headers name the access mode used. They always said "REST API".
- Removed from R: `soil_complete_profiles()`, `polaris_progress_every` /
  `POLARIS_PROGRESS_EVERY`, and the `buffer_m` argument of `gnatsgo_mukey_at_point()`.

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
