# Internal helpers for local-raster soil sources.

import glob
import os
import re
import time
import warnings

import numpy as np
import pandas as pd
from typing import Optional

from .soil_soilgrids_online import _calculate_soil_physics, _format_dssat_sol_file

_DEPTHS = [
    ("0_5", 5, 2.5),
    ("5_15", 15, 10.0),
    ("15_30", 30, 22.5),
    ("30_60", 60, 45.0),
    ("60_100", 100, 80.0),
    ("100_200", 200, 150.0),
]


def _find_raster(root: str, tokens, depth_token: Optional[str] = None) -> Optional[str]:
    tokens = [str(t).lower() for t in tokens]
    def token_match(token, name):
        pattern = r"(?<![a-z0-9])" + re.escape(token) + r"(?![a-z0-9])"
        return re.search(pattern, name) is not None
    depth_pattern = None if depth_token is None else (
        r"(?<![a-z0-9])" + re.escape(depth_token.lower()).replace("_", "[_-]") + r"(?:cm)?(?![a-z0-9])")
    matches = []
    for f in sorted(glob.glob(os.path.join(root, "**", "*"), recursive=True)):
        if not f.lower().endswith((".tif", ".tiff", ".vrt")):
            continue
        base = os.path.basename(f).lower()
        if all(token_match(t, base) for t in tokens) and (depth_pattern is None or re.search(depth_pattern, base)):
            matches.append(f)
    if len(matches) > 1:
        raise ValueError(f"Ambiguous soil rasters for {tokens}, depth {depth_token}: {matches}")
    return matches[0] if matches else None


