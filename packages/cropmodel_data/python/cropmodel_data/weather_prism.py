# Weather source: PRISM daily 4 km grids for the contiguous United States.

from __future__ import annotations

import json
import hashlib
import os
import shutil
import time
import tempfile
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, timedelta
from typing import Optional

import numpy as np
import pandas as pd
import requests

from .provider_cache import ProviderFileMissing, download_file
from .weather_format import dssat_station_fields
from .weather_gridded_common import write_wth, validate_daily_forcing
from .weather_solar import estimate_srad_bristow_campbell
from .weather_validation import is_wth_valid
import logging

_LOG = logging.getLogger(__name__)

_PRISM_URL = "https://services.nacse.org/prism/data/get/us/4km/{var}/{yyyymmdd}"
_VARS = {"ppt": "RAIN", "tmax": "TMAX", "tmin": "TMIN", "tdmean": "TDEW"}
# Polite spacing between NACSE requests (seconds) to avoid throttle responses.
_PRISM_REQUEST_DELAY = 1.0

# ACIS Web Services GridData endpoint and PRISM grid code (grid 21)
_ACIS_GRIDDATA_URL = "https://data.rcc-acis.org/GridData"
_ACIS_PRISM_GRID = "21"


def _download_grid(var: str, day: pd.Timestamp, cache_dir: str) -> str | None:
    ymd = day.strftime("%Y%m%d")
    out_dir = os.path.join(cache_dir, var, ymd)
    existing = _grid_files(out_dir)
    if existing:
        return existing[0]
    os.makedirs(os.path.join(cache_dir, var), exist_ok=True)
    url = _PRISM_URL.format(var=var, yyyymmdd=ymd)
    zpath = os.path.join(cache_dir, var, f"{var}_{ymd}.zip")
    try:
        # The NACSE PRISM service throttles rapid requests and then answers with a
        # text page; a small polite delay avoids that.
        time.sleep(_PRISM_REQUEST_DELAY)
        download_file(url, zpath, valid=zipfile.is_zipfile)
    except ProviderFileMissing as exc:
        print(f"  PRISM has no {var} grid for {ymd}: {exc}")
        return None
    # Unpack aside, so that an interrupted run leaves no partial grid in the cache.
    stage = os.path.join(cache_dir, var, f".{ymd}-{uuid.uuid4().hex}")
    try:
        with zipfile.ZipFile(zpath) as zf:
            zf.extractall(stage)
        if not _grid_files(stage):
            return None
        shutil.rmtree(out_dir, ignore_errors=True)          # holds no grid (checked above)
        os.replace(stage, out_dir)
        return _grid_files(out_dir)[0]
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        os.unlink(zpath)


def _grid_files(directory: str) -> list:
    if not os.path.isdir(directory):
        return []
    return [os.path.join(directory, f) for f in sorted(os.listdir(directory))
            if f.lower().endswith((".bil", ".tif", ".tiff"))]


def _grid_values(var: str, day: pd.Timestamp, cache_dir: str, lats, lons):
    """Values of one daily grid at the points, or None when PRISM has no such grid."""
    path = _download_grid(var, day, cache_dir)
    if not path:
        return None
    try:
        return _sample_raster(path, lats, lons)
    except Exception as exc:  # noqa: BLE001
        print(f"  Replacing unreadable PRISM grid {os.path.basename(path)}: {exc}")
        shutil.rmtree(os.path.join(cache_dir, var, day.strftime("%Y%m%d")))
        path = _download_grid(var, day, cache_dir)
        return _sample_raster(path, lats, lons) if path else None


def _sample_raster(path: str, lats, lons):
    import rasterio
    from pyproj import Transformer

    out = np.full(len(lats), np.nan, dtype=float)
    with rasterio.open(path) as src:
        dst = src.crs.to_string() if src.crs else "EPSG:4326"
        xs, ys = Transformer.from_crs("EPSG:4326", dst, always_xy=True).transform(lons, lats)
        nodata = src.nodata
        for i, cell in enumerate(src.sample(zip(xs, ys), masked=True)):
            v = cell[0]
            if v is np.ma.masked or np.ma.is_masked(v):
                continue
            if nodata is not None and float(v) == float(nodata):
                continue
            out[i] = float(v)
    return out


