This guide preserves the inherited feature documentation. Install and namespace
instructions in README.md take precedence over historical examples below.

# cropmodel_data

> **AI agents & maintainers:** read [`../../AGENTS.md`](../../AGENTS.md) before editing this repo.

Shared **weather** and **soil** download utilities for DSSAT gridded / spatial
crop-model pipelines. One versioned home for the download logic that was
previously duplicated between:

- **DSSAT_Gridded_Run_Tutorial** (source of truth — R + Python)
- **DSSAT_ML_Phenology_Prediction** (R)

Each function fetches data from a public source and writes DSSAT-format
`.WTH` (weather) or `.SOL` (soil) files for a set of grid points.

> **GitHub install.** Install requires access to `github.com/alwinhopf/cropmodel_data`.
> If Git prompts for authentication, configure Git Credential Manager, SSH keys,
> or a GitHub token before running the install command.

## What's inside

| Domain | Sources (function name is the same in R and Python) |
|---|---|
| Weather | `process_weather_daymet`, `process_weather_gridmet`, `process_weather_nasapower`, `process_weather_openmeteo`, `process_weather_agera5`, `process_weather_nasapower_chirps`, `process_weather_nasapower_chirps_v3`, `extract_chirps_v3_rainfall`, `merge_rainfall_into_weather`, `process_weather_cmfd`, `process_weather_dwd`, `process_weather_eobs`, `process_weather_xavier`, `process_weather_era5_land`, `process_weather_chelsa_w5e5`, `process_weather_agmerra`, `process_weather_agcfsr`, `process_weather_silo`, `process_weather_prism`, `process_weather_mswx`, `process_weather_mswep`, `process_weather_crujra`, `process_weather_terraclimate`, `process_weather_aphrodite`, `process_weather_anusplin`, `process_weather_tamsat`, `process_weather_ghcn`, `process_weather_pgf`, `process_weather_merra2` |
| Soil | `process_soils_ssurgo`, `process_soils_ssurgo_alderman`, `process_soils_polaris`, `process_soils_soilgrids`, `process_soils_soilgrids_online`, `process_soils_hwsd`, `process_soils_agmip`, `process_soils_hihydrosoil`, `process_soils_slga`, `process_soils_wise30sec`, `process_soils_wosis`, `process_soils_gnatsgo`, `process_soils_isdasoil`, `process_soils_lucas`, `process_soils_gsde`, `process_soils_china`, `process_soils_febr`, `process_soils_slc`, `process_soils_esdb`, `process_soils_openlandmap` |

Coverage notes: Daymet = North America; GridMET/SSURGO/gNATSGO/POLARIS = USA; NASA POWER /
Open-Meteo / AgERA5 / ERA5-Land / SoilGrids / HWSD2 = global; iSDAsoil = Africa;
LUCAS = Europe topsoil; CMFD = China; DWD = Germany; E-OBS = Europe; Xavier = Brazil;
SILO/SLGA = Australia; PRISM = CONUS; CHELSA-W5E5 / AgMERRA / AgCFSR / HiHydroSoil /
MSWX / MSWEP / CRU-JRA / TerraClimate / WISE30sec / WoSIS = global or near-global.
AgMIP/Han = global 5 arc-min DSSAT-ready country `.SOL` files (local download required).
Newer regional fills: APHRODITE = monsoon Asia rainfall (NASA-POWER hybrid); ANUSPLIN = Canada temperature/precipitation only. ANUSPLIN supports an explicit Bristow-Campbell SRAD estimate (default) or supplied radiation grids; disabling the estimate requires supplied SRAD;
TAMSAT = Africa rainfall (NASA-POWER hybrid); PGF / MERRA-2 = global reanalysis; GHCN-Daily =
global station obs (live NOAA download, nearest-station). Soil: GSDE = global 1 km 8-layer;
China BNU = China; FEBR/Embrapa = Brazil; SLC = Canada; ESDB = Europe full profile;
OpenLandMap = global 250 m (live COG sampling, no local data).
AgERA5, ERA5-Land, and E-OBS require a free Copernicus CDS API key; CHIRPS v2 fuses
NASA POWER with high-res rainfall (50S-50N) up to December 2026, when its production
ended. CHIRPS v3 is available via
`extract_chirps_v3_rainfall()` and `process_weather_nasapower_chirps_v3()` with
`rnl` (ERA5 daily disaggregation, full historical period) and `sat` (IMERG daily
disaggregation, recent period) options; v3 coverage is 60S-60N and currently uses
p05 daily NetCDFs. The v3 helper defaults to monthly NetCDF caching because
yearly v3 daily files are roughly 23.5 GiB/product-year, while a typical monthly
file is a few hundred MiB. POLARIS is a 30 m probabilistic
disaggregation of SSURGO (Chaney et al. 2019); `process_soils_polaris` builds
water limits from its van Genuchten curve and takes a `stat` argument (default
`"p50"`, the deterministic median — p5/p95 percentile layers are reserved for a
future uncertainty-ensemble layer).

