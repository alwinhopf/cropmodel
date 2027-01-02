from __future__ import annotations  # `X | None` annotations on Python 3.9 (requires-python >=3.9)

from .weather_format import tav_amp_from_frame
from .weather_format import format_wth_station, format_wth_value, wind_run

from .provider_retry import ProviderConnectivityError, provider_transient, bounded_map
# File: weather_daymet.py
# Python port of weather_daymet.R
#
# Fetches Daymet single-pixel data for each grid point and writes
# DSSAT-formatted .WTH files.  Daymet covers North America only and
# does NOT provide data for the current calendar year.
#
# API docs: https://daymet.ornl.gov/single-pixel/

import os
import io
import math
import logging
import time
from datetime import date, datetime, timedelta
from concurrent.futures import ProcessPoolExecutor, as_completed

import numpy as np
import pandas as pd
import requests

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _calc_tav(df: pd.DataFrame) -> float:
    """Annual mean temperature (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df, year="year", month="month", tavg="t_avg")[0]


def _calc_amp(df: pd.DataFrame) -> float:
    """Annual temperature amplitude (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df, year="year", month="month", tavg="t_avg")[1]


def _daymet_parse_csv(text: str) -> pd.DataFrame:
    lines = text.splitlines()
    header_idx = next(i for i, ln in enumerate(lines) if ln.strip().lower().startswith("year,"))
    df = pd.read_csv(io.StringIO("\n".join(lines[header_idx:])))
    df.columns = [c.strip().split(" ")[0] for c in df.columns]
    return df


def _daymet_api_url(lat: float, lon: float, start_year: int, end_year: int,
                    vars_param: str = "dayl,prcp,srad,tmax,tmin,vp") -> str:
    return (
        "https://daymet.ornl.gov/single-pixel/api/data"
        f"?lat={lat}&lon={lon}"
        f"&vars={vars_param}"
        f"&start={start_year}-01-01&end={end_year}-12-31"
    )


def _download_daymet_no_srad(lat: float, lon: float, year: int, timeout: int = 120) -> pd.DataFrame | None:
    url = _daymet_api_url(lat, lon, year, year, vars_param="dayl,prcp,tmax,tmin,vp")
    try:
        r = requests.get(url, timeout=timeout)
        if r.status_code == 200:
            df = _daymet_parse_csv(r.text)
            if not df.empty:
                df["srad"] = np.nan
                return df
    except Exception:
        return None
    return None


def _download_daymet(lat: float, lon: float, start_year: int, end_year: int,
                     retries: int = 3, backoff: float = 5.0) -> pd.DataFrame:
    """
    Download Daymet data for a single point.
    Returns a DataFrame with columns:
      year, yday, dayl, prcp, srad, tmax, tmin, vp
    """
    url = _daymet_api_url(lat, lon, start_year, end_year)
    for attempt in range(retries):
        splitting = False
        try:
            r = requests.get(url, timeout=120)
            body_lower = r.text.lower()
            if ("outside" in body_lower and "coverage" in body_lower) or "tile was not found" in body_lower:
                raise ValueError("Requested point is outside Daymet spatial coverage")
            if r.status_code >= 500 and start_year < end_year:
                splitting = True
                logger.warning("Daymet HTTP %s for %s-%s; retrying individual years at the same coordinates", r.status_code, start_year, end_year)
                frames = []
                for year in range(start_year, end_year + 1):
                    try:
                        frames.append(_download_daymet(lat, lon, year, year, retries, backoff))
                    except ProviderConnectivityError:
                        raise
                    except Exception:
                        # ORNL Tile 11392 returns HTTP 500 on 2025 srad while returning 200 without srad.
                        if frames or year >= 2025:
                            fb = _download_daymet_no_srad(lat, lon, year)
                            if fb is not None:
                                logger.warning("Daymet year %s lacked srad; downloaded without srad at (%s, %s) for Bristow-Campbell estimation", year, lat, lon)
                                frames.append(fb)
                                continue
                        raise
                return pd.concat(frames, ignore_index=True)
            r.raise_for_status()
            return _daymet_parse_csv(r.text)
        except Exception as exc:
            if splitting or "outside Daymet spatial coverage" in str(exc):
                raise
            if attempt < retries - 1:
                time.sleep(backoff * (attempt + 1))
            else:
                # Only for the server's own failure: an outage must not replace
                # Daymet radiation with an estimate.
                if start_year == end_year and start_year >= 2025 and not provider_transient(exc):
                    fb = _download_daymet_no_srad(lat, lon, start_year)
                    if fb is not None:
                        logger.warning("Daymet single-year %s failed; downloaded without srad at (%s, %s) for Bristow-Campbell estimation", start_year, lat, lon)
                        return fb
                if provider_transient(exc):
                    raise ProviderConnectivityError(f"Daymet {start_year}-{end_year} at {lat},{lon}: {exc}") from exc
                raise RuntimeError(f"Daymet {start_year}-{end_year} at {lat},{lon} download failed: {exc}") from exc


