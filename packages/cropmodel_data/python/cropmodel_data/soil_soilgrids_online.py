# File: soil_soilgrids_online.py
# Python port of soil_soilgrids_online.R
#
# Fetches SoilGrids 2.0 data via the ISRIC REST API or VRT/GDAL virtual
# rasters, computes DSSAT soil physics (Saxton & Rawls 2006), and writes
# individual per-point .SOL files plus a mapping CSV.
#
# REST API docs: https://rest.isric.org/soilgrids/v2.0/
# VRT data root: https://files.isric.org/soilgrids/latest/data/

from __future__ import annotations

import os
import re
import threading
import time
import warnings
from datetime import datetime
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

from .config import get_config_bool, get_config_number, get_config_value

# Legacy override for older pipeline scripts. When left as None, config.yml is
# the default source of truth.
USE_REST_API: bool | None = None

_ISRIC_REST_URL = get_config_value(
    "soil.soilgrids_online.rest_url",
    "https://rest.isric.org/soilgrids/v2.0/properties/query",
)
_ISRIC_VRT_ROOT = get_config_value(
    "soil.soilgrids_online.vrt_root",
    "https://files.isric.org/soilgrids/latest/data/",
)

_PROPS  = ["clay", "sand", "silt", "soc", "bdod", "cfvo"]
_DEPTHS = ["0-5cm", "5-15cm", "15-30cm", "30-60cm", "60-100cm", "100-200cm"]
_DEPTH_CENTERS = [2.5, 10.0, 22.5, 45.0, 80.0, 150.0]
_DEPTH_BOTTOMS = [5,   15,   30,   60,   100,   200]


# ---------------------------------------------------------------------------
# 1. Physics (Saxton & Rawls 2006)
# ---------------------------------------------------------------------------

def _calculate_soil_physics(sand_pct, clay_pct, om_pct):
    """Shared published PTF with explicitly configured compatibility policy."""
    from .soil_hydraulics import saxton_rawls
    return saxton_rawls(sand_pct, clay_pct, om_pct)


# ---------------------------------------------------------------------------
# 2. DSSAT .SOL formatter
# ---------------------------------------------------------------------------