def _acis_request(lat, lon, sdate, edate):
    # Match the coordinates actually sent to ACIS in both languages.
    return {"version": 3, "loc": f"{lon:.4f},{lat:.4f}", "grid": _ACIS_PRISM_GRID,
            "sdate": sdate, "edate": edate, "elements": "maxt,mint,pcpn",
            "units": "degreeC,degreeC,mm", "precision": 2}


def _acis_cache_file(cache_dir, lat, lon, sdate, edate):
    return os.path.join(cache_dir, f"prism_acis_v3_21_{lon:.4f}_{lat:.4f}_{sdate}_{edate}.json")


def _complete_acis_records(raw, sdate, edate):
    """Require exact ordered coverage and observed core forcing before caching."""
    try:
        dates = pd.date_range(sdate, edate).strftime("%Y-%m-%d").tolist()
        if not dates or not isinstance(raw, list) or len(raw) != len(dates):
            return False
        for row, expected in zip(raw, dates):
            if not isinstance(row, (list, tuple)) or len(row) != 4 or row[0] != expected:
                return False
            tmax, tmin = float(row[1]), float(row[2])
            rain = 0.0 if str(row[3]).strip().lower() == "t" else float(row[3])
            if (not np.isfinite([tmax, tmin, rain]).all()
                    or not -90 <= tmin <= 70 or not -90 <= tmax <= 70 or not 0 <= rain <= 2000):
                return False
        return True
    except (ValueError, TypeError, OverflowError):
        return False


def _publish_acis_wth(df, pid, lat, lon, output_dir, source_label, sdate, edate, srad_method):
    required = ["TMAX", "TMIN", "RAIN"]
    if srad_method != "none":
        required.append("SRAD")
    try:
        validate_daily_forcing(
            df, sdate, edate,
            allow_missing_srad=srad_method == "none",
            allow_temperature_inversion=True,
        )
    except (ValueError, KeyError):
        return False
    # Never replace an existing usable file with a partial or invalid download.
    with tempfile.TemporaryDirectory(prefix=".prism-", dir=output_dir) as stage:
        try:
            path = write_wth(
                df, pid, lat, lon, stage, source_label, "PRSM",
                refht=2.0, wndht=-99.0,
                allow_missing_srad=srad_method == "none",
                allow_temperature_inversion=True,
            )
        except ValueError:
            return False
        if not is_wth_valid(
            path, start_date=sdate, end_date=edate,
            required_columns=required, allow_temperature_inversion=True,
        ):
            return False
        os.replace(path, os.path.join(output_dir, f"{pid}.WTH"))
    return True


def _all_missing_acis_records(raw, sdate, edate):
    """Recognize an explicit complete all-missing response, not a transport error."""
    dates = pd.date_range(sdate, edate).strftime("%Y-%m-%d").tolist()
    try:
        return (len(raw) == len(dates) and bool(dates)
                and all(len(row) == 4 and row[0] == day
                        and all(str(v).strip().upper() in {"-999", "-999.0", "M"} for v in row[1:])
                        for row, day in zip(raw, dates)))
    except (TypeError, ValueError):
        return False


