# File: weather_nasapower_chirps.py
# ---------------------------------------------------------------------------
# HYBRID weather source: NASA POWER (all variables) + CHIRPS (rainfall).
#
# WHY: NASA POWER is global and provides every variable DSSAT needs, but its
# precipitation is coarse (~0.5°, ~50 km). Rainfall is the single most
# spatially variable and yield-critical input for rainfed crops. CHIRPS
# (Climate Hazards Group InfraRed Precipitation with Station data) is daily,
# ~0.05° (~5.5 km), 1981–present, and station-blended — markedly better for
# precipitation, especially in the tropics / semi-arid regions (Africa, India).
#
# This module fetches NASA POWER per point (TMAX/TMIN/SRAD/RH/dewpoint/wind),
# then REPLACES the RAIN column with CHIRPS values sampled from the gridded
# CHIRPS daily netCDF. Where CHIRPS has no coverage (|lat| > 50°) or a no-data
# cell, it falls back to the NASA POWER rainfall, so the result is still global.
#
# CHIRPS data:  https://www.chc.ucsb.edu/data/chirps
# CHIRPS netCDF: https://data.chc.ucsb.edu/products/CHIRPS/v2.0/global_daily/netcdf/
# License: CHIRPS is public domain (U.S. Government work); cite Funk et al. 2015,
#          Sci. Data 2:150066. NASA POWER is freely available; cite per their docs.
#
# Mirrors process_weather_nasapower() but takes an extra `chirps_cache_dir`
# kwarg (like GridMET's cache dir), so the pipeline wires it the same way.
# ---------------------------------------------------------------------------

from .weather_format import format_wth_value, wind_run

import os
import time
import logging
from datetime import date, timedelta
from concurrent.futures import ThreadPoolExecutor as ProcessPoolExecutor, as_completed
from typing import Union

import numpy as np
import pandas as pd

# Reuse NASA POWER fetch + climatology helpers (single source of truth).
from .weather_nasapower import _fetch_nasa_power, _calc_tav, _calc_amp
from .provider_retry import provider_retry

logger = logging.getLogger(__name__)

# CHIRPS spatial resolution: "p25" (~0.25°, ~28 km, default/light download) or
# "p05" (~0.05°, ~5.5 km, much larger download). Overridable from the
# pipeline before calling the entry point.
CHIRPS_RESOLUTION: str = "p25"

# CHIRPS covers 50°S–50°N only; outside this band fall back to NASA POWER rain.
_CHIRPS_LAT_LIMIT = 50.0
_CHIRPS_NODATA = -9999.0
_CHIRPS_NC_URL = (
    "https://data.chc.ucsb.edu/products/CHIRPS/v2.0/global_daily/netcdf/"
    "{res}/chirps-v2.0.{year}.days_{res}.nc"
)
_CHIRPS_NC_URL_FALLBACK = (
    "https://data.chc.ucsb.edu/products/CHIRPS-2.0/global_daily/netcdf/"
    "{res}/chirps-v2.0.{year}.days_{res}.nc"
)


# ---------------------------------------------------------------------------
# CHIRPS download + extraction
# ---------------------------------------------------------------------------

