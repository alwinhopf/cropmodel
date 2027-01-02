# cropmodel_data

Weather missing-value correction also treats zero and negative SRAD as invalid
and fills it from the valid day preceding and following the gap (one-day window).
Other variables retain the configured window. Repairs are logged and respect
dry-run, gap limits and the selected variables. Excluding SRAD disables this
correction; `repair_weather_missing_values: false` disables the entire stage.
Zero rainfall and valid zero temperatures are preserved. Imputed radiation is an
estimate, not an observation.

The matching Python and native R repairs share these limits:

- Neighbours are the calendar days right before and after a gap. If one is
  absent, missing or physically impossible, the gap stays as it is.
- `max_gap_days` limits missing values, missing dates and `TMIN > TMAX` runs,
  with `method = "swap"` too. A longer inversion run points to exchanged columns.
- A fill never puts TMIN or TDEW above that day's TMAX.
- Any DSSAT daily table is read, for example `@DATE  SRAD  TMAX  TMIN  RAIN` with
  two-digit years. Only changed cells are rewritten outside this package's own
  layout. A file with several different daily tables is rejected.
- Values left unrepaired are counted and logged with the reason.

Both PRISM writers retain two temperature decimals when one decimal would
produce a zero maximum and minimum. For an ordered pair still zero at two
decimals, the DSSAT export writes TMAX as 0.1 °C and warns with station and
dates. This compatibility adjustment applies only to the serialized weather.

Independent weather and soil providers, validation, fixed-width DSSAT inputs, neutral data conversion and APSIM input staging. This package owns its implementation and regression tests;
it requires no `dssatcalibrator`, `dssatengine`, `dssatutils`, or
`cropmodelcalibrator` repository or installed package.

DayCent revision-491 weather, soil/site writers, layer refinement and staging are
available in Python and through the R data bridge. See the repository's
[DayCent guide](../../DAYCENT_GUIDE.md) for units, required properties and provenance.

The cropmodel stack has three installable Python packages and three R packages:
`cropmodel_data` / `cropmodeldata`, `cropmodel_runtime` / `cropmodelruntime`, and
`cropmodel_calibration` / `cropmodelcalibration`. They share functionality with
one another. Data has no runtime/calibration dependency; runtime depends on data;
calibration depends on runtime and data. Model binaries, study templates and
observations remain external user inputs.

```python
from cropmodel_data import process_weather_daymet, process_soils_soilgrids, stage_apsim_inputs
```

From their parent directory, install with:

```sh
python workflows/scripts/install_local.py --dev
Rscript --vanilla workflows/scripts/install_local.R .
```

A wheel or source install uses ordinary third-party and cropmodel package
requirements; no editable DSSAT sibling is needed. The local installer supports
`--venv`, `--constraints`, `--upgrade` and `--dry-run`.

Read [PROVIDERS_GUIDE.md](PROVIDERS_GUIDE.md) for the inherited detailed feature and scientific guidance,
and [MIGRATION.md](../../workflows/MIGRATION.md) for namespace changes.
Run `scripts/pre-push.sh` for the exact offline Python CI gate and
`Rscript --vanilla run_r_tests.R` after installing the native R package.
Live providers and real model binaries are tested in separate scheduled/manual lanes.

## R/Python parity note

Optional soil PTFs use shared author backends through the Python bridge: Rosetta3
in Python and euptfv2 in a native R subprocess. `predict_soil_hydraulics` and
`fill_soil_hydraulics` have matching R/Python APIs; the bridge preserves numeric
precision. See [installation, public-data results and limitations](SOIL_PTF_VALIDATION.md).
These estimators are opt-in and do not replace valid supplied water limits.

SoilGrids cache acquisition uses the same Python implementation from both
languages. Its north-up coordinate calculation supports Affine 2 and 3 without
deprecated multiplication; the native R extraction path is unchanged.
The R package requires R >= 4.1.0 for native pipe syntax.

SoilGrids optional missing silt/coarse-fragment fields use fixed-width DSSAT
`-99` in both writers; required physical values must remain finite. The offline
`repair_soil_file_format` helper can recover older optional `NA`/`nan` tokens to
a new file without inventing physical values. Soil diagnostics identify the
invalid field and depth. POLARIS tile ownership and raster sampling tolerate
sub-millimetre coordinate/extent roundoff at integer tile edges, while preserving
interior coordinates and genuine outside-coverage locations.
Negative raw SoilGrids property samples are treated as missing before unit
conversion. All-null depths remain represented, so missing required layers
cannot silently shorten a profile. Writers reject invalid required physical
values and hydraulic ordering instead of publishing unusable files.

