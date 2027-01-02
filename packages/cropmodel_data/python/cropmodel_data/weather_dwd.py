# File: weather_dwd.py
# Python port of weather_dwd.R
#
# Weather source: DWD (Deutscher Wetterdienst) Open Data — daily climate station
# observations for Germany -> DSSAT .WTH.
#
# WHY: for German / Central-European sites (e.g. the winter-wheat phenology work)
# the national met service's quality-controlled station network is more accurate
# than a global reanalysis. DWD's daily "kl" product gives max/min/mean air
# temperature, precipitation, sunshine duration, wind, humidity and vapour
# pressure directly from gauges.
#
# ACCESS (fully open, no key): https://opendata.dwd.de/ (CDC).
#   Stations:  .../climate/daily/kl/historical/KL_Tageswerte_Beschreibung_Stationen.txt
#   Per-station daily:  historical/tageswerte_KL_<id>_<from>_<to>_hist.zip  (+ recent akt zip)
#
# DSSAT needs daily SOLAR RADIATION, which the kl product does NOT measure
# directly; it is estimated from sunshine duration (SDK, hours) with the
# Angstrom-Prescott relation (Rs = (a_s + b_s n/N) Ra, FAO-56), which is the
# standard fallback when measured Rs is unavailable. Where SDK is missing, SRAD
# is written as -99 (DSSAT-valid missing).
#
# Coverage: Germany. The network fetch (_dwd_stations / _fetch_station) is
# isolated from the .WTH formatting (_write_wth) so the latter is unit-testable
# with synthetic data, exactly like the AgERA5 module.

import pathlib
from .weather_format import tav_amp_from_frame
from .weather_format import format_wth_station, format_wth_value, wind_run
from .weather_solar import extraterrestrial_radiation

import io
import math
import os
import re
import zipfile
from datetime import date, timedelta

import numpy as np
import pandas as pd

_DWD_KL = ("https://opendata.dwd.de/climate_environment/CDC/"
           "observations_germany/climate/daily/kl/")
_STATION_DESC = "KL_Tageswerte_Beschreibung_Stationen.txt"

# DWD product column -> DSSAT variable. -999 is the DWD missing sentinel.
#   TXK air-temp max (°C), TNK min (°C), RSK precip (mm), SDK sunshine (h),
#   FM mean wind (m/s, 10 m), UPM relative humidity (%), VPM vapour pressure (hPa).


# ---------------------------------------------------------------------------
# Climatology helpers (shared convention with the other weather modules)
# ---------------------------------------------------------------------------

