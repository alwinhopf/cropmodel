# File: soil_polaris.py
# Python port of soil_polaris.R
#
# Fetches POLARIS soil-property data (30 m probabilistic disaggregation of
# SSURGO over CONUS) via GeoTIFF tiles streamed with GDAL /vsicurl, derives
# DSSAT soil physics from POLARIS's published van Genuchten retention curve,
# and writes individual per-point .SOL files plus a mapping CSV.
#
# This is the Tier-0 deterministic drop-in: one profile per point built from a
# single statistic layer (default the median, ``p50``). The percentile layers
# (p5/p95) for soil-input uncertainty are intentionally out of scope here -- the
# ``stat`` argument is the seam a later ensemble/Monte-Carlo layer hooks into.
#
# References:
#   Chaney et al. (2016) Geoderma 274:54-67   (POLARIS 30 m soil series)
#   Chaney et al. (2019) Water Resour. Res. 55:2916-2938  (POLARIS soil props)
# Data root (keyless): http://hydrology.cee.duke.edu/POLARIS/PROPERTIES/v1.0/

import math
import os
import warnings
from datetime import datetime
from typing import Dict, List, Optional

import numpy as np
import pandas as pd
import requests

# --------------------------------------------------------------------------- #
# 0. Product layout & units
# --------------------------------------------------------------------------- #
POLARIS_BASE = "http://hydrology.cee.duke.edu/POLARIS/PROPERTIES/v1.0"


def _polaris_positive_option(name, default):
    try:
        value = int(os.environ.get(name, default))
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default

# Properties needed to build a DSSAT profile. POLARIS publishes more (lambda,
# hb -- Brooks-Corey); we use the van Genuchten set + texture/bd/om/ph/ksat.
_VARS = ["clay", "sand", "silt", "bd", "om", "ph",
         "theta_r", "theta_s", "alpha", "n", "ksat"]

# These layers are stored as log10(value) and must be back-transformed (10**x).
#   om    -> log10(%)            alpha -> log10(kPa^-1)
#   ksat  -> log10(cm/hr)        hb    -> log10(kPa)   (unused here)
_LOG10_VARS = {"om", "alpha", "ksat", "hb"}

# POLARIS depth intervals (GlobalSoilMap standard), bottoms in cm.
_DEPTH_LABELS = ["0_5", "5_15", "15_30", "30_60", "60_100", "100_200"]
_DEPTH_BOTTOMS = [5, 15, 30, 60, 100, 200]
_DEPTH_CENTERS = [2.5, 10.0, 22.5, 45.0, 80.0, 150.0]

# Matric potentials (kPa, magnitudes) at which DUL / LL are evaluated on the
# van Genuchten curve. alpha is in kPa^-1 so psi must be in kPa to match.
# NOTE: if a future POLARIS release changes alpha's units to cm^-1, convert
# these to cm head (1 kPa ~ 10.2 cm) -- this is the #1 units gotcha.
PSI_DUL_KPA = 33.0      # field capacity (1/3 bar)
PSI_LL_KPA = 1500.0     # permanent wilting point (15 bar)

# Crash guards (same physical floors used by soil_soilgrids_online / soil_ssurgo
# to stop DSSAT's water balance SIGFPE-ing on degenerate sandy layers).
_LL_FLOOR = 0.02
_PAW_MIN = 0.04         # minimum DUL-LL and SSAT-DUL gap


# --------------------------------------------------------------------------- #
# 1. Tile addressing & value transforms (pure -> unit-testable offline)
# --------------------------------------------------------------------------- #
def _polaris_tile(lat: float, lon: float) -> str:
    """Return the 1 deg x 1 deg POLARIS tile token covering (lat, lon).

    Tiles are named ``lat{S}{N}_lon{W}{E}`` with integer bounds, e.g. a point at
    (42.35, -93.40) -> ``lat4243_lon-94-93``; (35.91, -101.40) ->
    ``lat3536_lon-102-101``.
    """
    # Adjacent tiles own their west/south edges. Projection roundoff must not
    # send a nominal integer coordinate to the other tile.
    lat = round(lat) if abs(lat - round(lat)) <= 1e-9 else lat
    lon = round(lon) if abs(lon - round(lon)) <= 1e-9 else lon
    s = math.floor(lat)
    w = math.floor(lon)
    return f"lat{s}{s + 1}_lon{w}{w + 1}"