Native DSSAT/provider/calibration functions retain their R and Python implementations.
Native APSIM calibration is implemented in both languages. RunSpec execution,
task calibration and neutral data conversion use the Python JSON bridge from R;
set `options(cropmodel.python="/absolute/path/to/python")` or `CROPMODEL_PYTHON`.
Stochastic calibration has statistical parity, not identical random draws.
The impact atlas and specialized diagnostic plots retain the inherited documented
Python/bridge differences. EnKF and forcing remain uncoupled prototypes;
use parameter recalibration for coupled in-season assimilation. Windows native
model execution and remote CI require separate validation.

## Implementation ownership

The DSSAT implementations were migrated under cropmodel names on 5 October 2026,
with their licenses, tests and fixtures preserved. The original repositories
remain unchanged. Future fixes belong to this package; no automatic forwarding
or synchronization with the DSSAT repositories occurs. Packaged API inventories
and offline behavioral tests protect the inherited feature coverage.

## Monorepo layout and CI

This package lives under packages/ in the cropmodel repository. Install and run
checks from the repository root using workflows/scripts/install_local.py and
scripts/pre-push.sh. Root .github/workflows uses one checkout and local packages;
no cross-repository read token is needed. The source-history/migration record is
../../MIGRATION.md. Package public APIs and detailed feature guides are retained.

## DSSAT serialization and platform corrections (6 October 2026)

Daily numeric fields preserve one separator and a five-character token, matching
DSSAT's header-based column reader. Writers prefer one decimal (two for the
existing near-freezing safeguard), reducing precision when rounding would consume
the separator: 999.96 becomes 1000 and 1062.7 becomes 1063. Negative temperatures
and dewpoints remain valid. Nonfinite values use -99; unrepresentable values raise
instead of clipping or shifting columns. The neutral writer also retains the
four-digit-year `$WEATHER` marker and seven-character date header.

Provider data and unit/height conversion helpers retain m/s internally. All
native DSSAT writers with available wind convert finite nonnegative m/s to
km/day exactly once (multiply by 86.4); missing wind remains -99. This includes
Open-Meteo, ERA5-Land, CMFD, DWD, E-OBS, Xavier, the common gridded writer and
NASA POWER rainfall hybrids. Height adjustments retain matching WNDHT metadata;
ERA5-Land explicitly declares its 10 m wind measurement height. Existing provider
caches are not rescaled automatically: verify their writer provenance before
regenerating outputs, so correctly converted wind is never converted twice.

QA and repairs recover adjacent legacy six-character fields without dropping
days. Rewritten files reserve the separator expected by the native reader;
large values consequently have integer precision. Existing adjacent-field WTH
files require reserialization before native model use; parsing alone does not
correct the file consumed by DSSAT. iSDAsoil, LUCAS, SSURGO, gNATSGO and Alderman
conductivity writers also handle the rounding boundary at 100 and character-valued
numeric responses. Existing provider conductivity caps are unchanged.

The R SSURGO/gNATSGO/Alderman adapters use sequential work on macOS, socket
workers on Windows and the existing fork path on Linux. This R-specific platform
policy preserves the R/Python output contract. Offline regressions exercise
native header columns, legacy row recovery, missing markers, conductivity and
socket workers with shared fixtures in both languages.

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

The current directory preparation helper preserves existing inputs and ignores
conversion markers; reuse checks are provider-specific. There is no universal
conversion-schema gate. When changing conversion behavior or source settings,
regenerate into **new weather/soil directories and new mapping CSV paths**, while
reusing the original raw provider cache. Keep old inputs and simulation results
for comparison. A run resumed against old installed code is not repaired by these
source changes; install the corrected package and regenerate inputs for a new run.
Do not treat an old conversion marker as proof of validity. Existing runs and their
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

