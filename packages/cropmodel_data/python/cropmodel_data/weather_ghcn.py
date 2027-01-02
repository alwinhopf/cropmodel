# Weather source: GHCN-Daily station observations (NOAA, live download).
#
# Global Historical Climatology Network - Daily is the standard ground-truth
# station archive. This backend snaps each grid point to the nearest station that
# actually has Tmax/Tmin (optionally precip) over the requested period and writes
# a DSSAT .WTH from the station record. SRAD/RH/wind are not GHCN-Daily core
# elements and are written DSSAT-missing (-99). Useful as an observational source
# and for bias-checking the gridded products.
#
# Access:
#   stations:  https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-stations.txt
#   per-stn:   https://www.ncei.noaa.gov/access/services/data/v1  (server-side
#              filtered by station/period/element; returns metric units directly)

import os
import re
from datetime import date, timedelta

import numpy as np
import pandas as pd

from .provider_retry import ProviderConnectivityError, bounded_map, shared_fetch
from .weather_gridded_common import (LATENCY_WINDOW_DAYS, published_period, trim_latency_days,
                                     validate_daily_forcing, weather_file_current, write_wth)
from .weather_solar import estimate_srad_bristow_campbell

_STATIONS_URL = "https://www.ncei.noaa.gov/pub/data/ghcn/daily/ghcnd-stations.txt"
_DATA_SERVICE = "https://www.ncei.noaa.gov/access/services/data/v1"
# A descriptive User-Agent is good-citizen practice; NCEI also rate-limits by IP,
# so heavy gridded runs should reuse the cache and avoid re-querying in tight loops.
_HEADERS = {"User-Agent": "cropmodel_data/0.4 (DSSAT weather pipeline; research use)"}


def _inventory_eligible(lines, start_year, end_year):
    """NOAA inventory identifies elements/years, not daily completeness."""
    elements = {}
    for line in lines:
        try:
            sid, element = line[:11].strip(), line[31:35]
            first, last = int(line[36:40]), int(line[41:45])
        except (ValueError, IndexError):
            continue
        if element in {'TMAX', 'TMIN', 'PRCP'} and first <= start_year and last >= end_year:
            elements.setdefault(sid, set()).add(element)
    return {sid for sid, values in elements.items() if values == {'TMAX', 'TMIN', 'PRCP'}}


def _load_stations(cache_dir: str, start_year=None, end_year=None) -> pd.DataFrame:
    """Stations with TMAX, TMIN and PRCP over the years, from NOAA's refreshed lists."""
    from .provider_cache import refreshed_file
    os.makedirs(cache_dir, exist_ok=True)

    def first_line(path):
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.readline()

    path = refreshed_file(_STATIONS_URL, os.path.join(cache_dir, "ghcnd-stations.txt"),
                          lambda p: bool(re.match(r"\S{11} +-?\d+\.\d+ +-?\d+\.\d+ ", first_line(p))),
                          headers=_HEADERS)
    ids, lats, lons = [], [], []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if len(line) < 31:
                continue
            try:
                lat, lon = float(line[12:20]), float(line[21:30])
            except ValueError:
                continue
            ids.append(line[0:11].strip()); lats.append(lat); lons.append(lon)
    stations = pd.DataFrame({"sid": ids, "lat": lats, "lon": lons})
    if start_year is not None and end_year is not None:
        # Do not cache an HTML error response as an empty inventory.
        inventory = refreshed_file(
            _STATIONS_URL.replace('stations', 'inventory'), os.path.join(cache_dir, 'ghcnd-inventory.txt'),
            lambda p: bool(re.match(r"\S{11} .{19}[A-Z]{3}[A-Z0-9] \d{4} \d{4}", first_line(p))),
            headers=_HEADERS)
        with open(inventory, encoding="utf-8") as fh:
            eligible = _inventory_eligible(fh, int(start_year), int(end_year))
        stations = stations[stations.sid.isin(eligible)].reset_index(drop=True)
    return stations


def _haversine(lat0, lon0, lats, lons):
    R = 6371.0
    dlat = np.radians(lats - lat0)
    dlon = np.radians(lons - lon0)
    a = np.sin(dlat / 2) ** 2 + np.cos(np.radians(lat0)) * np.cos(np.radians(lats)) * np.sin(dlon / 2) ** 2
    return 2 * R * np.arcsin(np.sqrt(a))


