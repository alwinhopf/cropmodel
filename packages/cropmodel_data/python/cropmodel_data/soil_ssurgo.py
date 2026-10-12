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


def _mapunit_names(mukeys) -> dict:
    """Return mukey -> muname for diagnostics when a map unit has no horizons."""
    df = _sda_query(
        f"SELECT mukey, muname FROM mapunit WHERE mukey IN {_format_in(mukeys)}"
    )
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

def _saxton_rawls(sand_pct: float, clay_pct: float, om_pct: float
                  ) -> Tuple[float, float, float]:
    """
    Compute SLLL (wilting point), SDUL (field capacity), SSAT (saturation)
    as volumetric water fractions using Saxton & Rawls (2006) equations.
    """
    S = sand_pct / 100.0
    C = clay_pct / 100.0
    OM = om_pct  # Saxton-Rawls requires organic matter in percent.

    # Theta at 1500 kPa (wilting point)
    theta_1500t = (-0.024 * S + 0.487 * C + 0.006 * OM
                   + 0.005 * S * OM - 0.013 * C * OM
                   + 0.068 * S * C + 0.031)
    SLLL = theta_1500t + (0.14 * theta_1500t - 0.02)
    # Floor the wilting point: Saxton & Rawls can yield SLLL <= 0 for very sandy,
    # low-clay layers, which is unphysical and makes DSSAT's water balance SIGFPE.
    # Clamp to 0.02 cm3/cm3 (mirrors the R soil modules). Shared by the gNATSGO twin.
    SLLL = max(SLLL, 0.02)

    # Theta at 33 kPa (field capacity)
    theta_33t = (-0.251 * S + 0.195 * C + 0.011 * OM
                 + 0.006 * S * OM - 0.027 * C * OM
                 + 0.452 * S * C + 0.299)
    SDUL = theta_33t + (1.283 * theta_33t**2 - 0.374 * theta_33t - 0.015)
    # Floor field capacity so plant-available water (DUL-LL) stays usable: on
    # near-pure-sand layers SDUL lands barely above the floored SLLL (DUL-LL ~
    # 0.005-0.014), which drives DSSAT's water balance to a divide-by-(DUL-LL)
    # singularity and SIGFPEs mid-season. Enforce DUL-LL >= 0.04 (mirrors the R
    # soil modules). Shared by the gNATSGO/iSDAsoil/LUCAS twins.
    SDUL = max(SDUL, SLLL + 0.04)

    # Saturation
    theta_s33t = (0.278 * S + 0.034 * C + 0.022 * OM
                  - 0.018 * S * OM - 0.027 * C * OM
                  - 0.584 * S * C + 0.078)
    theta_s33 = theta_s33t + (0.636 * theta_s33t - 0.107)
    SSAT = SDUL + theta_s33 - 0.097 * S + 0.043

    return float(SLLL), float(SDUL), float(SSAT)


def _saxton_rawls_ssks(theta_s: float, theta_33: float, theta_1500: float,
                       cf: float = 0.0, bd: float = 1.4) -> float:
    """
    Compute saturated hydraulic conductivity SSKS (cm/h) using
    Saxton & Rawls (2006) equations, clamped to [0.001, 999.0].
    """
    theta_s = max(theta_s, 0.02)
    theta_33 = max(theta_33, 0.01)
    theta_1500 = max(theta_1500, 0.005)
    if theta_33 <= 0 or theta_1500 <= 0 or theta_33 <= theta_1500:
        lambda_val = 0.5
    else:
        lambda_val = (math.log(theta_33) - math.log(theta_1500)) / (math.log(1500.0) - math.log(33.0))

    diff_sat_33 = max(theta_s - theta_33, 1e-4)
    Ks = 1930.0 * (diff_sat_33 ** (3.0 - lambda_val))

    denom = 1.0 - cf * (1.0 - 3.0 * (bd / 2.65) / 2.0)
    if denom == 0:
        denom = 1e-4
    Kb = Ks * (1.0 - cf) / denom / 10.0
    return float(min(999.0, max(Kb, 0.001)))


# ---------------------------------------------------------------------------
# Weighted soil property aggregation per layer
# ---------------------------------------------------------------------------