def _is_leap(year: int) -> bool:
    return (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)


def _process_single_point(args: dict) -> None:
    """
    Worker function (run in a subprocess).
    args keys: latitude, longitude, point_id, output_dir, start_year, end_year, log_file
    """
    lat = args["latitude"]
    lon = args["longitude"]
    pid = args["point_id"]
    output_dir = args["output_dir"]
    start_year = args["start_year"]
    end_year = args["end_year"]
    log_file = args["log_file"]

    out_path = os.path.join(output_dir, f"{pid}.WTH")
    from .weather_gridded_common import weather_file_current
    if weather_file_current(out_path, f"{start_year}-01-01", f"{end_year}-12-31"):
        return dict(point_id=pid, status="success", reason="")

    try:
        raw = _download_daymet(lat, lon, start_year, end_year)
        # Daymet is published by year. For a year it does not have yet, the server
        # returns its whole record instead.
        newest = int(raw["year"].max())
        if newest < end_year and end_year >= date.today().year - 1:
            if newest < start_year:
                raise ValueError(f"Daymet has not published {start_year} yet")
            print(f"NOTICE: Daymet is published up to {newest}; the file for point {pid} ends there.")
            end_year = newest
        raw = raw[raw["year"].between(start_year, end_year)].reset_index(drop=True)

        # Rename to standard names
        col_map = {
            "dayl": "dayl",
            "prcp": "prcp",
            "srad": "srad",
            "tmax": "tmax",
            "tmin": "tmin",
            "vp":   "vp",
        }
        raw = raw.rename(columns={k: v for k, v in col_map.items() if k in raw.columns})

        # Mean temperature & month for TAV/AMP
        raw["t_avg"] = (raw["tmax"] + raw["tmin"]) / 2.0
        raw["month"] = pd.to_datetime(
            raw["year"].astype(str) + raw["yday"].astype(str).str.zfill(3),
            format="%Y%j"
        ).dt.month

        tav = _calc_tav(raw)
        amp = _calc_amp(raw)

        # Solar radiation: srad (W/m²) × dayl (s/day) / 1e6  → MJ/m²/day
        if "srad" not in raw.columns:
            raw["srad"] = np.nan
        raw["srad_mj"] = (raw["srad"] * raw["dayl"]) / 1_000_000.0

        # Dewpoint from vapour pressure (Pa); same Magnus constants as es_Pa below,
        # so RH is 100 % exactly when TDEW equals the mean temperature.
        vp_Pa = raw["vp"]
        raw["tdew"] = (243.5 * np.log(vp_Pa / 611.2)) / (17.67 - np.log(vp_Pa / 611.2))

        # Relative humidity
        es_Pa = 611.2 * np.exp((17.67 * raw["t_avg"]) / (raw["t_avg"] + 243.5))
        raw["rh2m"] = np.clip(100.0 * (vp_Pa / es_Pa), 0, 100)

        raw["wind"] = -99.0
        raw["DATE"] = raw["year"].astype(str) + raw["yday"].astype(str).str.zfill(3)

        # Daymet uses a 365-day year; duplicate DOY 365 as DOY 366 for leap years
        leap_years = [y for y in range(start_year, end_year + 1) if _is_leap(y)]
        extra_rows = []
        for yr in leap_years:
            mask = (raw["year"] == yr) & (raw["yday"] == 365)
            if mask.any():
                row = raw[mask].copy()
                row["yday"] = 366
                row["DATE"] = f"{yr}366"
                extra_rows.append(row)
        if extra_rows:
            raw = pd.concat([raw] + extra_rows, ignore_index=True)

        raw = raw.sort_values(["year", "yday"]).reset_index(drop=True)

        missing_srad = raw["srad_mj"].isna()
        if missing_srad.any():
            from .weather_solar import estimate_srad_bristow_campbell
            est_srad = estimate_srad_bristow_campbell(
                raw["DATE"], raw["tmax"].to_numpy(), raw["tmin"].to_numpy(), lat
            )
            raw.loc[missing_srad, "srad_mj"] = est_srad[missing_srad.to_numpy()]

        from .weather_gridded_common import validate_daily_forcing
        check = raw.rename(columns={"tmax": "TMAX", "tmin": "TMIN", "prcp": "RAIN", "srad_mj": "SRAD"})
        validate_daily_forcing(
            check,
            f"{start_year}-01-01",
            f"{end_year}-12-31",
            allow_temperature_inversion=True,
        )
        # --- Write WTH file ---
        # Match header boundaries: LAT ends at column 15, LONG at column 25.
        header = (
            f"$WEATHER DATA: DayMet Data (Point ID: {pid})\n"
            f"{format_wth_station('DMET', lat, lon, None, tav, amp)}\n"
            f"@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
        )

        lines = []
        for _, row in raw.iterrows():
            line = (
                f"{row['DATE']:>7s}"
                f"{format_wth_value(row['srad_mj'], 1)}"
                f"{format_wth_value(row['tmax'], 1)}"
                f"{format_wth_value(row['tmin'], 1)}"
                f"{format_wth_value(row['prcp'], 1)}"
                f"{format_wth_value(row['tdew'], 1)}"
                f"{format_wth_value(row['rh2m'], 1)}"
                f"{format_wth_value(row['wind'], 1)}"
            )
            line = line.replace(" -99.0", "   -99")
            lines.append(line)

        from .weather_gridded_common import atomic_write_weather
        atomic_write_weather(out_path, header + "\n" + "\n".join(lines) + "\n")
        return dict(point_id=pid, status="success", reason="")

    except Exception as exc:
        msg = (
            f"\n--- ERROR ---\n"
            f"Failed: Point ID {pid} | Lat {lat:.3f}, Lon {lon:.3f}\n"
            f"Error: {exc}\n"
        )
        print(msg)
        with open(log_file, "a", encoding="utf-8") as lf:
            lf.write(msg)
        from .spatial_fallback import classify_provider_error
        status = "outside_coverage" if "outside" in str(exc).lower() and "coverage" in str(exc).lower() else classify_provider_error(exc)
        return dict(point_id=pid, status=status, reason=str(exc))


