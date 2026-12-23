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
from .weather_format import format_wth_value, wind_run

import gc
import math
import os
import warnings
import threading
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests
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


def _gridmet_url(variable: str, year) -> str:
    template = str(get_config_value("weather.gridmet.url_template", _GRIDMET_URL_TEMPLATE))
    return template.replace("{variable}", variable).replace("{year}", str(year))

# The netCDF4/HDF5 stack used by xarray is not safe to open/read from multiple
# Python threads in all CI environments. Serialize validation reads while still
# allowing downloads themselves to overlap.
_GRIDMET_NETCDF_LOCK = threading.RLock()


def _calc_tav(tmax_arr: np.ndarray, tmin_arr: np.ndarray,
              dates: pd.DatetimeIndex) -> float:
    """Mean of daily mean temperature across the full period."""
    return float(((tmax_arr + tmin_arr) / 2.0).mean())


def _calc_amp(tmax_arr: np.ndarray, tmin_arr: np.ndarray,
              dates: pd.DatetimeIndex) -> float:
    """Mean annual range of monthly temperatures, in degrees C.

    DSSAT STEMP divides TAMP by two internally. Match the Daymet, POWER,
    and AgERA5 writers; do not halve the range again at serialization.
    """
    df = pd.DataFrame({"tavg": (tmax_arr + tmin_arr) / 2.0}, index=dates)
    monthly = df.groupby([df.index.year, df.index.month])["tavg"].mean()
    return float(monthly.groupby(level=0).agg(lambda x: x.max() - x.min()).mean())


def _validate_gridmet_nc(path: str, abbrev: str) -> bool:
    """Return True only if *path* opens as a readable GridMET NetCDF.

    A partial/truncated NetCDF can have the right filename and non-zero size but
    fail only later during extraction. We open metadata and force-read a small
    data slice so corrupt HDF/NetCDF internals are caught before the file enters
    the cache.
    """
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    try:
        with _GRIDMET_NETCDF_LOCK:
            with xr.open_dataset(path) as ds:
                var_key = abbrev if abbrev in ds else (list(ds.data_vars)[0] if ds.data_vars else None)
                if var_key is None or not ds[var_key].dims:
                    return False
                time_dim = ds[var_key].dims[0]
                if time_dim not in ("time", "day"):
                    return False
                if ds.sizes.get(time_dim, 0) < 1:
                    return False
                sample = ds[var_key].isel({time_dim: 0}).load()
                if sample.size == 0:
                    return False
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  Invalid/corrupt NetCDF cache file {os.path.basename(path)}: {exc}")
        return False