def _calc_tav(df) -> float:
    """Annual mean temperature (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[0]


def _calc_amp(df) -> float:
    """Annual temperature amplitude (shared definition, see weather_format.tav_amp)."""
    return tav_amp_from_frame(df)[1]


# ---------------------------------------------------------------------------
# Solar radiation from sunshine duration (Angstrom-Prescott / FAO-56)
# ---------------------------------------------------------------------------

_extraterrestrial_radiation = extraterrestrial_radiation


def _srad_from_sunshine(lat_deg, doy, sunshine_h, a_s=0.25, b_s=0.50):
    """Estimate daily solar radiation (MJ/m²/day) from sunshine hours.

    Returns NaN where sunshine is missing/NaN. Clipped to [0, 0.8*Ra] (clear-sky
    transmissivity ceiling) so cloud-free days don't overshoot.
    """
    Ra, ws = _extraterrestrial_radiation(lat_deg, doy)
    N = 24.0 / math.pi * ws                                          # max daylight hours
    n = np.asarray(sunshine_h, dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        frac = np.where(N > 0, np.clip(n / N, 0.0, 1.0), 0.0)
        Rs = (a_s + b_s * frac) * Ra
    Rs = np.where(np.isnan(n), np.nan, np.clip(Rs, 0.0, 0.8 * Ra))
    return Rs


def _tdew_from_vapour_pressure(vpm_hpa):
    """Dew-point (°C) from vapour pressure (hPa) via the inverse Magnus formula."""
    e = np.asarray(vpm_hpa, dtype=float)
    with np.errstate(invalid="ignore", divide="ignore"):
        ln = np.log(np.where(e > 0, e / 6.1094, np.nan))
        td = (243.04 * ln) / (17.625 - ln)
    return td


# ---------------------------------------------------------------------------
# Station metadata + per-station daily data (network; cached on disk)
# ---------------------------------------------------------------------------

def _dwd_stations(cache_dir: str) -> pd.DataFrame:
    """Download + parse the DWD kl station description (id, lat, lon, elev, dates)."""
    from .provider_cache import refreshed_file
    os.makedirs(cache_dir, exist_ok=True)
    local = refreshed_file(
        _DWD_KL + "historical/" + _STATION_DESC, os.path.join(cache_dir, _STATION_DESC),
        lambda path: pathlib.Path(path).read_bytes().startswith(b"Stations_id"))
    with open(local, "r", encoding="latin-1") as fh:
        lines = fh.read().splitlines()
    rows = []
    for ln in lines[2:]:                       # skip header + dashed rule
        if not ln.strip():
            continue
        # The first 6 fields are whitespace-delimited numbers; only the trailing
        # station name + federal state contain spaces, so split off 6 tokens.
        parts = ln.split(None, 6)
        if len(parts) < 6:
            continue
        try:
            rows.append({
                "station_id": parts[0].zfill(5),
                "von": int(parts[1]), "bis": int(parts[2]),
                "elev": float(parts[3]) if parts[3] else np.nan,
                "lat": float(parts[4]), "lon": float(parts[5]),
            })
        except Exception:  # noqa: BLE001
            continue
    if not rows:
        return pd.DataFrame(columns=["station_id", "von", "bis", "elev", "lat", "lon"])
    return pd.DataFrame(rows).dropna(subset=["lat", "lon"])


def _historical_index(cache_dir: str) -> dict:
    """Map station_id -> historical zip filename by listing the historical dir."""
    from .provider_cache import refreshed_file

    def zip_names(path):
        return re.findall(r'href="(tageswerte_KL_[^"]+_hist\.zip)"',
                          pathlib.Path(path).read_text(encoding="utf-8", errors="replace"))

    # The names contain the last day, so they change when DWD extends the files.
    names = zip_names(refreshed_file(_DWD_KL + "historical/",
                                     os.path.join(cache_dir, "_hist_index.html"), zip_names))
    idx = {}
    for n in names:
        parts = n.split("_")
        if len(parts) >= 3:
            idx[parts[2].zfill(5)] = n
    return idx


def _parse_product_zip(content: bytes) -> pd.DataFrame:
    """Parse a DWD kl product zip into a daily DataFrame keyed by date."""
    zf = zipfile.ZipFile(io.BytesIO(content))
    prod = next((n for n in zf.namelist() if n.startswith("produkt")), None)
    if prod is None:
        return pd.DataFrame()
    raw = zf.read(prod).decode("latin-1")
    df = pd.read_csv(io.StringIO(raw), sep=";", skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    if "MESS_DATUM" not in df.columns:
        return pd.DataFrame()
    df["DATE"] = pd.to_datetime(df["MESS_DATUM"].astype(str), format="%Y%m%d", errors="coerce")
    df = df.dropna(subset=["DATE"])
    df = df.replace(-999, np.nan).replace(-999.0, np.nan)
    return df


def _zip_last_day(path: str):
    """Newest day in a DWD product zip, or None when it cannot be read."""
    try:
        daily = _parse_product_zip(pathlib.Path(path).read_bytes())
    except Exception:  # noqa: BLE001
        return None
    return None if daily.empty else daily["DATE"].max().date()


def _fetch_station(station_id: str, hist_name, cache_dir: str, last_day: date) -> pd.DataFrame:
    """Download (historical + recent) and parse one station's series up to *last_day*.

    An outage raises, so that a point never moves on to a farther station because of it.
    """
    from .provider_cache import ProviderFileMissing, download_file, period_file
    frames = []
    if hist_name:
        local = os.path.join(cache_dir, hist_name)
        if not (os.path.exists(local) and _zip_last_day(local)):
            download_file(_DWD_KL + "historical/" + hist_name, local,
                          valid=lambda path: _zip_last_day(path) is not None)
        frames.append(_parse_product_zip(pathlib.Path(local).read_bytes()))
    # Recent (last ~1.5 yr) — predictable name, may not exist for closed stations.
    if not frames or frames[0]["DATE"].max().date() < last_day:
        akt = f"tageswerte_KL_{station_id}_akt.zip"
        try:
            local = period_file([_DWD_KL + "recent/" + akt], os.path.join(cache_dir, akt),
                                _zip_last_day, last_day, last_day)
        except ProviderFileMissing:
            local = None
        if local:
            frames.append(_parse_product_zip(pathlib.Path(local).read_bytes()))

    frames = [f for f in frames if not f.empty]
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True).drop_duplicates("DATE").sort_values("DATE")
    return out.reset_index(drop=True)


# ---------------------------------------------------------------------------
# .WTH writer (TESTABLE with synthetic data; no network)
# ---------------------------------------------------------------------------

def _write_wth(df: pd.DataFrame, pid: str, lat: float, lon: float,
               elev, output_dir: str,
               allow_temperature_inversion: bool = False) -> str:
    """Write one DSSAT .WTH from a daily DataFrame.

    *df* must contain DATE (YYYYDOY str), SRAD, TMAX, TMIN, RAIN, TDEW, RH2M, WIND.
    """
    from .weather_gridded_common import validate_daily_forcing
    df = validate_daily_forcing(df, allow_temperature_inversion=allow_temperature_inversion)
    tav = _calc_tav(df)
    amp = _calc_amp(df)
    header = (
        f"$WEATHER DATA: DWD (Point ID: {pid})\n"
        f"{format_wth_station('DWD', lat, lon, elev, tav, amp, 2.0, 10.0)}\n"
        f"@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND"
    )
    lines = []
    for _, row in df.iterrows():
        line = (
            f"{row['DATE']:>7s}"
            f"{format_wth_value(row['SRAD'], 1)}{format_wth_value(row['TMAX'], 1)}{format_wth_value(row['TMIN'], 1)}"
            f"{format_wth_value(row['RAIN'], 1)}{format_wth_value(row['TDEW'], 1)}{format_wth_value(row['RH2M'], 1)}"
            f"{format_wth_value(wind_run(row['WIND']), 1)}"
        )
        line = line.replace(" -99.0", "   -99")
        lines.append(line)
    out_path = os.path.join(output_dir, f"{pid}.WTH")
    from .weather_gridded_common import atomic_write_weather
    atomic_write_weather(out_path, header + "\n" + "\n".join(lines) + "\n")
    return out_path


def _build_point_frame(station_daily: pd.DataFrame, lat: float,
                       start_year: int, end_year: int) -> pd.DataFrame:
    """Map a station's raw daily product to a DSSAT-ready frame for [start,end]."""
    d = station_daily.copy()
    d = d[(d["DATE"].dt.year >= start_year) & (d["DATE"].dt.year <= end_year)]
    if d.empty:
        return d
    doy = d["DATE"].dt.day_of_year.values
    out = pd.DataFrame({
        "DATE": [f"{t.year}{t.day_of_year:03d}" for t in d["DATE"]],
        "YEAR": d["DATE"].dt.year.values,
        "MM": d["DATE"].dt.month.values,
        "TMAX": pd.to_numeric(d.get("TXK"), errors="coerce").values,
        "TMIN": pd.to_numeric(d.get("TNK"), errors="coerce").values,
        "RAIN": pd.to_numeric(d.get("RSK"), errors="coerce").values,
        "RH2M": pd.to_numeric(d.get("UPM"), errors="coerce").values,
        "WIND": pd.to_numeric(d.get("FM"), errors="coerce").values,
    })
    sdk = pd.to_numeric(d.get("SDK"), errors="coerce").values
    out["SRAD"] = _srad_from_sunshine(lat, doy, sdk)
    out["TDEW"] = _tdew_from_vapour_pressure(pd.to_numeric(d.get("VPM"), errors="coerce").values)
    # Drop rows with no temperature at all (station gaps); keep partial-var days.
    out = out[out["TMAX"].notna() & out["TMIN"].notna()].reset_index(drop=True)
    return out


