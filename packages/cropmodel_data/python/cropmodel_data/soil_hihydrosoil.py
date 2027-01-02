# Soil source: HiHydroSoil v2.0 global hydraulic-property rasters.

import os

import numpy as np
import pandas as pd
from .soil_hydraulics import predictor, supplied_frame

from .soil_raster_common import (
    DEPTHS, coords, find_raster, sample_raster, texture_to_pct, publish_profiles,
)


def _first_existing(root, token_groups, depth):
    for tokens in token_groups:
        p = find_raster(root, tokens, depth)
        if p:
            return p
    return None


def _organic_carbon(om):
    """Organic carbon (%) of one cell; NaN, which skips the point, unless defaults are enabled."""
    try:
        return predictor(om / 1.724, 1.0, "soc_pct")
    except ValueError:
        return np.nan


def _water_limits(df):
    df = supplied_frame(df, "HiHydroSoil v2.0")
    df["bdod"] = (1 - df["SSAT"]) * 2.65
    if ((df["SLLL"] < 0) | (df["SSAT"] > 1)).any():
        raise ValueError("Invalid HiHydroSoil water fractions after scaling")
    return df


def process_soils_hihydrosoil(
    grid_points,
    hihydrosoil_raster_dir: str,
    output_csv_path: str,
    output_sol_dir: str,
    id_col: str = "ID",
    lat_col: str = "LAT",
    long_col: str = "LONG",
    integer_scale: float = 0.0001,
) -> None:
    """Build DSSAT .SOL files from local HiHydroSoil v2.0 GeoTIFF/VRT rasters.

    HiHydroSoil float layers are often distributed as integers scaled by 10000;
    *integer_scale* defaults to 0.0001 for hydraulic layers.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_sol_dir, "process_soils_hihydrosoil")
    if not os.path.isdir(hihydrosoil_raster_dir):
        raise FileNotFoundError(f"HiHydroSoil raster directory not found: {hihydrosoil_raster_dir}")
    ids, lats, lons = coords(grid_points, id_col, lat_col, long_col)
    rows = []
    for dtoken, dbot, dctr in DEPTHS:
        slll = sample_raster(_first_existing(hihydrosoil_raster_dir, [["pf42"], ["pf4.2"], ["pF4.2"]], dtoken), lats, lons, integer_scale)
        sdul_path = _first_existing(hihydrosoil_raster_dir, [["pf25"], ["pf2.5"], ["pF2.5"], ["pf2"], ["pF2"]], dtoken)
        sdul = sample_raster(sdul_path, lats, lons, integer_scale)
        ssat = sample_raster(_first_existing(hihydrosoil_raster_dir, [["thetas"], ["theta_s"], ["sat"]], dtoken), lats, lons, integer_scale)
        ksat = sample_raster(_first_existing(hihydrosoil_raster_dir, [["ksat"], ["conductivity"]], dtoken), lats, lons, integer_scale)
        om = sample_raster(_first_existing(hihydrosoil_raster_dir, [["organic"], ["om"]], dtoken), lats, lons, integer_scale)
        tex = sample_raster(_first_existing(hihydrosoil_raster_dir, [["texture"], ["usda"]], dtoken), lats, lons, 1.0)
        sand = sample_raster(find_raster(hihydrosoil_raster_dir, ["sand"], dtoken), lats, lons)
        clay = sample_raster(find_raster(hihydrosoil_raster_dir, ["clay"], dtoken), lats, lons)
        silt = sample_raster(find_raster(hihydrosoil_raster_dir, ["silt"], dtoken), lats, lons)
        for i, pid in enumerate(ids):
            sa, si, cl = sand[i], silt[i], clay[i]
            if not np.isfinite(sa) or not np.isfinite(si) or not np.isfinite(cl):
                sa, si, cl = texture_to_pct(tex[i])
            bdod = (1.0 - ssat[i]) * 2.65 if np.isfinite(ssat[i]) else np.nan
            rows.append({
                "ID": pid, "latitude": lats[i], "longitude": lons[i],
                "depth_bottom": dbot, "depth_center": dctr,
                "sand": sa, "clay": cl, "silt": si, "bdod": bdod,
                "soc_pct": _organic_carbon(om[i]),
                "dul_source": sdul_path,
                "cfvo": 0.0, "SLLL": slll[i], "SDUL": sdul[i],
                "SSAT": ssat[i],
                # ksat already scaled to cm/day; DSSAT SSKS is cm/h (/24).
                "SSKS": (ksat[i] / 24.0) if np.isfinite(ksat[i]) else np.nan,
            })
    publish_profiles(pd.DataFrame(rows), _water_limits, output_sol_dir, output_csv_path,
                     "HiHydroSoil", "HiHydroSoil v2.0", "local hydraulic rasters", [d[1] for d in DEPTHS],
                     ["sand", "clay", "bdod", "soc_pct", "SLLL", "SDUL", "SSAT"])