def _format_dssat_sol_file(site_data: pd.DataFrame, output_dir: str,
                           source_tag: str = "REST API",
                           source_name: str = "ISRIC SoilGrids 2.0") -> None:
    """Write one DSSAT .SOL file.  Mirrors ``format_dssat_sol_file`` in R.

    *source_name* is the product family (e.g. "ISRIC SoilGrids 2.0",
    "FAO HWSD v2.0") and *source_tag* the access detail (e.g. "REST API",
    "VRT", "HWSD2"); both are recorded in the header so provenance is visible.
    """
    if site_data.empty:
        raise ValueError("No soil layers found for this ID.")

    site_data = site_data.copy()
    numeric = ("latitude", "longitude", "depth_bottom", "depth_center", "sand", "clay",
               "silt", "bdod", "soc_pct", "cfvo", "SLLL", "SDUL", "SSAT", "SSKS")
    for column in numeric:
        if column in site_data:
            site_data[column] = pd.to_numeric(site_data[column], errors="coerce")
    depths = site_data["depth_bottom"].to_numpy(dtype=float)
    centers = site_data["depth_center"].to_numpy(dtype=float)
    if (len(depths) > 19 or not np.isfinite(depths).all() or
            (depths <= 0).any() or (depths != np.floor(depths)).any() or
            len(set(depths)) != len(depths) or not np.isfinite(centers).all() or
            (centers < 0).any() or (centers > depths).any()):
        raise ValueError("Invalid soil layer depths or centers; require unique positive integer depth bottoms (at most 19)")

    critical = ["sand", "clay", "bdod", "soc_pct"]
    if not np.isfinite(site_data[critical].to_numpy(dtype=float)).all():
        raise ValueError(
            "Critical soil physical data contains missing attributes: " + ", ".join(
                f"{col} at {row.depth_bottom} cm" for col in critical
                for row in site_data.loc[~np.isfinite(site_data[col].to_numpy(dtype=float))].itertuples())
        )

    if ((site_data["bdod"] <= 0).any() or (site_data["bdod"] > 3).any() or
            ((site_data[["sand", "clay", "soc_pct"]] < 0) |
             (site_data[["sand", "clay", "soc_pct"]] > 100)).any().any()):
        raise ValueError("Invalid required soil physical attributes; source no-data must remain missing")
    hydraulic = site_data[["SLLL", "SDUL", "SSAT"]].to_numpy(dtype=float)
    if (not np.isfinite(hydraulic).all() or
            ((hydraulic[:, 0] < 0) | (hydraulic[:, 0] >= hydraulic[:, 1]) |
             (hydraulic[:, 1] >= hydraulic[:, 2]) | (hydraulic[:, 2] > 1)).any()):
        raise ValueError("Invalid or missing soil hydraulic limits; regenerate from usable source data")

    # Optional source attributes may be absent after an otherwise usable read.
    # -99 must remain a five-character token, not the six-character -99.0.
    def optional_field(value):
        if pd.isna(value):
            return "  -99"
        value = float(value)
        return f"{value:5.1f}" if np.isfinite(value) and value != -99 else "  -99"

    soil_id = str(site_data["ID"].iloc[0])
    lat     = float(site_data["latitude"].iloc[0])
    lon     = float(site_data["longitude"].iloc[0])
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, f"{soil_id}.SOL")

    lines = [
        f"*SOILS: {source_name}",
        f"! Source: {source_name} ({source_tag})",
        "",
        f"*{soil_id[:10]:<10s}  SOILGRIDS     {lat:9.3f} {lon:9.3f}",
        "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
        f" {soil_id[:11]:<11s} {'World':<11s} {lat:8.3f} {lon:8.3f} ",
        "@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE",
        "    BN   .13     6    .6    73     1     1 IB001 IB001 IB001",
        "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC",
    ]

    site_data = site_data.sort_values("depth_bottom").reset_index(drop=True)

    for _, layer in site_data.iterrows():
        dc = float(layer["depth_center"])
        srgf = max(0.0, 1.0 * np.exp(-0.02 * dc))
        if srgf < 0.02:
            srgf = 0.0

        sand = float(layer["sand"])
        clay = float(layer["clay"])
        # Prefer a measured/source SSKS (cm/h) when the caller supplies one (e.g.
        # HiHydroSoil); else fall back to the texture-based Saxton-Rawls estimate.
        measured_ssks = layer["SSKS"] if "SSKS" in layer.index else np.nan
        if pd.notna(measured_ssks) and float(measured_ssks) > 0:
            ssks = min(999.0, float(measured_ssks))
        else:
            ssks = min(999.0, 60.96 * (10 ** (0.0126 * sand - 0.0064 * clay - 0.6)))

        lines.append(
            f"{int(layer['depth_bottom']):6d}   -99"
            f" {layer['SLLL']:5.3f} {layer['SDUL']:5.3f} {layer['SSAT']:5.3f}"
            f" {srgf:5.2f} {ssks:5.1f} {layer['bdod']:5.2f} {layer['soc_pct']:5.2f}"
            f" {layer['clay']:5.1f} {optional_field(layer.get('silt', np.nan))} {optional_field(layer.get('cfvo', np.nan))}"
            f"   -99   -99   -99   -99   -99"
        )
    lines.append("")

    # Validate serialized precision/columns before replacing a usable prior file.
    from .soil_validation import _soil_lines_issue
    from .weather_gridded_common import atomic_write_weather
    issue = _soil_lines_issue(lines)
    if issue:
        raise ValueError(issue)
    atomic_write_weather(path, "\n".join(lines) + "\n")
    from .soil_hydraulics import write_provenance
    write_provenance(site_data, path, source_name)


