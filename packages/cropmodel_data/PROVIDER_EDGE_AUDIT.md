# Cross-provider edge-case audit — 18–19 October 2026

This review extends the October 8 provider audit. It checks shared failure modes
across native Python and R implementations; it does not certify every remote
dataset, climate region, archive version or scientific assumption. Existing PRISM
precision and runtime grid-boundary edits were preserved separately.

## Corrections

| Failure mode | Sources affected and correction |
|---|---|
| Character-valued weather | The common daily validator returns a numeric copy and compares numeric values. The common, DWD, CMFD and Xavier writers use that copy. NASA POWER normalizes character sentinels after coercion; native R's missing-value helper does the same. Caller frames remain unchanged. |
| Missing markers transformed into data | Shared unit conversion removes `-99`, `-999`, `-9999` and nonfinite values **before** arithmetic. Common/Xavier dewpoint calculations keep missing or out-of-range RH missing instead of clipping it to a plausible observation. |
| NetCDF axes confused | The Python common reader selects `time, points` by dimension name, including when those dimensions have equal lengths. CMFD uses explicit axes too. Xavier now uses the shared reader's calendar, domain, unit and missing-value checks in both languages. |
| Incomplete subdaily coverage | CMFD requires eight finite, distinct observations at three-hour intervals for each daily reduction. A missing interval or value leaves that day's variable missing; overlapping timestamps raise. This applies the earlier ERA5 completeness principle at CMFD's own cadence. Off-grid requests raise rather than sampling a boundary cell. |
| Soil property/depth substring collisions | The shared local-raster matcher distinguishes `sat` from `ksat`, `0_5` from `0_50`, and `0_10` from `60_100`. Both hyphenated and underscored depths, including a trailing `cm`, work. Multiple matching files raise with filenames instead of selecting an arbitrary first match. |
| Missing horizons become shorter soil | HiHydroSoil, OpenLandMap and SLGA now use the same whole-profile completeness guard. SLGA's WISE30sec/GSDE/China/SLC/ESDB wrappers inherit it. Only points with all requested depths and finite required fields enter the new mapping. Excluded points produce diagnostics. No missing physical layer is imputed. |
| Soil publication precedes validation | The common SoilGrids-style SOL writer coerces numeric fields, rejects duplicate/noninteger/nonfinite depths and invalid density, validates the serialized fixed columns and hydraulic ordering, then replaces the destination. R writes to a staging file too. A failed write preserves the prior SOL. Mappings for the raster providers are published after the profiles and replaced atomically. Publication is per file, not a directory-wide transaction. |
| Raster metadata and aliases differ | Common Python sampling rejects missing CRS, respects masks/scale/offset and explicitly checks pixel coverage. OpenLandMap Python uses that helper too. R propagates raster read errors rather than converting every error into geographic nodata. R SLGA now supports the existing Python `bd` and `soc` aliases. |

The regional-raster smoke fixtures previously supplied density 130 and carbon 12
without declaring their units. They now explicitly use `cg/cm3` and `g/kg`, and
check the serialized SOL layout. This fixes the fixtures rather than restoring
the removed magnitude-based unit guessing. Public provider signatures and existing
scientific estimation defaults are unchanged. In particular, the deliberately
retained Alderman field-capacity formula was not changed.

## Coverage and remaining requirements