def _polaris_sample_points(src, points):
    """Resolve sub-millimetre extent differences without moving interior points."""
    bounds = src.bounds
    def inside(value, lower, upper, resolution):
        inset = max(abs(resolution) * 1e-7, 1e-10)
        if abs(value - lower) <= 1e-9:
            return lower + inset
        if abs(value - upper) <= 1e-9:
            return upper - inset
        return value
    return [(inside(x, bounds.left, bounds.right, src.res[0]),
             inside(y, bounds.bottom, bounds.top, src.res[1])) for x, y in points]


def _backtransform(var: str, value: float) -> float:
    """Undo POLARIS log10 storage for the log-scaled properties."""
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return float("nan")
    return float(10.0 ** value) if var in _LOG10_VARS else float(value)


def _vg_theta(psi_kpa, theta_r, theta_s, alpha, n):
    from .soil_hydraulics import vg_theta
    return vg_theta(psi_kpa, theta_r, theta_s, alpha, n, alpha_units="kPa^-1")


def _saxton_rawls(sand_pct, clay_pct, om_pct):
    from .soil_hydraulics import saxton_rawls
    return saxton_rawls(sand_pct, clay_pct, om_pct, policy="strict")


def water_limits(theta_r, theta_s, alpha, n, *, sand=None, clay=None, om_pct=None, policy=None, provenance=False):
    """Source curve/texture limits with explicit strict or legacy floor policy."""
    from .soil_hydraulics import curve_limits
    result = curve_limits(theta_r, theta_s, alpha, n, sand=sand, clay=clay, om_pct=om_pct, policy=policy)
    if not provenance:
        result.pop("hydraulic_provenance")
    return result


def _ssks_cmhr(ksat: float) -> float:
    """DSSAT SSKS (cm/hr), clamped to the column range. *ksat* is already
    back-transformed to linear cm/hr by ``_backtransform``."""
    if pd.isna(ksat):
        return -99.0
    return float(min(999.0, max(0.0, ksat)))


# --------------------------------------------------------------------------- #
# 2. DSSAT .SOL formatter (mirrors soil_soilgrids_online._format_dssat_sol_file)
# --------------------------------------------------------------------------- #
def _format_conductivity(value):
    value = float(value)
    if not np.isfinite(value) or value == -99:
        return "  -99"
    if value < 0:
        raise ValueError("Negative conductivity")
    for digits in range(4, -1, -1):
        token = f"{value:.{digits}f}"
        if token.startswith("0."):
            token = token[1:]
        if len(token) <= 5 and (value == 0 or float(token) > 0):
            return token.rjust(5)
    raise ValueError("Conductivity cannot be represented in the soil field")


