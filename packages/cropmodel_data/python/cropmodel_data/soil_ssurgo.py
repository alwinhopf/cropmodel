# File: soil_ssurgo.py
# Python port of soil_ssurgo.R
#
# Queries USDA SSURGO via the Soil Data Access (SDA) REST API, calculates
# DSSAT-ready soil physics using Saxton & Rawls (2006), and writes individual
# per-point .SOL files plus a mapping CSV.
#
# SDA REST endpoint: https://sdmdataaccess.nrcs.usda.gov/Tabular/post.rest
# Spatial SQL function: SDA_Get_Mukey_from_intersection_with_WktWgs84

from .weather_format import format_wth_value

import math
import os
import time
import warnings
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Optional, Tuple

import numpy as np
import pandas as pd
import requests

from .soil_sda_batch import (
    BEDROCK_SQL,
    HORIZON_SQL,
    MAPUNIT_NAME_SQL,
    POINTS_PER_BLOCK,
    blocks,
    mapunit_tables,
    point_mukeys,
    rows_for,
)

try:
    from tqdm import tqdm
    _HAS_TQDM = True
except ImportError:
    _HAS_TQDM = False

_SDA_URL = "https://SDMDataAccess.sc.egov.usda.gov/Tabular/post.rest"

# Standard SSURGO layer depth ranges (cm top, cm bottom)
_LAYER_RANGES = [
    (0, 5), (5, 20), (20, 35), (35, 50), (50, 65), (65, 80),
    (80, 95), (95, 110), (110, 125), (125, 140), (140, 155),
    (155, 170), (170, 185), (185, 200),
]


# ---------------------------------------------------------------------------
# SDA query helpers
# ---------------------------------------------------------------------------

def _sda_query_result(sql: str, max_retries: int = 3, delay: float = 5.0) -> dict:
    """POST a SQL query to SDA and return {ok, data, error}.

    Keep the original error text so per-point SSURGO failures can be logged with
    useful causes instead of disappearing as silent ``None`` values.
    """
    last_error = None
    for attempt in range(max_retries):
        try:
            r = requests.post(
                _SDA_URL,
                data={"query": sql, "format": "json+columnname"},
                timeout=120,
            )
            r.raise_for_status()
            payload = r.json()
            table = payload.get("Table")
            if not table:
                return {"ok": True, "data": None, "error": None}
            rows = table[1:]  # first row is headers
            cols = table[0]
            return {"ok": True, "data": pd.DataFrame(rows, columns=cols), "error": None}
        except Exception as exc:
            last_error = str(exc)
            if attempt < max_retries - 1:
                time.sleep(delay)
    return {"ok": False, "data": None, "error": last_error or "unknown SDA query error"}


def _sda_query(sql: str, max_retries: int = 3, delay: float = 5.0) -> Optional[pd.DataFrame]:
    """POST a SQL query to SDA and return a DataFrame, or None on failure."""
    res = _sda_query_result(sql, max_retries=max_retries, delay=delay)
    if not res["ok"] and res["error"]:
        warnings.warn(f"SDA query failed: {res['error']}")
    return res["data"]


def _sda_spatial_mukeys(lat: float, lon: float,
                         max_retries: int = 3, delay: float = 5.0) -> Optional[list]:
    """Return list of mukeys intersecting the given WGS84 point."""
    wkt = f"POINT({lon} {lat})"
    sql = f"SELECT mukey FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('{wkt}')"
    df = _sda_query(sql, max_retries=max_retries, delay=delay)
    if df is None or df.empty:
        return None
    return df["mukey"].dropna().tolist()


def _mapunit_rows(mukeys, table: str, prefetched: Optional[dict] = None) -> dict:
    """{ok, data, error} for the "bedrock" or "horizons" rows of *mukeys*.

    Uses the block prefetch when it answered every key, otherwise queries SDA.
    """
    rows = rows_for(prefetched, table, mukeys)
    if rows is not None:
        return {"ok": True, "data": rows, "error": None}
    sql = {"bedrock": BEDROCK_SQL, "horizons": HORIZON_SQL}[table]
    return _sda_query_result(sql.format(keys=_format_in(mukeys)))


