# SoilGrids shared raster cache

The cache downloads the original SoilGrids 2.0 **mean** GeoTIFF tiles referenced
by the published VRT indexes. No regridding, averaging or soil-unit conversion
occurs during download. The default is clay, sand, silt, SOC, bulk density and
coarse fragments, each at all six standard depths (36 layers).

Regional and worldwide fills use the same layout. Expand a regional cache by
running a larger region or `--world` against the same directory. Cache storage
must be outside the source checkout. The published global size estimate is about
5 GB per map (roughly 180 GB for these 36 layers); this is not a measured inventory
or a storage guarantee. Allow additional space for indexes and temporary files.

## Windows: small live test

These commands use this checkout without changing your installed packages:

```powershell
Set-Location C:\Users\alwin\Documents\GitHub\cropmodel
$env:PYTHONPATH = "$PWD\packages\cropmodel_data\python"
$cache = 'C:\Users\alwin\Documents\soilgrids-cache-smoke'

# Tiny region near longitude -90, latitude 32; all 36 layers.
python -m cropmodel_data.soilgrids_cache --cache-dir $cache --bbox -90.001 31.999 -89.999 32.001 --max-tiles 40

# Repeat: completed tiles should show as reused, with zero downloads.
python -m cropmodel_data.soilgrids_cache --cache-dir $cache --bbox -90.001 31.999 -89.999 32.001 --max-tiles 40

# Native Python extraction and validated DSSAT profile; no network calls.
$env:SOILGRIDS_CACHE_DIR = $cache
python packages/cropmodel_data/examples/soilgrids_cache_smoke.py --cache-dir $cache --output-dir "$cache\python-smoke"
```

For the smallest transfer, add `--properties clay --depths 0-5cm` to the download
command. That checks acquisition/reuse of one layer, but cannot generate a complete
DSSAT profile. The profile smoke test above needs all 36 layers.

Run the equivalent native R extraction directly from the checkout:

```powershell
& 'C:\Program Files\R\R-4.5.2\bin\Rscript.exe' --vanilla packages/cropmodel_data/examples/soilgrids_cache_smoke.R $cache "$cache\r-smoke"
```

## Regional and worldwide acquisition

```powershell
# Example region only: replace with the actual study extent.
python -m cropmodel_data.soilgrids_cache --cache-dir 'D:\soilgrids-cache' --bbox -105 25 -75 38 --dry-run
python -m cropmodel_data.soilgrids_cache --cache-dir 'D:\soilgrids-cache' --bbox -105 25 -75 38

# Inventory all global layers (downloads indexes, not tiles).
python -m cropmodel_data.soilgrids_cache --cache-dir 'D:\soilgrids-cache' --world --dry-run

# Optional bounded first batch; repeat to advance by another 100 new tiles.
python -m cropmodel_data.soilgrids_cache --cache-dir 'D:\soilgrids-cache' --world --max-tiles 100

# Fill the entire world, reusing previously completed regional/global tiles.
python -m cropmodel_data.soilgrids_cache --cache-dir 'D:\soilgrids-cache' --world
```

Use an existing drive with sufficient free space; `D:` is illustrative. Omit
`--max-tiles` for an unrestricted fill. A bounded/incomplete run exits with code 2;
a completed run or inventory exits 0. Failed tiles are listed in `last_run.json`.
Stop/restart with exactly the same command to continue. Already validated tiles
are checksum-verified and skipped; the interrupted tile restarts from its
beginning. Byte-range continuation within a tile is not implemented.

The downloader is serial, with a cross-process cache lock, HTTP timeouts and
exponential backoff. It does not multiply requests across study workers. Index
download errors stop that run; rerunning retains all completed indexes/tiles.
Five consecutive tile failures stop acquisition (`--max-failures` controls this)
and set `aborted: true`; counts then cover only the portion visited before stopping.
After widespread outages, rerun later rather than increasing concurrency.

## R and Python APIs

```python
from cropmodel_data import download_soilgrids_cache, process_soils_soilgrids_online
result = download_soilgrids_cache("D:/soilgrids-cache", bbox=[-105, 25, -75, 38])
# bbox=None selects the world. Check result['failed'] and result['deferred'].
process_soils_soilgrids_online(points, "mapping.csv", "sol", "ID",
                              cache_dir="D:/soilgrids-cache")
```