def _format_dssat_sol_file(site_data: pd.DataFrame, output_dir: str,
                           source_tag: str = "p50",
                           source_name: str = "POLARIS v1.0") -> None:
    """Write one DSSAT .SOL file from per-layer POLARIS-derived properties."""
    if site_data.empty:
        raise ValueError("No soil layers found for this ID.")
    depths = site_data["depth_bottom"].to_numpy(dtype=float)
    if len(depths) != 6 or sorted(depths.tolist()) != [5, 15, 30, 60, 100, 200]:
        raise ValueError("Incomplete POLARIS profile: expected unique depth bottoms 5,15,30,60,100,200 cm")
    # Columns actually written to the profile; any all-NA among these is fatal.
    critical = ["clay", "silt", "bd"]
    if not np.isfinite(site_data[critical].to_numpy(dtype=float)).all():
        raise ValueError("Critical soil data (clay/silt/bulk density) all NA.")
    if (site_data["bd"] <= 0).any() or ((site_data[["clay", "silt"]] < 0) | (site_data[["clay", "silt"]] > 100)).any().any():
        raise ValueError("Invalid POLARIS bulk density or texture; no profile published")

    if (site_data["clay"] + site_data["silt"] > 100).any():
        raise ValueError("POLARIS clay + silt exceeds 100 percent")
    hydraulic = site_data[["SLLL", "SDUL", "SSAT"]].to_numpy(dtype=float)
    if (not len(hydraulic) or not np.isfinite(hydraulic).all() or
            ((hydraulic[:, 0] < 0) | (hydraulic[:, 0] >= hydraulic[:, 1]) |
             (hydraulic[:, 1] >= hydraulic[:, 2]) | (hydraulic[:, 2] > 1)).any()):
        raise ValueError("Invalid or missing soil hydraulic limits; regenerate from usable source data")
    soil_id = str(site_data["ID"].iloc[0])
    lat = float(site_data["latitude"].iloc[0])
    lon = float(site_data["longitude"].iloc[0])
    os.makedirs(output_dir, exist_ok=True)
    path = os.path.join(output_dir, f"{soil_id}.SOL")

    lines = [
        f"*SOILS: {source_name}",
        f"! Source: {source_name} (statistic={source_tag})",
        "",
        f"*{soil_id[:10]:<10s}  POLARIS       {lat:9.3f} {lon:9.3f}",
        "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
        f" {soil_id[:11]:<11s} {'USA':<11s} {lat:8.3f} {lon:8.3f} ",
        "@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE",
        "    BN   .13     6    .6    73     1     1 IB001 IB001 IB001",
        "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC",
    ]

    site_data = site_data.sort_values("depth_bottom").reset_index(drop=True)
    for _, layer in site_data.iterrows():
        dc = float(layer["depth_center"])
        srgf = max(0.0, math.exp(-0.02 * dc))
        if srgf < 0.02:
            srgf = 0.0
        slhw = layer["ph"] if not pd.isna(layer["ph"]) else -99.0
        lines.append(
            f"{int(layer['depth_bottom']):6d}   -99"
            f" {layer['SLLL']:5.3f} {layer['SDUL']:5.3f} {layer['SSAT']:5.3f}"
            f" {srgf:5.2f} {_format_conductivity(layer['SSKS'])} {layer['bd']:5.2f} {layer['oc_pct']:5.2f}"
            f" {layer['clay']:5.1f} {layer['silt']:5.1f}   -99"
            f"   -99 {slhw:5.1f}   -99   -99   -99"
        )
    lines.append("")
    import tempfile
    from .soil_validation import soil_file_issue
    fd, stage = tempfile.mkstemp(prefix=".profile-", dir=output_dir)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        issue = soil_file_issue(stage)
        if issue:
            raise ValueError(issue)
        os.replace(stage, path)
        from .soil_hydraulics import write_provenance
        write_provenance(site_data, path, source_name)
    finally:
        if os.path.exists(stage): os.unlink(stage)


# --------------------------------------------------------------------------- #
# 3. Tile fetch (GDAL /vsicurl streaming, optional local cache)
# --------------------------------------------------------------------------- #
def _tile_source(var: str, stat: str, depth_label: str, tile: str,
                 cache_dir: Optional[str]) -> str:
    """Return a rasterio-openable path for one (var, stat, depth, tile) GeoTIFF.

    With *cache_dir* the tile is downloaded once and reused (HPC-friendly);
    otherwise it is streamed in place via GDAL /vsicurl (block-level range reads,
    so a small field never downloads the whole ~50 MB tile).
    """
    url = f"{POLARIS_BASE}/{var}/{stat}/{depth_label}/{tile}.tif"
    if not cache_dir:
        return f"/vsicurl/{url}"
    local = os.path.join(cache_dir, var, stat, depth_label, f"{tile}.tif")
    from .provider_cache import cache_file_lock
    os.makedirs(os.path.dirname(local), exist_ok=True)
    with cache_file_lock(local + '.lock'):
        return _cached_tile_source(url, local)