Live CHIRPS validation is available but skipped by default because it downloads
real NetCDFs. Run it explicitly with
`DSSATUTILS_RUN_LIVE_CHIRPS=1 python -m pytest tests/test_chirps_live.py -m live -q -s`.
The test caches data in `.live_cache/`, generates NASA POWER + CHIRPS v2 and
NASA POWER + CHIRPS v3 DSSAT `.WTH` files for a real point, and compares daily
rainfall over the overlapping period.

## Install

### R
```r
# install.packages("remotes")
remotes::install_github("alwinhopf/cropmodel_data@e9c859fa1d915623df23e2eb13084cb085dbfe3e")
library(cropmodel_data)
```

### Python
```bash
pip install "git+https://github.com/alwinhopf/cropmodel_data.git@e9c859fa1d915623df23e2eb13084cb085dbfe3e"
# CDS-backed weather sources: AgERA5, ERA5-Land, optional E-OBS CDS mode.
pip install "cropmodel_data[cds] @ git+https://github.com/alwinhopf/cropmodel_data.git@e9c859fa1d915623df23e2eb13084cb085dbfe3e"
```
or pin in `requirements.txt`:
```
cropmodel_data @ git+https://github.com/alwinhopf/cropmodel_data.git@e9c859fa1d915623df23e2eb13084cb085dbfe3e
```

```python
from cropmodel_data import process_weather_nasapower, process_soils_ssurgo
```

## Credentials

Most sources are keyless or use local files you download separately. Copernicus
CDS-backed sources (`process_weather_agera5`, `process_weather_era5_land`, and
`process_weather_eobs(..., eobs_use_cds=TRUE/True)`) need a free CDS Personal
Access Token and accepted dataset licences.

R:
```r
library(cropmodel_data)
setup_cds_credentials()
```

Python:
```python
from cropmodel_data import setup_cds_credentials
setup_cds_credentials()
```

The helper uses `CDSAPI_KEY`/`CDSAPI_URL`, imports an existing `~/.cdsapirc`, or
prompts in an interactive session. It writes a cdsapi-compatible `.cdsapirc`;
the R helper also stores the token for `ecmwfr`.

## Configuration

Package-level defaults live in `config.yml` and are read by both R and Python.
The installed package carries the same defaults in `inst/config.yml` and
`python/cropmodel_data/config.yml`. Callers can override those defaults by setting
`DSSATUTILS_CONFIG` to another YAML file or by passing explicit function
arguments. Consumer pipeline `config.yml` files remain the study-level source of
truth and are merged over the package defaults.

Currently configured package defaults include CDS URL, Open-Meteo rate-limit
settings, CHIRPS v3 product/cache/download settings, and SoilGrids Online
REST/VRT behavior.