# ---------------------------------------------------------------------------
# Public entry point (mirrors R function signature exactly)
# ---------------------------------------------------------------------------

def process_weather_daymet(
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
    Download Daymet weather data for every point in *shapefile* and write
    DSSAT .WTH files to *output_dir*.  Mirrors the R ``process_weather_daymet``
    function, including the current-year guard and per-file resume logic.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_daymet")
    today = date.today()
    current_year = today.year
    if end_year >= current_year:
        print(
            f"WARNING: Daymet data not available for the current year ({current_year}). "
            f"Adjusting end year to {current_year - 1}."
        )
        end_year = current_year - 1

    print(f"--- Starting DAYMET Download (Years: {start_year}–{end_year}) ---")
    print(f"Registered {n_cores} cores for parallel Daymet download.")

    os.makedirs(output_dir, exist_ok=True)

    tasks = []
    for _, row in shapefile.iterrows():
        tasks.append(
            dict(
                latitude=float(row[lat_col]),
                longitude=float(row[lon_col]),
                point_id=str(row[id_col]),
                output_dir=output_dir,
                start_year=start_year,
                end_year=end_year,
                log_file=log_file,
            )
        )

    from .spatial_fallback import record_provider_outcome
    for outcome in bounded_map(_process_single_point, tasks, max(1, n_cores)):
        if outcome:
            record_provider_outcome(output_dir, **outcome)

    print(f"\nDaymet processing complete. Check the '{output_dir}' directory.\n")
