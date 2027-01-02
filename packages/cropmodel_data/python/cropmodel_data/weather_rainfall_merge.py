"""Helpers for replacing coarse weather-source rainfall with gridded rain."""

from __future__ import annotations

import os
from typing import Mapping

import numpy as np
import pandas as pd

from .provider_retry import ProviderConnectivityError, bounded_map


def merge_rainfall_into_weather(
    weather: pd.DataFrame,
    rainfall: Mapping[str, float] | pd.Series | None,
    date_col: str = "DATE",
    rain_col: str = "RAIN",
) -> int:
    """Replace *weather[rain_col]* where daily rainfall has matching DATE keys.

    Parameters
    ----------
    weather:
        Daily weather frame with DSSAT-style ``YYYYDOY`` date codes.
    rainfall:
        Mapping or Series keyed by ``YYYYDOY`` with rainfall in mm/day.
    date_col, rain_col:
        Column names in *weather*.

    Returns
    -------
    int
        Number of daily rows replaced. The input DataFrame is modified in place.
    """
    if rainfall is None:
        return 0
    series = pd.Series(rainfall, dtype="float64")
    if series.empty:
        return 0
    series.index = series.index.astype(str)
    mapped = weather[date_col].astype(str).map(series)
    use = mapped.notna()
    if use.any():
        weather[rain_col] = pd.to_numeric(weather[rain_col], errors="coerce").astype("float64")
        weather.loc[use, rain_col] = mapped[use].values
    return int(use.sum())


def replace_power_rain(shapefile, start_year, end_year, output_dir, id_col, lat_col,
                       lon_col, n_cores, log_file, nc_dir, tokens, aliases, name,
                       insi, fetch) -> None:
    """Write .WTH files from NASA POWER with all rain taken from local NetCDF files.

    A point without a complete rain series is logged and skipped; it never keeps POWER
    rain. Points in one POWER grid cell share a download. *fetch* is the POWER request.
    """
    from .provider_cache import prepare_provider_output
    from .spatial_fallback import record_provider_outcome
    from .weather_gridded_common import (extract_netcdf_series, find_nc_files,
                                         published_period, validate_daily_forcing, write_wth)
    from .weather_nasapower import power_cell, shared_power_cells
    from .weather_validation import is_wth_valid

    prepare_provider_output(output_dir, f"process_weather_{name.lower()}")
    pts = shapefile.to_crs("EPSG:4326") if hasattr(shapefile, "geometry") else shapefile
    ids = [str(value) for value in pts[id_col]]
    if hasattr(pts, "geometry"):
        lats, lons = pts.geometry.y.to_numpy(float), pts.geometry.x.to_numpy(float)
    else:
        lats, lons = pts[lat_col].to_numpy(float), pts[lon_col].to_numpy(float)
    paths = find_nc_files(nc_dir, tokens)
    if not paths:
        raise FileNotFoundError(f"{name} rainfall NetCDF not found in {nc_dir}")
    first_day, last_day = published_period(start_year, end_year, 2)
    start, end = first_day.strftime("%Y%m%d"), last_day.strftime("%Y%m%d")
    rain = extract_netcdf_series(paths, aliases, ids, lats, lons,
                                 first_day.year, last_day.year, "rain")
    days = pd.date_range(first_day, last_day).strftime("%Y%j")
    shared = shared_power_cells(fetch)
    print(f"--- Starting NASA-POWER + {name} Processing (Years: {start_year}-{end_year}) ---")

    def write_point(point):
        pid, lat, lon = point
        path = os.path.join(output_dir, f"{pid}.WTH")
        if is_wth_valid(path, start_date=first_day, end_date=last_day,
                        required_columns=("SRAD", "TMAX", "TMIN", "RAIN")):
            return
        try:
            series = pd.Series(rain.get(pid, {}), dtype="float64")
            if series.empty:
                record_provider_outcome(output_dir, pid, "no_data", f"No {name} rain at this point")
            values = series.reindex(days)
            if not np.isfinite(values).all() or (values < 0).any():
                raise ValueError(f"Incomplete or invalid {name} replacement rainfall")
            df = shared(lat, lon, start, end).rename(columns={
                "ALLSKY_SFC_SW_DWN": "SRAD", "T2M_MAX": "TMAX", "T2M_MIN": "TMIN",
                "PRECTOTCORR": "RAIN", "T2MDEW": "TDEW", "RH2M": "RH2M", "WS2M": "WIND",
            })
            df["RAIN"] = df["DATE"].map(values).to_numpy()
            validate_daily_forcing(df, pd.Timestamp(first_day), pd.Timestamp(last_day),
                                   allow_temperature_inversion=True)
            write_wth(df, pid, lat, lon, output_dir,
                      f"NASA-POWER + {name} rain (100% replacement)", insi,
                      allow_temperature_inversion=True)
        except ProviderConnectivityError:
            raise
        except Exception as exc:  # noqa: BLE001
            message = f"{name} hybrid point {pid} ({lat:.3f},{lon:.3f}): {exc}"
            print(message)
            with open(log_file, "a", encoding="utf-8") as log:
                log.write(message + "\n")

    points = sorted(zip(ids, lats.tolist(), lons.tolist()), key=lambda p: power_cell(p[1], p[2]))
    for _ in bounded_map(write_point, points, max(1, int(n_cores))):
        pass
    print(f"\nNASA-POWER + {name} processing complete. Check '{output_dir}'.\n")
