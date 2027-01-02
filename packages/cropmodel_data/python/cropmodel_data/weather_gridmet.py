# File: weather_gridmet.py
# Python port of weather_gridmet.R  (Chunked-serial version)
#
# Downloads GridMET NetCDF files (~1 file/variable/year), pre-computes
# cell indices once, then extracts time-series for each grid point and
# writes DSSAT-formatted .WTH files.  No parallel cluster is used;
# bottleneck is I/O, not CPU.
#
# GridMET docs: https://www.climatologylab.org/gridmet.html
# Data: University of Idaho THREDDS server (config key weather.gridmet.url_template)

from .config import get_config_value
from .weather_format import tav_amp
from .weather_format import format_wth_value, wind_run

import gc
import glob
import math
import os
import re
import warnings
import threading
from datetime import date

import numpy as np
import pandas as pd
import xarray as xr

# netCDF4's Python 3.13/NumPy 2 wheels (and locally rebuilt extension) can emit
# Cython's obsolete opaque-PyArrayObject size warning even when compiled against
# the active NumPy headers. Import it once under an exact warning filter so
# xarray does not surface that false ABI alarm later. Other RuntimeWarnings are
# deliberately unaffected.
with warnings.catch_warnings():
    warnings.filterwarnings(
        "ignore",
        message=r"numpy\.ndarray size changed, may indicate binary incompatibility.*",
        category=RuntimeWarning,
    )
    import netCDF4 as _netcdf4  # noqa: F401

from typing import Dict, Tuple


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

_GRIDMET_VARS = {
    "TMIN": "tmmn",  # Kelvin
    "TMAX": "tmmx",  # Kelvin
    "RAIN": "pr",    # mm/day
    "WIND": "vs",  # m/s at 10 m
    "RHMIN": "rmin",
    "RHMAX": "rmax",
    "SRAD": "srad",  # W/m²
}

# The former address www.northwestknowledge.net/metdata/data/ now answers 404.
_GRIDMET_URL_TEMPLATE = (
    "https://thredds.northwestknowledge.net/thredds/fileServer/MET/"
    "{variable}/{variable}_{year}.nc"
)


# THREDDS cuts an area out of the same files. A subset is not compressed, so it is only
# quicker than the full file (about 55 MB) up to roughly this many 1/24 degree cells.
_GRIDMET_SUBSET_URL = ("https://thredds.northwestknowledge.net/thredds/ncss/grid/MET/"
                       "{variable}/{variable}_{year}.nc")
_GRIDMET_MAX_SUBSET_CELLS = 20000
_GRIDMET_EXTENT = (25.0667, 49.4, -124.7667, -67.0583)   # S, N, W, E cell centres
_GRIDMET_NC_NAMES = {
    "tmmn": "air_temperature", "tmmx": "air_temperature", "pr": "precipitation_amount",
    "vs": "wind_speed", "rmin": "relative_humidity", "rmax": "relative_humidity",
    "srad": "surface_downwelling_shortwave_flux_in_air",
}


def _gridmet_url(variable: str, year) -> str:
    template = str(get_config_value("weather.gridmet.url_template", _GRIDMET_URL_TEMPLATE))
    return template.replace("{variable}", variable).replace("{year}", str(year))

# The netCDF4/HDF5 stack used by xarray is not safe to open/read from multiple
# Python threads in all CI environments. Serialize validation reads while still
# allowing downloads themselves to overlap.
_GRIDMET_NETCDF_LOCK = threading.RLock()


def _calc_tav(tmax_arr: np.ndarray, tmin_arr: np.ndarray,
              dates: pd.DatetimeIndex) -> float:
    """Annual mean temperature (shared definition, see weather_format.tav_amp)."""
    dates = pd.DatetimeIndex(dates)
    return tav_amp(dates.year, dates.month, (np.asarray(tmax_arr) + np.asarray(tmin_arr)) / 2.0)[0]


def _calc_amp(tmax_arr: np.ndarray, tmin_arr: np.ndarray,
              dates: pd.DatetimeIndex) -> float:
    """Annual temperature amplitude in degrees C (see weather_format.tav_amp).

    DSSAT STEMP divides TAMP by two internally; do not halve the range here.
    """
    dates = pd.DatetimeIndex(dates)
    return tav_amp(dates.year, dates.month, (np.asarray(tmax_arr) + np.asarray(tmin_arr)) / 2.0)[1]