def _fetch_acis_point(
    lat: float,
    lon: float,
    sdate: str,
    edate: str,
    cache_file: str | None = None,
    max_retries: int = 3,
    outage: dict | None = None,
) -> list | None:
    """Daily ACIS records, or None. *outage* counts the points in a row that got no answer."""
    request = _acis_request(lat, lon, sdate, edate)
    if cache_file and os.path.exists(cache_file):
        try:
            with open(cache_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                if (isinstance(data, dict) and data.get("request") == request
                        and _complete_acis_records(data.get("data"), sdate, edate)):
                    return data["data"]
        except (OSError, ValueError) as exc:
            _LOG.warning("Ignoring unreadable PRISM cache %s: %s", cache_file, exc)

    payload = {
        "loc": f"{lon:.4f},{lat:.4f}",
        "sdate": sdate,
        "edate": edate,
        "grid": _ACIS_PRISM_GRID,
        "elems": [
            {"name": "maxt", "units": "degreeC", "prec": 2},
            {"name": "mint", "units": "degreeC", "prec": 2},
            {"name": "pcpn", "units": "mm", "prec": 2},
        ],
    }

    last_problem, answered = "no response", False
    for attempt in range(1, max_retries + 1):
        try:
            resp = requests.post(_ACIS_GRIDDATA_URL, json=payload, timeout=60)
            if resp.status_code != 200:
                last_problem = f"HTTP {resp.status_code}"
            answered = not (resp.status_code == 429 or resp.status_code >= 500)
            if answered and outage is not None:
                outage["points"] = 0
            if resp.status_code == 200:
                txt = resp.text.strip()
                if txt:
                    data = resp.json()
                    if isinstance(data, dict) and _all_missing_acis_records(data.get("data"), sdate, edate):
                        # Preserve the evidence for the caller; never cache or publish it.
                        return data["data"]
                    if isinstance(data, dict) and _complete_acis_records(data.get("data"), sdate, edate):
                        if cache_file:
                            parent = os.path.dirname(os.path.abspath(cache_file))
                            os.makedirs(parent, exist_ok=True)
                            fd, stage = tempfile.mkstemp(prefix=".prism-", suffix=".json", dir=parent)
                            try:
                                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                                    json.dump({"request": request, "data": data["data"]}, fh)
                                os.replace(stage, cache_file)
                            finally:
                                if os.path.exists(stage):
                                    os.unlink(stage)
                        return data["data"]
                    last_problem = "incomplete daily records"
                else:
                    last_problem = "empty response body"
        except (requests.RequestException, ValueError) as exc:
            last_problem = f"{type(exc).__name__}: {exc}"
            answered = isinstance(exc, ValueError)        # an answer that is not JSON
        if attempt < max_retries:
            time.sleep(1.0 * attempt)
    if outage is not None and not answered:
        outage["points"] = outage.get("points", 0) + 1
    _LOG.warning("PRISM/ACIS request failed after %d attempts at (%.4f, %.4f): %s",
                 max_retries, lat, lon, last_problem)
    return None


def _parse_acis_records(
    raw_data: list,
    lat: float,
    srad_method: str = "bristow_campbell",
) -> pd.DataFrame:
    if not raw_data:
        return pd.DataFrame()
    records = []
    for row in raw_data:
        if len(row) < 4:
            continue
        date_str, tmax_raw, tmin_raw, pcpn_raw = row[0], row[1], row[2], row[3]
        try:
            d = pd.to_datetime(date_str)
        except Exception:
            continue
        date_dssat = f"{d.year}{d.day_of_year:03d}"

        try:
            tmax = float(tmax_raw)
            if tmax == -999.0 or not np.isfinite(tmax):
                tmax = np.nan
        except (ValueError, TypeError):
            tmax = np.nan

        try:
            tmin = float(tmin_raw)
            if tmin == -999.0 or not np.isfinite(tmin):
                tmin = np.nan
        except (ValueError, TypeError):
            tmin = np.nan

        if np.isnan(tmax) or np.isnan(tmin):
            continue

        if isinstance(pcpn_raw, str) and pcpn_raw.strip().lower() == "t":
            pcpn = 0.0
        else:
            try:
                pcpn = float(pcpn_raw)
                if pcpn == -999.0 or not np.isfinite(pcpn):
                    pcpn = np.nan
            except (ValueError, TypeError):
                pcpn = np.nan

        records.append({
            "DATE": date_dssat,
            "YEAR": d.year,
            "MM": d.month,
            "SRAD": -99.0,
            "TMAX": tmax,
            "TMIN": tmin,
            "RAIN": -99.0 if np.isnan(pcpn) else pcpn,
            "TDEW": -99.0,
            "RH2M": -99.0,
            "WIND": -99.0,
        })
    df = pd.DataFrame(records)
    if df.empty:
        return df
    if srad_method == "bristow_campbell":
        df["SRAD"] = estimate_srad_bristow_campbell(df["DATE"], df["TMAX"], df["TMIN"], lat)
    else:
        df["SRAD"] = -99.0
    return df


def process_weather_prism(
    shapefile, start_year, end_year, output_dir,
    id_col, lat_col, lon_col, n_cores, log_file,
    prism_cache_dir: Optional[str] = None,
    srad_method: str = "bristow_campbell",
    backend: str = "acis",
    point_chunk_size: int = 32,
) -> None:
    """Download PRISM daily data and write DSSAT .WTH files.

    Supports two backends:
    - 'acis' (default): Rapid point-by-point time-series queries via NOAA RCC ACIS
      GridData API (grid 21). Eliminates national raster downloads and requires
      minimal disk cache.
    - 'nacse': Legacy automated download of whole-CONUS 4 km daily rasters from
      Oregon State University (NACSE) and local spatial sampling.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir, "process_weather_prism")
    backend_norm = str(backend or "acis").strip().lower()
    if backend_norm not in ("acis", "point", "nacse", "grid"):
        raise ValueError(
            f"Unknown PRISM backend: {backend!r}. Expected 'acis' or 'nacse'."
        )
    if backend_norm in ("nacse", "grid") and not prism_cache_dir:
        raise ValueError("prism_cache_dir is required for the NACSE grid backend")
    if srad_method not in ("bristow_campbell", "none", "prism"):
        raise ValueError(
            f"Unknown srad_method: {srad_method!r}. Expected 'bristow_campbell', 'prism' or 'none'."
        )

    if srad_method == "prism" and not prism_cache_dir:
        raise ValueError("prism_cache_dir is required for native soltotal grids")
    if int(point_chunk_size) <= 0:
        raise ValueError("point_chunk_size must be positive")
    if int(start_year) < 1981:
        raise ValueError("PRISM daily data starts in 1981")
    os.makedirs(output_dir, exist_ok=True)
    if prism_cache_dir:
        os.makedirs(prism_cache_dir, exist_ok=True)

    pts = shapefile.copy()
    if hasattr(pts, "geometry"):
        pts = pts.to_crs("EPSG:4326")
        pts[lat_col] = pts.geometry.y
        pts[lon_col] = pts.geometry.x
    ids = [str(r[id_col]) for _, r in pts.iterrows()]
    lats = np.array([float(r[lat_col]) for _, r in pts.iterrows()])
    lons = np.array([float(r[lon_col]) for _, r in pts.iterrows()])

    source_label = (
        "PRISM 4km (SRAD estimated: Bristow-Campbell 1984)"
        if srad_method == "bristow_campbell"
        else "PRISM 4km (SRAD: native soltotal)" if srad_method == "prism" else "PRISM 4km (SRAD unavailable)"
    )

    def _finished(pid, lat, lon, sdate, edate):
        """Whether a file for this place, with the same settings, already covers the period."""
        path = os.path.join(output_dir, f"{pid}.WTH")
        required = ["TMAX", "TMIN", "RAIN"] + ([] if srad_method == "none" else ["SRAD"])
        if not is_wth_valid(path, start_date=sdate, end_date=edate, required_columns=required,
                            allow_temperature_inversion=True):
            return False
        with open(path, encoding="utf-8", errors="replace") as fh:
            title, text = fh.readline(), fh.read(2000).splitlines()
        header = next((i for i, line in enumerate(text[:-1]) if line.startswith("@ INSI")), None)
        if header is None or source_label not in title:
            return False
        station = dssat_station_fields(text[header], text[header + 1])
        return all(station.get(name) is not None and abs(station[name] - value) < 1e-4
                   for name, value in (("LAT", lat), ("LONG", lon)))

    def _keep(pending):
        nonlocal ids, lats, lons
        if not all(pending):
            print(f"  {pending.count(False)} of {len(ids)} points already have a complete file.")
        ids = [pid for pid, todo in zip(ids, pending) if todo]
        lats, lons = lats[np.array(pending, dtype=bool)], lons[np.array(pending, dtype=bool)]

    if backend_norm in ("acis", "point"):
        print(f"--- Starting PRISM ACIS Point Processing (Years: {start_year}-{end_year}) ---")
        if srad_method == "bristow_campbell":
            print("  PRISM: Estimating solar radiation using Bristow-Campbell (1984)")
        elif srad_method == "prism":
            print("  PRISM: Fetching native soltotal solar grids (MJ/m2/day)")
        else:
            print("  PRISM: Solar radiation estimation disabled (srad_method='none')")

        sdate = f"{int(start_year):04d}-01-01"
        latest_safe = pd.Timestamp(date.today() - timedelta(days=2))
        edate = min(pd.Timestamp(f"{int(end_year):04d}-12-31"), latest_safe).strftime("%Y-%m-%d")
        if sdate > edate:
            raise ValueError("PRISM start date is after the available end date")
        _keep([not _finished(pid, lat, lon, sdate, edate) for pid, lat, lon in zip(ids, lats, lons)])

        cache_dir = os.path.join(prism_cache_dir, "acis") if prism_cache_dir else None
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

        outage = {"points": 0}

        def _worker(pid, lat, lon):
            cfile = _acis_cache_file(cache_dir, lat, lon, sdate, edate) if cache_dir else None
            # Without this, an outage would be waited for at every remaining point.
            raw = _fetch_acis_point(lat, lon, sdate, edate, cfile, 3, outage) if outage["points"] < 3 else None
            if not _complete_acis_records(raw, sdate, edate):
                from .spatial_fallback import record_provider_outcome
                no_data = _all_missing_acis_records(raw, sdate, edate)
                record_provider_outcome(output_dir, pid, "no_data" if no_data else "retryable",
                    "ACIS returned a full all-missing history" if no_data else
                    "ACIS transport or incomplete/invalid response; retry at the original coordinate")
                return pid, lat, lon, pd.DataFrame()
            df = _parse_acis_records(raw, lat, srad_method)
            if srad_method == "prism":
                vals = []
                for day in pd.date_range(sdate, edate):
                    values = _grid_values("soltotal", day, prism_cache_dir, [lat], [lon])
                    vals.append(np.nan if values is None else values[0])
                df["SRAD"] = vals  # PRISM solar is already MJ/m2/day.
            return pid, lat, lon, df

        if srad_method == "prism":
            # Raster cache is shared: keep grid downloads sequential and bounded.
            n_cores = 1
        written = 0
        workers = min(max(1, int(n_cores)), 4)
        if workers > 1 and len(ids) > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [pool.submit(_worker, pid, lat, lon) for pid, lat, lon in zip(ids, lats, lons)]
                for fut in as_completed(futures):
                    pid, lat, lon, df = fut.result()
                    if df.empty:
                        with open(log_file, "a", encoding="utf-8") as lf:
                            lf.write(f"PRISM point {pid}: incomplete or invalid ACIS history for {sdate} through {edate}; not published\n")
                        continue
                    df = df.fillna(-99)
                    if _publish_acis_wth(df, pid, lat, lon, output_dir, source_label, sdate, edate, srad_method):
                        written += 1
                    else:
                        with open(log_file, "a", encoding="utf-8") as lf:
                            lf.write(f"PRISM point {pid}: invalid WTH forcing; not published\n")
        else:
            for pid, lat, lon in zip(ids, lats, lons):
                _, _, _, df = _worker(pid, lat, lon)
                if df.empty:
                    with open(log_file, "a", encoding="utf-8") as lf:
                        lf.write(f"PRISM point {pid}: incomplete or invalid ACIS history for {sdate} through {edate}; not published\n")
                    continue
                df = df.fillna(-99)
                if _publish_acis_wth(df, pid, lat, lon, output_dir, source_label, sdate, edate, srad_method):
                    written += 1
                else:
                    with open(log_file, "a", encoding="utf-8") as lf:
                        lf.write(f"PRISM point {pid}: invalid WTH forcing; not published\n")
        print(f"\nPRISM processing complete: {written}/{len(ids)} point(s) written.\n")
        return

    # Legacy NACSE CONUS grid download / raster extraction backend
    latest_safe = pd.Timestamp(date.today() - timedelta(days=2))
    dates = pd.date_range(f"{start_year}-01-01", min(pd.Timestamp(f"{end_year}-12-31"), latest_safe), freq="D")
    _keep([not _finished(pid, lat, lon, dates[0], dates[-1]) for pid, lat, lon in zip(ids, lats, lons)])
    written = 0
    variables = dict(_VARS)
    if srad_method == "prism":
        variables["soltotal"] = "SRAD"
    for offset in range(0, len(ids), int(point_chunk_size)):
        chunk_ids = ids[offset:offset + int(point_chunk_size)]
        chunk_lats = lats[offset:offset + int(point_chunk_size)]
        chunk_lons = lons[offset:offset + int(point_chunk_size)]
        identity = {"schema": 1, "dates": [str(dates[0].date()), str(dates[-1].date())],
                    "lats": chunk_lats.tolist(), "lons": chunk_lons.tolist(), "variables": variables}
        key = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
        extraction_dir = os.path.join(prism_cache_dir, "point-extractions", "python")
        os.makedirs(extraction_dir, exist_ok=True)
        extracted = os.path.join(extraction_dir, key + ".npz")
        required = ["TMAX", "TMIN", "RAIN"] + (["SRAD"] if srad_method == "prism" else [])
        arrays = None
        if os.path.exists(extracted):
            try:
                with np.load(extracted, allow_pickle=False) as cached:
                    if str(cached["request"].item()) == json.dumps(identity, sort_keys=True):
                        arrays = {v: cached[v].copy() for v in variables.values()}
                if arrays is not None and (any(a.shape != (len(dates), len(chunk_ids)) for a in arrays.values())
                                           or any(not np.isfinite(arrays[v]).all() for v in required)):
                    arrays = None
            except (OSError, ValueError, KeyError):
                arrays = None
        if arrays is None:
            arrays = {v: np.full((len(dates), len(chunk_ids)), np.nan) for v in variables.values()}
            for di, day in enumerate(dates):
                for var, target in variables.items():
                    values = _grid_values(var, day, prism_cache_dir, chunk_lats, chunk_lons)
                    if values is not None:
                        arrays[target][di, :] = values
            if all(np.isfinite(arrays[v]).all() for v in required):
                handle, stage = tempfile.mkstemp(prefix=".extract-", suffix=".npz", dir=extraction_dir)
                os.close(handle)
                try:
                    np.savez_compressed(stage, request=json.dumps(identity, sort_keys=True), **arrays)
                    os.replace(stage, extracted)
                finally:
                    if os.path.exists(stage): os.unlink(stage)
        for i, (pid, lat, lon) in enumerate(zip(chunk_ids, chunk_lats, chunk_lons)):
            df = pd.DataFrame({v: values[:, i] for v, values in arrays.items()})
            df["DATE"] = dates.strftime("%Y%j"); df["YEAR"] = dates.year; df["MM"] = dates.month
            df["RH2M"] = -99.0; df["WIND"] = -99.0
            if srad_method == "bristow_campbell":
                df["SRAD"] = estimate_srad_bristow_campbell(df["DATE"], df["TMAX"], df["TMIN"], lat)
            elif srad_method == "none":
                df["SRAD"] = -99.0
            if _publish_acis_wth(df, pid, lat, lon, output_dir, source_label, str(dates[0].date()), str(dates[-1].date()), srad_method):
                written += 1
            else:
                with open(log_file, "a", encoding="utf-8") as lf:
                    lf.write(f"PRISM point {pid}: incomplete or invalid raster forcing; not published\n")
    print(f"PRISM processing complete: {written}/{len(ids)} point(s) written.")
