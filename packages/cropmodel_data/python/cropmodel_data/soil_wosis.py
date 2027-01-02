# Soil source: processed WoSIS point profiles.

import os
import numpy as np
import pandas as pd

from .soil_raster_common import add_physics_texture, publish_profiles


def _nearest(gp_lats, gp_lons, soil_lats, soil_lons):
    R = 6371000.0
    idx = []
    for la, lo in zip(gp_lats, gp_lons):
        dlat = np.radians(soil_lats - la)
        dlon = np.radians(soil_lons - lo)
        a = np.sin(dlat / 2) ** 2 + np.cos(np.radians(la)) * np.cos(np.radians(soil_lats)) * np.sin(dlon / 2) ** 2
        idx.append(int(np.argmin(2 * R * np.arcsin(np.sqrt(a)))))
    return np.array(idx)


def process_soils_wosis(
    grid_points,
    wosis_profile_csv: str,
    output_csv_path: str,
    output_sol_dir: str,
    id_col: str = "ID",
    lat_col: str = "LAT",
    long_col: str = "LONG",
    max_distance_km: float = 100.0,
) -> None:
    """Build DSSAT .SOL files from a processed WoSIS layer CSV.

    Required CSV columns: profile_id, latitude, longitude, depth_bottom, sand,
    clay, silt, bdod, soc_pct. Raw WoSIS exports should be harmonized to this
    schema before calling the backend.
    """
    from .provider_cache import prepare_provider_output
    from .spatial_fallback import record_provider_outcome
    prepare_provider_output(output_sol_dir, "process_soils_wosis")
    if not os.path.exists(wosis_profile_csv):
        raise FileNotFoundError(wosis_profile_csv)
    src = pd.read_csv(wosis_profile_csv)
    required = ["profile_id", "latitude", "longitude", "depth_bottom", "sand", "clay", "silt", "bdod", "soc_pct"]
    missing = [c for c in required if c not in src.columns]
    if missing:
        raise ValueError(f"WoSIS processed CSV missing columns: {missing}")
    if src.empty or not np.isfinite(src[["latitude", "longitude"]].to_numpy(dtype=float)).all():
        raise ValueError("WoSIS requires finite source profile coordinates")
    gp = grid_points.to_crs("EPSG:4326") if hasattr(grid_points, "geometry") else pd.DataFrame(grid_points)
    if hasattr(gp, "geometry"):
        gp_lats = gp.geometry.y.values.astype(float); gp_lons = gp.geometry.x.values.astype(float)
    else:
        gp_lats = gp[lat_col].astype(float).values; gp_lons = gp[long_col].astype(float).values
    ids = gp[id_col].astype(str).values
    heads = src.drop_duplicates("profile_id")
    ni = _nearest(gp_lats, gp_lons, heads["latitude"].values, heads["longitude"].values)
    selected = heads.iloc[ni]
    a = np.sin(np.radians(selected["latitude"].values - gp_lats)/2)**2 + np.cos(np.radians(gp_lats))*np.cos(np.radians(selected["latitude"].values))*np.sin(np.radians(selected["longitude"].values-gp_lons)/2)**2
    distances = 6371 * 2 * np.arcsin(np.sqrt(np.clip(a, 0, 1)))
    if not np.isfinite(max_distance_km) or max_distance_km <= 0:
        raise ValueError("max_distance_km must be finite and positive")
    near = np.isfinite(distances) & (distances <= max_distance_km)
    if not near.all():
        print(f"{(~near).sum()} of {len(ids)} points have no source profile within {max_distance_km:g} km and get no soil.")
        for pid in ids[~near]:
            record_provider_outcome(output_sol_dir, pid, "no_data", "Nearest WoSIS profile exceeds max_distance_km")
    if not near.any():
        raise ValueError("Nearest WoSIS profile exceeds max_distance_km for every point; no soil written")
    layers = dict(tuple(src.groupby(src["profile_id"].astype(str), sort=False)))
    rows = []
    for pid, src_id in zip(ids[near], selected["profile_id"].astype(str).values[near]):
        sub = layers[src_id].copy()
        sub["ID"] = pid
        sub = sub.sort_values("depth_bottom")
        if "depth_center" not in sub:
            tops = sub.get("depth_top", sub["depth_bottom"].shift(1, fill_value=0))
            # Overlapping horizons give no centre, and the .SOL writer then skips the point.
            ordered = (sub["depth_bottom"] > tops).all()
            sub["depth_center"] = (tops + sub["depth_bottom"]) / 2 if ordered else np.nan
        sub["cfvo"] = sub.get("cfvo", 0.0)
        rows.append(sub)
    written = publish_profiles(pd.concat(rows, ignore_index=True), add_physics_texture, output_sol_dir, output_csv_path,
                               "WoSIS", "WoSIS processed point profiles", "nearest processed profile")
    matches = pd.DataFrame({"ID": ids, "profile_id": selected["profile_id"].values, "distance_km": distances})
    matches[matches["ID"].isin(written)].to_csv(output_csv_path + ".provenance.csv", index=False)