# ---------------------------------------------------------------------------
# 3. REST API fetcher (with exponential back-off)
# ---------------------------------------------------------------------------

def _fetch_soilgrids_rest(lat: float, lon: float,
                           max_retries: int | None = None,
                           base_wait: float | None = None,
                           ) -> Optional[pd.DataFrame]:
    """
    Fetch SoilGrids mean values for one point via the REST API.
    Returns a tidy DataFrame: prop, depth_label, depth_bottom, depth_center, value, or
    None when the service has no soil there. Raises when it gives no answer.
    Mirrors ``fetch_soilgrids_rest`` in R.
    """
    from .provider_retry import ProviderConnectivityError, provider_transient
    params: List[Tuple] = [
        ("lat", lat), ("lon", lon), ("value", "mean"),
    ]
    for p in _PROPS:
        params.append(("property", p))
    for d in _DEPTHS:
        params.append(("depth", d))

    max_retries = int(max_retries if max_retries is not None else get_config_number(
        "soil.soilgrids_online.rest_max_retries", 5
    ))
    base_wait = float(base_wait if base_wait is not None else get_config_number(
        "soil.soilgrids_online.rest_base_wait_seconds", 2
    ))
    polite_delay = get_config_number(
        "soil.soilgrids_online.rest_polite_delay_seconds", 1
    )

    problem = "no attempt made"
    for attempt in range(max_retries):
        if attempt:
            wait = min(base_wait * 2 ** (attempt - 1), 60)
            print(f"SoilGrids REST: {problem}. Retrying in {wait:.0f}s…")
            time.sleep(wait)
        if polite_delay > 0:
            time.sleep(polite_delay)
        try:
            r = requests.get(_ISRIC_REST_URL, params=params, timeout=90)
            status = r.status_code
            if status in (408, 429) or status >= 500:
                problem = f"HTTP {status}"
            elif status != 200:
                raise RuntimeError(f"SoilGrids REST refused the request: HTTP {status}")
            else:
                data = r.json()
                layers = data.get("properties", {}).get("layers", [])
                if not layers:
                    return None
                records = []
                for layer in layers:
                    prop_name = layer["name"]
                    for depth_info in layer["depths"]:
                        label = depth_info["label"]
                        val   = depth_info["values"].get("mean")
                        nums  = [int(x) for x in re.findall(r"\d+", label)]
                        records.append({
                            "prop": prop_name,
                            "depth_label": label,
                            "depth_bottom": nums[1] if len(nums) >= 2 else None,
                            "depth_center": (nums[0] + nums[1]) / 2 if len(nums) >= 2 else None,
                            "value": val,
                        })
                return pd.DataFrame(records)
        except (requests.RequestException, ValueError) as exc:
            if not isinstance(exc, ValueError) and not provider_transient(exc):
                raise
            problem = str(exc)
    raise ProviderConnectivityError(f"SoilGrids REST service unavailable after {max_retries} attempts (connection): {problem}")


# ---------------------------------------------------------------------------
# 4. VRT fetcher
# ---------------------------------------------------------------------------

class SoilGridsDeadlineError(TimeoutError):
    """A remote layer was not read within the overall time limit."""