def _cells(src, lats, lons, bands=1):
    """Stored values of the first *bands* bands at each point: (points, bands).

    NaN where a point lies outside the grid or on a cell without data. Points are
    read block by block, so that each block is fetched and decoded once.
    """
    from pyproj import Transformer
    if src.crs is None:
        raise ValueError(f"Soil raster has no CRS: {src.name}")
    xs, ys = Transformer.from_crs("EPSG:4326", src.crs.to_string(), always_xy=True).transform(
        np.asarray(lons, dtype=float), np.asarray(lats, dtype=float))
    out = np.full((len(xs), bands), np.nan, dtype=float)
    # Some untagged rasters return zero outside their extent, even with
    # masked=True. Check pixel ownership before reading.
    inside = []
    for i in np.flatnonzero(np.isfinite(xs) & np.isfinite(ys)):
        row, col = src.index(xs[i], ys[i])
        if 0 <= row < src.height and 0 <= col < src.width:
            height, width = src.block_shapes[0]
            inside.append((row // height, col // width, i))
    order = [i for _, _, i in sorted(inside)]
    cells = src.sample([(xs[i], ys[i]) for i in order], indexes=list(range(1, bands + 1)), masked=True)
    for i, cell in zip(order, cells):
        out[i] = np.ma.asarray(cell, dtype=float).filled(np.nan)
    if src.nodata is not None:
        out[out == src.nodata] = np.nan
    return out


def _sample(path: Optional[str], lats, lons, scale: float = 1.0):
    if not path:
        return np.full(len(lats), np.nan, dtype=float)
    import rasterio
    with rasterio.open(path) as src:
        return (_cells(src, lats, lons)[:, 0] * src.scales[0] + src.offsets[0]) * scale


def sample_remote(url, lats, lons, bands=1, connections=4, attempts=4, delay_seconds=5):
    """``_cells`` of a GeoTIFF on a web server, over up to *connections* connections.

    A file that cannot be read after the retries raises ``ProviderConnectivityError``:
    an outage must never look like a place without soil data.
    """
    import rasterio
    from concurrent.futures import ThreadPoolExecutor
    from .provider_retry import ProviderConnectivityError

    lats, lons = np.asarray(lats, dtype=float), np.asarray(lons, dtype=float)

    def read(part):
        for attempt in range(attempts):
            try:
                with rasterio.Env(GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR", GDAL_HTTP_CONNECTTIMEOUT="30",
                                  GDAL_HTTP_TIMEOUT="120", CPL_VSIL_CURL_NON_CACHED="/vsicurl/" + url if attempt else ""):
                    with rasterio.open("/vsicurl/" + url) as src:
                        return _cells(src, lats[part], lons[part], bands)
            except (rasterio.errors.RasterioError, OSError) as exc:
                if attempt + 1 == attempts:
                    raise ProviderConnectivityError(f"Connection failed or file unreadable after {attempts} attempts: {url}: {exc}") from exc
                print(f"Reading {url} failed ({exc}); retry {attempt + 2}/{attempts}")
                time.sleep(delay_seconds * 2 ** attempt)

    # Neighbours share file blocks, so each connection gets one contiguous strip.
    parts = [p for p in np.array_split(np.lexsort((lons, lats)), min(connections, len(lats) // 10 + 1)) if len(p)]
    out = np.full((len(lats), bands), np.nan, dtype=float)
    with ThreadPoolExecutor(max_workers=max(1, len(parts))) as pool:
        for part, values in zip(parts, pool.map(read, parts)):
            out[part] = values
    return out


def publish_profiles(df, convert, output_sol_dir, output_csv_path, label, source_name, source_tag,
                     expected_depths=None, required=()):
    """Write a .SOL file for every usable profile, and the mapping of those points.

    *convert* adds the DSSAT water limits. A point with a missing horizon or unusable
    values is skipped and recorded as "no data": it neither becomes a thinner soil nor
    stops the other points. Raises only when no point is usable. Returns the written IDs.
    """
    from .spatial_fallback import record_provider_outcome
    df = df.copy()
    for column in set(required) | {"depth_bottom"}:
        df[column] = pd.to_numeric(df[column], errors="coerce")
    sites, skipped = {}, {}
    for pid, site in df.groupby("ID", sort=False):
        if expected_depths is None or (
                sorted(site.depth_bottom.tolist()) == sorted(expected_depths) and
                np.isfinite(site[list(required)].to_numpy(dtype=float)).all()):
            sites[pid] = site
        else:
            skipped[pid] = "incomplete profile; missing required layers/properties"
    incomplete = len(skipped)
    if sites:
        try:    # together, because a transfer-function model is slow to start
            converted = convert(pd.concat(sites.values()))
            sites = dict(tuple(converted.groupby("ID", sort=False)))
        except ValueError:
            for pid, site in list(sites.items()):
                try:
                    sites[pid] = convert(site)
                except ValueError as exc:
                    skipped[pid] = str(exc)
                    del sites[pid]
    written = []
    for pid, site in sites.items():
        try:
            _format_dssat_sol_file(site, output_sol_dir, source_name=source_name, source_tag=source_tag)
            written.append(pid)
        except ValueError as exc:
            skipped[pid] = str(exc)
    for pid, reason in skipped.items():
        warnings.warn(f"{label} point {pid}: {reason}")
        if written or len(skipped) == incomplete:    # otherwise the settings may be at fault
            record_provider_outcome(output_sol_dir, pid, "no_data", reason)
    if not written and len(skipped) == incomplete:
        raise ValueError(f"No complete {label} profiles: no data for the required layers/properties")
    if not written:
        raise ValueError(f"No usable {label} profiles; the last point failed with: {list(skipped.values())[-1]}")
    write_mapping(written, output_csv_path)
    return written


def _coords(grid_points, id_col, lat_col="LAT", long_col="LONG"):
    if hasattr(grid_points, "geometry") and grid_points.geometry.notna().any():
        g = grid_points.to_crs("EPSG:4326")
        lats = g.geometry.y.values.astype(float)
        lons = g.geometry.x.values.astype(float)
    else:
        g = pd.DataFrame(grid_points)
        lats = g[lat_col].astype(float).values
        lons = g[long_col].astype(float).values
    ids = g[id_col].astype(str).values
    return ids, lats, lons


def _texture_to_pct(cls):
    table = {
        1: (92, 5, 3), 2: (82, 12, 6), 3: (65, 25, 10), 4: (43, 39, 18),
        5: (20, 65, 15), 6: (10, 80, 10), 7: (52, 7, 41), 8: (45, 15, 40),
        9: (32, 34, 34), 10: (20, 40, 40), 11: (10, 34, 56), 12: (22, 20, 58),
    }
    if np.isnan(cls):
        return np.nan, np.nan, np.nan
    return table.get(int(round(cls)), (np.nan, np.nan, np.nan))


def write_mapping(ids, output_csv_path):
    from .weather_gridded_common import atomic_write_weather
    atomic_write_weather(output_csv_path, pd.DataFrame({"ID": ids, "SOIL_ID": ids}).to_csv(index=False))


def add_physics_texture(df):
    from .soil_hydraulics import resolve_frame
    return resolve_frame(df)


def normalize_bd(values, units="g/cm3"):
    scales = {"g/cm3": 1.0, "cg/cm3": 0.01, "kg/m3": 0.001}
    if units not in scales:
        raise ValueError(f"Unsupported bulk-density units: {units}")
    return np.asarray(values, dtype=float) * scales[units]


DEPTHS = _DEPTHS
find_raster = _find_raster
sample_raster = _sample
coords = _coords
texture_to_pct = _texture_to_pct