def _gridmet_last_day(path: str, abbrev: str):
    """Newest day in a gridMET NetCDF, or None when the file cannot be read.

    Reads the first and the last day, so a truncated file never enters the cache.
    """
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return None
    try:
        with _GRIDMET_NETCDF_LOCK:
            with xr.open_dataset(path) as ds:
                var_key = abbrev if abbrev in ds else (list(ds.data_vars)[0] if ds.data_vars else None)
                if var_key is None or not ds[var_key].dims:
                    return None
                time_dim = ds[var_key].dims[0]
                if time_dim not in ("time", "day") or ds.sizes.get(time_dim, 0) < 1:
                    return None
                for index in (0, -1):
                    if ds[var_key].isel({time_dim: index}).load().size == 0:
                        return None
                return _gridmet_calendar(ds, time_dim).max().date()
    except Exception as exc:  # noqa: BLE001
        print(f"  Invalid/corrupt NetCDF cache file {os.path.basename(path)}: {exc}")
        return None


def _validate_gridmet_nc(path: str, abbrev: str) -> bool:
    """Whether *path* opens as a readable GridMET NetCDF."""
    return _gridmet_last_day(path, abbrev) is not None


def _gridmet_box(lats, lons):
    """Whole-degree N, S, W, E around the points, or None to use the full file.

    Whole degrees let later runs on the same area reuse the cached subset. None means
    that the area is too large for a subset to be quicker, that no point is on the
    grid, or that another server is configured.
    """
    lats, lons = np.asarray(lats, dtype=float), np.asarray(lons, dtype=float)
    south, north, west, east = _GRIDMET_EXTENT
    on_grid = (lats >= south) & (lats <= north) & (lons >= west) & (lons <= east)
    template = str(get_config_value("weather.gridmet.url_template", _GRIDMET_URL_TEMPLATE))
    if template != _GRIDMET_URL_TEMPLATE or not on_grid.any():
        return None
    pad = 0.05                                       # more than half a 1/24 degree cell
    box = (math.ceil(lats[on_grid].max() + pad), math.floor(lats[on_grid].min() - pad),
           math.floor(lons[on_grid].min() - pad), math.ceil(lons[on_grid].max() + pad))
    cells = (box[0] - box[1]) * (box[3] - box[2]) * 24 ** 2
    return box if cells <= _GRIDMET_MAX_SUBSET_CELLS else None


def _gridmet_cached_subset(cache_dir: str, abbrev: str, year: int, box) -> str:
    """Cache path for *box*: an existing subset that covers it, or its own name."""
    for path in sorted(glob.glob(os.path.join(glob.escape(cache_dir), f"{abbrev}_{year}_box_*.nc"))):
        found = re.fullmatch(r".*_box_(-?\d+)_(-?\d+)_(-?\d+)_(-?\d+)\.nc", os.path.basename(path))
        if found:
            north, south, west, east = map(int, found.groups())
            if north >= box[0] and south <= box[1] and west <= box[2] and east >= box[3]:
                return path
    return os.path.join(cache_dir, f"{abbrev}_{year}_box_" + "_".join(map(str, box)) + ".nc")


def _download_gridmet(abbrev: str, year: int, cache_dir: str, box, last_day):
    """Local path of one variable and year up to *last_day*; None when not published yet.

    A small area is fetched as a subset. An outage raises.
    """
    from .provider_cache import period_file
    dest = os.path.join(cache_dir, f"{abbrev}_{year}.nc")
    url, params = _gridmet_url(abbrev, year), None
    if box is not None and not os.path.exists(dest):
        dest = _gridmet_cached_subset(cache_dir, abbrev, year, box)
        north, south, west, east = map(int, re.findall(r"-?\d+", dest.rsplit("_box_", 1)[1])[:4])
        url = _GRIDMET_SUBSET_URL.format(variable=abbrev, year=year)
        params = dict(var=_GRIDMET_NC_NAMES[abbrev], north=north, south=south, west=west,
                      east=east, temporal="all", accept="netcdf")
    if not os.path.exists(dest):
        print(f"  Downloading {os.path.basename(dest)}...")
    return period_file([url], dest, lambda path: _gridmet_last_day(path, abbrev),
                       date(year, 1, 1), last_day, params=params)