SoilGrids VRT extraction now reopens each layer with bounded network timeouts,
retries transport errors and missing samples up to three times, and retains
finite samples recovered across attempts. Diagnostics name the property, depth,
URL, attempt, affected point IDs and underlying read error. GDAL transport/read
warnings are failures, rather than valid zero or nodata values. An exhausted
required sand/clay/SOC/density layer aborts before mapping or soil publication;
optional silt/coarse-fragment failures remain explicit missing values. Clean
nodata remains missing and is not automatically classified as geographic exclusion.
Both R and Python have the same recovery policy; public signatures are unchanged.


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

Two settings in the packaged `config.yml` define daily values:

- `weather.openmeteo.timezone: auto` sums Open-Meteo days in the point's local time. `UTC`
  restores the former days. Files whose header names another setting are fetched again.
- `weather.agera5.rh2m: daily_mean` derives AgERA5 RH2M from the dew point and the mean of
  TMAX and TMIN. `15h` restores the 15:00 value, which is close to the daily minimum.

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


R/Python cache and fallback behavior: converted soil/weather directories are
reusable without conversion-provenance sidecars. Old markers are preserved but
ignored; providers still perform their content checks. Corrected scientific inputs
must be regenerated explicitly when needed. Native R fallback wrappers eagerly
bind each provider and its options when registered in a loop; Python already binds
function arguments eagerly. Both languages have provider-identity regressions.


Fallback recovery treats explicit per-point NoData/outside-coverage outcomes
independently of connection failures reported for other points in the same batch.
Unknown failures remain retryable. The exact SoilGrids all-null response permits
spatial fallback; it does not establish permanent geographic exclusion.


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


## Shared offline SoilGrids raster cache

`download_soilgrids_cache()` now supports regional or worldwide acquisition of
the 36 native mean layers, with pinned VRT indexes, per-tile validation/checksums,
atomic publication, bounded retries and reuse across restarts and regions. Set
`SOILGRIDS_CACHE_DIR` or pass `cache_dir` to the SoilGrids profile processor for
strict local extraction. Missing tiles fail explicitly without remote fallback.
See [SOILGRIDS_CACHE.md](SOILGRIDS_CACHE.md) for small live tests, regional/global
commands, storage estimates, offline behavior and limitations.

R/Python parity note: acquisition uses the existing R-to-Python bridge and one
shared cache implementation; local extraction remains native in both languages.
The matching Python package is required only for acquisition through R.


## Shared offline SoilGrids raster cache

`download_soilgrids_cache()` supports regional or worldwide acquisition of the
36 native mean layers, with pinned VRT indexes, per-tile validation/checksums,
atomic publication, bounded retries and reuse across restarts and regions. Set
`SOILGRIDS_CACHE_DIR` or pass `cache_dir` to the SoilGrids profile processor for
strict local extraction. Missing tiles fail explicitly without remote fallback.
See [SOILGRIDS_CACHE.md](SOILGRIDS_CACHE.md) for small live tests, regional/global
commands, storage estimates, offline behavior and limitations.

R/Python parity note: acquisition uses the existing R-to-Python bridge and one
shared cache implementation; local extraction remains native in both languages.
The matching Python package is required only for acquisition through R.


Resolution-relative fallback: `input_fallback_resolution_fraction: 0.10` sets the maximum distance to 10% of the grid width (300 km → 30 km; 200 → 20; 100 → 10; 50 → 5; 25 → 2.5; 10 → 1; 5 → 0.5 km). Zero retains `input_fallback_max_distance_m`. `input_fallback_enabled` independently enables relocation. Exact-site validation uses the fixed metre limit; regional validation supplies its actual resolution through `input_fallback_resolution_m` and preserves the original grid-cell centre. Keep `input_fallback_within_cell: true` to constrain candidates to that cell.

Relative nearest-valid searches retain the configured fine spacing in the first 20 steps and double the spacing in successive outward bands, keeping large searches bounded. Candidates are globally ordered by distance and limited by `input_fallback_max_candidates`; the first valid tested coordinate wins. This does not guarantee the nearest valid native source pixel. Network/server failures remain retryable and do not trigger relocation. The radius policy and resolution are part of the fallback cache key.

## Sampling recovery provenance

Native R/Python `read_sampling_record`, `write_sampling_record`, and `sampling_provenance` expose input-hash-verified per-layer request/recovery records. Python implementations live in `sampling_records`. Fallback options accept `record_provenance`, `cell_file`, `eligibility_mask`, and `eligibility_values`. Recovery respects sample-support polygons and crop eligibility; unknown cached locations remain unknown. See the sibling study SAMPLING_EXPERIMENT.md.