For AgERA5, consumer pipelines should prefer `agera5_backend = "timeseries"`.
The time-series backend requests all seven DSSAT weather variables together and
stores CSVs by year and globally anchored AgERA5 grid chunk. With
`agera5_timeseries_chunk_degrees = 0.1`, each cache entry represents one
canonical 0.1-degree AgERA5 cell, so crops, soils, point subsets, and model-grid
resolutions that select the same cell reuse the same download. Larger values
group cells into fixed global tiles and reduce request count at the cost of more
downloaded data. Both R and Python process one tile across all requested years,
write its complete point weather files, and release its assembled data before
starting the next tile. Download concurrency applies to years within that tile;
point-history memory therefore scales with points per tile and requested years,
rather than all points in the study. Existing annual CSV caches, completeness
checks, and atomic weather-file publication are preserved. A missing year blocks
publication for affected points while other tiles can still finish. Large tiles
or long histories can still need substantial memory.

The legacy `gridded` backend remains available for callers that need the original
daily-NetCDF ZIPs.

## Versioning

Semantic versioning with Git tags. **Consumer repos always pin to a tag**
(`@vX.Y.Z`), never `main`, so upstream changes never break a pipeline until you
deliberately bump the pin. Workflow: branch â†’ CI smoke tests â†’ merge â†’ tag
`vX.Y.Z` â†’ bump the pin in each consumer repo.

## Known limitations / notes

### Input-cache integrity fixes (2026-08-31)

- R GRIDMET extraction now retains an NA row for each out-of-coverage point.
  Previously `terra` dropped those cells and subsequent weather rows were
  assigned to the wrong point IDs. Python already retained invalid rows; its
  extraction helper now shares the same regression cases (invalid points at
  either end/in the middle, duplicate cells, out-of-order cells, single layers).
  Native NetCDF caches are reusable. Existing affected `.WTH` files are NOT
  repaired by installing this change: re-extract into a new weather directory,
  using the same native cache, then rebuild dependent model runs/results.
- SSURGO/gNATSGO's older R vector writer inserted an extra space before each
  layer after the first. Although the row writer was corrected on August 30,
  existing caches remained reusable under whitespace-only preflight checks.
  In DSSAT's fixed columns an intended 200 cm depth could become 20 cm.
- Alderman had a separate R/Python writer error: SLB occupied five rather than
  six columns. Full-width values could lose their first character; for example,
  SSKS 10.08 became 0.08. The writer now uses six-column SLB. All three USDA
  writers also use DSSAT's profile/site header widths; conductivity values of
  100 or more use one decimal to fit five numeric columns. Alderman missing
  conductivity/decimal values retain the `-99` sentinel without overflowing.
- `soil_file_issue(path)` returns `NULL`/`None` or a diagnostic, reading actual
  header-defined columns, not whitespace-separated apparent depths. It checks
  finite layer fields, alignment, positive/increasing depths and the 19-layer
  limit. This is a **format check**, not a physiological-quality guarantee.
  The gridded driver uses it before model execution. It does not change files.
  `soil_file_warning(path)` separately describes a saturation above the pore space
  of the layer's bulk density, which DSSAT accepts.

**Offline recovery, without new downloads.** Keep original caches as evidence.
For SSURGO and gNATSGO, their existing layer mapping CSVs contain the properties
needed to regenerate `.SOL` files. Both languages expose the same helper:

```r
rebuild_soil_files_from_mapping("soil/study_SSURGO.CSV",
                              "soil/study_SSURGO_rebuilt", "SSURGO")
```

```python
from cropmodel_data import rebuild_soil_files_from_mapping
rebuild_soil_files_from_mapping("soil/study_SSURGO.CSV",
                              "soil/study_SSURGO_rebuilt", "SSURGO")
```

The destination must not exist (even as an empty directory). The result has
`ID` and `path` columns, preserves leading-zero IDs and stored property values,
and does not rerun pedotransfer calculations or download data. Use `GNATSGO`
for that source. **Alderman's mapping CSV contains metadata, not full layers**:
its legacy `.SOL` layer text must instead be read using the historical
five-column SLB layout and passed to the corrected Alderman writer. Do not
discard those files. Do not apply a generic formatter or whitespace parser to
them: horizon names can contain spaces.