def _download_chirps_year(year: int, res: str, cache_dir: str,
                          timeout: int = 7200) -> Union[str, None]:
    """Download one CHIRPS yearly netCDF to *cache_dir* (skip if present).

    Returns the local path, or None on failure.
    """
    import requests
    fname = f"chirps-v2.0.{year}.days_{res}.nc"
    dest = os.path.join(cache_dir, fname)
    if os.path.exists(dest) and _validate_chirps_nc(dest):
        return dest
    if os.path.exists(dest):
        print(f"  Removing corrupt cached CHIRPS file: {fname}")
        try:
            os.remove(dest)
        except OSError:
            pass
    candidate_urls = [
        _CHIRPS_NC_URL.format(res=res, year=year),
        _CHIRPS_NC_URL_FALLBACK.format(res=res, year=year),
    ]
    seen = set()
    candidate_urls = [u for u in candidate_urls if not (u in seen or seen.add(u))]

    print(f"  Downloading CHIRPS {year} ({res})... (large file; cached after first run)")
    last_exc = None
    for url in candidate_urls:
        def _fetch():
            tmp = dest + ".part"
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            with requests.get(url, stream=True, timeout=timeout) as r:
                r.raise_for_status()
                with open(tmp, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        if chunk:
                            fh.write(chunk)
            if not _validate_chirps_nc(tmp):
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                raise RuntimeError("downloaded file failed NetCDF validation")
            os.replace(tmp, dest)
            return dest

        try:
            return provider_retry(_fetch, attempts=3, delay_seconds=2)
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            tmp = dest + ".part"
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            continue

    print(f"  CHIRPS {year} download failed: {last_exc}")
    return None


def _validate_chirps_nc(path: str) -> bool:
    """Return True only if a CHIRPS NetCDF opens and has readable precip data."""
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return False
    try:
        import xarray as xr
        with xr.open_dataset(path) as ds:
            var = "precip" if "precip" in ds else (list(ds.data_vars)[0] if ds.data_vars else None)
            if var is None or "time" not in ds[var].dims:
                return False
            if ds.sizes.get("time", 0) < 1:
                return False
            sample = ds[var].isel(time=0).load()
            if sample.size == 0:
                return False
        return True
    except Exception as exc:  # noqa: BLE001
        print(f"  Invalid/corrupt CHIRPS NetCDF {os.path.basename(path)}: {exc}")
        return False


def _extract_chirps_rain(nc_paths: list, ids: list, lats: np.ndarray,
                         lons: np.ndarray) -> dict:
    """Vectorised per-point CHIRPS rainfall extraction from yearly netCDFs.

    Returns {point_id: pandas.Series indexed by DATE-code 'YYYYDOY' → rain mm}.
    Points outside CHIRPS coverage / over no-data cells get NaN for those days
    (the caller falls back to NASA POWER there).
    """
    import xarray as xr

    # Build per-point empty series; fill from each yearly file.
    out = {pid: {} for pid in ids}
    pts_lat = xr.DataArray(lats, dims="points")
    pts_lon = xr.DataArray(lons, dims="points")

    for path in nc_paths:
        with xr.open_dataset(path) as ds:
            # CHIRPS uses 'precip' with coords latitude/longitude/time.
            var = "precip" if "precip" in ds else list(ds.data_vars)[0]
            latname = "latitude" if "latitude" in ds.coords else "lat"
            lonname = "longitude" if "longitude" in ds.coords else "lon"

            sel = ds[var].sel(
                {latname: pts_lat, lonname: pts_lon}, method="nearest"
            )  # dims: (time, points)
            vals = sel.values  # (ntime, npoints)
            times = pd.to_datetime(ds["time"].values)
            date_codes = [f"{t.year}{t.day_of_year:03d}" for t in times]

            vals = np.where(vals <= _CHIRPS_NODATA, np.nan, vals)
            date_codes = np.asarray(date_codes)
            # Vectorised: keep only non-NaN days per point (one pass per point,
            # no inner per-day Python loop).
            for j, pid in enumerate(ids):
                col = vals[:, j]
                good = ~np.isnan(col)
                if good.any():
                    out[pid].update(zip(date_codes[good].tolist(),
                                        col[good].astype(float).tolist()))

    return {pid: pd.Series(d, dtype="float64") for pid, d in out.items()}


# ---------------------------------------------------------------------------
# Per-point worker (NASA POWER fetch + CHIRPS rain merge + .WTH write)
# ---------------------------------------------------------------------------

def _process_single_point(args: dict) -> None:
    lat = args["latitude"]
    lon = args["longitude"]
    pid = args["point_id"]
    output_dir = args["output_dir"]
    start_date = args["start_date"]
    end_date = args["end_date"]
    log_file = args["log_file"]
    chirps_rain = args["chirps_rain"]   # dict DATE→mm (may be empty)
    res = args.get("chirps_resolution", CHIRPS_RESOLUTION)

    out_path = os.path.join(output_dir, f"{pid}.WTH")
    from .weather_gridded_common import (trim_latency_days, validate_daily_forcing,
                                         weather_file_current)
    if weather_file_current(out_path, start_date, end_date):
        return

    try:
        df = _hybrid_cached_power(output_dir, pid, lat, lon, start_date, end_date)
        cached_wind = df is not None
        if df is None:
            df = _fetch_nasa_power(lat, lon, start_date, end_date)
        if df.empty:
            raise ValueError("No data returned from NASA POWER.")

        df = df.rename(columns={
            "ALLSKY_SFC_SW_DWN": "SRAD", "T2M_MAX": "TMAX", "T2M_MIN": "TMIN",
            "PRECTOTCORR": "RAIN", "T2MDEW": "TDEW", "RH2M": "RH2M",
            "WS2M": "WIND",
        })

        # --- Merge CHIRPS rainfall over NASA POWER rain ---
        n_chirps = 0
        if abs(lat) <= _CHIRPS_LAT_LIMIT and chirps_rain:
            cseries = pd.Series(chirps_rain, dtype="float64")
            mapped = df["DATE"].map(cseries)
            use = mapped.notna()
            df.loc[use, "RAIN"] = mapped[use].values
            n_chirps = int(use.sum())
        rain_source = (f"CHIRPS({res}) where available, "
                       f"{n_chirps} days; NASA-POWER otherwise"
                       if n_chirps else "NASA-POWER (CHIRPS unavailable here)")

        df, last_date = trim_latency_days(df, end_date)
        validate_daily_forcing(df, pd.to_datetime(start_date), last_date, allow_temperature_inversion=True)
        tav = _calc_tav(df)
        amp = _calc_amp(df)

        header = (
            f"$WEATHER DATA: NASA-POWER + CHIRPS rain (Point ID: {pid}) "
            f"[{rain_source}]\n"
            f"@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT\n"
            f"  NAPC {lat:8.4f} {lon:9.4f}   -99 {tav:5.1f} {amp:5.1f}   2.0   2.0\n"
            f"@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
        )

        # DSSAT WIND is wind run (km/day); provider winds are m/s.
        lines = []
        for _, row in df.iterrows():
            line = (
                f"{row['DATE']:>7s}"
                f"{format_wth_value(row['SRAD'], 1)}{format_wth_value(row['TMAX'], 1)}{format_wth_value(row['TMIN'], 1)}"
                f"{format_wth_value(row['RAIN'], 1)}{format_wth_value(row['TDEW'], 1)}{format_wth_value(row['RH2M'], 1)}"
                f"{format_wth_value(row['WIND'] if cached_wind else wind_run(row['WIND']), 1)}"
            )
            line = line.replace(" -99.0", "   -99")
            lines.append(line)

        from .weather_gridded_common import atomic_write_weather
        atomic_write_weather(out_path, header + "\n" + "\n".join(lines) + "\n")

    except Exception as exc:  # noqa: BLE001
        msg = (f"\n--- ERROR ---\nFailed: Point ID {pid} | "
               f"Lat {lat:.3f}, Lon {lon:.3f}\nError: {exc}\n")
        print(msg)
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(msg)


# ---------------------------------------------------------------------------
# Public entry point (mirrors process_weather_nasapower + chirps_cache_dir)
# ---------------------------------------------------------------------------

def process_weather_nasapower_chirps(
    shapefile,           # GeoDataFrame
    start_year: int,
    end_year: int,
    output_dir: str,
    id_col: str,
    lat_col: str,
    lon_col: str,
    n_cores: int,
    log_file: str,
    chirps_cache_dir: str,
    timeout=None,
    chunk_size: int = 128,
) -> None:
    """Download NASA POWER + CHIRPS and write hybrid DSSAT .WTH files.

    NASA POWER supplies all variables; CHIRPS replaces rainfall within its
    50°S–50°N coverage (NASA POWER rain is kept elsewhere). Requires xarray +
    netCDF4. The CHIRPS yearly netCDF is downloaded once into *chirps_cache_dir*
    and reused across points/runs.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_nasapower_chirps")
    today = date.today()
    current_year = today.year
    start_date = f"{start_year}0101"
    if end_year == current_year:
        safe_end = today - timedelta(days=2)
        end_date = safe_end.strftime("%Y%m%d")
        print(f"End year is current year. Fetching up to: {safe_end.isoformat()}")
    else:
        end_date = f"{end_year}1231"

    res = CHIRPS_RESOLUTION
    print(f"--- Starting NASA-POWER + CHIRPS({res}) Hybrid (Years: {start_year}–{end_year}) ---")
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(chirps_cache_dir, exist_ok=True)

    ids = [str(r[id_col]) for _, r in shapefile.iterrows()]
    if hasattr(shapefile, "geometry") and shapefile.geometry.notna().any():
        try:
            g = shapefile.to_crs("EPSG:4326")
            lons = g.geometry.x.values.astype(float)
            lats = g.geometry.y.values.astype(float)
        except Exception:
            lats = np.array([float(r[lat_col]) for _, r in shapefile.iterrows()])
            lons = np.array([float(r[lon_col]) for _, r in shapefile.iterrows()])
    else:
        lats = np.array([float(r[lat_col]) for _, r in shapefile.iterrows()])
        lons = np.array([float(r[lon_col]) for _, r in shapefile.iterrows()])

    if isinstance(chunk_size, bool) or not isinstance(chunk_size, int) or chunk_size < 1:
        raise ValueError("chunk_size must be a positive integer")
    from .weather_gridded_common import weather_file_current
    pending = [i for i, pid in enumerate(ids)
               if not weather_file_current(os.path.join(output_dir, f"{pid}.WTH"), start_date, end_date)]
    nc_paths = []
    if any(abs(lats[i]) <= _CHIRPS_LAT_LIMIT for i in pending):
        for yr in range(start_year, end_year + 1):
            p = _download_chirps_year(yr, res, chirps_cache_dir, **({"timeout": timeout} if timeout is not None else {}))
            if p:
                nc_paths.append(p)
    for offset in range(0, len(pending), chunk_size):
        batch = pending[offset:offset + chunk_size]
        in_band = [i for i in batch if abs(lats[i]) <= _CHIRPS_LAT_LIMIT]
        chirps_by_point = {}
        if nc_paths and in_band:
            try:
                extracted = _extract_chirps_rain(nc_paths, [ids[i] for i in in_band], lats[in_band], lons[in_band])
                chirps_by_point = {pid: series.to_dict() for pid, series in extracted.items()}
            except Exception as exc:
                print(f"CHIRPS extraction failed ({exc}); using NASA-POWER rain only.")
        tasks = [dict(latitude=float(lats[i]), longitude=float(lons[i]), point_id=ids[i],
                      output_dir=output_dir, start_date=start_date, end_date=end_date,
                      log_file=log_file, chirps_rain=chirps_by_point.get(ids[i], {}),
                      chirps_resolution=res) for i in batch]
        from .provider_retry import bounded_map
        for _ in bounded_map(_process_single_point, tasks, n_cores):
            pass

    print(f"\nNASA-POWER + CHIRPS processing complete. Check '{output_dir}'.\n")


def _hybrid_cached_power(output_dir, pid, lat, lon, start, end):
    """Read only a matching grid/sampling cache; keep DSSAT wind in km/day."""
    from pathlib import Path
    from .weather_repair import _parse_wth
    from .weather_gridded_common import validate_daily_forcing
    folder = Path(output_dir)
    if "NASA_POWER_CHIRPS" not in folder.name:
        return None
    path = folder.parent / folder.name.replace("NASA_POWER_CHIRPS", "NASA_POWER", 1) / f"{pid}.WTH"
    if not path.is_file():
        return None
    try:
        lines, _, _, df, status = _parse_wth(path)
        if status != "ok" or "NASA-POWER" not in lines[0] or "CHIRPS" in lines[0]:
            return None
        header = next(i for i, line in enumerate(lines) if line.split()[:2] == ["@", "INSI"])
        meta = lines[header + 1].split()
        if len(meta) != 8:
            return None
        values = np.array([float(meta[i]) for i in (1, 2, 6, 7)])
        if (not np.isfinite(values).all() or abs(values[0] - lat) > .000051
                or abs(values[1] - lon) > .000051 or any(values[2:] != 2)):
            return None
        expected = pd.date_range(pd.to_datetime(start), pd.to_datetime(end)).strftime("%Y%j")
        if df.DATE.duplicated().any() or not expected.isin(df.DATE).all():
            return None
        df = df.set_index("DATE").loc[expected].reset_index(names="DATE")
        columns = ["SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"]
        if (not np.isfinite(df[columns].to_numpy()).all() or (df.WIND < 0).any()
                or ((df.RH2M < 0) | (df.RH2M > 100)).any()):
            return None
        validate_daily_forcing(df, pd.to_datetime(start), pd.to_datetime(end), allow_temperature_inversion=True)
        dates = pd.to_datetime(df.DATE, format="%Y%j")
        df["YEAR"], df["MM"] = dates.dt.year, dates.dt.month
        return df
    except (ValueError, OSError, StopIteration, IndexError, KeyError):
        return None