The gNATSGO provider publishes per-point failure outcomes beside its input files even when its failure CSV is written elsewhere. WCS/SDA network or non-raster service responses remain retryable and cannot initiate or continue spatial relocation. Native R and Python share this behavior.

### PRISM ACIS precision

Native R/Python ACIS requests explicitly use two decimal places for temperatures and precipitation (raw cache version 3). Omitting precision can round distinct subzero temperatures to zero, causing DSSAT failure and changing Bristow–Campbell radiation estimates. Existing version-2 raw caches are not reused. Previously exported WTH files and completed model outputs are not automatically migrated: use a fresh output/cache identity and rerun affected PRISM scenarios. Keep original results for provenance.

## Cross-provider edge cases (18 October 2026)

Shared R/Python checks now preserve missing values through weather conversion,
require complete HiHydroSoil/OpenLandMap/regional-raster profiles, distinguish
soil filename tokens and validate staged SOL files before publication. CMFD
requires complete three-hourly days; Xavier uses the shared daily NetCDF reader.
Character numeric responses are normalized before comparisons. Python extraction
uses named dimensions so equal point/day counts cannot exchange forcing values.
Regional soil rasters require explicit units; ambiguous matching files raise.
See [the provider audit](PROVIDER_EDGE_AUDIT.md) for coverage, tests and live limits.

R/Python parity note: these acceptance/publication rules are mirrored. The named
NetCDF-axis repair is Python-specific; native R uses terra's point-by-layer
extraction and has a matching behavioral regression. Credentialed downloads and
all regional raw-product formats have not been certified by offline tests.

For missing hydraulic observations, see the [soil gap-filling investigation](SOIL_HYDRAULIC_GAP_FILLING.md).
It documents the implemented shared R/Python resolver, source-specific units,
Saxton–Rawls applicability, provenance and the remaining empirical research.

Hydraulic configuration uses `soil.hydraulics.policy: legacy` to retain explicit
compatibility floors, or `strict` to preserve raw estimates and reject invalid
ordering. A 0.04 DUL−LL floor is a heuristic, not a universal DSSAT requirement.
Missing predictors now fail by default (`soil.hydraulics.missing_predictors:
error`); `legacy` explicitly permits historical adapter defaults with warnings.
Supplied harmonized hydraulic limits survive gap filling. Ordinary USDA sources
prefer completely covered retention fields; their water percentages are already
whole-soil volumetric values. Alderman retains its named -0.013 clay × OM
coefficient, distinct from published Saxton–Rawls -0.027.

Conductivity fallback now uses rock-fragment volume consistently and retains
the equation's 33-kPa target when DUL uses 10 kPa. Supplied Alderman conductivity
is used without evaluating an unnecessary fallback; incompatible fallback inputs
fail explicitly.

New soil files have hash-bound `.SOL.hydraulics.json` provenance sidecars. Existing
cached soil files are not migrated: use a fresh output/cache identity to evaluate
the corrected fragment conversion or a new policy, retaining old runs for
comparison. Offline equation/format tests do not certify regional predictive
accuracy or substitute for held-out soil and model validation.

PRISM ACIS failure outcomes distinguish full all-missing histories (`no_data`,
no repeated same-location download) from transport or incomplete responses
(`retryable`, bounded retries at the original coordinate). Neither is published
as weather or cached as valid forcing. Python and native R follow this contract.

## Weather download recovery (November 2026)

GridMET decodes the actual NetCDF time coordinate in both languages and rejects
missing, duplicate or unsupported calendars; it never invents dates from layer
counts. R now uses bulk fixed-column weather parsing and date conversion, with
strict legacy-row validation. This is an R performance optimization; the Python
parser retains the same accepted formats and malformed-row rejection. Configured
repairs on existing files remain enabled before validation.

NASA POWER + CHIRPS processes only unfinished points in bounded batches (default
`chunk_size=128` in both APIs). Yearly CHIRPS downloads are reused across batches.
It can reuse a sibling NASA_POWER WTH cache only when replacing NASA_POWER_CHIRPS
in the directory name preserves the complete grid/sampling suffix, the header
identifies NASA POWER at the requested coordinates and 2 m heights, and the
requested daily calendar/core forcing validates. Unusable caches fall back to
POWER requests. Cached DSSAT wind run is preserved without a second conversion;
CHIRPS replaces only available rainfall days. Cache reuse retains the rounded
precision of the existing WTH files. Source caches are never rewritten.