def _cached_tile_source(url, local):
    if os.path.exists(local):
        try:
            import rasterio
            with rasterio.open(local) as src:
                if not src.crs or src.count != 1 or not src.width or not src.height:
                    raise ValueError("Invalid POLARIS raster metadata")
                src.read(1, window=rasterio.windows.Window(0, 0, 1, 1))
        except Exception:
            os.unlink(local)
    if not os.path.exists(local):
        os.makedirs(os.path.dirname(local), exist_ok=True)
        timeout = _polaris_positive_option('POLARIS_TIMEOUT_SEC', 45)
        with requests.get(url, stream=True, timeout=(10, timeout)) as r:
            r.raise_for_status()
            import tempfile
            fd, tmp = tempfile.mkstemp(prefix=".polaris-", suffix=".tif", dir=os.path.dirname(local))
            try:
                with os.fdopen(fd, "wb") as fh:
                    import time
                    started = time.monotonic()
                    for chunk in r.iter_content(chunk_size=1 << 20):
                        if time.monotonic() - started > timeout:
                            raise TimeoutError('POLARIS tile download exceeded time limit')
                        fh.write(chunk)
                import rasterio
                with rasterio.open(tmp) as src:
                    if not src.crs or src.count != 1:
                        raise ValueError("Invalid downloaded POLARIS raster")
                    src.read(1, window=rasterio.windows.Window(0, 0, 1, 1))
                os.replace(tmp, local)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
    return local