R/Python parity note: validation, USDA writer corrections, recovery API and
test fixtures are mirrored. Real-cache verification rebuilt 143 SSURGO/gNATSGO
profiles identically byte-for-byte in R and Python; 72 Alderman profiles were
also reconstructed and validated in an isolated diagnostic. Native DSSAT
smoke runs completed with each of the three corrected soil writer outputs.
The 300/200 km sweep was not rerun and no production cache was overwritten.
Tests: `tests/test_input_cache_integrity.py` and its `tests/testthat/` twin.

Install/reload the corrected shared package in a **new** session after any
active sweep ends. Pinned releases do not yet contain uncommitted local fixes;
the current R session does not automatically reload edited package source.

- **Optional weather repair and QA** is available after provider downloads via
  `repair_weather_missing_values()`, `repair_weather_date_gaps()`,
  `repair_weather_temperature_inversions()`, and `audit_weather_quality()`.
  Repair functions support both neighbor averaging and bounded same-day swap
  (`method = "neighbor"` or `"swap"`, with `max_inversion_c = 2.0`);
  `max_gap_days` limits both, and neighbours must be the calendar days next to the
  gap (see the package README);
  the audit writes flag-only findings to CSV and appends notes to
  `weather_repair.log`. Provider `NA`/`NaN`/infinite values are normalized to
  DSSAT's numeric `-99` marker before writing, and the repair reader also accepts
  those literal tokens in older cached files.
- **Weather-file validation** via `is_wth_valid()` understands DSSAT's
  fixed-width daily rows (including adjacent negative fields), requires
  consecutive dates, validates optional `start_year` and `end_year` bounds, and
  rejects physically impossible forcing while retaining the standard `-99` missing-value sentinel.
  Callers can pass `required_columns` to reject `-99` in model-essential fields while still
  permitting optional missing humidity/wind inputs.
- **AgERA5 time-series retrieval & assembly**:
  The time-series backend enforces per-cell CSV cache validation (`_valid_agera5_timeseries_csv`),
  atomic lock acquisition across workers, and inspection of the canonical CSV destination
  after requests return (even on non-path return objects). Incomplete annual jobs are not
  silently skipped; the assembler verifies exact calendar date coverage across the requested
  years before serialization. Incomplete points are reported without publishing partial
  `.WTH` files; the engine records exhausted attempts as retryable failures. Callers can enable `cache_only = True` for offline sweeps.
- **GridMET** RH2M and TDEW are *estimated* (`TDEW â‰ˆ TMIN âˆ’ 2.5`, RH from the
  diurnal temperature range), not measured.
- **PRISM** provides precipitation, maximum temperature, minimum temperature, and mean dewpoint on a 4 km CONUS grid. PRISM daily native `soltotal` solar radiation is available from 1981 onward; `process_weather_prism` provides `srad_method` (default `"bristow_campbell"`, `"prism"`, or `"none"`):
  - When `srad_method = "bristow_campbell"`, daily solar radiation is estimated using the diurnal temperature range formulation of Bristow & Campbell (1984):
    transmittance $T_t = A [1 - \exp(-B \cdot \Delta T^C)]$ with $A = 0.75$, $C = 2.4$, and $B = 0.036 \exp(-0.154 \overline{\Delta T}_m)$, where $\overline{\Delta T}_m$ is the monthly mean diurnal temperature range. Daily range $\Delta T(t) = T_{\max}(t) - [T_{\min}(t) + T_{\min}(t+1)] / 2$ (accounting for night-time cooling into the following morning; terminal/gap days use same-day range). Extraterrestrial radiation $R_a$ follows FAO-56 Eq. 21 (Allen et al. 1998), and $R_s = \min(T_t \cdot R_a, 0.80 R_a)$. The output `.WTH` header records `$WEATHER DATA: PRISM 4km (SRAD estimated: Bristow-Campbell 1984)`.
  - When `srad_method = "none"`, `SRAD` is written as DSSAT missing sentinel (`-99.0`) and the header explicitly records unavailable SRAD.