def _find_nearest_indices(ds: xr.Dataset, lons: np.ndarray,
                           lats: np.ndarray) -> Tuple[np.ndarray, np.ndarray]:
    """
    Return arrays of integer (lat_idx, lon_idx) for each (lon, lat) pair.
    Returns -1 indices where the point falls outside the dataset extent.
    """
    grid_lats = ds["lat"].values
    grid_lons = ds["lon"].values

    lat_min, lat_max = grid_lats.min(), grid_lats.max()
    lon_min, lon_max = grid_lons.min(), grid_lons.max()

    lats, lons = np.asarray(lats, dtype=float), np.asarray(lons, dtype=float)
    inside = (lats >= lat_min) & (lats <= lat_max) & (lons >= lon_min) & (lons <= lon_max)
    lat_idxs = np.full(len(lats), -1, dtype=int)
    lon_idxs = np.full(len(lons), -1, dtype=int)
    lat_idxs[inside] = np.abs(grid_lats[:, None] - lats[inside]).argmin(axis=0)
    lon_idxs[inside] = np.abs(grid_lons[:, None] - lons[inside]).argmin(axis=0)

    return lat_idxs, lon_idxs


# ---------------------------------------------------------------------------
# Point-aligned extraction (mirrors the R helper, including invalid rows).
def _gridmet_extract_requested(ds, var_key, selected, lat_idxs, lon_idxs):
    """Read paired point cells only, retaining outside/duplicate point slots."""
    import xarray as xr
    coord = "time" if "time" in ds.coords else "day"
    inside = (lat_idxs >= 0) & (lon_idxs >= 0)
    result = np.full((len(lat_idxs), len(selected)), np.nan)
    if inside.any():
        result[inside] = ds[var_key].isel({
            coord: selected,
            "lat": xr.DataArray(lat_idxs[inside], dims="point"),
            "lon": xr.DataArray(lon_idxs[inside], dims="point"),
        }).transpose("point", coord).values
    return result


def _gridmet_extract_cells(data, lat_idxs, lon_idxs, n_use):
    if len(lat_idxs) != len(lon_idxs):
        raise ValueError("GRIDMET latitude/longitude index counts differ")
    values = np.full((len(lat_idxs), n_use), np.nan)
    for i, (lat, lon) in enumerate(zip(lat_idxs, lon_idxs)):
        if lat < 0 or lon < 0:
            continue
        values[i, :] = data[:n_use, lat, lon]
    return values


# Public entry point
# ---------------------------------------------------------------------------