```r
library(cropmodeldata)
# Acquisition uses the existing Python bridge: install the matching Python package.
options(cropmodel.python = "C:/path/to/python.exe")
result <- download_soilgrids_cache("D:/soilgrids-cache", bbox=c(-105,25,-75,38))
process_soils_soilgrids_online(points, "mapping.csv", "sol", "ID",
                              cache_dir="D:/soilgrids-cache")
```

**R/Python parity:** the downloader is one Python implementation exposed through
the existing R JSON bridge. This intentionally avoids two competing writers for
the same cache. Extraction remains native (`terra` in R, `rasterio` in Python)
and uses identical raster files. R extraction alone does not require Python.

Existing drivers can opt in without changing their calls:

```powershell
$env:SOILGRIDS_CACHE_DIR = 'D:\soilgrids-cache'
# Launch the desired R or Python study driver in this same shell.
```

They must load the updated package. Running processes and older installed
packages do not acquire this feature automatically. An explicit `cache_dir`
takes precedence over the environment. Local mode overrides the default REST
setting; explicitly requesting both REST and a cache is rejected. To restore
the normal remote mode, remove the environment variable in that shell:
`Remove-Item Env:SOILGRIDS_CACHE_DIR`.

## Integrity, offline behavior and limits

- Original VRT indexes are pinned on first acquisition, with source URL, HTTP
  metadata and SHA-256. A different source root requires a separate directory.
- Each completed tile is fully decoded and checked against the VRT dimensions,
  CRS, placement, Int16 encoding and nodata before atomic publication. Receipts
  record SHA-256, bytes, URL, ETag/Last-Modified when provided, and index hash.
- Local VRTs contain only local relative tile paths. Uncached tiles remain
  referenced, causing an explicit read error if queried. They are never replaced
  by zero-valued pixels. Missing layers, including optional layers, fail locally;
  there is no automatic remote fallback. Actual source nodata remains nodata.
- No soil data exists at some ocean/coverage-gap locations even in a global cache.
- A bounding box selects whole overlapping tiles, so it can download beyond the
  requested area. Antimeridian-crossing regions must be split into two requests.
- `latest` is a mutable upstream alias. Frozen indexes and tile receipts preserve
  what was acquired, but cannot prove that a publisher never changes a referenced
  tile during a long acquisition. Keep a completed cache unchanged for a study;
  use a new cache for updates. Local checksums are not publisher-signed checksums.
- The global path is covered by offline tests; a worldwide transfer has not been
  performed. Rechecking a large global cache reads each completed tile to hash it.

## Offline regression tests

```powershell
python -m pytest packages/cropmodel_data/tests/test_soilgrids_cache.py packages/cropmodel_data/tests/test_soilgrids_recovery.py -q
```

Official references: [WebDAV](https://docs.isric.org/globaldata/soilgrids/WebDav.html),
[download structure and approximate sizes](https://docs.isric.org/globaldata/soilgrids/SoilGrids_faqs_02.html).


## Validation on 13 October 2026

- Live tiny-region acquisition completed all 36 layers. The rerun reported
  36 reused, zero downloaded, zero deferred and zero failed tiles.
- Native R and Python produced valid six-depth DSSAT profiles from the local
  cache; their serialized soil-layer tables were identical.
- The actual R-to-Python download bridge reused a completed tile successfully.
- The data-package Python offline suite passed (277 passed, one skipped, three
  deselected). The installed native R suite passed with two expected skips;
  focused R cache tests also passed from the final checkout.
- The repository-wide Bash pre-push wrapper could not launch because this
  Windows machine has no WSL distribution. The package's Python gate was run
  directly, and its native R suite was run with an isolated test installation.
- No global raster transfer or global performance benchmark was run. Test
  rasters and generated profiles live outside the repository at
  `C:/Users/alwin/Documents/soilgrids-cache-smoke`. The small test includes the
  global indexes for all layers, bringing its total footprint to about 396 MiB.


### Gridded workflow preparation

`prepare_soilgrids_cache(gridfile, cache_dir, download, scope, bbox, buffer_degrees)`
is available in both languages. The gridded engines call it once before the
SoilGrids stage, then use the local raster root for extraction. Region mode uses
actual grid bounds plus padding; `bbox` overrides those bounds. World mode uses
all tiles. With `download=False`/`FALSE`, preparation does not acquire data.
The Bioenergy config forwards these settings to both engine twins and its
parallel R input downloader.