- **Open-Meteo** uses the API's `dew_point_2m_mean` and
  `relative_humidity_2m_mean` for DSSAT `TDEW` and `RH2M`. The default
  `era5_seamless` model combines ERA5-Land temperature/humidity with ERA5
  forcing fields so radiation, precipitation, and wind remain complete. The R
  adapter runs its rate-limited request stream sequentially in-process.
- **TAV/AMP** use one convention for every source: TAV is the mean daily mean
  temperature, AMP the mean annual range of monthly mean temperatures (see the
  GridMET AMP note below; `DSSAT::calc_AMP` is no longer used). The code is still
  per adapter (`.gridmet_calc_amp`, `weather_calc_tav/amp` for the local gridded
  sources, `_calc_tav/_calc_amp` in the Python modules); consolidating it into one
  shared helper is a planned cleanup.
- **SoilGrids Online** defaults are controlled in `config.yml`
  (`soil.soilgrids_online.use_rest_api`; `false` = VRT, `true` = REST). The
  gridded tutorial exposes this through its `soilgrids_mode` key.

See `SHARED_UTILS_MIGRATION.md` in the Gridded Run Tutorial repo for the full
extraction history and the remaining packaging-polish checklist.

### Weather recovery integrity (2026-09-06)

R and Python now interpret `start_year` as January 1 and `end_year` as
December 31. `start_date` / `end_date` explicitly override those endpoints for
partial-year requests; a consecutive superset is allowed, but missing boundary
days are not. AgERA5 engine validation freezes an explicit endpoint capped at
its existing ten-day availability allowance. This does not change that allowance
or the configured temperature-repair policy.

Annual AgERA5 CSV checks reject any nonfinite or `-99` forcing value, invalid
coordinates, dates missing within a cell, duplicates, and cells outside the
requested area. Provider assembly also checks all seven forcing variables before
publication. Temperature inversions remain raw and are handled by optional shared
QC, not silently corrected by the downloader.

Time-series cache access uses OS byte-range locks compatible across R (`filelock`,
an R dependency) and Python (standard-library locking plus a thread guard).
A process exit releases ownership; elapsed time never steals a live lock. Empty
`.lock` files intentionally remain and must not be deleted during concurrent use.
Old directory-style `.lock` entries are not stolen: remove those only after
confirming their previous owners have stopped. Deploy/restart all workers together;
older package versions do not implement this protocol. Downloads use private
staging directories, validate before same-filesystem publication, and preserve
invalid prior cache bytes in `.invalid-*` evidence files when replacing them.
Cache-only misses do not delete prior files. R PSOCK workers explicitly resolve
exported downloader helpers rather than mixing old installed namespace functions.

Offline regressions: `test_weather_recovery_integrity.py` and its R twin cover
boundary/leap dates, individual missing values, multi-cell tiles, staged client
errors, cache preservation, and parallel assembly. Python tests additionally run
R/Python lock contention and process-exit recovery on the local platform.

### Offline CI compatibility

The offline suite supports Python 3.9 and newer; AgERA5 annotations are deferred
to avoid evaluating newer union syntax during Python 3.9 imports. This is a
Python compatibility detail with no R/Python behavioral divergence. R AgERA5 and
ERA5-Land conversion tests mock credential setup as well as downloads, so they
require neither CDS secrets nor a developer keyring.

## Daily NetCDF input contract

