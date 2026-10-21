# Internal helpers for local-raster soil sources.

import glob
import os
import re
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


def _sample(path: Optional[str], lats, lons, scale: float = 1.0):
    if not path:
        return np.full(len(lats), np.nan, dtype=float)
    import rasterio
    from pyproj import Transformer

    out = np.full(len(lats), np.nan, dtype=float)
    with rasterio.open(path) as src:
        if src.crs is None:
            raise ValueError(f"Soil raster has no CRS: {path}")
        dst = src.crs.to_string()
        xs, ys = Transformer.from_crs("EPSG:4326", dst, always_xy=True).transform(lons, lats)
        nodata = src.nodata
        for i, cell in enumerate(src.sample(zip(xs, ys), masked=True)):
            # Some untagged rasters return zero outside their extent, even with
            # masked=True. Check pixel ownership before accepting that value.
            if not np.isfinite([xs[i], ys[i]]).all():
                continue
            row, col = src.index(xs[i], ys[i])
            if not (0 <= row < src.height and 0 <= col < src.width):
                continue
            v = cell[0]
            if v is np.ma.masked or np.ma.is_masked(v):
                continue
            if nodata is not None and float(v) == float(nodata):
                continue
            out[i] = (float(v) * src.scales[0] + src.offsets[0]) * scale
    return out


def complete_profiles(df, expected_depths, required, source_name):
    """Keep whole usable profiles; never turn a missing horizon into a thinner soil."""
    df = df.copy()
    for column in set(required) | {"depth_bottom"}:
        df[column] = pd.to_numeric(df[column], errors="coerce")
    accepted = []
    expected = sorted(expected_depths)
    for pid, profile in df.groupby("ID", sort=False):
        if (sorted(profile.depth_bottom.tolist()) == expected and
                np.isfinite(profile[list(required)].to_numpy(dtype=float)).all()):
            accepted.append(pid)
        else:
            warnings.warn(f"{source_name} point {pid}: incomplete profile; missing required layers/properties")
    if not accepted:
        raise ValueError(f"No complete {source_name} profiles; missing required layers/properties")
    return df[df.ID.isin(accepted)].copy()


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


def write_profiles(df, output_sol_dir, source_name, source_tag):
    os.makedirs(output_sol_dir, exist_ok=True)
    for _, site in df.groupby("ID"):
        _format_dssat_sol_file(site, output_sol_dir, source_name=source_name, source_tag=source_tag)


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