def _download_nc(url: str, dest: str, abbrev: str, timeout: int = 3600) -> bool:
    """Stream-download a NetCDF file, validate it, then atomically promote it."""
    tmp_dest = dest + ".tmp"
    if os.path.exists(tmp_dest):
        try:
            os.remove(tmp_dest)
        except OSError:
            pass
    try:
        with requests.get(url, stream=True, timeout=timeout) as r:
            r.raise_for_status()
            with open(tmp_dest, "wb") as fh:
                for chunk in r.iter_content(chunk_size=1 << 20):
                    if chunk:
                        fh.write(chunk)
        if not _validate_gridmet_nc(tmp_dest, abbrev):
            raise RuntimeError("downloaded file failed NetCDF validation")
        os.replace(tmp_dest, dest)
        return True
    except Exception as exc:
        print(f"Download error ({url}): {exc}")
        if os.path.exists(tmp_dest):
            try:
                os.remove(tmp_dest)
            except Exception:
                pass
        return False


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

    lat_idxs = np.full(len(lats), -1, dtype=int)
    lon_idxs = np.full(len(lons), -1, dtype=int)

    for i, (la, lo) in enumerate(zip(lats, lons)):
        if not (lat_min <= la <= lat_max and lon_min <= lo <= lon_max):
            lat_idxs[i] = -1
            lon_idxs[i] = -1
        else:
            lat_idxs[i] = int(np.argmin(np.abs(grid_lats - la)))
            lon_idxs[i] = int(np.argmin(np.abs(grid_lons - lo)))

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
    # 1. Date logic (clip to data availability)
    # -----------------------------------------------------------------------
    start_date = pd.Timestamp(f"{start_year}-01-01")
    latest_safe = pd.Timestamp(date.today() - timedelta(days=2))
    requested_end = pd.Timestamp(f"{end_year}-12-31")
    end_date = min(requested_end, latest_safe)
    if end_date < requested_end:
        print(f"NOTICE: Adjusting end date to {end_date.date()} (data availability limit).")

    full_date_seq = pd.date_range(start_date, end_date, freq="D")
    years_needed = sorted(full_date_seq.year.unique().tolist())

    # -----------------------------------------------------------------------
    # 2. Download NetCDF files
    # -----------------------------------------------------------------------
    from concurrent.futures import ThreadPoolExecutor, as_completed

    os.makedirs(gridmet_cache_dir, exist_ok=True)
    downloaded: Dict[str, Dict[int, str]] = {v: {} for v in _GRIDMET_VARS}

    tasks = []
    for var_name, abbrev in _GRIDMET_VARS.items():
        for yr in years_needed:
            fname = f"{abbrev}_{yr}.nc"
            dest = os.path.join(gridmet_cache_dir, fname)
            url = _gridmet_url(abbrev, yr)
            tasks.append((var_name, yr, url, dest))

    def _download_task(task):
        var_name, yr, url, dest = task
        abbrev = _GRIDMET_VARS[var_name]
        if os.path.exists(dest) and not _validate_gridmet_nc(dest, abbrev):
            print(f"  Removing corrupt cached GridMET file: {os.path.basename(dest)}")
            try:
                os.remove(dest)
            except OSError:
                pass
        if not os.path.exists(dest):
            print(f"  Downloading {os.path.basename(dest)}...")
            success = _download_nc(url, dest, abbrev)
            if not success:
                print(f"  Failed to download {os.path.basename(dest)}")
        return var_name, yr, dest

    try:
        download_workers = int(n_cores)
    except (TypeError, ValueError):
        download_workers = 8
    download_workers = max(1, min(download_workers, 8))

    print(f"Starting parallel download of {len(tasks)} GridMET NetCDF weather files using {download_workers} threads...")
    with ThreadPoolExecutor(max_workers=download_workers) as executor:
        futures = {executor.submit(_download_task, t): t for t in tasks}
        for future in as_completed(futures):
            var_name, yr, dest = future.result()
            if os.path.exists(dest) and _validate_gridmet_nc(dest, _GRIDMET_VARS[var_name]):
                downloaded[var_name][yr] = dest

    # -----------------------------------------------------------------------
    # 3. Pre-compute cell indices using the first TMIN file as spatial reference
    # -----------------------------------------------------------------------
    print("\n--- Calculating Grid Indices ---")
    first_yr = years_needed[0]
    ref_path = downloaded.get("TMIN", {}).get(first_yr)
    if ref_path is None:
        raise FileNotFoundError(
            "Cannot find base TMIN NetCDF for spatial reference: "
            f"{_gridmet_url(_GRIDMET_VARS['TMIN'], first_yr)} could not be downloaded. If the "
            "server moved, set weather.gridmet.url_template in config.yml.")

    with xr.open_dataset(ref_path) as ref_ds:
        point_lats = shapefile[lat_col].values.astype(float)
        point_lons = shapefile[lon_col].values.astype(float)
        lat_idxs, lon_idxs = _find_nearest_indices(ref_ds, point_lons, point_lats)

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

    os.makedirs(output_dir, exist_ok=True)

    for k in range(num_chunks):
        start_idx = k * chunk_size
        end_idx = min((k + 1) * chunk_size, total_points)
        chunk_indices = list(range(start_idx, end_idx))
        print(f"\nProcessing Chunk {k+1}/{num_chunks} "
              f"(Points {start_idx+1} to {end_idx})...")

        chunk_lat_idxs = lat_idxs[chunk_indices]
        chunk_lon_idxs = lon_idxs[chunk_indices]

        if (chunk_lat_idxs == -1).all():
            print("  Skipping chunk (all points outside GridMET grid).")
            continue

        # Build per-variable time-series matrices: shape (n_chunk_pts, n_days)
        chunk_data: Dict[str, np.ndarray] = {}

        for var_name in _GRIDMET_VARS:
            year_arrays = []
            sorted_years = sorted(downloaded[var_name].keys())

            for yr in sorted_years:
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
                    pt_vals = _gridmet_extract_requested(ds, var_key, selected, chunk_lat_idxs, chunk_lon_idxs)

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

            out_f = os.path.join(output_dir, f"{pid}.WTH")
            if os.path.exists(out_f) or chunk_lat_idxs[ci] == -1:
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
