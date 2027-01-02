# File: weather_xavier.py
# Python port of weather_xavier.R
#
# Weather source: BR-DWGD (Xavier et al.) Brazilian Daily Weather Gridded Data
# -> DSSAT .WTH.
#
# WHY: BR-DWGD is the standard high-resolution (0.1°) daily gauge-interpolated
# weather product for BRAZIL, 1961-present. It already provides daily solar
# radiation in MJ/m^2/day (no estimation needed) plus Tmax/Tmin, precipitation,
# relative humidity and 2 m wind — exactly DSSAT's inputs.
#
# Variables (one NetCDF per variable; single data variable inside):
#   Tmax (°C)  Tmin (°C)  pr (mm)  Rs (MJ/m^2/day)  RH (%)  u2 (m/s @2m)  ETo (mm)
#
# ACCESS (open, NO key): download the NetCDF files (per variable, partitioned in
# ~20-year blocks) from the BR-DWGD site and point *xavier_nc_dir* at the folder:
#   https://sites.google.com/site/alexandrecandidoxavierufes/brazilian-daily-weather-gridded-data
# (also mirrored as a Google Earth Engine ImageCollection). Coverage: Brazil.
#
# The NetCDF extraction (_extract_points) and .WTH writer (_write_wth) are
# isolated from any download so they are unit-testable with synthetic data.

from .weather_format import tav_amp_from_frame
from .weather_format import format_wth_station, format_wth_value, wind_run

import glob
import os
from datetime import date

import numpy as np
import pandas as pd

# DSSAT var -> (E-OBS-style filename token / variable name in the Xavier files).
_XAVIER_VARS = {
    "TMAX": "Tmax",
    "TMIN": "Tmin",
    "RAIN": "pr",
    "SRAD": "Rs",      # already MJ/m^2/day — no conversion
    "RH2M": "RH",
    "WIND": "u2",      # 2 m wind
}