SSL connection/handshake dropouts use bounded exponential backoff; certificate
validation errors fail without retry. Pipeline attempt counts use
`weather_download_retries` (total attempts, not extra retries). These fixes require
loading the updated local package; existing published dependency pins are unchanged.

## Local physical QA and explicit repairs
`audit_input_quality(path, kind="weather"|"soil")` is read-only and returns a
policy version, source hash, validity and individual findings. Radiation must be
strictly positive. Soil texture refers to sand+silt+clay (not carbon or stones):
SOL stores clay and silt, so sand is the nonnegative remainder to 100 percent.
Missing clay/silt is flagged, never assumed to be zero.
`repair_input_quality(path, kind, output_path, max_gap_days=3, repair_rain=False)`
writes a NEW candidate and `.quality.json` before/after report. Weather donors
must be valid and calendar-adjacent; rainfall is opt-in. Calendar gaps must be
resolved separately. Only soil texture rounding excess <=0.2 percentage points
is automatically corrected; impossible compositions and unknown soil properties
require source recovery. Unresolved findings remain errors: a candidate is not
necessarily accepted. Never replace raw inputs with candidates without review.
R/Python parity note: these two new APIs use the existing explicit Python bridge
from R, ensuring one policy implementation; set CROPMODEL_PYTHON. Legacy native
repair APIs remain available. Cloud packaging validates locally prepared inputs
without repairing them. Existing submitted jobs are not altered.

## Live-provider fixes (6 November 2026)

ERA5-Land requests use the CDS date-range syntax. Both native readers accept
plain CSV and the current ZIP of parameter-group CSVs, including `valid_time`
and ECMWF short variable names. Groups are joined by timestamp and checked for
duplicate hours, unequal coverage and inconsistent coordinates before daily
aggregation. The R reader extracts each CSV to a temporary file for compatibility
with R 4.3. Entirely masked coastal cells remain unusable; these are not
three-year gaps that can be interpolated.