Generic gridded adapters require declared units and geographic, one-dimensional
latitude/longitude coordinates. Points outside the coordinate-centre domain,
projected grids, ambiguous variables, duplicate dates and subdaily records are
rejected. Reproject and aggregate upstream with the variable's physical semantics.
Radiation accepts J/kJ/MJ per square metre per daily record or daily-mean W/mÂ²;
unknown units are errors. Vapour pressure accepts Pa/hPa/kPa/mbar. Wind must
declare its measurement height via the variable attribute `height_m` (metres)
or the adapter variable specification; m/s and km/h are supported and converted
to the WTH 2 m reference height. Already-MJ radiation is never rescaled.

SoilGrids online accepts `use_rest_api` explicitly in R and Python; an explicit
argument takes precedence over the legacy global/configuration default.

## Local and CI validation lanes

`scripts/pre-push.sh` runs the exact offline Python PR gate and records JUnit
and a test log. Native R tests run in the separate language-parity lane, with
logs uploaded on success or failure. Platform and live-provider checks remain
separate. Workflow actions are revision-pinned; Python 3.11 and R 4.3 are explicit.

## Wind units in DSSAT weather files

DSSAT v4.8 `WEATHER.CDE` specifies `WIND` in km/day. NASA POWER, its CHIRPS
hybrid, and AgERA5 provide wind in m/s; both language writers convert finite
nonnegative wind by 86.4 at serialization and preserve missing sentinels.
Weather validation and QA use km/day bounds (100 and 75 m/s equivalents).
Existing WTH caches from these adapters are not automatically rescaled: their
units must be verified against their writer provenance before regeneration or
a backed-up conversion, to avoid converting an already-correct file twice.
Raw provider caches remain in provider-native units. This fix does not certify
wind units in other adapters.

Daymet R station metadata now uses the same column alignment as Python. An
extra leading space previously truncated coordinate precision in DSSAT
although whitespace-based validation saw the intended coordinate. Both
entry-point tests check the actual fixed-column coordinate fields. Previously
generated files require explicit header repair or regeneration.

Every weather adapter reserves nine columns for station longitude in both
languages, so longitudes west of 100°W fit without shifting ELEV, TAV or AMP
across DSSAT's header boundaries. Daymet, NASA POWER, NASA POWER + CHIRPS v2
and AgERA5 write that layout themselves. The shared gridded writer (GridMET,
PRISM, MSWEP, TAMSAT, TerraClimate, GHCN, APHRODITE, E-OBS and the repair
tools), ERA5-Land, DWD, CMFD, Open-Meteo, Xavier and NASA POWER + CHIRPS v3
build the station line with `format_wth_station()` (Python) or
`.format_wth_station()` (R). Before that change they printed a nine-column
longitude under the classic header, whose LONG label ends one column earlier,
so DSSAT read ELEV -99 as -9, dropped the decimals of TAV and AMP, read DWD's
450 m as 45 m, and read ERA5-Land as TAV 9 and AMP 3. `.WTH` files written by
those adapters before the fix keep the bad station line and need regenerating.
`tests/test_wth_station_header.py` and `tests/testthat/test_wth_station_header.R`
read each writer's station line through a port of DSSAT's `PARSE_HEADERS`
(`dssat_station_fields()` / `.dssat_station_fields()`); regression fixtures
include three-digit negative longitudes.
AgERA5 also retains two temperature decimals when both values would round to
zero at one decimal. This prevents rounding alone from creating a zero pair
that DSSAT rejects; true source zeros are preserved, not artificially perturbed.

GridMET AMP now uses the full mean annual range of monthly temperatures,
matching Daymet, POWER and AgERA5. DSSAT `SPAM/STEMP.for` divides TAMP by two
internally; the former `DSSAT::calc_AMP` convention halved it a second time.
Python and R share the corrected convention and an offline seasonal regression.
Previously cached headers require explicit regeneration.

## PRISM point downloads and cache integrity

