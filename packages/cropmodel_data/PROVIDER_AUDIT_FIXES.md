# Weather and soil audit repairs — 8 October 2026

This records repairs in `cropmodel_data`, the current owner of the shared R and Python provider implementations. It supersedes the implementation status in the read-only audit at `../../../.weather-soil-review-20261008/review.md`. The user explicitly excluded **F03, Alderman’s field-capacity fallback**. Its SDUL/SSAT fallback calculations remain unchanged.

## Finding dispositions

| Finding | Repair in both language APIs unless stated otherwise |
|---|---|
| F01 — Saxton–Rawls OM units | Supply organic matter as percent, with sand/clay as fractions, throughout the affected non-Alderman helpers. Independent equation reference checks cover 40% sand, 20% clay, 5% OM. |
| F02 — Missing USDA attributes | Exclude missing attributes from each attribute’s weight denominator; preserve all-missing values rather than zero. Validate required finite soil attributes and water-limit ordering before publishing SSURGO/gNATSGO profiles. Preserve the existing bulk-density fallback. |
| F03 — Alderman coefficient | **Intentionally retained, as requested.** No scientific fallback correction. The public entry point receives only the common conversion-cache migration guard. |
| F04 — GridMET variables | Read provider wind velocity and minimum/maximum RH alongside temperature/rain/radiation. Derive dewpoint from paired temperature/RH extrema; label RH as the extrema mean. Record 10 m wind height; serialize wind run once. Validate actual NetCDF dates against the requested calendar. |
| F05 — PRISM solar | Add explicit `srad_method="prism"` for native daily `soltotal` from NACSE grids, including when temperature/rain use ACIS. Require a raster cache and dates from 1981. Retain explicit Bristow–Campbell default and `none` choices. Native solar is MJ/m²/day. |
| F06 — Converted-input reuse | Add per-provider conversion-schema markers. Reject legacy WTH/SOL directories without a matching marker rather than silently reusing their old calculations. Preserve raw download caches and existing results. |
| F07 — OpenLandMap carbon | Convert stored carbon to percent with `/2`, and use the explicit product bulk-density scale `/100`. |
| F08 — MERRA-2 radiation | Remove net-shortwave SWGNT from incident-SRAD aliases. Use boundary-aware variable matching so clear-sky SWGDNCLR cannot satisfy SWGDN. |
| F09 — ERA5-Land missing hours | Require 24 finite hourly observations for daily core aggregates; all-missing/partial fluxes remain missing for existing repair diagnostics. Reject duplicate timestamps. Pad download boundaries for local-time shifts. |
| F10 — ANUSPLIN SRAD contract | Support explicit Bristow–Campbell estimation when native SRAD is absent; disabling estimation requires supplied radiation. Label estimation in the output. |
| F11 — Filename tokens | Use recursive, boundary-aware compound-token matching; support names such as `2020.max_temp.nc` without substring false matches. |
| F12 — Multi-file adapters | Read all matching chunks for TerraClimate, E-OBS and local MSWEP/APHRODITE/TAMSAT rainfall. Reject overlaps, mixed units, missing requested dates and incomplete replacement rain. Local rainfall hybrids require complete replacement coverage rather than silent base-rain retention. |
| F13 — CHIRPS v3 Earth Engine | Query through next January 1, enforce supported final-stream selection, validate cached yearly calendars/finite nonnegative rain, and publish validated cache files atomically. The R GEE route delegates to this Python implementation. |
| F14 — Soil unit guesses | Add explicit SOC and bulk-density unit choices to SLGA and its regional wrappers. Apply raster scale/offset metadata before explicit product conversions. Exclude incomplete layer profiles from mapping/publication. |
| F15 — HiHydroSoil parity | Raise SDUL before SSAT in both languages, recompute derived density from repaired saturation, and reject unphysical fractions. Preserve and document the explicit scaling argument and existing 1% carbon assumption. |
| F16 — WoSIS/FEBR | Sort horizons and derive midpoint from top/bottom boundaries, not bottom/2. Validate coordinates and widths, impose configurable `max_distance_km=100`, and write profile/distance provenance. |
| F17 — E-OBS cache | Include requested area, dates and configurable product version in cache identity; validate NetCDF structure before atomic cache publication. Reject extraction outside the cached grid. Default version remains `30.0e`, not a claim that this is the newest release. |
| F18 — Forcing publication | Centralize strict calendar/core-variable checks and atomic weather publication. Update bespoke writers and station candidate selection to require complete usable forcing. Missing SRAD is permitted only through explicit supported choices. Preserve prior files on validation failure. |
| F19 — PRISM raster memory | Extract bounded point batches (`point_chunk_size=32` default), with reusable coordinate/date/variable/schema-keyed extraction caches. Reuse raw rasters across batches; validate extraction-cache shapes/core finiteness. Avoid accumulating the complete national point-day table. |

Also repaired the HWSD Python missing-column error, which referenced an undefined variable, and explicitly exported the new USDA aggregation/validation helpers to Windows R workers.

## Regenerating inputs

1. Install the repaired package from this checkout in the runtime used by the intended new experiment. R and Python source APIs have matching options; no new public function requires an export registration.
2. Use **new converted-weather and converted-soil directories and new mapping CSV paths**. Keep existing inputs/results as the old-method comparison. Do not copy schema markers onto legacy converted files.
3. Reuse compatible raw download caches. E-OBS now uses its corrected request-specific filenames; old files remain on disk. PRISM extraction caches are separate R/Python subdirectories beneath `point-extractions`.
4. Regenerate affected inputs, inspect their provenance and run controlled comparisons. Re-running DSSAT alone cannot correct previously generated inputs.

Workflow configuration now exposes `prism_srad_method`, `prism_point_chunk_size`, and `eobs_version`. For native PRISM solar select `prism`; the raster cache is required even with ACIS. PRISM's current solar grids cover CONUS, not every US state/territory. Native grids and point extractions are different cache layers; choosing this option does not initiate a full historic raster archive download by itself.

Conversion markers describe this code revision, not every scientific parameter or coordinate identity. Keep distinct output folders for different input-method choices; continue using workflow grid identity checks.

## Validation and practical limits

Final verification after all edits: **Python 221 passed, 1 skipped, 3 deselected** (`not slow and not live`); the **full native R test directory passed**, with the live POLARIS test skipped. R package/workflow parsing and Python syntax validation passed. R reported environment locale/package-build warnings; Python reported dependency deprecation warnings. No test failures remain. Regression fixtures cover independent Saxton–Rawls values, missing-attribute weighting, exact radiation aliases, hourly completeness, publication preservation, schema migration, raster scales, hydraulic repair order, horizon midpoints/distance, PRISM native solar/bounded extraction/cache replay, CHIRPS year end, and E-OBS request identity. Workflow R parsing and Python syntax are checked separately.

No live CDS/Earth Engine requests or full national PRISM benchmark were submitted. Product-specific native filenames/scales and live endpoint/version/licence acceptance still require real-provider validation; offline tests do not certify them. Daily-prepared local NetCDF inputs remain required by the daily adapters. Daymet leap-year duplication, AgERA5 RH-at-15:00 convention, iSDAsoil/LUCAS depth extrapolation, and documented estimation defaults remain scientific assumptions.

The active Carinata/PRISM processes, Bioenergy installed runtime, study configurations, existing downloaded data and prior results were preserved. They continue using their existing package/runtime. Existing outputs are not retroactively repaired, and yield effects/source-ranking changes have not been quantified.