def _read_soilgrids_vrt_layer(vrt_url, lons, lats):
    """Read one layer; remote reads get one overall deadline.

    GDAL's timeout applies to each request, and one layer needs many, so it cannot
    bound the total. The read runs in a daemon thread that is abandoned when time is
    up: GDAL offers no way to cancel it.
    """
    if not str(vrt_url).startswith("/vsicurl/"):
        return _read_soilgrids_vrt_layer_direct(vrt_url, lons, lats)
    limit = get_config_number("soil.soilgrids_online.vrt_timeout_seconds", 300)
    outcome = {}

    def read():
        try:
            outcome["value"] = _read_soilgrids_vrt_layer_direct(vrt_url, lons, lats, limit)
        except BaseException as exc:  # noqa: BLE001 - re-raised in the caller
            outcome["error"] = exc

    worker = threading.Thread(target=read, name="soilgrids-read", daemon=True)
    worker.start()
    worker.join(limit)
    if worker.is_alive():
        raise SoilGridsDeadlineError(
            f"no complete answer within {limit:g} s (soil.soilgrids_online.vrt_timeout_seconds); "
            "the server is too slow. download_soilgrids_cache() fetches a region once for offline use")
    if "error" in outcome:
        raise outcome["error"]
    return outcome["value"]


def _read_soilgrids_vrt_layer_direct(vrt_url, lons, lats, limit=300):
    """Reopen one layer without a stale curl cache; stalled transfers are dropped."""
    import rasterio
    from pyproj import Transformer
    with rasterio.Env(GDAL_HTTP_TIMEOUT=str(max(1, int(limit))), GDAL_HTTP_CONNECTTIMEOUT="15",
                      GDAL_HTTP_LOW_SPEED_TIME="60", GDAL_HTTP_LOW_SPEED_LIMIT="1000",
                      GDAL_HTTP_MAX_RETRY="0", VSI_CACHE=False,
                      CPL_VSIL_CURL_NON_CACHED=vrt_url):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with rasterio.open(vrt_url) as src:
                if src.crs is None:
                    raise ValueError("SoilGrids raster has no CRS")
                xs, ys = Transformer.from_crs("EPSG:4326", src.crs, always_xy=True).transform(lons, lats)
                values = list(src.sample(zip(xs, ys), masked=True))
                result = np.array([np.ma.asarray(v, dtype=float).filled(np.nan)[0]
                                   for v in values], dtype=float)
            failures = [str(w.message) for w in caught if re.search(
                r"HTTP|SSL|curl|failed|I/O|IReadBlock|TIFFRead|range downloading|connection|timed? out",
                str(w.message), re.I)]
            if failures:
                raise IOError("GDAL read warning: " + "; ".join(failures))
    return result