`process_weather_prism(..., backend="acis")` is the default in both languages.
It requests PRISM daily maximum/minimum temperature in degrees C and precipitation
in mm from RCC ACIS GridData (grid 21). `backend="nacse"` retains the CONUS raster
reader and requires `prism_cache_dir`. ACIS does not retrieve dewpoint, humidity
or wind; those optional columns remain -99. Solar radiation retains the existing
Bristow-Campbell estimate by default; `srad_method="prism"` retrieves native
`soltotal` grids (already MJ/m2/day) alongside either backend and requires a raster
cache. `srad_method="none"` emits missing SRAD and is unsuitable as complete model forcing.

ACIS cache entries under `<prism_cache_dir>/acis/` use the actual four-decimal
request coordinates, grid, dates and version, with matching elements/units recorded
inside the JSON. Changing point IDs can reuse the same location; moving a point
cannot reuse its former forcing. Legacy ID-only caches without request metadata
are preserved but not trusted: this version requests fresh data rather than
assuming their coordinates or units. Complete validated entries are reusable
offline; incomplete, empty, mismatched or malformed entries are retried.

Exact ordered daily coverage and finite observed TMAX/TMIN/RAIN are required.
Trace precipitation (`T`) becomes zero; missing temperatures or precipitation
block caching/publication rather than dropping days or publishing missing core
forcing. Requests end on December 31 or today minus two days, whichever is earlier.
Cache and weather files are staged and atomically published; unsuccessful points
are logged and existing weather files are preserved. Existing invalid WTH files
are not automatically repaired; validate/rebuild them before a model run.

R/Python parity note: cache schema, acceptance checks, units and WTH behavior are
mirrored and tested with shared offline fixtures and cross-language cache replay.
R processes points sequentially; Python uses up to four threads when `n_cores > 1`.
The native cropmodel implementation has no dependency on the DSSAT-named packages.


## Provider corrections and cache migration (8 October 2026)

Both R and Python now use organic matter **percent** in Saxton-Rawls equations
(sand/clay remain fractions), excluding missing USDA attributes from each
property's weighted denominator. OpenLandMap organic carbon uses stored value / 2
for percent; bulk density uses / 100 for g/cm3. Alderman's field-capacity fallback
is intentionally unchanged at the user's request. See [the repair record](PROVIDER_AUDIT_FIXES.md).

Converted inputs now carry a per-provider conversion-schema marker. Legacy WTH/SOL
files without this identity are preserved and rejected for automatic reuse.
Regenerate into **new weather/soil directories and new mapping CSV paths**, while
reusing the original raw provider cache. Keep old inputs and simulation results
for comparison. A run resumed against old installed code is not repaired by these
source changes; install the corrected package and regenerate inputs for a new run.
Do not copy the new provenance marker onto old inputs. Existing runs and their
installed libraries are not modified by this repair.

Daily publication requires ordered complete requested calendars, finite core
TMAX/TMIN/RAIN/SRAD, nonnegative rain/radiation, and TMAX >= TMIN. Writers stage
content and replace the final file only after validation. The explicitly selected
PRISM/GHCN `srad_method="none"` mode produces missing radiation and is not complete
DSSAT forcing. Optional dewpoint, RH and wind can remain missing. ERA5-Land requires
24 distinct hourly records for daily core aggregation; absent fluxes remain missing,
and the existing neighbor-repair diagnostics record any subsequent imputation.
Nonzero UTC offsets request an extra boundary day on each side. Hourly time-series
fluxes are already deaccumulated and are summed without differencing.

GridMET now downloads `vs`, `rmin` and `rmax`: WIND is 10 m wind converted from
m/s to DSSAT km/day exactly once, RH2M is the mean of daily RH extrema, and TDEW
is derived from paired temperature/RH extrema (FAO-56 vapor-pressure convention).
These derived humidity conventions are stated in the WTH header. PRISM `soltotal`
is provider modeled horizontal solar irradiance, rather than a station measurement.
Its national grids cover CONUS; they do not cover Alaska/Hawaii or all US territories.
The radiation default remains explicit Bristow-Campbell for compatibility.