def _calc_tav(df) -> float:
    """Annual mean temperature (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[0]


def _calc_amp(df) -> float:
    """Annual temperature amplitude (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[1]


def _tdew_from_rh(tmean_c, rh_pct):
    """Dew-point (°C) from mean temperature + relative humidity (Magnus)."""
    from .weather_gridded_common import tdew_from_rh
    return tdew_from_rh(tmean_c, rh_pct)


def _find_var_files(nc_dir, token):
    """All Xavier NetCDFs for a variable token (filenames may be year-partitioned)."""
    from .weather_gridded_common import find_nc_files
    return find_nc_files(nc_dir, [token])


def _extract_points(paths, dssat_var, ids, lats, lons, year_start, year_end):
    """Per-point daily series ({pid: {YYYYDOY: value}}) across one variable's files."""
    from .weather_gridded_common import extract_netcdf_series
    kinds = {"TMAX": "temp", "TMIN": "temp", "RAIN": "rain", "SRAD": "srad", "RH2M": "rh", "WIND": "wind"}
    return extract_netcdf_series(paths, [_XAVIER_VARS[dssat_var]], ids, lats, lons,
                                 year_start, year_end, kinds[dssat_var], wind_height_m=2)


def _write_wth(df, pid, lat, lon, output_dir, allow_temperature_inversion: bool = False):
    from .weather_gridded_common import validate_daily_forcing
    df = validate_daily_forcing(df, allow_temperature_inversion=allow_temperature_inversion)
    tav = _calc_tav(df)
    amp = _calc_amp(df)
    header = (
        f"$WEATHER DATA: BR-DWGD/Xavier (Point ID: {pid})\n"
        f"{format_wth_station('XAVR', lat, lon, None, tav, amp, 2.0, 2.0)}\n"
        f"@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
    )
    lines = []
    for _, row in df.iterrows():
        line = (
            f"{row['DATE']:>7s}"
            f"{format_wth_value(row['SRAD'], 1)}{format_wth_value(row['TMAX'], 1)}{format_wth_value(row['TMIN'], 1)}"
            f"{format_wth_value(row['RAIN'], 1)}{format_wth_value(row['TDEW'], 1)}{format_wth_value(row['RH2M'], 1)}{format_wth_value(wind_run(row['WIND']), 1)}"
        )
        line = line.replace(" -99.0", "   -99")
        lines.append(line)
    out_path = os.path.join(output_dir, f"{pid}.WTH")
    from .weather_gridded_common import atomic_write_weather
    atomic_write_weather(out_path, header + "\n" + "\n".join(lines) + "\n")
    return out_path


def process_weather_xavier(
    shapefile, start_year, end_year, output_dir,
    id_col, lat_col, lon_col, n_cores, log_file,
    xavier_nc_dir="",
):
    """Build DSSAT .WTH from the BR-DWGD/Xavier Brazilian grids for each point.

    Point *xavier_nc_dir* at the folder of pre-downloaded Xavier NetCDFs
    (Tmax/Tmin/pr/Rs/RH/u2). TMAX/TMIN/RAIN required; SRAD is taken directly
    (already MJ/m^2/day); TDEW is derived from mean temperature + RH.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_xavier")
    os.makedirs(output_dir, exist_ok=True)
    end_year = min(end_year, date.today().year)
    if not xavier_nc_dir or not os.path.isdir(xavier_nc_dir):
        raise FileNotFoundError(
            "Xavier needs xavier_nc_dir pointing at a folder of BR-DWGD NetCDF files "
            "(Tmax/Tmin/pr/Rs/RH/u2). Download from the BR-DWGD site (no key).")

    pts = shapefile.copy()
    if hasattr(pts, "geometry"):
        pts = pts.to_crs("EPSG:4326")
        pts[lat_col] = pts.geometry.y
        pts[lon_col] = pts.geometry.x
    ids = [str(r[id_col]) for _, r in pts.iterrows()]
    lats = np.array([float(r[lat_col]) for _, r in pts.iterrows()])
    lons = np.array([float(r[lon_col]) for _, r in pts.iterrows()])

    print(f"--- Starting BR-DWGD/Xavier Processing (Years: {start_year}-{end_year}) ---")
    var_files = {v: _find_var_files(xavier_nc_dir, tok) for v, tok in _XAVIER_VARS.items()}
    if not var_files["TMAX"] or not var_files["TMIN"]:
        raise FileNotFoundError("Xavier requires at least Tmax and Tmin NetCDF files.")

    per_var = {}
    for v, paths in var_files.items():
        if not paths:
            print(f"  Xavier: no file for {v} ({_XAVIER_VARS[v]}); it will be written as -99.")
            continue
        per_var[v] = _extract_points(paths, v, ids, lats, lons, start_year, end_year)

    from .spatial_fallback import record_provider_outcome
    from .weather_gridded_common import last_local_day
    expected_end = last_local_day(per_var, end_year, [v for v in ("TMAX", "TMIN", "RAIN", "SRAD") if v in per_var])
    written = 0
    for pid, lat, lon in zip(ids, lats, lons):
        try:
            cols = {v: pd.Series(per_var.get(v, {}).get(pid, {}), dtype="float64") for v in _XAVIER_VARS}
            if cols["TMAX"].empty:
                record_provider_outcome(output_dir, pid, "no_data", "No Xavier values at this point")
                raise ValueError("No Xavier data extracted (point outside the Brazil grid).")
            frame = pd.DataFrame(cols)
            frame.index.name = "DATE"
            frame = frame.reset_index()
            dts = pd.to_datetime(frame["DATE"], format="%Y%j")
            frame["YEAR"] = dts.dt.year
            frame["MM"] = dts.dt.month
            tmean = (frame["TMAX"] + frame["TMIN"]) / 2.0
            frame["TDEW"] = _tdew_from_rh(tmean.values, frame["RH2M"].values) if "RH2M" in frame else -99.0
            for need in ("SRAD", "RAIN", "RH2M", "WIND", "TDEW"):
                if need not in frame:
                    frame[need] = -99.0
            frame = frame[frame["TMAX"].notna() & frame["TMIN"].notna()].reset_index(drop=True)
            frame = frame.fillna(-99)
            from .weather_gridded_common import validate_daily_forcing
            validate_daily_forcing(frame, f"{start_year}-01-01", expected_end, allow_temperature_inversion=True)
            _write_wth(frame, pid, lat, lon, output_dir, allow_temperature_inversion=True)
            written += 1
        except Exception as exc:  # noqa: BLE001
            msg = f"\n--- ERROR ---\nXavier point {pid} ({lat:.3f},{lon:.3f}): {exc}\n"
            print(msg)
            with open(log_file, "a", encoding="utf-8") as lf:
                lf.write(msg)
    print(f"\nXavier processing complete: {written}/{len(ids)} points written to '{output_dir}'.\n")