def _fetch_soilgrids_vrt(gridfile, id_col, attempts=3, retry_delay=2, cache_dir=None):
    """Recover layer reads; abort failed required layers before publishing profiles."""
    if attempts < 1 or retry_delay < 0:
        raise ValueError("attempts must be positive and retry_delay nonnegative")
    gdf = gridfile.to_crs("EPSG:4326")
    ids = gridfile[id_col].astype(str).tolist()
    lons, lats = gdf.geometry.x.values, gdf.geometry.y.values
    import os
    from pathlib import Path
    cache_dir = cache_dir or os.environ.get("SOILGRIDS_CACHE_DIR")
    records = []
    required = {"sand", "clay", "soc", "bdod"}
    for prop in _PROPS:
        for i, depth in enumerate(_DEPTHS):
            vrt_url = (str(Path(cache_dir).resolve() / prop / f"{prop}_{depth}_mean.vrt")
                       if cache_dir else f"/vsicurl/{_ISRIC_VRT_ROOT}{prop}/{prop}_{depth}_mean.vrt")
            if cache_dir:
                if not Path(vrt_url).is_file():
                    raise FileNotFoundError(f"Offline SoilGrids layer missing: {vrt_url}. Run download_soilgrids_cache first.")
                attempts = 1
            print(f"[SoilGrids] Reading {prop} {depth}: {len(ids)} points; URL={vrt_url}")
            best = np.full(len(ids), np.nan)
            clean_read = False
            for attempt in range(1, attempts + 1):
                try:
                    vals = np.asarray(_read_soilgrids_vrt_layer(vrt_url, lons, lats), dtype=float)
                    if vals.shape != best.shape:
                        raise ValueError(f"Expected {len(ids)} samples, received shape {vals.shape}")
                    best[np.isfinite(vals)] = vals[np.isfinite(vals)]
                    clean_read = True
                    detail = f"{np.isfinite(best).sum()}/{len(ids)} finite samples"
                    if np.isfinite(best).all():
                        break
                except Exception as exc:
                    if cache_dir:
                        raise RuntimeError(f"Offline SoilGrids cache incomplete or unreadable: {vrt_url}: {exc}") from exc
                    detail = f"{type(exc).__name__}: {exc}"
                    if isinstance(exc, SoilGridsDeadlineError):
                        print(f"[SoilGrids] {prop} {depth}: {detail}; URL={vrt_url}")
                        break               # another attempt would only wait as long again
                print(f"[SoilGrids] {prop} {depth}, attempt {attempt}/{attempts}: {detail}; URL={vrt_url}")
                if attempt < attempts:
                    time.sleep(retry_delay * 2 ** (attempt - 1))
            if not clean_read:
                message = f"SoilGrids layer {prop} {depth} unavailable after {attempt} attempts: {detail}; URL={vrt_url}"
                if prop in required:
                    raise RuntimeError(message + "; required layer failed, no profiles published. Retry this task.")
                print(message + "; optional values left missing.")
            missing = [ids[j] for j in np.flatnonzero(~np.isfinite(best))]
            if missing and clean_read:
                print(f"[SoilGrids] {prop} {depth}: {len(missing)} missing samples after recovery; "
                      f"IDs={','.join(missing[:10])}. Clean reads do not establish geographic exclusion.")
            for j, pid in enumerate(gridfile[id_col]):
                records.append({"ID": pid, "prop": prop, "depth_label": depth,
                                "depth_bottom": _DEPTH_BOTTOMS[i], "depth_center": _DEPTH_CENTERS[i],
                                "value": best[j], "VRT": True})
    return pd.DataFrame(records)


# ---------------------------------------------------------------------------
# 5. Main pipeline function
# ---------------------------------------------------------------------------