# ---------------------------------------------------------------------------
# Public entry point (mirrors the other weather sources + dwd_cache_dir)
# ---------------------------------------------------------------------------

def process_weather_dwd(
    shapefile,           # GeoDataFrame
    start_year: int,
    end_year: int,
    output_dir: str,
    id_col: str,
    lat_col: str,
    lon_col: str,
    n_cores: int,        # parallel points, at most 4; stations are shared
    log_file: str,
    dwd_cache_dir: str,
    max_station_km: float = 70.0,
) -> None:
    """Build DSSAT .WTH files from the nearest DWD station for each grid point.

    For each point the nearest station with a complete record for [start_year,end_year]
    (within *max_station_km*) is used. Station downloads are cached and shared, so
    many nearby points reuse one fetch. SRAD is estimated from sunshine duration.
    The run stops when DWD cannot be reached.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_dwd")
    os.makedirs(output_dir, exist_ok=True)
    os.makedirs(dwd_cache_dir, exist_ok=True)
    from .provider_retry import ProviderConnectivityError, bounded_map, shared_fetch
    from .spatial_fallback import record_provider_outcome
    from .weather_gridded_common import (LATENCY_WINDOW_DAYS, published_period, trim_latency_days,
                                         validate_daily_forcing, weather_file_current)
    first_day, last_day = published_period(start_year, end_year, 1)

    print(f"--- Starting DWD Download (Years: {start_year}–{end_year}) ---")
    stations = _dwd_stations(dwd_cache_dir)
    hist_idx = _historical_index(dwd_cache_dir)
    # Keep only stations whose record spans the requested window.
    settled = min(last_day, date.today() - timedelta(days=LATENCY_WINDOW_DAYS))
    stations = stations[(stations["von"] <= int(first_day.strftime("%Y%m%d")))
                        & (stations["bis"] >= int(settled.strftime("%Y%m%d")))].reset_index(drop=True)
    if stations.empty:
        print("DWD: no stations cover the requested period."); return
    print(f"DWD: {len(stations)} candidate stations cover {start_year}-{end_year}.")

    pts = shapefile.copy()
    if hasattr(pts, "geometry"):
        pts = pts.to_crs("EPSG:4326")
        pts[lat_col] = pts.geometry.y
        pts[lon_col] = pts.geometry.x

    st_lat = stations["lat"].values
    st_lon = stations["lon"].values

    def _nearest_station(lat, lon):
        # Great-circle distance to every candidate station (km).
        dlat = np.radians(st_lat - lat)
        dlon = np.radians(st_lon - lon)
        a = (np.sin(dlat / 2) ** 2 + np.cos(np.radians(lat))
             * np.cos(np.radians(st_lat)) * np.sin(dlon / 2) ** 2)
        dist = 6371.0 * 2 * np.arcsin(np.sqrt(a))
        order = np.argsort(dist)
        return order, dist

    def _station_daily(sid):
        daily = _fetch_station(sid, hist_idx.get(sid), dwd_cache_dir, last_day)
        return daily if daily.empty else daily[daily["DATE"] >= pd.Timestamp(first_day)]

    # Shared across points; only the requested period stays in memory.
    fetch = shared_fetch(_station_daily, lambda sid: sid, keep=256)

    def write_point(point):
        pid, lat, lon = point
        if weather_file_current(os.path.join(output_dir, f"{pid}.WTH"), first_day, last_day):
            return True
        try:
            order, dist = _nearest_station(lat, lon)
            frame = None
            used = None
            for k in order[dist[order] <= max_station_km]:
                daily = fetch(stations.iloc[k]["station_id"])
                if daily.empty:
                    continue
                f = _build_point_frame(daily, stations.iloc[k]["lat"], start_year, end_year)
                # Many stations measure no sunshine or no rain at all.
                if f.empty or f[["SRAD", "RAIN"]].isna().all().any():
                    continue
                f, end = trim_latency_days(f, last_day)
                try:
                    validate_daily_forcing(f, first_day, end, allow_temperature_inversion=True)
                except ValueError:
                    continue
                frame = f; used = stations.iloc[k]; break
            if frame is None:
                reason = f"no DWD station within {max_station_km:.0f} km with data for {start_year}-{end_year}"
                record_provider_outcome(output_dir, pid, "no_data", reason)
                raise ValueError(reason)
            optional = ["SRAD", "RAIN", "TDEW", "RH2M", "WIND"]
            frame[optional] = frame[optional].fillna(-99)
            elev = used["elev"] if "elev" in used else np.nan
            # Write at the STATION coordinates (where the obs actually are).
            _write_wth(frame, pid, float(used["lat"]), float(used["lon"]), elev, output_dir, allow_temperature_inversion=True)
            return True
        except ProviderConnectivityError:
            raise
        except Exception as exc:  # noqa: BLE001
            msg = f"\n--- ERROR ---\nDWD point {pid} ({lat:.3f},{lon:.3f}): {exc}\n"
            print(msg)
            with open(log_file, "a", encoding="utf-8") as lf:
                lf.write(msg)
            return False

    points = [(str(row[id_col]), float(row[lat_col]), float(row[lon_col])) for _, row in pts.iterrows()]
    written = sum(bounded_map(write_point, points, max(1, min(int(n_cores), 4))))

    print(f"\nDWD processing complete: {written}/{len(pts)} points written to '{output_dir}'.\n")