E-OBS CDS requests use the current grid/version codes and research licence
selection. The CDS interface supplies complete European variable datasets;
year/area selection happens during local extraction. Full-variable caches are
shared across requested locations/years but remain separated by dataset version.
Current CDS ZIP responses are unpacked to a validated NetCDF under a cache lock;
transport files are cleaned up only after validation/publication. These downloads
can be large. Existing local-mode NetCDF inputs remain supported.
See the [ECMWF interface change announcement](https://forum.ecmwf.int/t/e-obs-daily-gridded-data-new-dataset-implementation-to-support-open-data/15543).
This implementation selects the original Europe-wide research product, not the
new E-OBS_EU product with different geographic coverage.

SSURGO and gNATSGO now retain `wsatiated_r`, the NRCS estimated whole-soil
volumetric saturation percentage, when every contributing horizon has a usable
value. This prevents unnecessary mineral-soil PTF estimates of saturation in
organic profiles. Supplied limits must still satisfy LL < DUL < SAT; no clipping
or large texture normalization is used. The saturation source is recorded in
the hydraulic provenance sidecar. Native R gNATSGO now uses the working raw
SoilWeb WCS request directly, avoiding obsolete mapfiles in some soilDB versions.
Missing dominant-component texture in the
Alderman method still requires usable source data; another component is not
silently substituted. See the [NRCS SSURGO column definitions](https://www.nrcs.usda.gov/sites/default/files/2022-08/SSURGO-Metadata-Table-Column-Descriptions-Report.pdf).

GHCN station candidates are filtered using NOAA's element/year inventory for
TMAX, TMIN and PRCP before applying `max_candidates` (default 8). Daily completeness
is checked separately; inventory coverage is not proof of a gap-free record.
Delete only the inventory cache when intentionally refreshing its availability
metadata. Radiation remains an explicitly identified Bristow–Campbell estimate.
See the [NOAA inventory format](https://www.ncei.noaa.gov/pub/data/ghcn/daily/readme.txt).

CHIRPS v3 remote COG reads use a 10-second connect timeout, a 45-second HTTP
transfer timeout and one GDAL retry, plus one retry of a failed raster read.
Python concurrency is capped at eight daily COG reads. Successful nodata is not
retried as a transport failure. Exhausted COG read failures are recovered from
the matching CHIRPS v3 product/stream's monthly NetCDF, in both Python and native
R. Only failed dates are replaced; successful COG values and nodata are retained.
Recovery can download a large monthly file, which is reused from the existing
product-specific cache. If the month or requested dates cannot be recovered,
extraction raises before publishing a point cache or hybrid WTH file, rather than
silently substituting NASA POWER rainfall for transport failures. Genuine CHIRPS
nodata still permits the documented base-source rainfall fallback.
COG date requests stop at the hybrid provider's safe end date (today minus two
days), so future files are not treated as failed downloads.
Completed futures are consumed promptly and caches retain chronological date
order. POLARIS streaming uses bounded
HTTP transfers, and tile downloads have a time budget. Both languages accept
`POLARIS_TIMEOUT_SEC` (default 45), `POLARIS_RETRIES` (default 3) and
`POLARIS_CONNECTIONS` (layers read at the same time, default 4); completed
tiles remain reusable. Timeout settings bound individual transfers, not the
entire multi-point campaign. Whole-tile POLARIS downloads and multi-year daily
COG reads can legitimately exceed a five-minute campaign limit.

## Input review corrections (November 2026)

Neutral weather conversion emits the shared eight-column weather contract.
AgMIP dewpoint recovery fills missing cells without overwriting observations.
POLARIS mappings include successfully written profiles; impossible clay/silt
sums are rejected and small positive conductivity retains field precision.
RPC responses carry empty-frame column/type metadata and use explicit UTF-8.
Windows sourced soil providers export their helper environment to fresh workers;
installed providers continue resolving helpers through their package namespace.
Zero-radiation quality policy and separate incomplete repair candidates are unchanged.

Resume checks validate SSURGO/gNATSGO profiles and requested Open-Meteo/ERA5-Land
weather coverage before reuse. Soil layer CSV publication atomically replaces
all layers of regenerated IDs while preserving all layers of other profiles.
POLARIS mapping publication filters missing or structurally invalid profiles
and leaves the previous mapping intact if replacement fails.

## Provider delay, GridMET and SoilGrids limits (December 2026)

These rules are the same in R and Python.

- **NASA POWER and POWER+CHIRPS.** The newest days are often incomplete. Trailing days
  without a core value are left out if they are less than 60 days old; any other gap is
  still rejected. An existing `.WTH` that starts on time but ends too early is downloaded
  again, at most once a day. Files with an unrecognised layout are never overwritten.
- **GridMET.** The former `northwestknowledge.net/metdata` address no longer works. Files
  come from the university's THREDDS server; `weather.gridmet.url_template` changes it.
- **SoilGrids online.** `soil.soilgrids_online.vrt_timeout_seconds` (300) limits the whole
  read of one layer, and a layer that runs out of time is not retried. Each layer starts
  with a 6 MB index, so on a slow connection use `download_soilgrids_cache()` instead.
  Python reads in a thread, R in one background process.

## Batched Soil Data Access queries (January 2027)

`process_soils_ssurgo`, `process_soils_gnatsgo` and `process_soils_ssurgo_alderman` fetch
USDA Soil Data Access (SDA) answers for blocks of 1,000 points before building profiles:
up to 100 points per spatial query, 500 map units or components per table query and four
connections at a time. gNATSGO points in the same 60 km tile share one SoilWeb raster
request. Function calls, files and results are unchanged.

A batch only saves requests. If it fails, or may have been cut off at SDA's 100,000-row
limit, its points run the former per-point queries, with their retries and failure
reasons. Single-point calls, Alderman soil-name lookups and `STATSGO=TRUE` always do.

A failed bedrock query is a retryable `network:` failure, never an assumed 200 cm
profile. Map units for which SDA records no bedrock still use 200 cm.

SSURGO and gNATSGO log a point that raises an error and carry on. `invalid_data:` means
that its soil data are incomplete or invalid, such as missing sand; `worker_error:` is
anything unexpected, such as a full disk. Both providers record every failure in
`download_outcomes.log` beside the `.SOL` files. With the spatial fallback enabled, only
points without usable soil data may move; `network:` and `worker_error:` points stay and
can be retried.

The SSURGO_ALDERMAN mapping CSV has one row per grid point. Points without a profile have
no component details; details of points finished in an earlier run are kept.

R/Python parity note: `soil_sda_batch.R` and `soil_sda_batch.py` use the same block sizes,
queries and fallback rules. Python builds fully prefetched profiles in one thread, because
threads slow that step; R keeps its fork or socket workers, and on macOS sends the batches
one after another.

## Provider downloads (January 2027)

These rules are the same in R and Python and apply to every weather and soil provider.

**Outages.** A request that fails for a temporary reason is repeated with growing pauses. If
the service still does not answer, the run stops with a connection error
(`ProviderConnectivityError`; class `dssat_connectivity_error` in R) or the point is recorded
as `retryable`. Nothing else takes the place of the missing data, and the spatial fallback does
not move the point. Finished files stay, so running again fetches only what is missing. `no_data`
in `download_outcomes.log` always means that the provider answered and has nothing there.

**Cached files.** A download is written beside its target and replaces it only when it is
complete and readable. Files of a period that is still growing are checked for a newer version
at most once a day. If that check fails, a copy that ends less than 60 days ago is used, with a
message.

**Shared requests.** Points in one NASA POWER cell (radiation 1 degree, other variables 0.5 x
0.625 degrees), one 0.1 degree ERA5-Land cell or one 60 km gNATSGO tile share a request.
Stations (GHCN, DWD) and raster files are fetched once for all points.

**Limits to know**

- CHIRPS v2 ended with December 2026. Later years raise an error that points to CHIRPS v3.
  Days that CHIRPS has not published yet keep NASA POWER rain; the header gives the number of
  CHIRPS days.
- Open-Meteo's free service counts a long period as many requests, so a few points with
  decades of data reach its daily limit. The run stops there and continues on another day.
- POLARIS: a tile with an unreadable layer gives no profiles. After three tiles in a row
  without an answer the run stops.
- For a point exactly on the edge between two raster cells, R and Python can pick different
  cells. Both are equally near.

R/Python parity note: R reads OpenLandMap files one after another, Python up to four at a
time. R keeps PROJ's network access off, as `pyproj` does by default; set `PROJ_NETWORK=ON`
before loading the package to keep it on.

## Optional deterministic input repair

`repair_input_quality` retains its conservative candidate-file behavior by default.
An explicit `policy` enables the user-selected Phase 1 model-compatibility rules:

```python
from cropmodel_data import repair_input_quality
policy = dict(zero_temperature_pair=True, radiation_floor=True, dewpoint_cap=True)
preview = repair_input_quality("point.WTH", "weather", policy=policy,
                               in_place=True, dry_run=True)
result = repair_input_quality("point.WTH", "weather", policy=policy, in_place=True)
```

The R API takes the same options, with `policy=list(...)`. Both use the shared
Python policy through the documented R bridge. Repairs are offline and opt-in.
Changed files retain a SHA-256-named original and a per-value repair journal.
Candidates with unresolved validation errors are not published. Reruns preserve
unchanged bytes and do not repeat corrections. This is numerical compatibility
repair, not recovery of measured observations or proof of model accuracy.

Policy switches (all disabled unless explicitly set):

- `zero_temperature_pair`: change an exact TMAX=TMIN=0 pair to TMAX=0.1.
- `radiation_floor`: change observed 0 <= SRAD < 0.1 to 0.1 MJ/m2/day; missing,
  negative, and nonfinite values remain errors rather than fabricated radiation.
- `dewpoint_cap`: cap finite, nonmissing TDEW at finite, nonmissing TMAX.
- `interpolate_single_missing`: fill only isolated missing days with valid,
  calendar-adjacent donors; includes rainfall only when this switch is enabled.
- `daymet_calendar`: explicitly convert Daymet's 365-day leap-year series by
  duplicating December 30 into December 31; use only with verified Daymet data.
  Other calendar gaps remain errors.
- `temperature_statistics`: recompute TAV from daily mean temperatures and AMP
  from the mean annual range of monthly mean temperatures, requiring 12 months
  in each year. Intended for the requested Daymet repair.
- `truncate_bedrock`: truncate each profile from its first SLCF >=90 or -99
  hydraulic layer; refuse removal of an entire profile. This is a user-selected
  assumption; missing hydraulics alone are not independent bedrock evidence.
- `normalize_texture`: proportionally normalize clay+silt totals above 100.
- `saturation_gap`: raise SSAT to SDUL+0.02 where needed, refusing values >1.
- `bulk_density_floor`: floor positive mineral SBDM at 0.80 when SLOC<5 and
  positive organic SBDM at 0.40 otherwise. Missing values are not invented.
- `site_spacing`: repair the fixed-column SITE record without reformatting
  layer tables.
- `pore_space`: lower an estimated SSAT that exceeds `1 - SBDM/2.65`, with the
  dependent SDUL and SSKS estimates. Only layers whose `.hydraulics.json` record
  says SSAT was estimated are changed. SSKS stays as it is when SDUL is the
  10-kPa value of a sandy layer. See "Saturation and pore space".

The density and hydraulic thresholds above are explicitly requested study/model
compatibility assumptions, not universal scientific validity thresholds. Soil
repairs preserve available original hydraulic provenance, mark its absence when
unavailable, and bind the repaired sidecar to the resulting file hash.

`repair_input_dataset(manifest, dry_run=True)` provides reusable local operations.
A manifest is a list of dictionaries, in dependency order. Supported operations:

- `repair`: `path`, `kind`, `policy`; calls the same optional repair function.
- `extract_local_chirps`: explicit local NetCDF `sources` and `points` containing
  `id`, `latitude`, `longitude`, `target` rainfall CSV. No downloader is invoked.
- `weather_copy_or_overlay`: `source`, `target`, optional repair `policy`, and
  optional `rain_source` WTH or `rain_csv` (DATE, RAIN). Rain is matched by exact
  date; incomplete/invalid donors reject publication. Sources and hashes are logged.
- `soil_transfer`: combined SOL `source`, `target`, and explicit profile `ids`.
  Existing differing profiles require `replace=True`; original source labels
  remain in transferred blocks. Cross-source transfers are recorded as such.
- `soil_summary`: explicit canonical SOL `sources`, expected grid `ids`, `target`,
  and `schema="mapping"` or `"layers"`. Only validated profiles belonging to the
  grid are included. Layer summaries derive their properties from serialized SOL
  values, not stale provider CSV values; unknown provider-only metadata is not
  fabricated. Empty replacements are rejected; omissions are reported.

Dry runs do not publish task outputs. For dependent manifests, dry-run a stage
only after its prerequisite inputs exist. Apply sequentially and inspect each
result; `valid=False` or an `error` indicates incomplete work. No network failure
is reclassified as a permanent coverage exclusion by these offline operations.

Acceptance policy `physical-inputs-v2` uses `MAX_RAIN_MM=1000.0`. Existing flatline
checks remain informational and are not rejection criteria. The physical audit
reports SSAT more than 0.05 above `1 - SBDM/2.65` as a `warning`, which does not
make a file invalid, because organic layers have a lower particle density.
The unrelated legacy recovery script is not the reusable entry point.

## Saturation and pore space

The Saxton-Rawls estimate of saturation (SSAT) assumes a soil at its normal
density. It is now limited by the layer's own bulk density: SSAT is at most
`1 - BD/2.65`, and an estimated SDUL falls by 0.2 of the reduction (the density
adjustment of Saxton & Rawls 2006). SSKS follows. Supplied SSAT and SDUL are never
changed. With `policy = "legacy"`, SSAT stays at least 0.04 above SDUL when a
supplied SDUL reaches the pore space; `strict` reports that conflict instead.

Before this change, organic-rich layers could hold more water than their volume:
SSURGO layers in Iowa reached SSAT 0.798 at bulk density 1.24 (pore space 0.532).
`soil_file_warning(path)` describes such a layer in an existing file. To correct
cached files without a download, use the `pore_space` repair above or
`repair_soil_profiles: true` in the gridded engine.

## Comparing soil sources

Yield differences between `soil_source` settings are not only differences in soil
data. The writers also use different conventions:

- Surface values: POLARIS, SoilGrids, SSURGO and gNATSGO profiles all use the same
  fixed `SALB`, `SLU1`, `SLDR` and `SLRO`. Only SSURGO_ALDERMAN derives them from
  the survey.
- Root growth factor (`SRGF`): POLARIS and SoilGrids let it fall exponentially with
  depth. SSURGO, gNATSGO and SSURGO_ALDERMAN use 1.0 at every depth above bedrock.

State this when reporting a soil-source effect, or give every source the same
surface values and root profile before comparing them.