def _mapunit_names(mukeys, prefetched: Optional[dict] = None) -> dict:
    """Return mukey -> muname for diagnostics when a map unit has no horizons."""
    df = rows_for(prefetched, "names", mukeys)
    if df is None:
        df = _sda_query(MAPUNIT_NAME_SQL.format(keys=_format_in(mukeys)))
    if df is None or df.empty or "muname" not in df.columns:
        return {}
    return {
        str(row["mukey"]): str(row["muname"])
        for _, row in df.iterrows()
        if pd.notna(row.get("mukey"))
    }


def _failure(ID: str, lat: float, lon: float, reason: str) -> dict:
    return {
        "_fail": True,
        "ID": ID,
        "latitude": lat,
        "longitude": lon,
        "reason": reason,
    }


def _format_in(values) -> str:
    """Format a list as SQL IN clause: ('a','b','c')."""
    cleaned = list({str(v) for v in values if v is not None})
    if not cleaned:
        return "('')"
    inner = ",".join(f"'{v}'" for v in cleaned)
    return f"({inner})"


# ---------------------------------------------------------------------------
# Soil physics: Saxton & Rawls (2006)
# ---------------------------------------------------------------------------

def _saxton_rawls(sand_pct, clay_pct, om_pct):
    from .soil_hydraulics import saxton_rawls
    result = saxton_rawls(sand_pct, clay_pct, om_pct)
    return tuple(result[k] for k in ("SLLL", "SDUL", "SSAT"))


def _saxton_rawls_ssks(theta_s: float, theta_33: float, theta_1500: float,
                       cf: float = 0.0, bd: float = 1.4) -> float:
    # bd retained for API compatibility; cf is a volume fraction.
    from .soil_hydraulics import saxton_conductivity
    return saxton_conductivity(theta_s, theta_33, theta_1500, cf)


# ---------------------------------------------------------------------------
# Weighted soil property aggregation per layer
# ---------------------------------------------------------------------------

_LAYER_MEANS = {"clay_pct": "claytotal_r", "sand_pct": "sandtotal_r",
                "om_pct": "om_r", "bulk_density": "dbthirdbar_r"}
_LAYER_RETENTION = ("wfifteenbar_r", "wthirdbar_r", "wtenthbar_r", "wsatiated_r")


def _horizon_arrays(props_df: pd.DataFrame) -> dict:
    """Numeric horizon columns as float arrays, converted once per profile."""
    def numeric(column):
        return pd.to_numeric(props_df[column], errors="coerce").to_numpy(dtype=float, na_value=np.nan)
    arrays = {c: numeric(c) for c in ("hzdept_r", "hzdepb_r", "comppct_r", *_LAYER_MEANS.values())}
    arrays.update({c: numeric(c) for c in _LAYER_RETENTION if c in props_df})
    return arrays


def _aggregate_layer(arrays: dict, top_cm: float, bot_cm: float) -> Optional[dict]:
    """Thickness x component-percentage means for one depth interval, or None."""
    thickness = np.minimum(arrays["hzdepb_r"], bot_cm) - np.maximum(arrays["hzdept_r"], top_cm)
    inside = thickness > 0
    w = (thickness * arrays["comppct_r"])[inside]
    if np.nansum(w) == 0:  # no overlapping horizon, or no usable weight
        return None
    relevant = np.isfinite(w) & (w > 0)

    def weighted(column):
        values = arrays[column][inside]
        good = np.isfinite(values) & relevant
        return float((values[good] * w[good]).sum() / w[good].sum()) if good.any() else np.nan

    def retention(column):
        if column not in arrays:
            return np.nan
        values = arrays[column][inside]
        # Partial component/horizon coverage is not a whole-layer observation.
        good = np.isfinite(values) & (values > 0) & (values <= 100)
        return weighted(column) if good[relevant].all() else np.nan

    return {**{name: weighted(column) for name, column in _LAYER_MEANS.items()},
            **{column: retention(column) for column in _LAYER_RETENTION}}


