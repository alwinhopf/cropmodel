from .weather_format import tav_amp_from_frame
from .weather_format import format_wth_station, format_wth_value, wind_run

from .provider_retry import (ProviderConnectivityError, provider_transient, bounded_map,
                             provider_retry, shared_fetch)
# File: weather_nasapower.py
# Python port of weather_nasapower.R
#
# Fetches NASA POWER daily data for each grid point and writes
# DSSAT-formatted .WTH files.  Covers the globe; available from ~1981 onward.
#
# API docs: https://power.larc.nasa.gov/docs/services/api/temporal/daily/

import math
import os
import time
import logging
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd
import requests

logger = logging.getLogger(__name__)

# NASA POWER parameters required for DSSAT
_NASA_PARAMS = [
    "T2M_MAX",            # Max air temperature at 2 m  (°C)
    "T2M_MIN",            # Min air temperature at 2 m  (°C)
    "ALLSKY_SFC_SW_DWN",  # Solar radiation (MJ/m²/day)
    "PRECTOTCORR",        # Precipitation (mm/day)
    "T2MDEW",             # Dew-point temperature (°C)
    "RH2M",               # Relative humidity at 2 m (%)
    "WS2M",               # Wind speed at 2 m (m/s)
]


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _calc_tav(df) -> float:
    """Annual mean temperature (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[0]


def _calc_amp(df) -> float:
    """Annual temperature amplitude (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[1]


def _fetch_nasa_power(lat: float, lon: float, start: str, end: str,
                      retries: int = 5, backoff: float = 5.0) -> pd.DataFrame:
    """
    Fetch NASA POWER daily data for a single point.
    start / end: "YYYYMMDD" strings.
    Returns a DataFrame with columns matching _NASA_PARAMS plus YEAR, MM, DOY.
    """
    url = "https://power.larc.nasa.gov/api/temporal/daily/point"
    params = {
        "parameters": ",".join(_NASA_PARAMS),
        "community": "AG",
        "longitude": lon,
        "latitude": lat,
        "start": start,
        "end": end,
        "format": "JSON",
    }
    def operation():
        r = requests.get(url, params=params, timeout=180)
        r.raise_for_status()
        data = r.json()
        param_dict = data["properties"]["parameter"]
        # param_dict[param][YYYYMMDD] = value
        records = {}
        for param, daily in param_dict.items():
            records[param] = daily
        df = pd.DataFrame(records)
        df.index = pd.to_datetime(df.index, format="%Y%m%d")
        df["YEAR"] = df.index.year
        df["MM"] = df.index.month
        df["DOY"] = df.index.day_of_year
        df["DATE"] = df["YEAR"].astype(str) + df["DOY"].astype(str).str.zfill(3)
        df = df.reset_index(drop=True)
        # Replace NASA's documented sentinel and occasional JSON nulls with
        # DSSAT's numeric missing marker. Literal NaN/Inf tokens corrupt the
        # fixed-width WTH row and cannot be repaired reliably downstream.
        for column in _NASA_PARAMS:
            values = pd.to_numeric(df[column], errors="coerce")
            values = values.replace([-999, -9999], np.nan)
            df[column] = values.where(np.isfinite(values), -99.0)
        return df
    return provider_retry(operation, attempts=retries, delay_seconds=backoff, sleep=time.sleep)


def cell_index(value: float, width: float, edge: float):
    """Index of the grid cell holding *value*; None within 0.0005 degrees of a cell edge."""
    position = (value - edge) / width
    index = math.floor(position)
    return None if min(position - index, index + 1 - position) * width < 5e-4 else index


def power_cell(lat: float, lon: float) -> tuple:
    """Key shared by points that receive identical NASA POWER data.

    POWER serves the value of the grid cell holding the point: 0.5 x 0.625 degrees for
    meteorology (centred on multiples) and 1 x 1 degree for solar radiation. A point
    within 0.0005 degrees of a cell edge keeps its own key, so the server alone decides
    which side it belongs to.
    """
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return (lat, lon)
    key = (cell_index(lat, .5, .25), cell_index(lon, .625, .3125),
           cell_index(lat, 1, 0), cell_index(lon, 1, 0))
    return (lat, lon) if None in key else key


def shared_power_cells(fetch):
    """Wrap *fetch* so that points in the same POWER cell share one download."""
    return shared_fetch(fetch, lambda lat, lon, start, end: (power_cell(lat, lon), start, end))


def _process_single_point(args: dict) -> None:
    """Write one point's file; points in one POWER cell share ``args["fetch"]``."""
    lat = args["latitude"]
    lon = args["longitude"]
    pid = args["point_id"]
    output_dir = args["output_dir"]
    start_date = args["start_date"]
    end_date = args["end_date"]
    log_file = args["log_file"]

    out_path = os.path.join(output_dir, f"{pid}.WTH")
    from .weather_gridded_common import (trim_latency_days, validate_daily_forcing,
                                         weather_file_current)
    if weather_file_current(out_path, start_date, end_date):
        return

    try:
        df = args.get("fetch", _fetch_nasa_power)(lat, lon, start_date, end_date)

        if df.empty:
            raise ValueError("No data returned from NASA POWER.")

        # Rename parameter columns to DSSAT convention
        rename = {
            "ALLSKY_SFC_SW_DWN": "SRAD",
            "T2M_MAX": "TMAX",
            "T2M_MIN": "TMIN",
            "PRECTOTCORR": "RAIN",
            "T2MDEW": "TDEW",
            "RH2M": "RH2M",
            "WS2M": "WIND",
        }
        df = df.rename(columns=rename)

        df, last_date = trim_latency_days(df, end_date)
        validate_daily_forcing(df, pd.to_datetime(start_date), last_date, allow_temperature_inversion=True)
        tav = _calc_tav(df)
        amp = _calc_amp(df)

        # --- Write WTH file ---
        header = (
            f"$WEATHER DATA: NASA-POWER (Point ID: {pid})\n"
            f"{format_wth_station('NASA', lat, lon, None, tav, amp, 2.0, 2.0)}\n"
            f"@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
        )

        # DSSAT WIND is wind run (km/day); provider winds are m/s.
        lines = []
        for _, row in df.iterrows():
            line = (
                f"{row['DATE']:>7s}"
                f"{format_wth_value(row['SRAD'], 1)}"
                f"{format_wth_value(row['TMAX'], 1)}"
                f"{format_wth_value(row['TMIN'], 1)}"
                f"{format_wth_value(row['RAIN'], 1)}"
                f"{format_wth_value(row['TDEW'], 1)}"
                f"{format_wth_value(row['RH2M'], 1)}"
                f"{format_wth_value(wind_run(row['WIND']), 1)}"
            )
            line = line.replace(" -99.0", "   -99")
            lines.append(line)

        from .weather_gridded_common import atomic_write_weather
        atomic_write_weather(out_path, header + "\n" + "\n".join(lines) + "\n")

    except Exception as exc:
        if isinstance(exc, ProviderConnectivityError):
            raise
        msg = (
            f"\n--- ERROR ---\n"
            f"Failed: Point ID {pid} | Lat {lat:.3f}, Lon {lon:.3f}\n"
            f"Error: {exc}\n"
        )
        print(msg)
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(msg)


# ---------------------------------------------------------------------------
# Public entry point (mirrors R function signature exactly)
# ---------------------------------------------------------------------------

def process_weather_nasapower(
    shapefile,           # GeoDataFrame
    start_year: int,
    end_year: int,
    output_dir: str,
    id_col: str,
    lat_col: str,
    lon_col: str,
    n_cores: int,
    log_file: str,
) -> None:
    """
    Download NASA POWER weather data for every point in *shapefile* and write
    DSSAT .WTH files to *output_dir*.  Mirrors the R ``process_weather_nasapower``
    function, including the current-year partial-data handling.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_nasapower")
    from .weather_gridded_common import published_period
    # NASA POWER data typically lags by a day or two.
    start_date, end_date = (day.strftime("%Y%m%d")
                            for day in published_period(start_year, end_year, 2))

    print(f"--- Starting NASA-POWER Download (Years: {start_year}–{end_year}) ---")
    print(f"Registered {n_cores} cores for parallel NASA-POWER download.")

    os.makedirs(output_dir, exist_ok=True)

    fetch = shared_power_cells(_fetch_nasa_power)
    tasks = []
    for _, row in shapefile.iterrows():
        tasks.append(
            dict(
                latitude=float(row[lat_col]),
                longitude=float(row[lon_col]),
                point_id=str(row[id_col]),
                output_dir=output_dir,
                start_date=start_date,
                end_date=end_date,
                log_file=log_file,
                fetch=fetch,
            )
        )
    tasks.sort(key=lambda task: power_cell(task["latitude"], task["longitude"]))

    for _ in bounded_map(_process_single_point, tasks, max(1, n_cores)):
        pass

    print(f"\nNASA-POWER processing complete. Check the '{output_dir}' directory.\n")