def _fetch_polaris(gridfile, id_col: str, stat: str,
                   cache_dir: Optional[str]) -> pd.DataFrame:
    """Sample all POLARIS properties at every grid point, grouped by tile.

    Returns a long DataFrame: ID, prop, depth_bottom, depth_center, value
    (log-scaled props already back-transformed to linear units).
    """
    try:
        import rasterio  # noqa: F401
    except ImportError as exc:
        raise ImportError("rasterio is required for POLARIS. "
                          "Install with: pip install rasterio") from exc
    import rasterio

    gdf = gridfile.to_crs("EPSG:4326")
    lons = gdf.geometry.x.values
    lats = gdf.geometry.y.values
    ids = list(gridfile[id_col])

    # group point indices by the tile that contains them
    tiles: Dict[str, List[int]] = {}
    for i, (la, lo) in enumerate(zip(lats, lons)):
        tiles.setdefault(_polaris_tile(la, lo), []).append(i)

    records = []
    retryable_ids = set()
    for tile, idxs in tiles.items():
        pts = [(float(lons[i]), float(lats[i])) for i in idxs]
        for var in _VARS:
            for d, dlabel in enumerate(_DEPTH_LABELS):
                sampled = None
                src_path = None
                retries = _polaris_positive_option('POLARIS_RETRIES', 3)
                for attempt in range(retries):
                    try:
                        src_path = _tile_source(var, stat, dlabel, tile, cache_dir)
                        from contextlib import nullcontext
                        from .provider_cache import cache_file_lock
                        guard = nullcontext() if src_path.startswith('/vsicurl/') else cache_file_lock(src_path + '.lock')
                        with guard:
                            try:
                                with rasterio.Env(GDAL_HTTP_CONNECTTIMEOUT='10',
                                        GDAL_HTTP_TIMEOUT=str(_polaris_positive_option('POLARIS_TIMEOUT_SEC', 45)),
                                        GDAL_HTTP_MAX_RETRY='0', GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR'), rasterio.open(src_path) as src:
                                    sampled = list(src.sample(_polaris_sample_points(src, pts), masked=True))
                            except Exception:
                                # Remove the failed generation while still holding its lock.
                                if not src_path.startswith('/vsicurl/') and os.path.exists(src_path):
                                    os.unlink(src_path)
                                raise
                        break
                    except Exception as exc:
                        if attempt == retries - 1:
                            warnings.warn(f"POLARIS read failed after {retries} attempts {var}/{stat}/{dlabel}/{tile}: {exc}")
                        else:
                            import time
                            time.sleep(min(2**attempt, 4))
                if sampled is None:
                    retryable_ids.update(str(ids[k]) for k in idxs)
                    continue
                for k, cell in zip(idxs, sampled):
                    v = cell[0] if cell is not None else None
                    if v is None or np.ma.is_masked(v):
                        val = float("nan")
                    else:
                        val = _backtransform(var, float(v))
                    records.append({
                        "ID": ids[k], "prop": var,
                        "depth_bottom": _DEPTH_BOTTOMS[d],
                        "depth_center": _DEPTH_CENTERS[d],
                        "value": val,
                    })
    result = pd.DataFrame(records)
    # Fallback (+1e-4 deg) for points within 1e-3 deg of an integer tile seam
    # that returned all-masked values from the primary tile.
    if not result.empty:
        seam_idxs = [
            i for i, (la, lo) in enumerate(zip(lats, lons))
            if abs(lo - round(lo)) <= 1e-3 or abs(la - round(la)) <= 1e-3
        ]
        if seam_idxs:
            nan_ids = {
                uid for uid in result.groupby("ID")["value"].apply(lambda s: s.isna().all()).loc[lambda s: s].index
            }
            retry_idxs = [i for i in seam_idxs if ids[i] in nan_ids]
            if retry_idxs:
                fb_tiles: Dict[str, List[int]] = {}
                fb_coords: Dict[int, tuple] = {}
                for i in retry_idxs:
                    fx = float(lons[i]) + (1e-4 if abs(lons[i] - round(lons[i])) <= 1e-3 else 0.0)
                    fy = float(lats[i]) + (1e-4 if abs(lats[i] - round(lats[i])) <= 1e-3 else 0.0)
                    fb_coords[i] = (fx, fy)
                    fb_tiles.setdefault(_polaris_tile(fy, fx), []).append(i)
                fb_records = []
                for tile, idxs in fb_tiles.items():
                    pts = [fb_coords[i] for i in idxs]
                    for var in _VARS:
                        for d, dlabel in enumerate(_DEPTH_LABELS):
                            sampled = None
                            retries = _polaris_positive_option('POLARIS_RETRIES', 3)
                            for attempt in range(retries):
                                try:
                                    src_path = _tile_source(var, stat, dlabel, tile, cache_dir)
                                    from contextlib import nullcontext
                                    from .provider_cache import cache_file_lock
                                    guard = nullcontext() if src_path.startswith('/vsicurl/') else cache_file_lock(src_path + '.lock')
                                    with guard:
                                        with rasterio.Env(GDAL_HTTP_CONNECTTIMEOUT='10',
                                                GDAL_HTTP_TIMEOUT=str(_polaris_positive_option('POLARIS_TIMEOUT_SEC', 45)),
                                                GDAL_HTTP_MAX_RETRY='0', GDAL_DISABLE_READDIR_ON_OPEN='EMPTY_DIR'), rasterio.open(src_path) as src:
                                            sampled = list(src.sample(_polaris_sample_points(src, pts), masked=True))
                                    break
                                except Exception:
                                    if attempt < retries - 1:
                                        import time
                                        time.sleep(min(2**attempt, 4))
                            if sampled is None:
                                continue
                            for k, cell in zip(idxs, sampled):
                                v = cell[0] if cell is not None else None
                                val = float("nan") if (v is None or np.ma.is_masked(v)) else _backtransform(var, float(v))
                                fb_records.append({
                                    "ID": ids[k], "prop": var,
                                    "depth_bottom": _DEPTH_BOTTOMS[d],
                                    "depth_center": _DEPTH_CENTERS[d],
                                    "value": val,
                                })
                if fb_records:
                    fb_df = pd.DataFrame(fb_records)
                    filled_ids = set(fb_df.loc[fb_df["value"].notna(), "ID"])
                    if filled_ids:
                        result = pd.concat(
                            [result[~result["ID"].isin(filled_ids)], fb_df[fb_df["ID"].isin(filled_ids)]],
                            ignore_index=True,
                        )
    result.attrs["retryable_ids"] = retryable_ids
    return result


# --------------------------------------------------------------------------- #
# 4. Public entry point
# --------------------------------------------------------------------------- #
def process_soils_polaris(
    gridfile,                 # GeoDataFrame with .geometry and an id column
    soilfile_csv_path: str,
    output_sol_dir: str,
    id_col: str,
    stat: str = "p50",
    cache_dir: Optional[str] = None,
) -> None:
    """Fetch POLARIS soil properties, derive DSSAT physics, and write per-point
    .SOL files plus a mapping CSV. Mirrors ``process_soils_polaris`` in R.

    Parameters
    ----------
    gridfile : GeoDataFrame
        Grid points with geometry and an ``id_col`` column.
    soilfile_csv_path : str
        Output path for the ID -> SOIL_ID mapping CSV.
    output_sol_dir : str
        Directory to receive ``<ID>.SOL`` files.
    id_col : str
        Grid-point ID column.
    stat : str
        POLARIS statistic layer to use. Default ``"p50"`` (median) -- the
        Tier-0 deterministic drop-in. ``"mean"``, ``"p5"`` and ``"p95"`` are
        valid too; building an uncertainty ensemble from p5/p50/p95 is left to
        a higher layer.
    cache_dir : str, optional
        If given, POLARIS tiles are downloaded here once and reused.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_sol_dir, "process_soils_polaris")
    if stat not in ("p50", "mean", "mode", "p5", "p95"):
        raise ValueError(f"Unknown POLARIS statistic: {stat!r}")
    if not hasattr(gridfile, "geometry"):
        raise TypeError("gridfile must be a GeoDataFrame (with .geometry column).")

    print(f"--- POLARIS extraction (statistic={stat}, CONUS 30 m) ---")
    grid_wgs84 = gridfile.to_crs("EPSG:4326").copy()
    grid_wgs84["lon_wgs84"] = grid_wgs84.geometry.x
    grid_wgs84["lat_wgs84"] = grid_wgs84.geometry.y

    tile_keys = [_polaris_tile(p.y, p.x) for p in grid_wgs84.geometry]
    if len(set(tile_keys)) > 1:
        # Publish each complete tile immediately; interruption cannot discard
        # finished points while later remote tiles are still being fetched.
        import tempfile
        mapping_frames = []
        if os.path.exists(soilfile_csv_path) and os.path.getsize(soilfile_csv_path) > 0:
            try:
                mapping_frames.append(pd.read_csv(soilfile_csv_path, dtype=str))
            except pd.errors.EmptyDataError:
                pass
        for tile in dict.fromkeys(tile_keys):
            subset = gridfile.iloc[[i for i, key in enumerate(tile_keys) if key == tile]].copy()
            fd, mapping = tempfile.mkstemp(prefix=".polaris-map-", dir=os.path.dirname(os.path.abspath(soilfile_csv_path)))
            os.close(fd); os.unlink(mapping)
            try:
                process_soils_polaris(subset, mapping, output_sol_dir, id_col, stat, cache_dir)
            except Exception as exc:
                from .spatial_fallback import record_provider_outcome, classify_provider_error
                for pid in subset[id_col].astype(str):
                    record_provider_outcome(output_sol_dir, pid, classify_provider_error(exc), exc)
                warnings.warn(f"POLARIS tile {tile} failed; preserving completed tiles: {exc}")
            finally:
                if os.path.exists(mapping):
                    if os.path.getsize(mapping) > 0:
                        try:
                            mapping_frames.append(pd.read_csv(mapping, dtype=str))
                        except pd.errors.EmptyDataError:
                            pass
                    os.unlink(mapping)
            if mapping_frames:
                merged = pd.concat(mapping_frames, ignore_index=True).drop_duplicates(id_col, keep="last")
                _publish_mapping(merged, soilfile_csv_path, output_sol_dir)
        return

    long_df = _fetch_polaris(gridfile, id_col, stat, cache_dir)
    from .spatial_fallback import record_provider_outcome
    for pid in long_df.attrs.get("retryable_ids", set()):
        record_provider_outcome(output_sol_dir, pid, "retryable", "POLARIS transport/raster read failed")
    if long_df.empty:
        raise RuntimeError("No POLARIS data extracted (coords outside CONUS, or "
                           "the Duke server is unreachable).")

    wide = long_df.pivot_table(index=["ID", "depth_bottom", "depth_center"],
                               columns="prop", values="value",
                               aggfunc="first").reset_index()
    for v in _VARS:
        if v not in wide.columns:
            wide[v] = np.nan

    # drop points with no texture anywhere -> no usable physics
    input_ids = set(long_df["ID"].unique())
    usable = wide.groupby("ID")[["sand", "clay"]].transform(
        lambda s: s.notna().any()).any(axis=1)
    wide = wide[usable].reset_index(drop=True)
    skipped = sorted(input_ids - set(wide["ID"].unique()))
    if skipped:
        print(f"  [warn] {len(skipped)} point(s) had no POLARIS texture and were "
              f"skipped: {', '.join(map(str, skipped[:10]))}"
              + (" ..." if len(skipped) > 10 else ""))
    if wide.empty:
        if long_df.attrs.get("retryable_ids"):
            raise RuntimeError("POLARIS transport/raster read failed; retry required.")
        raise RuntimeError("No usable POLARIS data for any point.")

    # derived organic carbon (om already back-transformed to % by _backtransform)
    wide["oc_pct"] = wide["om"] / 1.724
    wide["SSKS"] = wide["ksat"].apply(_ssks_cmhr)

    coords = grid_wgs84[[id_col, "lon_wgs84", "lat_wgs84"]].rename(
        columns={id_col: "ID", "lon_wgs84": "longitude", "lat_wgs84": "latitude"})
    final_df = wide.merge(coords, on="ID", how="inner")

    # 1. mapping CSV (point ID == soil ID, like the other gridded sources)
    successful_ids = []

    # 2. per-point .SOL files with error logging
    os.makedirs(output_sol_dir, exist_ok=True)
    log_path = os.path.join(output_sol_dir, "soil_processing_errors.log")
    with open(log_path, "a", encoding="utf-8") as lf:
        lf.write(f"Log started: {datetime.now()}\n")

    success = errors = 0
    for uid in final_df["ID"].unique():
        subset = final_df[final_df["ID"] == uid].copy()
        try:
            lim = subset.apply(lambda r: pd.Series(water_limits(
                r["theta_r"], r["theta_s"], r["alpha"], r["n"],
                sand=r["sand"], clay=r["clay"], om_pct=r["om"], provenance=True)), axis=1)
            subset = pd.concat([subset, lim], axis=1)
            _format_dssat_sol_file(subset, output_sol_dir, source_tag=stat)
            successful_ids.append(uid)
            success += 1
        except Exception as exc:
            print(f"SKIPPED: ID {uid} | {exc}")
            with open(log_path, "a", encoding="utf-8") as lf:
                lf.write(f"ID: {uid} | Error: {exc}\n")
            errors += 1

    _publish_mapping(pd.DataFrame({id_col: successful_ids, "SOIL_ID": successful_ids}), soilfile_csv_path, output_sol_dir)
    print(f"POLARIS processing complete. Success: {success}, Errors: {errors}")
    print(f"See {log_path} for any skipped points.")


def _publish_mapping(frame, path, output_sol_dir):
    """Publish only existing validated profiles; preserve old mapping on failure."""
    import tempfile
    from .soil_validation import soil_file_issue
    frame = frame[frame["SOIL_ID"].map(lambda uid: soil_file_issue(os.path.join(output_sol_dir, f"{uid}.SOL")) is None)]
    fd, stage = tempfile.mkstemp(prefix=".polaris-map-", dir=os.path.dirname(os.path.abspath(path)))
    os.close(fd)
    try:
        frame.to_csv(stage, index=False)
        os.replace(stage, path)
    finally:
        if os.path.exists(stage):
            os.unlink(stage)