PRISM raster mode defaults to 32 points per extraction batch, with reusable,
coordinate/date/variable-keyed point extraction caches. Complete extracted batches
are staged before caching; incomplete batches are retried. Python NPZ and native R
RDS caches are separate; raw national raster caches are reusable by both. Memory
scales with batch size and history length, rather than total grid size. ZIP archives
and existing rasters are retained. National storage remains substantial; the first
pass can reread cached rasters for successive batches. No full national benchmark
or archive download was performed during repair.

Local daily adapters recursively match whole filename tokens (including `max_temp`)
and read all matching annual chunks. Overlaps, subdaily inputs, mixed units and
out-of-domain points are rejected. Raw archives requiring daily preprocessing still
need harmonization. TerraClimate requires all requested months and supplied SRAD;
its monthly-to-daily expansion remains a screening approximation. MSWEP/APHRODITE/
TAMSAT hybrids require full replacement rainfall, with the replacement declared in
headers. CHIRPS v3 GEE includes December 31, validates each complete cache year,
and supports the final stream only. CHIRPS hybrids retain their explicitly labeled
NASA fallback where replacement is unavailable.

E-OBS local mode reads all annual files. CDS cache names include rounded request
bounds (six decimal places), years and the selected release; corrupt/non-NetCDF
responses cannot become valid cache hits. `eobs_version="30.0e"` remains an explicit
release pin, not a claim to be the newest release. Choose a release supported by
CDS and accept its licence before requesting it. MERRA-2 SRAD accepts downward
shortwave (`SWGDN`) and rejects net/clear-sky substitutes (`SWGNT`, `SWGDNCLR`).

SLGA and China/GSDE/ESDB/SLC/WISE wrappers consume harmonized local profiles with
explicit `soc_units="percent"` or `"g/kg"`, and `bulk_density_units="g/cm3"`,
`"cg/cm3"` or `"kg/m3"`. Defaults are percent and g/cm3; magnitude-based guessing
has been removed. Raster scale/offset metadata is applied before declared unit
conversion (terra applies it natively; rasterio applies it explicitly). All required
layers must exist for a published profile. HiHydroSoil uses the same hydraulic guard
order in both languages and derives density from the repaired porosity. Its declared
hydraulic `integer_scale` default is 0.0001 and absent OM still assumes 1% carbon;
verify encoding for the supplied harmonized product rather than assuming all raw
HiHydroSoil releases share that scale.

WoSIS/FEBR infer consecutive horizon tops before midpoint/root-growth calculation.
`max_distance_km=100` is a configurable matching limit, not an assertion that a
profile 100 km away is representative. More distant requests fail explicitly;
mapping provenance sidecars record selected source profiles and distances.

SoilGrids VRT reads now retry errors and partial missing samples up to three
times, with one overall limit per layer (`vrt_timeout_seconds`, 300) and fresh layer handles. Finite values
recovered across attempts are retained. Diagnostics identify property, depth,
URL, attempt and read error; transport-related GDAL warnings trigger retries.
A required sand/clay/SOC/density layer that never reads successfully aborts
before mapping/profile publication; optional silt/coarse-fragment failures remain
explicit missing values. Clean nodata is not automatically geographic exclusion.
R and Python implement the same policy. Existing scientific formulas are unchanged.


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


SoilGrids can use a resumable local raster cache for regional/worldwide mean
layers. See [shared cache instructions](SOILGRIDS_CACHE.md). Local mode is enabled
by `SOILGRIDS_CACHE_DIR` or the processor `cache_dir` argument and never falls
back to remote reads.


## November 2026 provider recovery

See [live-provider fixes](README.md#live-provider-fixes-6-november-2026) for the current ERA5-Land ZIP schema, E-OBS full-variable CDS requests, NRCS supplied saturation, GHCN inventory filtering, and bounded POLARIS/CHIRPS transfers. These changes do not certify sources whose required external datasets are absent. Keep raw downloads, accepted inputs, and QA/repair candidates separate.