def _calc_layer_props(props_df: pd.DataFrame,
                      top_cm: float, bot_cm: float) -> Optional[pd.Series]:
    """
    Compute component-percentage-weighted average clay, sand, OM, and bulk
    density for the depth interval [top_cm, bot_cm].  Returns None if no
    horizons overlap.
    """
    layer = _aggregate_layer(_horizon_arrays(props_df), top_cm, bot_cm)
    return None if layer is None else pd.Series(layer)


# ---------------------------------------------------------------------------
# DSSAT .SOL file writer
# ---------------------------------------------------------------------------

def _write_sol(profile: pd.DataFrame, output_dir: str) -> None:
    """Write one DSSAT .SOL file from a profile DataFrame."""
    _validate_usda_profile(profile)
    soil_id = str(profile["ID"].iloc[0])
    lat = profile["latitude"].iloc[0]
    lon = profile["longitude"].iloc[0]
    path = os.path.join(output_dir, f"{soil_id}.SOL")
    from .soil_validation import soil_file_issue
    if soil_file_issue(path) is None:
        return

    lines = [
        "*SOILS: USA SSURGO Soil Profiles",
        "! Generated from SSURGO database",
        "",
        f"*{soil_id:<10s}  {'SSURGO':<11s} {'-99':<5s} {profile['depth_bottom'].max():5.0f} SSURGO profile",
        "@SITE        COUNTRY          LAT     LONG SCS FAMILY",
        f" {soil_id:<11s} {'USA':<11s} {lat:8.3f} {lon:8.3f} ",
        "@ SCOM  SALB  SLU1  SLDR  SLRO  SLNF  SLPF  SMHB  SMPX  SMKE",
        "    BN   .13     6    .6    73     1     1 IB001 IB001 IB001",
        "@  SLB  SLMH  SLLL  SDUL  SSAT  SRGF  SSKS  SBDM  SLOC  SLCL  SLSI  SLCF  SLNI  SLHW  SLHB  SCEC  SADC",
    ]

    for _, layer in profile.sort_values("depth_bottom").iterrows():
        slll = f"{layer['SLLL']:5.3f}"
        if slll.startswith("0."):
            slll = " " + slll[1:]
        sdul = f"{layer['SDUL']:5.3f}"
        if sdul.startswith("0."):
            sdul = " " + sdul[1:]
        ssat = f"{layer['SSAT']:5.3f}"
        if ssat.startswith("0."):
            ssat = " " + ssat[1:]

        depth = int(layer["depth_bottom"])
        depth_str = f"{depth:6d}" if depth >= 10 else f"{depth:6d}"
        om_sloc = layer["om_pct"] / 1.724  # OM → SOC
        ssks_val = pd.to_numeric(layer.get("SSKS"), errors="coerce")
        ssks_val = float(ssks_val) if pd.notna(ssks_val) and np.isfinite(ssks_val) and ssks_val > 0 else None
        ssks_str = format_wth_value(min(999.0, ssks_val), 2) if ssks_val is not None else "   -99"
        lines.append(
            f"{depth_str}   -99 {slll} {sdul} {ssat}  1.00{ssks_str}"
            f" {layer['bulk_density']:5.2f} {om_sloc:5.2f}"
            f" {layer['clay_pct']:5.1f} {layer['silt_pct']:5.1f}"
            f"   -99   -99   -99   -99   -99   -99"
        )
    lines.append("")

    from .weather_gridded_common import atomic_write_weather
    atomic_write_weather(path, "\n".join(lines) + "\n")
    from .soil_hydraulics import write_provenance
    write_provenance(profile, path, "USDA")


# ---------------------------------------------------------------------------
# Per-point worker
# ---------------------------------------------------------------------------