def _fetch_station(sid: str, start_year: int, end_year: int, cache_dir: str) -> pd.DataFrame:
    """Daily frame (DATE, TMAX, TMIN, RAIN) of one station; empty when it has no such days.

    Uses the NCEI data service with server-side station/period/element filtering
    and ``units=metric`` (Tmax/Tmin already in degC, precip in mm — no /10). The answer
    is cached; one fetched before the period was settled is renewed once a day. An
    outage raises, so that a point never moves on to a farther station because of it.
    """
    from .provider_cache import checked_today, download_file
    path = os.path.join(cache_dir, f"{sid}_{start_year}_{end_year}.csv")
    settled = date(end_year, 12, 31) + timedelta(days=LATENCY_WINDOW_DAYS)

    def valid(file):
        with open(file, encoding="utf-8", errors="replace") as fh:
            return "STATION" in fh.readline()

    if not (os.path.exists(path) and valid(path)
            and (checked_today(path) or date.fromtimestamp(os.path.getmtime(path)) > settled)):
        download_file(_DATA_SERVICE, path, valid=valid, headers=_HEADERS, params={
            "dataset": "daily-summaries", "stations": sid,
            "startDate": f"{start_year}-01-01", "endDate": f"{end_year}-12-31",
            "dataTypes": "TMAX,TMIN,PRCP", "units": "metric", "format": "csv",
        })
    df = pd.read_csv(path)
    if df.empty or "DATE" not in df or "TMAX" not in df or "TMIN" not in df:
        return pd.DataFrame()
    dts = pd.to_datetime(df["DATE"], errors="coerce")
    out = pd.DataFrame({
        "DATE": dts.dt.strftime("%Y%j").values,
        "YEAR": dts.dt.year.values, "MM": dts.dt.month.values,
        "SRAD": -99.0,
        "TMAX": pd.to_numeric(df["TMAX"], errors="coerce").values,
        "TMIN": pd.to_numeric(df["TMIN"], errors="coerce").values,
        "RAIN": (pd.to_numeric(df["PRCP"], errors="coerce").values
                 if "PRCP" in df else -99.0),
        "TDEW": -99.0, "RH2M": -99.0, "WIND": -99.0,
    })
    return out[out["TMAX"].notna() & out["TMIN"].notna()].reset_index(drop=True)


def process_weather_ghcn(
    shapefile, start_year, end_year, output_dir,
    id_col, lat_col, lon_col, n_cores, log_file,
    ghcn_cache_dir: str,
    max_candidates: int = 8,
    srad_method: str = "bristow_campbell",
) -> None:
    """Write DSSAT .WTH from the nearest GHCN-Daily station with valid Tmax/Tmin.

    For each grid point the nearest stations are tried in order until one has complete
    Tmax/Tmin/rain for the requested years; its distance is written to the file header.
    The run stops when NOAA cannot be reached. *ghcn_cache_dir* caches the station list
    and the station data, which nearby points share.
    """
    from .provider_cache import prepare_provider_output
    from .spatial_fallback import record_provider_outcome
    if srad_method not in ("bristow_campbell", "none"):
        raise ValueError("srad_method must be bristow_campbell or none")
    prepare_provider_output(output_dir, "process_weather_ghcn")
    first_day, last_day = published_period(start_year, end_year, 1)
    # A station has to report until the newest day that every provider has published.
    settled = min(last_day, date.today() - timedelta(days=LATENCY_WINDOW_DAYS))
    stations = _load_stations(ghcn_cache_dir, first_day.year, max(first_day.year, settled.year))
    pts = shapefile.copy()
    if hasattr(pts, "geometry"):
        pts = pts.to_crs("EPSG:4326")
        lats = pts.geometry.y.values.astype(float); lons = pts.geometry.x.values.astype(float)
    else:
        lats = pts[lat_col].astype(float).values; lons = pts[lon_col].astype(float).values
    ids = [str(r[id_col]) for _, r in pts.iterrows()]

    print(f"--- Starting GHCN-Daily Processing (Years: {start_year}-{end_year}) ---")
    fetch = shared_fetch(_fetch_station, lambda sid, *_: sid)

    def nearest(point):
        km = _haversine(point[1], point[2], stations["lat"].values, stations["lon"].values)
        order = np.argsort(km, kind="stable")[:max_candidates]
        return point, order, km[order]

    def write_point(job):
        (pid, lat, lon), order, km = job
        if weather_file_current(os.path.join(output_dir, f"{pid}.WTH"), first_day, last_day):
            return True
        try:
            for k, distance in zip(order, km):
                sid = stations["sid"].iloc[int(k)]
                frame = fetch(sid, first_day.year, last_day.year, ghcn_cache_dir)
                if frame.empty:
                    continue
                frame, end = trim_latency_days(frame.assign(SRAD=0.0), last_day)
                frame["SRAD"] = -99.0
                try:
                    validate_daily_forcing(frame, first_day, end, allow_missing_srad=True, allow_temperature_inversion=True)
                except ValueError:
                    continue
                if srad_method == "bristow_campbell":
                    frame["SRAD"] = estimate_srad_bristow_campbell(frame["DATE"], frame["TMAX"], frame["TMIN"], stations["lat"].iloc[int(k)])
                if distance > 100:
                    print(f"WARNING: nearest complete GHCN station for point {pid} is {distance:.0f} km away ({sid}).")
                write_wth(frame, pid, lat, lon, output_dir, f"GHCN-Daily {sid} at {distance:.0f} km (SRAD: {srad_method})", "GHCN", allow_missing_srad=srad_method == "none", allow_temperature_inversion=True)
                return True
            reason = f"no GHCN station with Tmax/Tmin near ({lat:.3f},{lon:.3f}) in {start_year}-{end_year}"
            record_provider_outcome(output_dir, pid, "no_data", reason)
            raise ValueError(reason)
        except ProviderConnectivityError:
            raise
        except Exception as exc:  # noqa: BLE001
            msg = f"\n--- ERROR ---\nGHCN point {pid} ({lat:.3f},{lon:.3f}): {exc}\n"
            print(msg)
            with open(log_file, "a", encoding="utf-8") as lf:
                lf.write(msg)
            return False

    jobs = sorted(map(nearest, zip(ids, lats, lons)), key=lambda job: int(job[1][0]) if len(job[1]) else -1)
    # Few parallel requests: NCEI limits the rate per address.
    written = sum(bounded_map(write_point, jobs, max(1, min(int(n_cores), 4))))
    print(f"\nGHCN-Daily processing complete: {written}/{len(ids)} point(s) written.\n")