| Provider family reviewed | Verification and remaining limits |
|---|---|
| Daymet, GridMET, NASA POWER, Open-Meteo, AgERA5, ERA5-Land | Existing mocked download, retry, calendar, cache and serialization suites; new common missing-value checks. AgERA5/ERA5 CDS credentials and long historical archives were not exercised live. Daymet's documented leap-day convention remains. |
| PRISM, DWD, GHCN | Existing offline station/point/raster, cache, solar-estimation and publication tests. PRISM's already-present precision changes were preserved. No full national raster acquisition or station-coverage survey. |
| CHELSA-W5E5, AgMERRA, AgCFSR, SILO, MSWX, CRU-JRA, ANUSPLIN, PGF, MERRA-2, E-OBS, Xavier | Shared daily NetCDF extraction and tiny file fixtures; units, dimension order, duplicate dates and missing forcing guards. Xavier is newly routed through the shared implementation. These daily adapters require declared units and prepared daily geographic grids. E-OBS CDS release/licence acceptance remains a live setup requirement. |
| CMFD | New native R/Python synthetic three-hourly files check finite/full days, missing sentinels and duplicate timestamps; Python also checks coordinate rejection. Raw product cadence and units must match the documented CMFD contract. |
| TerraClimate | Existing monthly completeness and supplied-radiation checks. Monthly-to-daily expansion remains a screening approximation, not observed daily weather. |
| NASA POWER + CHIRPS v2/v3, MSWEP, APHRODITE, TAMSAT | Existing rainfall replacement/calendar/cache regressions. CHIRPS retains its explicitly documented NASA fallback; other replacement-rain adapters require complete coverage. No Earth Engine or bulk CHIRPS archive download. |
| SSURGO, gNATSGO, Alderman | Existing character-response fixtures, weighting, depth/bedrock, conductivity, output-layout and retry tests. Live SDA point intersection was reachable. Regional gNATSGO rasters/WCS were not downloaded. |
| SoilGrids local/online, POLARIS, HWSD | Existing extraction, cache, recovery, layer and fixed-column tests; SoilGrids-style writer guards apply to its callers. SoilGrids REST also returned a usable live one-layer response. No global raster acquisition or broad geographic coverage claim. |
| HiHydroSoil, OpenLandMap, SLGA, WISE30sec, GSDE, China, SLC, ESDB | New partial-profile regressions for HiHydroSoil/OpenLandMap and shared completeness, filename and raster checks. Regional wrappers consume harmonized user-supplied rasters, not arbitrary raw national distributions. OpenLandMap catalogue reachability does not certify every COG asset or scale. |
| WoSIS, FEBR, LUCAS, iSDAsoil, AgMIP soil profiles | Existing profile-distance, geometry, character-data, unit/writer and fixture checks. Matching distance, depth extrapolation and supplied-profile representativeness remain study choices, not guarantees established by this audit. |

Converted input reuse still depends on provider-specific checks. The directory
preparation helper currently preserves existing files and ignores conversion
markers; it is **not** a universal cache identity or provenance gate. Rebuild
affected converted files in a fresh output directory, reuse compatible raw caches,
and keep old outputs/results for comparison. These edits do not repair already
running studies or previously generated WTH/SOL files.

## Live checks

Small read-only probes on 18 October 2026 returned three valid consecutive daily
records each from NASA POWER and Open-Meteo, and a valid SoilGrids REST response
for 0–5 cm at 40 N, 90 W. SSURGO SDA returned a point-intersection row;
OpenLandMap's clay STAC collection returned links. GridMET's yearly archive
answered HTTP/HTTPS HEAD requests (HTTP redirected to HTTPS). No national raster
body, credentials, or study inputs were downloaded. These are point-in-time
access/parsing checks, not all-source end-to-end validation.

## Validation results

New regression tests first reproduced 11 failures in the prior implementation;
the final writer check separately reproduced DWD's character-arithmetic failure.
Validation completed locally on Windows with Python 3.12.10 and R 4.5.2:

- The data package's full offline Python gate (`pytest -q -m "not slow and not live"`):
  **316 passed, 1 skipped, 3 deselected**. This is the test selection used by
  `scripts/pre-push.sh`, invoked directly with the resolved Windows interpreter.
  The skip is the legacy POLARIS source-marker test's missing sibling path;
  native R POLARIS behavioral tests ran separately.
- The freshly installed native R package's full suite: **794 passing JUnit checks,
  1 skipped, no failures/errors**, including the DayCent bridge. Only the opt-in
  live POLARIS test was skipped.
- After the final DWD writer change, the edge-case, serialization and new-source
  suites passed again: **76 Python tests and 233 native R JUnit checks**. The
  edge-case file now contains 30 Python cases, with mirrored native R behavior.
- Gridded workflow weather-recovery and soil-preflight checks: **4 passed**,
  exercising Python and R paths.
- Clean-wheel builds and public API imports passed for all three packages with
  legacy DSSAT package imports explicitly blocked. No optional imports were skipped.
- `git diff --check` passed. Test warnings were dependency deprecations/version
  and locale notices, plus the deliberately incomplete soil-profile diagnostics.

Local logs and JUnit files are retained under the ignored `validation/` directory
(`provider-audit-final`, `provider-audit-r-final`, `provider-edge-followup`,
`provider-edge-r-followup`, `provider-workflow-checks`, and `provider-audit-wheels`).
The full native R JUnit report is `r-test-results.xml` in this package. These are
local results, not a hosted CI, Linux/macOS, full DSSAT simulation, or all-provider
live certification. No study outputs were regenerated.