def _process_point(args: dict):
    """Query SSURGO for one point and write its .SOL file."""
    ID = args["ID"]
    lat = args["lat"]
    lon = args["lon"]
    output_dir = args["output_dir"]

    # Skip if already written
    from .soil_validation import soil_file_issue
    if soil_file_issue(os.path.join(output_dir, f"{ID}.SOL")) is None:
        return None

    # 1. Spatial query → mukeys
    prefetched = args.get("prefetched")
    mukeys = args.get("mukeys")  # None: not prefetched; []: SDA found no map unit
    if mukeys is None:
        wkt = f"POINT({lon} {lat})"
        spatial_res = _sda_query_result(
            f"SELECT mukey FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('{wkt}')"
        )
        if not spatial_res["ok"]:
            return _failure(ID, lat, lon, f"network: SDA spatial query failed ({spatial_res['error']})")
        spatial_df = spatial_res["data"]
        mukeys = [] if spatial_df is None or spatial_df.empty else spatial_df["mukey"].dropna().tolist()
    if not mukeys:
        return _failure(ID, lat, lon, "no-coverage: no SSURGO map unit at this location (outside surveyed area / offshore)")

    # 2. Bedrock depth
    bed_res = _mapunit_rows(mukeys, "bedrock", prefetched)
    if not bed_res["ok"]:
        # An unknown depth must not become a valid-looking 200 cm profile.
        return _failure(ID, lat, lon, f"network: SDA bedrock query failed ({bed_res['error']})")
    bed_df = bed_res["data"]
    bedrock_depth = 200.0
    if bed_df is not None and not bed_df.empty:
        brd = pd.to_numeric(bed_df["brockdepmin"], errors="coerce").dropna()
        if not brd.empty:
            bedrock_depth = float(brd.min())
    if not math.isfinite(bedrock_depth) or bedrock_depth <= 0:
        bedrock_depth = 200.0  # 0 cm is a rock outcrop beside the soil, not the soil's own depth

    # 3. Determine valid layers up to bedrock
    valid_layers = [(t, min(b, bedrock_depth))
                    for t, b in _LAYER_RANGES if t < bedrock_depth]
    if not valid_layers:
        valid_layers = [(0.0, bedrock_depth)]

    # 4. Query horizon properties
    prop_res = _mapunit_rows(mukeys, "horizons", prefetched)
    if not prop_res["ok"]:
        return _failure(ID, lat, lon, f"network: SDA horizon query failed ({prop_res['error']})")
    props_df = prop_res["data"]
    if props_df is None or props_df.empty:
        names = _mapunit_names(mukeys, prefetched)
        muname = "; ".join(
            sorted({v for v in names.values() if v and v.lower() != "nan"})
        )
        mukey_label = ", ".join(map(str, mukeys))
        suffix = f" [{muname}]" if muname else ""
        return _failure(
            ID, lat, lon,
            f"no-soil: map unit has no soil horizons{suffix} — typically Water / Urban / Pits / Rock outcrop (mukey {mukey_label})",
        )

    from .soil_hydraulics import predictor, usda_layer, usda_conductivity
    # Hydraulic aggregation
    horizons = _horizon_arrays(props_df)
    layer_rows = []
    for (top, bot) in valid_layers:
        agg = _aggregate_layer(horizons, top, bot)
        if agg is None:
            continue
        clay = predictor(agg["clay_pct"], 20, "clay_pct")
        sand = predictor(agg["sand_pct"], 40, "sand_pct")
        om = predictor(agg["om_pct"], 1, "om_pct")
        bd = predictor(agg["bulk_density"], 1.4, "bulk_density")
        silt = max(0.0, 100.0 - clay - sand)

        hydraulic = usda_layer(agg, sand, clay, om)
        SLLL, SDUL, SSAT = (hydraulic[k] for k in ("SLLL", "SDUL", "SSAT"))
        SSKS = usda_conductivity(agg, hydraulic, sand, clay, om)
        layer_rows.append({
            "ID": ID, "latitude": lat, "longitude": lon,
            "depth_top": top, "depth_bottom": bot,
            "clay_pct": clay, "sand_pct": sand, "silt_pct": silt,
            "om_pct": om, "bulk_density": bd,
            "SLLL": SLLL, "SDUL": SDUL, "SSAT": SSAT,
            "SSKS": SSKS, "hydraulic_provenance": hydraulic["hydraulic_provenance"],
        })

    if not layer_rows:
        names = _mapunit_names(mukeys, prefetched)
        muname = "; ".join(
            sorted({v for v in names.values() if v and v.lower() != "nan"})
        )
        return _failure(
            ID, lat, lon,
            f"no-layers: horizon data present but no usable layers after depth filtering (bedrock {bedrock_depth:g} cm; muname {muname or 'unknown'})",
        )

    profile_df = pd.DataFrame(layer_rows)
    _write_sol(profile_df, output_dir)
    return profile_df