def process_soils_soilgrids_online(
    gridfile,               # GeoDataFrame
    soilfile_csv_path: str,
    output_sol_dir: str,
    id_col: str,
    use_rest_api=None,
    cache_dir=None,
) -> None:
    """
    Fetch SoilGrids data, compute DSSAT soil physics, write per-point .SOL
    files and a mapping CSV.  Mirrors ``process_soils_soilgrids_online`` in R.

    ``soil.soilgrids_online.use_rest_api`` in config.yml switches between:
      True  → JSON REST API (one request per point; rate-limited)
      False → VRT/GDAL virtual rasters (batch-friendly; requires GDAL)
    ``cache_dir`` or SOILGRIDS_CACHE_DIR selects strictly local raster reads.
    """
    from .provider_cache import prepare_provider_output
    from .spatial_fallback import record_provider_outcome
    prepare_provider_output(output_sol_dir, "process_soils_soilgrids_online")
    use_rest = (
        USE_REST_API
        if USE_REST_API is not None
        else get_config_bool("soil.soilgrids_online.use_rest_api", False)
    )
    if use_rest_api is not None:
        use_rest = bool(use_rest_api)
    import os
    cache_dir = cache_dir or os.environ.get("SOILGRIDS_CACHE_DIR")
    if cache_dir:
        if use_rest_api is not None and bool(use_rest_api):
            raise ValueError("Local SoilGrids cache cannot be combined with REST mode")
        use_rest = False
    mode = "LOCAL" if cache_dir else ("REST API" if use_rest else "VRT")
    print(f"--- Starting SoilGrids Extraction (Mode: {mode}) ---")

    if not hasattr(gridfile, "geometry"):
        raise TypeError("gridfile must be a GeoDataFrame (with .geometry column).")

    grid_wgs84 = gridfile.to_crs("EPSG:4326")
    grid_wgs84 = grid_wgs84.copy()
    grid_wgs84["lon_wgs84"] = grid_wgs84.geometry.x
    grid_wgs84["lat_wgs84"] = grid_wgs84.geometry.y

    full_df: Optional[pd.DataFrame] = None

    # --- Branch: REST API ---
    if use_rest:
        results, failed = [], {}
        n = len(grid_wgs84)
        for i, (_, row) in enumerate(grid_wgs84.iterrows()):
            if i % 10 == 0:
                print(f"  Processed {i} / {n} points...")
            pid = row[id_col]
            if len(failed) >= 3 and not results:
                failed[pid] = last_error     # the service is down; do not wait for every point
                continue
            try:
                res = _fetch_soilgrids_rest(float(row["lat_wgs84"]), float(row["lon_wgs84"]))
            except Exception as exc:  # noqa: BLE001
                failed[pid] = last_error = exc
                warnings.warn(f"SoilGrids point {pid} failed: {exc}")
                continue
            if res is not None:
                res["ID"] = pid
                results.append(res)
            else:
                record_provider_outcome(output_sol_dir, pid, "no_data", "SoilGrids returned no soil layers")
        for pid, exc in failed.items():
            record_provider_outcome(output_sol_dir, pid, "retryable", exc)
        if failed:
            print(f"  [warn] {len(failed)} of {n} points got no answer; run again to fetch them.")
            if not results:
                raise last_error
        if results:
            full_df = pd.concat(results, ignore_index=True)

    # --- Branch: VRT ---
    else:
        full_df = (_fetch_soilgrids_vrt(gridfile, id_col, cache_dir=cache_dir)
                   if cache_dir else _fetch_soilgrids_vrt(gridfile, id_col))

    if full_df is None or full_df.empty:
        raise RuntimeError("No soil data at any of these coordinates.")

    # -----------------------------------------------------------------------
    # Restructure to wide format and compute physics
    # -----------------------------------------------------------------------
    print("Restructuring and calculating soil physics...")

    full_df = full_df.copy()
    full_df["value"] = pd.to_numeric(full_df["value"], errors="coerce")
    # Every requested property is nonnegative. Unmasked raster no-data values
    # (such as legacy -32768 samples) must never enter the physics calculation.
    full_df.loc[~np.isfinite(full_df["value"]) | (full_df["value"] < 0), "value"] = np.nan

    wide_df = full_df.pivot_table(
        index=["ID", "depth_label", "depth_bottom", "depth_center"],
        columns="prop",
        values="value",
        aggfunc="first",
    ).reset_index()
    # Retain all-null depths so a missing required layer cannot disappear and
    # leave a misleadingly complete, shallower profile.
    index_columns = ["ID", "depth_label", "depth_bottom", "depth_center"]
    wide_df = full_df[index_columns].drop_duplicates().merge(wide_df, on=index_columns, how="left")

    # pivot_table silently DROPS a property column when every value for it is
    # null, and produces ZERO rows when a point returns all-null values (e.g. a
    # point over water or a SoilGrids coverage gap). Guarantee all expected
    # property columns exist (filled with NaN) so the unit conversions below
    # never raise KeyError, and bail out cleanly if nothing usable came back.
    for _prop in _PROPS:
        if _prop not in wide_df.columns:
            wide_df[_prop] = np.nan

    _input_ids = set(full_df["ID"].unique())

    if not wide_df.empty:
        # Drop points whose sand/clay are entirely NaN — no usable physics.
        _usable = wide_df.groupby("ID")[["sand", "clay"]].transform(
            lambda s: s.notna().any()
        ).any(axis=1)
        wide_df = wide_df[_usable].reset_index(drop=True)

    _kept_ids    = set(wide_df["ID"].unique()) if not wide_df.empty else set()
    _skipped_ids = sorted(_input_ids - _kept_ids)
    if _skipped_ids:
        for pid in _skipped_ids:
            record_provider_outcome(output_sol_dir, pid, "no_data", "SoilGrids has no texture at this location")
        print(f"  [warn] {len(_skipped_ids)} point(s) had no SoilGrids data "
              f"and were skipped: {', '.join(map(str, _skipped_ids[:10]))}"
              + (" ..." if len(_skipped_ids) > 10 else ""))

    if wide_df.empty:
        raise RuntimeError(
            "No usable soil data for any point (all coordinates returned null). "
            "Check coordinates or try SOILGRIDS_10K / SSURGO."
        )

    # Unit conversions (matching R script)
    wide_df["clay"]    = wide_df["clay"]  / 10.0    # g/kg → %
    wide_df["sand"]    = wide_df["sand"]  / 10.0
    wide_df["silt"]    = wide_df["silt"]  / 10.0
    wide_df["soc_pct"] = wide_df["soc"]   / 100.0   # dg/kg → %
    wide_df["om_pct"]  = wide_df["soc_pct"] * 1.724
    wide_df["bdod"]    = wide_df["bdod"]  / 100.0   # cg/cm³ → g/cm³
    wide_df["cfvo"]    = wide_df["cfvo"]  / 10.0    # cm³/dm³ → %

    processed_df = wide_df

    # Join coordinates back
    coords_df = grid_wgs84[[id_col, "lon_wgs84", "lat_wgs84"]].rename(
        columns={
            id_col: "ID",
            "lon_wgs84": "longitude",
            "lat_wgs84": "latitude",
        }
    )
    final_df = processed_df.merge(coords_df, on="ID", how="inner")

    # -----------------------------------------------------------------------
    # Write outputs
    # -----------------------------------------------------------------------
    # 2. Individual SOL files with error logging
    os.makedirs(output_sol_dir, exist_ok=True)
    log_path = os.path.join(output_sol_dir, "soil_processing_errors.log")
    with open(log_path, "w", encoding="utf-8") as lf:
        lf.write(f"Log started: {datetime.now()}\n")

    unique_ids = final_df["ID"].unique()
    print(f"Writing {len(unique_ids)} potential .SOL files to: {output_sol_dir}")

    success = errors = incomplete = 0
    written_ids = []
    for uid in unique_ids:
        subset = final_df[final_df["ID"] == uid].copy()
        try:
            from .soil_hydraulics import resolve_frame
            if (sorted(subset.depth_bottom.tolist()) != [5, 15, 30, 60, 100, 200] or
                    not np.isfinite(subset[["sand", "clay", "bdod", "soc_pct"]].to_numpy(dtype=float)).all()):
                incomplete += 1
                missing = [f"{col} at {row.depth_bottom:g} cm" for col in ("sand", "clay", "bdod", "soc_pct")
                           for row in subset[subset[col].isna()].itertuples()]
                raise ValueError("Incomplete SoilGrids profile; no missing horizons are invented. "
                                 f"Missing: {', '.join(missing) or 'whole layers'}")
            subset = resolve_frame(subset)
            _format_dssat_sol_file(subset, output_sol_dir, source_tag=mode)
            written_ids.append(uid)
            success += 1
        except Exception as exc:
            msg = f"ID: {uid} | Error: {exc}"
            print(f"SKIPPED: {msg}")
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(msg + "\n")
            record_provider_outcome(output_sol_dir, uid, "no_data", exc)
            errors += 1

    if not written_ids and errors == incomplete:
        raise ValueError("No complete SoilGrids profiles: no data in required layers; see soil_processing_errors.log")
    if not written_ids:
        raise ValueError("No complete SoilGrids profiles were published; see soil_processing_errors.log")
    from .weather_gridded_common import atomic_write_weather
    atomic_write_weather(soilfile_csv_path, pd.DataFrame({id_col: written_ids, "SOIL_ID": written_ids}).to_csv(index=False))
    print(f"SoilGrids processing complete. Success: {success}, Errors: {errors}")
    print(f"Check {log_path} for details on skipped points.")