def process_weather_gridmet(
    shapefile,               # GeoDataFrame
    start_year: int,
    end_year: int,
    output_dir: str,
    id_col: str,
    lat_col: str,
    lon_col: str,
    n_cores: int,            # download concurrency; extraction stays serial
    log_file: str,
    gridmet_cache_dir: str,
    chunk_size: int = 3000,
) -> None:
    """
    Download GridMET NetCDF files and write DSSAT .WTH files for every point
    in *shapefile*.  Mirrors the R ``process_weather_gridmet`` function exactly,
    including chunked processing, unit conversions, and file-exists resume.

    Unit conversions applied:
      • Temperature (K → °C): subtract 273.15
      • Solar radiation (W/m² → MJ/m²/day): multiply by 0.0864
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_gridmet")
    print(f"--- Starting GridMET Serial Download (Years: {start_year}–{end_year}) ---")

    # -----------------------------------------------------------------------
    # 1. Period and points still to do
    # -----------------------------------------------------------------------
    from .weather_gridded_common import (LATENCY_WINDOW_DAYS, published_period,
                                         weather_file_current)
    first_day, last_day = published_period(start_year, end_year, 2)
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(gridmet_cache_dir, exist_ok=True)
    pending = [not weather_file_current(os.path.join(output_dir, f"{pid}.WTH"), first_day, last_day)
               for pid in shapefile[id_col].astype(str)]
    shapefile = shapefile[pending]
    if shapefile.empty:
        print("All GridMET weather files already exist.")
        return
    point_lats = shapefile[lat_col].values.astype(float)
    point_lons = shapefile[lon_col].values.astype(float)

    # -----------------------------------------------------------------------
    # 2. Download NetCDF files
    # -----------------------------------------------------------------------
    from .provider_retry import bounded_map
    box = _gridmet_box(point_lats, point_lons)
    years = range(first_day.year, last_day.year + 1)
    tasks = [(var_name, yr) for var_name in _GRIDMET_VARS for yr in years]
    try:
        download_workers = int(n_cores)
    except (TypeError, ValueError):
        download_workers = 8
    download_workers = max(1, min(download_workers, 8))

    def _download_task(task):
        var_name, yr = task
        path = _download_gridmet(_GRIDMET_VARS[var_name], yr, gridmet_cache_dir, box,
                                 min(last_day, date(yr, 12, 31)))
        return var_name, yr, path

    print(f"Fetching {len(tasks)} GridMET files with {download_workers} threads"
          + (" (only the area of the points)..." if box else "..."))
    downloaded: Dict[str, Dict[int, str]] = {v: {} for v in _GRIDMET_VARS}
    published = last_day
    for var_name, yr, path in bounded_map(_download_task, tasks, download_workers):
        if path is None:                             # the new year is not published yet
            published = min(published, date(yr - 1, 12, 31))
            continue
        downloaded[var_name][yr] = path
        if yr == last_day.year:
            published = min(published, _gridmet_last_day(path, _GRIDMET_VARS[var_name]))
    if published < last_day:
        if (date.today() - published).days > LATENCY_WINDOW_DAYS:
            raise RuntimeError(f"GridMET ends on {published}; {last_day} was requested")
        if published < first_day:
            raise ValueError(f"GridMET has not published any day of {first_day.year} yet")
        print(f"NOTICE: GridMET is published up to {published}; the files end there.")
    full_date_seq = pd.date_range(first_day, published, freq="D")

    # -----------------------------------------------------------------------
    # 3. Cell indices. Files can cover different areas (full file or a cached subset).
    # -----------------------------------------------------------------------
    print("\n--- Calculating Grid Indices ---")
    cell_cache: Dict[tuple, Tuple[np.ndarray, np.ndarray]] = {}

    def _cells(ds):
        grid = (ds["lat"].values.tobytes(), ds["lon"].values.tobytes())
        if grid not in cell_cache:
            cell_cache[grid] = _find_nearest_indices(ds, point_lons, point_lats)
        return cell_cache[grid]

    with xr.open_dataset(downloaded["TMIN"][first_day.year]) as ref_ds:
        lat_idxs, _ = _cells(ref_ds)

    invalid = lat_idxs == -1
    from .spatial_fallback import record_provider_outcome
    for pid in shapefile.loc[invalid, id_col].astype(str):
        record_provider_outcome(output_dir, pid, "outside_coverage", "Point outside GRIDMET grid")
    if invalid.any():
        print(f"WARNING: {invalid.sum()} point(s) fall outside the GridMET coverage area. "
              "They will be skipped.")

    # -----------------------------------------------------------------------
    # 4. Chunked processing
    # -----------------------------------------------------------------------
    total_points = len(shapefile)
    num_chunks = math.ceil(total_points / chunk_size)
    print(f"\n--- Processing {total_points} points in {num_chunks} chunks "
          f"(chunk size: {chunk_size}) ---")

    for k in range(num_chunks):
        start_idx = k * chunk_size
        end_idx = min((k + 1) * chunk_size, total_points)
        chunk_indices = list(range(start_idx, end_idx))
        print(f"\nProcessing Chunk {k+1}/{num_chunks} "
              f"(Points {start_idx+1} to {end_idx})...")

        chunk_lat_idxs = lat_idxs[chunk_indices]

        if (chunk_lat_idxs == -1).all():
            print("  Skipping chunk (all points outside GridMET grid).")
            continue

        # Build per-variable time-series matrices: shape (n_chunk_pts, n_days)
        chunk_data: Dict[str, np.ndarray] = {}

        for var_name in _GRIDMET_VARS:
            year_arrays = []
            for yr in sorted(full_date_seq.year.unique()):
                fpath = downloaded[var_name][yr]
                with xr.open_dataset(fpath) as ds:
                    # Variable name in file is the abbrev (tmmn, tmmx, pr, srad)
                    abbrev = _GRIDMET_VARS[var_name]
                    # Identify the actual variable name in the dataset
                    var_key = abbrev if abbrev in ds else list(ds.data_vars)[0]
                    coord = "time" if "time" in ds.coords else "day"
                    actual_dates = _gridmet_calendar(ds, coord)
                    target_dates = full_date_seq[full_date_seq.year == int(yr)]
                    if actual_dates.has_duplicates or not target_dates.isin(actual_dates).all():
                        raise ValueError(f"Incomplete GridMET {var_name} calendar for {yr}")
                    selected = actual_dates.get_indexer(target_dates)
                    # Paired indices avoid an outer product and load only requested
                    # dates/cells. Never pass -1 (outside coverage) to xarray.
                    file_lat_idxs, file_lon_idxs = _cells(ds)
                    pt_vals = _gridmet_extract_requested(
                        ds, var_key, selected, file_lat_idxs[chunk_indices], file_lon_idxs[chunk_indices])

                    year_arrays.append(pt_vals)
                gc.collect()

            chunk_data[var_name] = np.concatenate(year_arrays, axis=1)
            del year_arrays
            gc.collect()

        if any(v.shape[1] != len(full_date_seq) for v in chunk_data.values()):
            raise ValueError("Incomplete GridMET variable/year downloads")
        chunk_dates = full_date_seq

        # Write WTH files (serial)
        print("  -> Writing .WTH files...")
        for ci, global_idx in enumerate(chunk_indices):
            row = shapefile.iloc[global_idx]
            pid = str(row[id_col])
            lat = float(row[lat_col])
            lon = float(row[lon_col])

            if chunk_lat_idxs[ci] == -1:
                continue

            try:
                tmin_arr = chunk_data["TMIN"][ci] - 273.15  # K → °C
                tmax_arr = chunk_data["TMAX"][ci] - 273.15
                rain_arr = chunk_data["RAIN"][ci]
                srad_arr = chunk_data["SRAD"][ci] * 0.0864  # W/m² → MJ/m²/day

                if np.isnan(tmin_arr).any() or np.isnan(tmax_arr).any():
                    record_provider_outcome(output_dir, pid, "no_data", "GridMET cell is masked")
                    continue

                from .weather_gridded_common import write_wth
                rhmin = chunk_data["RHMIN"][ci]; rhmax = chunk_data["RHMAX"][ci]
                if not (np.isfinite(rhmin).all() and np.isfinite(rhmax).all() and ((rhmin >= 0) & (rhmax <= 100) & (rhmin <= rhmax)).all()):
                    raise ValueError("Invalid GridMET humidity")
                # FAO-56 pairing of daily temperature and RH extrema gives vapour pressure.
                ea = (6.1094*np.exp(17.625*tmin_arr/(243.04+tmin_arr))*rhmax/100 + 6.1094*np.exp(17.625*tmax_arr/(243.04+tmax_arr))*rhmin/100)/2
                ln = np.log(ea/6.1094)
                tdew_arr = 243.04*ln/(17.625-ln)
                frame = pd.DataFrame({"DATE": chunk_dates.strftime("%Y%j"), "YEAR": chunk_dates.year, "MM": chunk_dates.month,
                    "TMAX": tmax_arr, "TMIN": tmin_arr, "RAIN": rain_arr, "SRAD": srad_arr,
                    "TDEW": tdew_arr, "RH2M": (rhmin+rhmax)/2, "WIND": chunk_data["WIND"][ci]})
                write_wth(frame, pid, lat, lon, output_dir, "GridMET (RH: extrema mean; TDEW: derived)", "GMET", wndht=10.0, allow_temperature_inversion=True)

            except Exception as exc:
                msg = f"Error on point {pid}: {exc}"
                print(f"  {msg}")
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(msg + "\n")

        del chunk_data
        gc.collect()

    print(f"GridMET processing complete. Output: {output_dir}")


def _gridmet_calendar(ds, coord):
    """Validate decoded metadata, never synthesize a calendar from layer count."""
    values = ds[coord].values
    if np.issubdtype(values.dtype, np.number):
        raise ValueError("GridMET time coordinate must be decoded from NetCDF units")
    dates = pd.DatetimeIndex(pd.to_datetime(values))
    if dates.hasnans or dates.has_duplicates or not (dates == dates.normalize()).all():
        raise ValueError("Invalid GridMET time coordinate")
    return dates