def _calc_layer_props(props_df: pd.DataFrame,
                      top_cm: float, bot_cm: float) -> Optional[pd.Series]:
    """
    Compute component-percentage-weighted average clay, sand, OM, and bulk
    density for the depth interval [top_cm, bot_cm].  Returns None if no
    horizons overlap.
    """
    df = props_df.copy()
    for col in ("hzdept_r", "hzdepb_r", "comppct_r"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["adj_top"] = df["hzdept_r"].clip(lower=top_cm)
    df["adj_bot"] = df["hzdepb_r"].clip(upper=bot_cm)
    df["thickness"] = (df["adj_bot"] - df["adj_top"]).clip(lower=0)
    df = df[df["thickness"] > 0].copy()
    if df.empty:
        return None

    w = df["thickness"] * df["comppct_r"]
    total_w = w.sum()
    if total_w == 0:
        return None

    def weighted(column):
        values = pd.to_numeric(df[column], errors="coerce")
        good = np.isfinite(values) & np.isfinite(w) & (w > 0)
        return float((values[good] * w[good]).sum() / w[good].sum()) if good.any() else np.nan

    bd_val = weighted("dbthirdbar_r")
    if not np.isfinite(bd_val) or bd_val <= 0:
        bd_val = 1.4
    return pd.Series({
        "clay_pct": weighted("claytotal_r"),
        "sand_pct": weighted("sandtotal_r"),
        "om_pct": weighted("om_r"),
        "bulk_density": bd_val,
    })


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
    if os.path.exists(path):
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
    if os.path.exists(os.path.join(output_dir, f"{ID}.SOL")):
        return None

    # 1. Spatial query → mukeys
    wkt = f"POINT({lon} {lat})"
    spatial_res = _sda_query_result(
        f"SELECT mukey FROM SDA_Get_Mukey_from_intersection_with_WktWgs84('{wkt}')"
    )
    if not spatial_res["ok"]:
        return _failure(ID, lat, lon, f"network: SDA spatial query failed ({spatial_res['error']})")
    spatial_df = spatial_res["data"]
    if spatial_df is None or spatial_df.empty:
        return _failure(ID, lat, lon, "no-coverage: no SSURGO map unit at this location (outside surveyed area / offshore)")
    mukeys = spatial_df["mukey"].dropna().tolist()
    if not mukeys:
        return _failure(ID, lat, lon, "no-coverage: no SSURGO mukey returned at this location")

    # 2. Bedrock depth
    q_bed = (
        f"SELECT mukey, brockdepmin FROM muaggatt "
        f"WHERE mukey IN {_format_in(mukeys)}"
    )
    bed_df = _sda_query(q_bed)
    bedrock_depth = 200.0
    if bed_df is not None and not bed_df.empty:
        brd = pd.to_numeric(bed_df["brockdepmin"], errors="coerce").dropna()
        if not brd.empty:
            bedrock_depth = float(brd.min())
    if not math.isfinite(bedrock_depth):
        bedrock_depth = 200.0

    # 3. Determine valid layers up to bedrock
    valid_layers = [(t, min(b, bedrock_depth))
                    for t, b in _LAYER_RANGES if t < bedrock_depth]
    if not valid_layers:
        valid_layers = [(0.0, bedrock_depth)]

    # 4. Query horizon properties
    q_prop = (
        "SELECT component.mukey, component.cokey, component.comppct_r, "
        "chorizon.hzdept_r, chorizon.hzdepb_r, chorizon.claytotal_r, "
        "chorizon.sandtotal_r, chorizon.om_r, chorizon.dbthirdbar_r "
        "FROM component INNER JOIN chorizon ON component.cokey = chorizon.cokey "
        f"WHERE component.mukey IN {_format_in(mukeys)}"
    )
    prop_res = _sda_query_result(q_prop)
    if not prop_res["ok"]:
        return _failure(ID, lat, lon, f"network: SDA horizon query failed ({prop_res['error']})")
    props_df = prop_res["data"]
    if props_df is None or props_df.empty:
        names = _mapunit_names(mukeys)
        muname = "; ".join(
            sorted({v for v in names.values() if v and v.lower() != "nan"})
        )
        mukey_label = ", ".join(map(str, mukeys))
        suffix = f" [{muname}]" if muname else ""
        return _failure(
            ID, lat, lon,
            f"no-soil: map unit has no soil horizons{suffix} — typically Water / Urban / Pits / Rock outcrop (mukey {mukey_label})",
        )

    # Coerce numeric columns
    for col in ["hzdept_r", "hzdepb_r", "claytotal_r", "sandtotal_r",
                "om_r", "dbthirdbar_r", "comppct_r"]:
        props_df[col] = pd.to_numeric(props_df[col], errors="coerce")

    # 5. Aggregate per layer
    layer_rows = []
    for (top, bot) in valid_layers:
        agg = _calc_layer_props(props_df, top, bot)
        if agg is None:
            continue
        clay = float(agg["clay_pct"]) if not np.isnan(agg["clay_pct"]) else 20.0
        sand = float(agg["sand_pct"]) if not np.isnan(agg["sand_pct"]) else 40.0
        om   = float(agg["om_pct"])   if not np.isnan(agg["om_pct"])   else 1.0
        bd   = float(agg["bulk_density"]) if (not np.isnan(agg["bulk_density"]) and float(agg["bulk_density"]) > 0) else 1.4
        silt = max(0.0, 100.0 - clay - sand)

        SLLL, SDUL, SSAT = _saxton_rawls(sand, clay, om)
        SSKS = _saxton_rawls_ssks(SSAT, SDUL, SLLL, cf=0.0, bd=bd)
        layer_rows.append({
            "ID": ID, "latitude": lat, "longitude": lon,
            "depth_top": top, "depth_bottom": bot,
            "clay_pct": clay, "sand_pct": sand, "silt_pct": silt,
            "om_pct": om, "bulk_density": bd,
            "SLLL": SLLL, "SDUL": SDUL, "SSAT": SSAT,
            "SSKS": SSKS,
        })

    if not layer_rows:
        names = _mapunit_names(mukeys)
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
        iter_obj = (
            tqdm(tasks, desc=f"Chunk {chunk_i+1}", unit="pt") if _HAS_TQDM else tasks
        )

        with ThreadPoolExecutor(max_workers=min(n_cores, 16)) as pool:
            future_map = {pool.submit(_process_point, t): t["ID"] for t in tasks}
            for fut in as_completed(future_map):
                pid = future_map[fut]
                try:
                    res = fut.result()
                    if isinstance(res, dict) and res.get("_fail"):
                        failures.append(res)
                    elif res is not None:
                        results.append(res)
                except Exception as exc:
                    failures.append(_failure(str(pid), math.nan, math.nan, f"network: worker failed ({exc})"))

        if results:
            chunk_df = pd.concat(results, ignore_index=True)
            chunk_df.to_csv(
                output_dir_csv,
                mode="a",
                index=False,
                header=not csv_header_written,
            )
            csv_header_written = True

    if failures:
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
