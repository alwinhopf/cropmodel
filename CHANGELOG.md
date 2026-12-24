# Changelog

## Unreleased — December 2026 review fixes

Changes that can alter results are marked **(results)**. Re-run affected studies.

### Calibration
- **(results)** R now flags missing DSSAT simulations, as Python does. Before,
  `missing_simulation_policy` and the standardized penalty had no effect on DSSAT
  runs in R, so parameters that made DSSAT fail could win, and RMSE/EF included
  the synthetic +1000 values. Re-run R calibrations that had missing outputs.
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

### Gridded input caches
- **(results)** Soil and weather caches belong to one set of points. Before, a
  second area under the same project name and spacing reused the first area's
  files; now it gets caches named with a hash of its point IDs and coordinates.
  Existing caches stay in use while their files state the requested coordinates.
  With the download step off, a cache for another location is an error. An
  explicit `cache_identity` keeps its name and only warns. Check earlier studies
  that reused a project name for another area.

### Weather inputs
- **(results)** TAV/AMP in every DSSAT `.WTH` writer (Python and R) use one
  definition that ignores partial first/last years. Previously a series from
  1 Dec 2019 to 31 Jan 2021 gave AMP 6.6 °C instead of ~19.8 °C. This affects
  DSSAT soil temperature. Regenerate weather files to pick it up.
- **(results)** `extend_weather_repeat_single_ignore_partial` (Python) wrote
  missing values as a 5-column `-99`, shifting every later field by one column.
- Daymet, NASA POWER, POWER+CHIRPS and AgERA5 station lines use the shared
  `format_wth_station` writer; missing TAV/AMP become `-99`, not `nan`.

### Runtime
- Model execution works on python-build-standalone interpreters (what `uv`
  installs), which lack `posix_spawn(setsid=True)`.
- `run_dssat` raises `FileNotFoundError` for a missing executable instead of
  `NameError`.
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
