# cropmodel_data

Independent weather and soil providers, validation, fixed-width DSSAT inputs, neutral data conversion and APSIM input staging. This package owns its implementation and regression tests;
it requires no `dssatcalibrator`, `dssatengine`, `dssatutils`, or
`cropmodelcalibrator` repository or installed package.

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
Bristow-Campbell estimate; `srad_method="none"` disables that estimate.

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