def _record_failures(output_dir: str, failures: list) -> None:
    """Record *failures* beside the .SOL files.

    The spatial fallback may move a point without usable soil data, but never one
    that a service or an unexpected error stopped.
    """
    from .spatial_fallback import record_provider_outcome
    for failure in failures:
        retry = failure["reason"].startswith(("network:", "worker_error:"))
        record_provider_outcome(output_dir, failure["ID"], "retryable" if retry else "no_data", failure["reason"])


def _prefetch_block(tasks: list) -> bool:
    """Attach batched SDA answers to *tasks*: three queries instead of three per point.

    A single point keeps the plain per-point queries. Returns True when no point
    needs the network any more.
    """
    if len(tasks) < 2:
        return False
    found = point_mukeys([(t["lat"], t["lon"]) for t in tasks], _sda_query_result)
    mukeys = {k for keys in found.values() for k in keys}
    tables = mapunit_tables(mukeys, _sda_query_result)
    for i, task in enumerate(tasks):
        task.update(mukeys=found.get(i), prefetched=tables)
    return len(found) == len(tasks) and mukeys <= tables["bedrock"].keys() & tables["horizons"].keys()


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def process_soils_ssurgo(
    grid_points,              # GeoDataFrame
    output_dir_csv: str,
    output_dir_individual: str,
    n_cores: int,
    id_col: str,
    lat_col: str,
    long_col: str,
    format_sql_func=None,     # kept for API compat; unused internally
) -> bool:
    """
    Query SSURGO for every point in *grid_points*, write per-point .SOL files
    to *output_dir_individual*, and append a mapping CSV to *output_dir_csv*.
    Mirrors the R ``process_soils_ssurgo`` function including smart-resume.
    """
    from .provider_cache import prepare_provider_output
    prepare_provider_output(output_dir_individual, "process_soils_ssurgo")
    import geopandas as gpd

    print("Starting SSURGO Processing (Smart Resume Mode)...")
    os.makedirs(output_dir_individual, exist_ok=True)

    # --- Smart resume: skip points that already have a .SOL file ---
    existing = {
        os.path.splitext(f)[0]
        for f in os.listdir(output_dir_individual)
        if f.endswith(".SOL")
    }

    # Build task list from GeoDataFrame
    gdf = grid_points.copy()
    if hasattr(gdf, "geometry"):
        import geopandas as gpd
        gdf = gdf.to_crs("EPSG:4326")
        gdf[lat_col] = gdf.geometry.y
        gdf[long_col] = gdf.geometry.x

    from .soil_validation import soil_file_issue, publish_soil_layers
    existing = {uid for uid in existing if soil_file_issue(os.path.join(output_dir_individual, f"{uid}.SOL")) is None}
    all_ids = gdf[id_col].astype(str).tolist()
    missing_mask = [str(pid) not in existing for pid in all_ids]
    to_process = gdf[missing_mask].reset_index(drop=True)

    n_total = len(all_ids)
    n_skip = n_total - len(to_process)
    n_proc = len(to_process)
    print(f"Resume Check: Found {n_skip} existing profiles. Processing {n_proc} remaining.")

    if n_proc == 0:
        print("All soil profiles already exist. Skipping SSURGO processing.")
        return True

    CHUNK_SIZE = 10_000
    num_chunks = math.ceil(n_proc / CHUNK_SIZE)
    print(f"Processing {n_proc} points in {num_chunks} chunk(s)...")

    csv_header_written = os.path.exists(output_dir_csv)
    failures = []

    for chunk_i in range(num_chunks):
        s = chunk_i * CHUNK_SIZE
        e = min((chunk_i + 1) * CHUNK_SIZE, n_proc)
        chunk = to_process.iloc[s:e]
        print(f"  > Chunk {chunk_i+1}/{num_chunks} (Points {s+1} – {e})")

        tasks = [
            {"ID": str(row[id_col]),
             "lat": float(row[lat_col]),
             "lon": float(row[long_col]),
             "output_dir": output_dir_individual}
            for _, row in chunk.iterrows()
        ]

        results = []
        progress = tqdm(total=len(tasks), desc=f"Chunk {chunk_i+1}", unit="pt") if _HAS_TQDM else None

        for block in blocks(tasks, POINTS_PER_BLOCK):
            # Threads only help points that still wait for SDA; they slow the CPU work.
            workers = 1 if _prefetch_block(block) else min(n_cores, 16)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                future_map = {pool.submit(_process_point, t): t["ID"] for t in block}
                for fut in as_completed(future_map):
                    pid = future_map[fut]
                    try:
                        res = fut.result()
                        if isinstance(res, dict) and res.get("_fail"):
                            failures.append(res)
                        elif res is not None:
                            results.append(res)
                    except Exception as exc:
                        failures.append(_failure(str(pid), math.nan, math.nan, f"{'invalid_data' if isinstance(exc, ValueError) else 'worker_error'}: worker failed ({exc})"))
                    if progress is not None:
                        progress.update()
        if progress is not None:
            progress.close()

        if results:
            chunk_df = pd.concat(results, ignore_index=True)
            publish_soil_layers(chunk_df, output_dir_csv)
            csv_header_written = True

    if failures:
        _record_failures(output_dir_individual, failures)
        fail_df = pd.DataFrame(failures)[["ID", "latitude", "longitude", "reason"]]
        base = os.path.splitext(os.path.basename(output_dir_csv))[0]
        failure_log = os.path.join(
            os.path.dirname(output_dir_csv),
            f"{base}_download_failures.csv",
        )
        fail_df.to_csv(failure_log, index=False)

        categories = fail_df["reason"].str.split(":", n=1).str[0].fillna("unknown")
        counts = categories.value_counts().to_dict()
        labels = {
            "network": "SDA request failed after retries",
            "no-coverage": "no SSURGO map unit here (outside survey area / offshore)",
            "no-soil": "non-soil map unit (Water, Urban, Pits, Rock) — no horizons exist",
            "no-layers": "horizons present but unusable after depth filtering",
            "invalid_data": "soil data incomplete or invalid, e.g. missing sand",
            "worker_error": "unexpected error; see the log, then re-run",
        }
        print(f"[SSURGO] {len(fail_df)} of {n_proc} processed point(s) produced NO soil profile:")
        for key in sorted(counts):
            print(f"   - {key:<12} {counts[key]:4d}   ({labels.get(key, 'see failure CSV')})")
        print(f"   Per-point details (ID, lat, long, reason) -> {failure_log}")

    print("SSURGO Processing Complete.")
    return True


def _validate_usda_profile(profile):
    required = ["clay_pct", "silt_pct", "om_pct", "bulk_density", "SLLL", "SDUL", "SSAT"]
    values = profile[required].apply(pd.to_numeric, errors="coerce")
    if profile.empty or not np.isfinite(values.to_numpy()).all():
        raise ValueError("Missing required USDA soil attributes; profile not published")
    if ((values["clay_pct"] < 0) | (values["silt_pct"] < 0) | (values["clay_pct"] + values["silt_pct"] > 100) |
        (values["om_pct"] < 0) | (values["bulk_density"] <= 0) | (values["SLLL"] < 0) |
        (values["SLLL"] >= values["SDUL"]) | (values["SDUL"] >= values["SSAT"]) | (values["SSAT"] > 1)).any():
        raise ValueError("Invalid USDA soil attributes; profile not published")
