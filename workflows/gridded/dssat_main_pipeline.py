#!/usr/bin/env python3
"""
dssat_main_pipeline.py
======================
Python port of dssat_main_pipeline.R

End-to-end spatial / gridded DSSAT crop modeling pipeline:
Step 0 - Create or load a grid / point shapefile
Step 1 - Download and format soil data
Step 2 - Download and format weather data
Step 3 - Build DSSAT run folders and (optionally) run simulations
Step 4 - Combine results and visualize

HOW TO USE (beginners)
1. Edit SECTION 0 below (paths, crop, weather/soil sources, years).
2. Set DSSAT_EXE in your shell first (once):
   export DSSAT_EXE=/full/path/to/dscsm048   # Linux / macOS
   set DSSAT_EXE=C:\\DSSAT48\\DSCSM048.EXE    # Windows
3. Run:
   python dssat_main_pipeline.py

THREE SPATIAL DOMAIN MODES (same as R pipeline)
MODE A - Regular grid from a boundary polygon (default demo)
MODE B - Your own point / polygon shapefile
MODE C - Cropland-only points from CDL / NLCD (build with landcover scripts,
         then feed shapefile here via MODE B)
"""

from __future__ import annotations

# =============================================================================
# STANDARD LIBRARY
# =============================================================================
import csv
import gc
import math
import multiprocessing
import os
import platform
import re
import shutil
import subprocess
import sys
import zipfile
import json
import hashlib
from datetime import date, datetime
from pathlib import Path
from typing import Optional

# =============================================================================
# THIRD-PARTY (install: pip install geopandas pandas numpy matplotlib pyproj)
# =============================================================================
try:
    import geopandas as gpd
    import numpy as np
    import pandas as pd
    from pyproj import CRS, Transformer
    from shapely.geometry import Point, box, mapping
    from shapely.ops import transform as shp_transform
except ImportError as exc:
    sys.exit(
        f"Required package missing: {exc}\n"
        "Install with: pip install geopandas pandas numpy matplotlib pyproj shapely"
    )

# =============================================================================
# SECTION 0 - MASTER CONFIGURATION
# =============================================================================

# --- 0.1 Path & platform detection -----------------------------------------

def _sha256_stream(stream) -> str:
    """SHA-256 of a binary stream (hashlib.file_digest needs Python 3.11)."""
    import hashlib
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        digest.update(block)
    return digest.hexdigest()


def _detect_project_dir() -> str:
    """Return the directory that contains this script."""
    return str(Path(__file__).resolve().parent)

MAIN_PROJECT_DIR = _detect_project_dir()
CODE_ROOT_DIR    = MAIN_PROJECT_DIR

print(f"Running engine code from: {CODE_ROOT_DIR}")

# --- 0.2 DSSAT executable ---------------------------------------------------
_os = platform.system()
if _os == "Windows":
    DSSAT_BASE     = r"C:\DSSAT48"
    DSSAT_EXE_NAME = "DSCSM048.EXE"
else:
    # macOS / Linux: compile from source - see README
    DSSAT_BASE     = os.path.expanduser("~/Documents/GitHub/DSSAT48")
    DSSAT_EXE_NAME = "dscsm048"

# A sibling checkout is the portable developer/workspace layout on every OS.
_SIBLING_DSSAT = Path(CODE_ROOT_DIR).parent / "DSSAT48"
if _SIBLING_DSSAT.is_dir():
    DSSAT_BASE = str(_SIBLING_DSSAT)

DSSAT_BASE = os.environ.get("DSSAT_BASE", DSSAT_BASE)

# --- Shared config overlay (config.yml) -------------------------------------
# The repository config is mandatory; DSSAT_CONFIG_FILE may select a partial
# override that is merged over it by config_loader.
import sys as _sys
_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config_loader import cfg_get


def resolve_config_path(path, base=CODE_ROOT_DIR) -> str:
    path = str(path or "").strip()
    if not path:
        return ""
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path(base) / p
    return str(p.resolve())


# Dispatch before DSSAT-specific setup, imports or executable discovery.
if __name__ == '__main__' and str(cfg_get('model', 'dssat')).lower() == 'daycent':
    from cropmodel_runtime import run_daycent_study
    study = resolve_config_path(cfg_get('daycent_study_config', ''))
    if not study:
        raise ValueError('DayCent requires daycent_study_config')
    result = run_daycent_study(study)
    print(json.dumps(result, indent=2))
    sys.exit(1 if result.get('failed', 0) or result.get('failures') else 0)


DSSAT_BASE = os.environ.get(
    "DSSAT_BASE", resolve_config_path(cfg_get("dssat_base", DSSAT_BASE))
)
# A DSSAT folder that has only the Rust version (dssat-csm) works as well.
_RUST_EXE_NAME = "dssat-csm.exe" if _os == "Windows" else "dssat-csm"
if (not os.path.isfile(os.path.join(DSSAT_BASE, DSSAT_EXE_NAME))
        and os.path.isfile(os.path.join(DSSAT_BASE, _RUST_EXE_NAME))):
    DSSAT_EXE_NAME = _RUST_EXE_NAME
DSSAT_EXE_NAME = str(cfg_get("dssat_executable_name", DSSAT_EXE_NAME))


def as_int_list(value) -> list[int]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",")] if "," in value else [value]
    elif not isinstance(value, (list, tuple, set)):
        value = [value]
    out = []
    for item in value:
        try:
            out.append(int(item))
        except (TypeError, ValueError):
            continue
    return out


def unique_preserve_order(values: list[int]) -> list[int]:
    seen = set()
    out = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


# CODE_ROOT_DIR holds code/templates/static resources. OUTPUT_ROOT_DIR holds
# generated model artifacts (gridpoints, weather, soils, run folders, results).
INPUT_ROOT_DIR  = resolve_config_path(cfg_get("input_root_dir", CODE_ROOT_DIR), CODE_ROOT_DIR)
OUTPUT_ROOT_DIR = resolve_config_path(cfg_get("output_root_dir", CODE_ROOT_DIR), CODE_ROOT_DIR)
PROJECT_ROOT     = OUTPUT_ROOT_DIR
R_SCRIPTS_DIR    = os.path.join(CODE_ROOT_DIR, "r_scripts")   # unused in Python port
PY_SCRIPTS_DIR   = os.path.join(CODE_ROOT_DIR, "python_scripts")
SHAPEFILE_DIR    = resolve_config_path(cfg_get("shapefile_dir", os.path.join(INPUT_ROOT_DIR, "shapefile")), CODE_ROOT_DIR)
GRIDPOINTS_DIR   = resolve_config_path(cfg_get("gridpoints_dir", os.path.join(OUTPUT_ROOT_DIR, "gridpoints")), CODE_ROOT_DIR)
WEATHER_ROOT_DIR = resolve_config_path(cfg_get("weather_root_dir", os.path.join(OUTPUT_ROOT_DIR, "weather")), CODE_ROOT_DIR)
SOIL_ROOT_DIR    = resolve_config_path(cfg_get("soil_root_dir", os.path.join(OUTPUT_ROOT_DIR, "soil")), CODE_ROOT_DIR)
RUNS_ROOT_DIR    = resolve_config_path(cfg_get("runs_root_dir", os.path.join(OUTPUT_ROOT_DIR, "dssat_runs")), CODE_ROOT_DIR)
RESULTS_ROOT_DIR = resolve_config_path(cfg_get("results_root_dir", os.path.join(OUTPUT_ROOT_DIR, "results")), CODE_ROOT_DIR)

print(f"Engine input/static root: {INPUT_ROOT_DIR}")
print(f"Engine generated-output root: {OUTPUT_ROOT_DIR}")

# --- 0.3 Project settings ---------------------------------------------------
PROJECT_NAME        = cfg_get("project_name", "dssat_spatial_demo")
GRID_SPACING_METERS = cfg_get("grid_spacing_meters", 50_000)   # 50 km test; 5-10 km production
CROP_EXTENSION      = cfg_get("crop_extension", "MZ")     # MZ=maize  WH=wheat  SB=soybean ...

# --- 0.3b Optional run-folder naming ----------------------------------------
RUN_TAG           = cfg_get("run_tag", "")        # e.g. "run1" / "calibA"
RUN_NAME_STYLE    = cfg_get("run_name_style", "grid")    # "grid" | "scenario"
RUN_NAME_OVERRIDE = cfg_get("run_name_override", "")        # If set, used verbatim as run-folder name

# --- 0.4 Spatial domain (choose MODE A / B / C) ----------------------------
USE_EXISTING_POINT_SHAPEFILE  = cfg_get("use_existing_point_shapefile", False)
EXISTING_POINT_SHAPEFILE_PATH = cfg_get("existing_point_shapefile_path",
                                        os.path.join(GRIDPOINTS_DIR, "my_points.shp"))

# Optional persistent master lattice.  When enabled, target grids are exact
# row/column subsets of one origin-anchored master grid.  Leave disabled to use
# the legacy independent grid placement above, or supply existing points.
USE_MASTER_GRID = bool(cfg_get("use_master_grid", False))
MASTER_GRID_SPACING_METERS = int(cfg_get("master_grid_spacing_meters", 1000))
MASTER_GRID_CRS = str(cfg_get("master_grid_crs", "EPSG:6933"))
MASTER_GRID_ORIGIN_X = float(cfg_get("master_grid_origin_x", 0))
MASTER_GRID_ORIGIN_Y = float(cfg_get("master_grid_origin_y", 0))
MASTER_GRID_PHASE_ROW = int(cfg_get("master_grid_phase_row", 0))
MASTER_GRID_PHASE_COL = int(cfg_get("master_grid_phase_col", 0))
MASTER_GRID_PATH_CONFIG = str(cfg_get("master_grid_path", "")).strip()
REUSE_MASTER_GRID = bool(cfg_get("reuse_master_grid", True))
GRID_BOUNDARY_SELECTION = str(cfg_get("grid_boundary_selection", "centre_inside"))
if GRID_BOUNDARY_SELECTION not in ("centre_inside", "cell_intersection"):
    raise ValueError("grid_boundary_selection must be centre_inside or cell_intersection")
MASTER_GRID_COVERAGE_SPACING = cfg_get("master_grid_coverage_spacing_m", None)
MASTER_GRID_COVERAGE_SPACING = float(GRID_SPACING_METERS if MASTER_GRID_COVERAGE_SPACING is None else MASTER_GRID_COVERAGE_SPACING)
if GRID_BOUNDARY_SELECTION == "cell_intersection":
    if USE_EXISTING_POINT_SHAPEFILE:
        raise ValueError("cell_intersection cannot generate cells from an existing arbitrary point shapefile")
    if not math.isfinite(MASTER_GRID_COVERAGE_SPACING) or MASTER_GRID_COVERAGE_SPACING < GRID_SPACING_METERS:
        raise ValueError("master_grid_coverage_spacing_m must cover the target grid width")

if USE_MASTER_GRID and USE_EXISTING_POINT_SHAPEFILE:
    raise ValueError(
        "use_master_grid and use_existing_point_shapefile are mutually exclusive; "
        "enable only one point-generation mode."
    )
if USE_MASTER_GRID:
    ratio = float(GRID_SPACING_METERS) / MASTER_GRID_SPACING_METERS
    if (MASTER_GRID_SPACING_METERS <= 0 or ratio < 1
            or not math.isclose(ratio, round(ratio), rel_tol=0, abs_tol=1e-9)):
        raise ValueError(
            f"grid_spacing_meters ({GRID_SPACING_METERS}) must be an integer multiple "
            f"of master_grid_spacing_meters ({MASTER_GRID_SPACING_METERS})."
        )

# MODE A boundary settings (ignored when USE_EXISTING_POINT_SHAPEFILE = True)
BOUNDARY_SHAPEFILE_NAME = cfg_get("boundary_shapefile_name", "tl_2024_us_state.shp")
ENABLE_BOUNDARY_FILTER  = cfg_get("enable_boundary_filter", True)
BOUNDARY_FILTER_COLUMN  = cfg_get("boundary_filter_column", "NAME")
STATE_NAME_FILTER       = list(cfg_get("state_name_filter", ["Iowa"]))

# Optional cropland mask. Shapefile fields stay <=10 chars:
# crop_frac [0-1], crop_pct [0-100], crop_ha, boundary-domain cell_ha,
# complete-square full_ha, and optional anchor-move audit fields.
USE_CROPLAND_MASK     = bool(cfg_get("use_cropland_mask", False))
CROPLAND_RASTER_FILE  = str(cfg_get("cropland_raster_file", ""))
CROPLAND_CLASSES      = [int(x) for x in cfg_get("cropland_classes", [82])]
CROPLAND_MIN_FRACTION = float(cfg_get("cropland_min_fraction", 0))
CROPLAND_STRICT       = bool(cfg_get("cropland_strict", False))
CROPLAND_NODATA       = str(cfg_get("cropland_nodata", "noncrop")).strip().lower()
if CROPLAND_NODATA not in {"noncrop", "exclude"}:
    raise ValueError("cropland_nodata must be 'noncrop' or 'exclude'.")
REUSE_CROPLAND_GRID   = bool(cfg_get("reuse_cropland_grid", True))
CROPLAND_FILTER_BASIS = str(cfg_get("cropland_filter_basis", "cell_fraction")).strip().lower()
CROPLAND_CLIP_TO_BOUNDARY = bool(cfg_get("cropland_clip_to_boundary", True))
CROPLAND_RELOCATE_ANCHOR = bool(cfg_get("cropland_relocate_anchor", False))
from cropmodel_runtime import build_sampling_grid, sampling_strategy, sampling_grid_identity
# An explicit strategy opts into the shared, area-conserving sampling contract.
# Null retains legacy cropland-mask behavior for existing studies.
SAMPLING_STRATEGY = cfg_get("sampling_strategy", None)
SAMPLING_STRATA = cfg_get("sampling_strata", 5)
SAMPLING_CELL_CRS = cfg_get("sampling_cell_crs", None) or MASTER_GRID_CRS
SAMPLING_MASK_YEAR = cfg_get("sampling_mask_year", 2024)
if SAMPLING_STRATEGY is not None:
    SAMPLING_STRATEGY = sampling_strategy(SAMPLING_STRATEGY)
    if not USE_CROPLAND_MASK or CROPLAND_FILTER_BASIS != "cell_fraction":
        raise ValueError("Explicit sampling_strategy requires use_cropland_mask=true and cropland_filter_basis=cell_fraction")
    if CROPLAND_RELOCATE_ANCHOR:
        raise ValueError("Choose sampling_strategy instead of cropland_relocate_anchor")
    if int(SAMPLING_STRATA) != SAMPLING_STRATA or not 1 <= SAMPLING_STRATA <= 32:
        raise ValueError("sampling_strata must be an integer in 1..32")
    if USE_MASTER_GRID:
        from pyproj import CRS
        if CRS.from_user_input(SAMPLING_CELL_CRS) != CRS.from_user_input(MASTER_GRID_CRS):
            raise ValueError("sampling_cell_crs must match master_grid_crs for a master lattice")
if CROPLAND_FILTER_BASIS not in {"cell_fraction", "point"}:
    raise ValueError("cropland_filter_basis must be 'cell_fraction' or 'point'.")

# --- 0.5 Auto-naming convention ---------------------------------------------
if GRID_SPACING_METERS < 1000:
    RESOLUTION_TAG = f"{GRID_SPACING_METERS:g}m"
else:
    RESOLUTION_TAG = f"{GRID_SPACING_METERS / 1000:g}km"

GRID_BASE_NAME        = f"{PROJECT_NAME}_{RESOLUTION_TAG}"
BOUNDARY_FILTER_VALUE = STATE_NAME_FILTER

# Weather settings
WEATHER_SOURCE     = cfg_get("weather_source", "GRIDMET")   # DAYMET | NASA_POWER | GRIDMET | OPEN_METEO | NASA_POWER_CHIRPS | NASA_POWER_CHIRPS_V3
WEATHER_START_YEAR = int(cfg_get("weather_start_year", 1982))
WEATHER_END_YEAR   = int(cfg_get("weather_end_year", 1983))
CHECK_WEATHER_DOWNLOADS = bool(cfg_get("check_weather_downloads", False))
WEATHER_DOWNLOAD_RETRIES = max(1, int(cfg_get("weather_download_retries", 3)))
# NASA_POWER_CHIRPS only: CHIRPS rainfall resolution "p25" (~28 km, default)
# or "p05" (~5.5 km, much larger download).
CHIRPS_RESOLUTION  = str(cfg_get("chirps_resolution", "p25"))
# NASA_POWER_CHIRPS_V3 only: CHIRPS v3 rainfall product/options.
# product: "rnl" = rain-gauge-adjusted final rainfall; "sat" = satellite-only.
# fetch_mode: monthly_netcdf is much smaller per request than yearly_netcdf.
CHIRPS_V3_PRODUCT    = str(cfg_get("chirps_v3_product", "rnl"))
CHIRPS_V3_STREAM     = str(cfg_get("chirps_v3_stream", "final"))
CHIRPS_V3_FETCH_MODE = str(cfg_get("chirps_v3_fetch_mode", "monthly_netcdf"))
CHIRPS_V3_RESOLUTION = str(cfg_get("chirps_v3_resolution", "p05"))
_CHIRPS_V3_MONTHS_RAW = cfg_get("chirps_v3_months", None)
CHIRPS_V3_MONTHS = as_int_list(_CHIRPS_V3_MONTHS_RAW) or None
CHIRPS_GEE_PROJECT = str(cfg_get("chirps_gee_project", "")) or None

# Soil settings
SOIL_SOURCE        = cfg_get("soil_source", "SSURGO")   # SSURGO | SOILGRIDS_10K | AGMIP | SOILGRIDS_ONLINE | POLARIS
STATSGO            = bool(cfg_get("statsgo", False))
STANDARDIZE_LAYERS = bool(cfg_get("standardize_layers", False))
EXTERNAL_SOIL_FILE = cfg_get("external_soil_file",
                             os.path.join(INPUT_ROOT_DIR, "SoilGrids", "US.SOL"))
# SOILGRIDS_ONLINE only: "REST" (JSON API, rate-limited, no extra deps) or
# "VRT" (GDAL virtual rasters via rasterio; batch-friendly, better coverage).
SOILGRIDS_MODE     = str(cfg_get("soilgrids_mode", "REST")).upper()
SOIL_DOWNLOAD_RETRIES = max(1, int(cfg_get("soil_download_retries", 3)))
CHECK_SOIL_DOWNLOADS = bool(cfg_get("check_soil_downloads", False))
# POLARIS only (CONUS 30 m): which statistic layer to build the profile from.
# "p50" (median) is the deterministic drop-in; p5/p95 are reserved for a future
# soil-uncertainty ensemble. Optional polaris_cache_dir caches the GeoTIFF tiles.
POLARIS_STAT       = str(cfg_get("polaris_stat", "p50"))
POLARIS_CACHE_DIR  = cfg_get("polaris_cache_dir", "") or None
# HWSD only: paths to the FAO HWSD v2.0 raster (SMU IDs) + SQLite database,
# downloaded once from FAO (blank = script defaults under HWSD/).
HWSD_RASTER_FILE   = cfg_get("hwsd_raster_file",
                             os.path.join(INPUT_ROOT_DIR, "HWSD", "HWSD2.bil"))
HWSD_DB_FILE       = cfg_get("hwsd_db_file",
                             os.path.join(INPUT_ROOT_DIR, "HWSD", "HWSD2.sqlite"))
# E-OBS only: folder of pre-downloaded E-OBS NetCDFs (tx/tn/rr/qq...). Set
# eobs_use_cds: true to fetch an area subset via the Copernicus CDS instead
# (run setup_cds_credentials() once, or provide CDSAPI_KEY / ~/.cdsapirc).
EOBS_NC_DIR        = cfg_get("eobs_nc_dir",
                             os.path.join(INPUT_ROOT_DIR, "eobs_netcdf"))
EOBS_USE_CDS       = bool(cfg_get("eobs_use_cds", False))
# Xavier (Brazil) / CMFD (China) only: folders of pre-downloaded NetCDFs.
XAVIER_NC_DIR      = cfg_get("xavier_nc_dir", os.path.join(INPUT_ROOT_DIR, "xavier_netcdf"))
CMFD_NC_DIR        = cfg_get("cmfd_nc_dir", os.path.join(INPUT_ROOT_DIR, "cmfd_netcdf"))
# Large local/cache-backed weather products.
CHELSA_NC_DIR      = cfg_get("chelsa_nc_dir", os.path.join(INPUT_ROOT_DIR, "chelsa_w5e5_netcdf"))
AGMERRA_NC_DIR     = cfg_get("agmerra_nc_dir", os.path.join(INPUT_ROOT_DIR, "agmerra_netcdf"))
AGCFSR_NC_DIR      = cfg_get("agcfsr_nc_dir", os.path.join(INPUT_ROOT_DIR, "agcfsr_netcdf"))
SILO_NC_DIR        = cfg_get("silo_nc_dir", os.path.join(INPUT_ROOT_DIR, "silo_netcdf"))
PRISM_CACHE_DIR    = cfg_get("prism_cache_dir", os.path.join(INPUT_ROOT_DIR, "prism_cache"))
PRISM_BACKEND      = cfg_get("prism_backend", "acis")
PRISM_SRAD_METHOD = cfg_get("prism_srad_method", "bristow_campbell")
PRISM_POINT_CHUNK_SIZE = int(cfg_get("prism_point_chunk_size", 32))
EOBS_VERSION = str(cfg_get("eobs_version", "30.0e"))
MSWX_NC_DIR        = cfg_get("mswx_nc_dir", os.path.join(INPUT_ROOT_DIR, "mswx_netcdf"))
MSWEP_NC_DIR       = cfg_get("mswep_nc_dir", os.path.join(INPUT_ROOT_DIR, "mswep_netcdf"))
CRUJRA_NC_DIR      = cfg_get("crujra_nc_dir", os.path.join(INPUT_ROOT_DIR, "crujra_netcdf"))
TERRACLIMATE_NC_DIR = cfg_get("terraclimate_nc_dir", os.path.join(INPUT_ROOT_DIR, "terraclimate_netcdf"))
# LUCAS (Europe) only: the downloaded ESDAC LUCAS topsoil table (CSV/XLSX).
LUCAS_CSV          = cfg_get("lucas_csv", os.path.join(INPUT_ROOT_DIR, "LUCAS", "lucas_topsoil.csv"))
# Local/cache-backed soil products.
HIHYDROSOIL_RASTER_DIR = cfg_get("hihydrosoil_raster_dir", os.path.join(INPUT_ROOT_DIR, "HiHydroSoil"))
SLGA_RASTER_DIR        = cfg_get("slga_raster_dir", os.path.join(INPUT_ROOT_DIR, "SLGA"))
WISE30SEC_RASTER_DIR   = cfg_get("wise30sec_raster_dir", os.path.join(INPUT_ROOT_DIR, "WISE30sec"))
WOSIS_PROFILE_CSV      = cfg_get("wosis_profile_csv", os.path.join(INPUT_ROOT_DIR, "WoSIS", "wosis_processed_profiles.csv"))

# Boundary selection changes IDs/coordinates/support: isolate every derived cache.
from cropmodel_runtime import grid_boundary_key
import config_loader as _boundary_config_loader
_BOUNDARY_CONFIG = dict(_boundary_config_loader._CONFIG,
    shapefile_dir=SHAPEFILE_DIR, boundary_shapefile_name=BOUNDARY_SHAPEFILE_NAME)
_BOUNDARY_GRID_KEY = grid_boundary_key(_BOUNDARY_CONFIG, CODE_ROOT_DIR)
_MASTER_BOUNDARY_KEY = grid_boundary_key(dict(_BOUNDARY_CONFIG,
    grid_spacing_meters=MASTER_GRID_SPACING_METERS, master_grid_phase_row=0, master_grid_phase_col=0,
    master_grid_coverage_spacing_m=MASTER_GRID_COVERAGE_SPACING), CODE_ROOT_DIR)
if _BOUNDARY_GRID_KEY:
    GRID_BASE_NAME += "_" + _BOUNDARY_GRID_KEY

_SAMPLING_GRID_KEY = ""
if SAMPLING_STRATEGY is not None:
    if USE_EXISTING_POINT_SHAPEFILE:
        # Isolate provider caches for supplied grids too, even with unchanged IDs.
        _sampling_parts = ["sampling_strategy=" + SAMPLING_STRATEGY]
        for _ext in (".shp", ".dbf", ".prj", ".cells.gpkg", ".sampling.json"):
            _path = Path(EXISTING_POINT_SHAPEFILE_PATH).with_suffix(_ext)
            if not _path.is_file():
                raise ValueError("Existing points must carry matching sampling_strategy and both sampling sidecars; missing " + str(_path))
            with _path.open("rb") as _f:
                _sampling_parts.append(_ext + "=" + _sha256_stream(_f))
        _SAMPLING_GRID_KEY = hashlib.sha256(("\n".join(_sampling_parts)+"\n").encode()).hexdigest()
    else:
        _SAMPLING_GRID_KEY = sampling_grid_identity(dict(_BOUNDARY_CONFIG,
            sampling_strategy=SAMPLING_STRATEGY, sampling_strata=SAMPLING_STRATA,
            sampling_cell_crs=SAMPLING_CELL_CRS, sampling_mask_year=SAMPLING_MASK_YEAR,
            cropland_raster_file=resolve_config_path(CROPLAND_RASTER_FILE, CODE_ROOT_DIR)), CODE_ROOT_DIR)
    GRID_BASE_NAME += "_sg" + _SAMPLING_GRID_KEY[:16]

# Constructed names
_CACHE_IDENTITY = re.sub(r"[^A-Za-z0-9_-]", "_", str(cfg_get("cache_identity", "")).strip())
_CACHE_SUFFIX = f"_{_CACHE_IDENTITY[:48]}" if _CACHE_IDENTITY else ""
from cropmodel_data.spatial_fallback import fallback_policy_key
_sampling_key = fallback_policy_key({'input_fallback_resolution_fraction':cfg_get('input_fallback_resolution_fraction',0),'input_fallback_resolution_m':cfg_get('input_fallback_resolution_m',GRID_SPACING_METERS),'input_fallback_mode':cfg_get('input_fallback_mode','nearest_valid_land'),'input_fallback_search_step_m':cfg_get('input_fallback_search_step_m',50),'input_fallback_enabled': cfg_get('input_fallback_enabled', False), 'input_fallback_land_mask': cfg_get('input_fallback_land_mask', ''), 'input_fallback_land_values': cfg_get('input_fallback_land_values', []), 'input_fallback_max_distance_m': cfg_get('input_fallback_max_distance_m', 500), 'input_fallback_max_candidates': cfg_get('input_fallback_max_candidates', 10000), 'input_fallback_within_cell': cfg_get('input_fallback_within_cell', True), 'input_fallback_cell_crs': cfg_get('input_fallback_cell_crs', 'EPSG:5070')})
if _sampling_key and not _CACHE_IDENTITY.endswith(_sampling_key):
    _CACHE_SUFFIX += "_" + _sampling_key
SOIL_BASENAME    = f"{GRID_BASE_NAME}_{SOIL_SOURCE}{_CACHE_SUFFIX}"
WEATHER_DIR_NAME = f"{GRID_BASE_NAME}_{WEATHER_SOURCE}{_CACHE_SUFFIX}"
SCENARIO_ID      = f"{GRID_BASE_NAME}_{WEATHER_SOURCE}_{SOIL_SOURCE}"

if RUN_NAME_OVERRIDE:
    DSSAT_RUN_NAME = RUN_NAME_OVERRIDE
elif RUN_TAG:
    if RUN_NAME_STYLE == "scenario":
        DSSAT_RUN_NAME = f"{SCENARIO_ID}_{RUN_TAG}"
    else:
        DSSAT_RUN_NAME = f"{GRID_BASE_NAME}_{RUN_TAG}"
else:
    DSSAT_RUN_NAME = SCENARIO_ID

DSSAT_RUN_NAME = re.sub(r"[^A-Za-z0-9_\-]", "_", DSSAT_RUN_NAME)

# --- 0.6 Dynamic paths ------------------------------------------------------
# Raw provider products are shared across study and validation output roots.
PROVIDER_CACHE_ROOT = resolve_config_path(cfg_get("provider_cache_root", ""), INPUT_ROOT_DIR) or INPUT_ROOT_DIR
SOILGRIDS_CACHE_DIR = resolve_config_path(os.environ.get("SOILGRIDS_CACHE_DIR") or cfg_get("soilgrids_cache_dir", ""), PROVIDER_CACHE_ROOT)
SOILGRIDS_CACHE_DOWNLOAD = bool(cfg_get("soilgrids_cache_download", False))
SOILGRIDS_CACHE_SCOPE = str(cfg_get("soilgrids_cache_scope", "region")).lower()
SOILGRIDS_CACHE_BBOX = cfg_get("soilgrids_cache_bbox", [])
SOILGRIDS_CACHE_BUFFER_DEGREES = float(cfg_get("soilgrids_cache_buffer_degrees", 0.02))
if SOILGRIDS_CACHE_DIR:
    os.environ["SOILGRIDS_CACHE_DIR"] = SOILGRIDS_CACHE_DIR
GRIDMET_CACHE_DIR     = os.path.join(PROVIDER_CACHE_ROOT, "gridmet_netcdf_cache")
CHIRPS_CACHE_DIR      = os.path.join(PROVIDER_CACHE_ROOT, "chirps_netcdf_cache")
CHIRPS_V3_CACHE_DIR   = os.path.join(PROVIDER_CACHE_ROOT, "chirps_v3_netcdf_cache")
AGERA5_CACHE_DIR      = os.path.join(PROVIDER_CACHE_ROOT, "agera5_netcdf_cache")
AGERA5_MAX_CONCURRENT_REQUESTS = int(cfg_get("agera5_max_concurrent_requests", 4))
if AGERA5_MAX_CONCURRENT_REQUESTS < 1:
    sys.exit("agera5_max_concurrent_requests must be at least 1.")
AGERA5_BACKEND = str(cfg_get("agera5_backend", "timeseries")).strip().lower()
if AGERA5_BACKEND not in ("gridded", "timeseries"):
    sys.exit("agera5_backend must be 'gridded' or 'timeseries'.")
AGERA5_DATA_FORMAT = str(cfg_get("agera5_data_format", "csv")).strip().lower()
AGERA5_TIMESERIES_CHUNK_DEGREES = float(cfg_get("agera5_timeseries_chunk_degrees", 0.1))
if AGERA5_TIMESERIES_CHUNK_DEGREES <= 0:
    sys.exit("agera5_timeseries_chunk_degrees must be a positive number.")
DWD_CACHE_DIR         = os.path.join(PROVIDER_CACHE_ROOT, "dwd_station_cache")
EOBS_CACHE_DIR        = os.path.join(PROVIDER_CACHE_ROOT, "eobs_cds_cache")
GRIDPOINTS_OUTPUT_DIR = GRIDPOINTS_DIR
ALL_LAND_POINT_SHAPEFILE_NAME = f"{GRID_BASE_NAME}.shp"
CROPLAND_GRID_TAG = ""
if USE_CROPLAND_MASK:
    class_tag = "-".join(map(str, CROPLAND_CLASSES))
    min_tag = f"{CROPLAND_MIN_FRACTION:g}".replace(".", "p")
    CROPLAND_GRID_TAG = re.sub(
        r"[^A-Za-z0-9_\-]", "_",
        f"_cropland_{class_tag}_min{min_tag}_basis{CROPLAND_FILTER_BASIS}"
        f"_clip{int(CROPLAND_CLIP_TO_BOUNDARY)}"
        f"_move{int(CROPLAND_RELOCATE_ANCHOR)}",
    )
POINT_SHAPEFILE_NAME  = f"{GRID_BASE_NAME}{CROPLAND_GRID_TAG}.shp"
ALL_LAND_POINT_SHAPEFILE_PATH = os.path.join(GRIDPOINTS_OUTPUT_DIR, ALL_LAND_POINT_SHAPEFILE_NAME)
POINT_SHAPEFILE_PATH  = os.path.join(GRIDPOINTS_OUTPUT_DIR, POINT_SHAPEFILE_NAME)
_master_resolution_tag = (
    f"{MASTER_GRID_SPACING_METERS}m" if MASTER_GRID_SPACING_METERS < 1000
    else f"{MASTER_GRID_SPACING_METERS / 1000:g}km"
)
_master_project_tag = re.sub(r"[^A-Za-z0-9_\-]", "_", str(PROJECT_NAME).strip())
MASTER_GRID_PATH = (
    resolve_config_path(MASTER_GRID_PATH_CONFIG, OUTPUT_ROOT_DIR)
    if MASTER_GRID_PATH_CONFIG
    else os.path.join(
        GRIDPOINTS_OUTPUT_DIR,
        f"{_master_project_tag}_master_{_master_resolution_tag}{'_'+_BOUNDARY_GRID_KEY if _BOUNDARY_GRID_KEY else ''}.gpkg",
    )
)
DSSAT_RUN_DIR         = os.path.join(RUNS_ROOT_DIR, DSSAT_RUN_NAME)
FINAL_OUTPUT_DIR      = RESULTS_ROOT_DIR
FINAL_RESULTS_PATH    = os.path.join(FINAL_OUTPUT_DIR, f"{DSSAT_RUN_NAME}_results.csv")
FINAL_PLOT_PATH       = os.path.join(FINAL_OUTPUT_DIR, f"{DSSAT_RUN_NAME}_yield_map.png")
FAILED_RUN_ARCHIVE_PATH = os.path.join(
    FINAL_OUTPUT_DIR, f"{DSSAT_RUN_NAME}_failed_run_folders.zip"
)

POINT_ID_COLUMN = "ID"
LAT_COLUMN      = "LAT"
LONG_COLUMN     = "LONG"

# --- 0.7 Weather extension --------------------------------------------------
EXTEND_WEATHER_DATA    = bool(cfg_get("extend_weather_data", False))
WEATHER_REFERENCE_YEAR = int(cfg_get("weather_reference_year", WEATHER_END_YEAR))
REPAIR_WEATHER_MISSING_VALUES = bool(cfg_get("repair_weather_missing_values", False))
REPAIR_WEATHER_DATE_GAPS = bool(cfg_get("repair_weather_date_gaps", False))
REPAIR_WEATHER_TEMPERATURE_INVERSIONS = bool(cfg_get("repair_weather_temperature_inversions", False))
REPAIR_SOIL_PROFILES = bool(cfg_get("repair_soil_profiles", False))
SOIL_REPAIR_POLICY = {
    "truncate_bedrock": bool(cfg_get("soil_repair_truncate_bedrock", True)),
    "normalize_texture": bool(cfg_get("soil_repair_normalize_texture", True)),
    "saturation_gap": bool(cfg_get("soil_repair_saturation_gap", True)),
    "bulk_density_floor": bool(cfg_get("soil_repair_bulk_density_floor", True)),
    "site_spacing": bool(cfg_get("soil_repair_site_spacing", True)),
    "compact_slmh": bool(cfg_get("soil_repair_compact_slmh", True)),
    "pore_space": bool(cfg_get("soil_repair_pore_space", True)),
}
WEATHER_REPAIR_INVERSION_METHOD = str(cfg_get("weather_repair_inversion_method", "neighbor"))
WEATHER_REPAIR_MAX_INVERSION_C = float(cfg_get("weather_repair_max_inversion_c", 2.0))
AGERA5_CACHE_ONLY = bool(cfg_get("agera5_cache_only", False))
REEVALUATE_UNRESOLVABLE_WEATHER = bool(cfg_get("reevaluate_unresolvable_weather", False))
AUDIT_WEATHER_QUALITY = bool(cfg_get("audit_weather_quality", False))
WEATHER_REPAIR_MAX_GAP_DAYS = int(cfg_get("weather_repair_max_gap_days", 3))
WEATHER_REPAIR_WINDOW_DAYS = int(cfg_get("weather_repair_window_days", 2))
WEATHER_QUALITY_FLATLINE_DAYS = int(cfg_get("weather_quality_flatline_days", 10))
WEATHER_REPAIR_VARIABLES = cfg_get(
    "weather_repair_variables",
    ["SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND"],
)
if isinstance(WEATHER_REPAIR_VARIABLES, str):
    WEATHER_REPAIR_VARIABLES = [v.strip() for v in WEATHER_REPAIR_VARIABLES.split(",") if v.strip()]

# Soil/weather placeholders in the *FIELDS data row of the FileX template:
#   SID00000 -> per-point soil ID        (preferred; 8-char, ID_SOIL column only)
#   WID00000 -> per-point weather/WSTA ID (preferred; 8-char, WSTA column only)
# Legacy templates may instead use SOIL_ID / ID_SOIL for soil and 00000000 for
# WSTA; both engines still handle those as a fallback (see _create_folders_and_files).
TEMPLATE_SOIL_ID_PLACEHOLDER = str(cfg_get("template_soil_id_placeholder", "SOIL_ID"))
INITIAL_SOIL_WATER = str(cfg_get("initial_soil_water", "template")).strip().lower()
INITIAL_SOIL_WATER_FRACTION = cfg_get("initial_soil_water_fraction", 1.0)
if INITIAL_SOIL_WATER not in {"template", "soil_fraction"}:
    raise ValueError("initial_soil_water must be 'template' or 'soil_fraction'.")

# --- 0.8 DSSAT settings -----------------------------------------------------
_CONFIGURED_DSSAT_EXE = resolve_config_path(cfg_get("dssat_exe_path", ""))
DSSAT_EXE_PATH = os.environ.get(
    "DSSAT_EXE", _CONFIGURED_DSSAT_EXE or os.path.join(DSSAT_BASE, DSSAT_EXE_NAME)
)
# Bundled templates belong to cropmodel_runtime. Explicit study templates
# can override them through template_dir or DSSAT_TEMPLATE_DIR.
from importlib.resources import files as _package_files
_DEFAULT_TEMPLATE_DIR = str(_package_files("cropmodel_runtime").joinpath("templates"))
TEMPLATE_DIR = resolve_config_path(os.environ.get(
    "DSSAT_TEMPLATE_DIR", cfg_get("template_dir", _DEFAULT_TEMPLATE_DIR)))
TEMPLATE_FILE_NAME = cfg_get("template_file_name", "UFGA8201.MZX")   # DEMO PLACEHOLDER - replace with your own
TEMPLATE_FILE_PATH = os.path.join(TEMPLATE_DIR, TEMPLATE_FILE_NAME)

# --- 0.9 Run mode -----------------------------------------------------------
RUN_MODE        = cfg_get("run_mode", "experiment")   # "experiment" | "sequence"
TREATMENT_START = int(cfg_get("treatment_start", 1))
TREATMENT_END   = int(cfg_get("treatment_end", 4))
if cfg_get("treatments", None) is not None:
    raise SystemExit(
        "Config key 'treatments' is ambiguous in the gridded engine. "
        "Use treatment_start/treatment_end for a contiguous range, or "
        "treatment_list for explicit non-contiguous treatment IDs."
    )
TREATMENT_LIST = unique_preserve_order(as_int_list(cfg_get("treatment_list", [])))
if TREATMENT_END < TREATMENT_START:
    raise SystemExit(
        f"treatment_end ({TREATMENT_END}) must be >= treatment_start ({TREATMENT_START})."
    )
if any(t < 1 for t in TREATMENT_LIST):
    raise SystemExit("treatment_list must contain positive integer treatment IDs.")
TREATMENT_RUN_LABEL = (
    ",".join(str(t) for t in TREATMENT_LIST)
    if TREATMENT_LIST
    else f"{TREATMENT_START}-{TREATMENT_END}"
)
SEQUENCE_START  = int(cfg_get("sequence_start", 1))
SEQUENCE_END    = int(cfg_get("sequence_end", 1))

# --- 0.10 HPC & switches ----------------------------------------------------
ZIP_FOR_HPC         = bool(cfg_get("zip_for_hpc", False))
RUN_STEP_1_SOILS    = bool(cfg_get("run_step_1_soils", True))
RUN_STEP_2_WEATHER  = bool(cfg_get("run_step_2_weather", True))
DOWNLOAD_ONLY       = bool(cfg_get("download_only", False))
CHECK_PROVENANCE = bool(cfg_get("check_provenance", True))
RUN_DSSAT_EXECUTION = bool(cfg_get("run_dssat_execution", True))
CLEANUP_RUN_FOLDERS = bool(cfg_get("cleanup_run_folders", False))
ARCHIVE_FAILED_RUN_FOLDERS = bool(cfg_get("archive_failed_run_folders", False))
RESUME_DSSAT_RUNS   = bool(cfg_get("resume_dssat_runs", False))


def archive_failed_run_folders(failed_ids: list[str]) -> bool:
    """Write failed per-point folders to one durable, scenario-level ZIP."""
    failed_ids = list(dict.fromkeys(str(ID) for ID in failed_ids))
    os.makedirs(FINAL_OUTPUT_DIR, exist_ok=True)

    if not failed_ids:
        # Do not leave a stale failure archive after a clean rerun.
        if os.path.exists(FAILED_RUN_ARCHIVE_PATH):
            os.remove(FAILED_RUN_ARCHIVE_PATH)
            print(f"Removed stale failed-run archive: {FAILED_RUN_ARCHIVE_PATH}")
        return True

    available_ids = [
        ID for ID in failed_ids
        if os.path.isdir(os.path.join(DSSAT_RUN_DIR, ID))
    ]
    if not available_ids:
        print(
            "WARNING: failed-run archiving was requested, but none of the "
            "failed point folders exist; no ZIP was written."
        )
        return False

    tmp_path = FAILED_RUN_ARCHIVE_PATH + ".tmp"
    try:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("FAILED_IDS.txt", "\n".join(failed_ids) + "\n")
            for ID in available_ids:
                point_dir = os.path.join(DSSAT_RUN_DIR, ID)
                for root, dirs, files in os.walk(point_dir):
                    rel_root = os.path.relpath(root, DSSAT_RUN_DIR)
                    if not dirs and not files:
                        zf.writestr(rel_root.rstrip("/") + "/", "")
                    for file_name in files:
                        abs_path = os.path.join(root, file_name)
                        arc_path = os.path.relpath(abs_path, DSSAT_RUN_DIR)
                        zf.write(abs_path, arc_path)
        os.replace(tmp_path, FAILED_RUN_ARCHIVE_PATH)
        print(
            f"Archived {len(available_ids)} failed run folder(s) -> "
            f"{FAILED_RUN_ARCHIVE_PATH}"
        )
        missing_count = len(failed_ids) - len(available_ids)
        if missing_count:
            print(
                f"WARNING: {missing_count} failed point folder(s) were absent "
                "and could not be included in the ZIP."
            )
        return True
    except Exception as exc:
        if os.path.exists(tmp_path):
            os.remove(tmp_path)
        print(
            f"WARNING: could not archive failed run folders: {exc}. "
            "Failed folders will be preserved uncompressed."
        )
        return False


def _sha256_file(path: str) -> str | None:
    p = Path(path)
    if not p.exists() or not p.is_file():
        return None
    digest = hashlib.sha256()
    with p.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _sha256_dataset(path: str) -> str | None:
    """Hash a file-backed spatial dataset, including shapefile sidecars."""
    p = Path(path)
    if p.suffix.lower() != ".shp":
        return _sha256_file(str(p))
    members = sorted(x for x in p.parent.glob(p.stem + ".*") if x.is_file())
    if not members:
        return None
    digest = hashlib.sha256()
    for member in members:
        digest.update(member.suffix.lower().encode("ascii", "ignore"))
        file_hash = _sha256_file(str(member))
        digest.update((file_hash or "").encode("ascii"))
    return digest.hexdigest()


def _sha256_file_collection(paths) -> str | None:
    """Hash file names and contents for an order-independent input collection."""
    members = sorted(
        (Path(path) for path in paths if path and Path(path).is_file()),
        key=lambda path: path.as_posix(),
    )
    if not members:
        return None
    digest = hashlib.sha256()
    for member in members:
        digest.update(member.name.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")
        digest.update((_sha256_file(str(member)) or "").encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


_boundary_path = os.path.join(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME)
# The mask reads a relative raster path from the input root, the sampler from the code root.
_raster_path = resolve_config_path(
    CROPLAND_RASTER_FILE, INPUT_ROOT_DIR if SAMPLING_STRATEGY is None else CODE_ROOT_DIR
) if CROPLAND_RASTER_FILE else ""
RUN_PROVENANCE = {
    "schema": 2,
    "grid": {"spacing_m": GRID_SPACING_METERS, "existing": USE_EXISTING_POINT_SHAPEFILE,
             "existing_sha256": _sha256_dataset(EXISTING_POINT_SHAPEFILE_PATH),
             "boundary_sha256": _sha256_dataset(_boundary_path),
             "filter": [BOUNDARY_FILTER_COLUMN, BOUNDARY_FILTER_VALUE],
             "master": {"enabled": USE_MASTER_GRID,
                         "spacing_m": MASTER_GRID_SPACING_METERS,
                         "crs": MASTER_GRID_CRS,
                         "origin": [MASTER_GRID_ORIGIN_X, MASTER_GRID_ORIGIN_Y],
                         "phase": [MASTER_GRID_PHASE_ROW, MASTER_GRID_PHASE_COL],
                         "path": os.path.abspath(MASTER_GRID_PATH) if USE_MASTER_GRID else None}},
    "cropland": {"enabled": USE_CROPLAND_MASK, "raster_sha256": _sha256_file(_raster_path),
                 "classes": CROPLAND_CLASSES, "min_fraction": CROPLAND_MIN_FRACTION,
                 "filter_basis": CROPLAND_FILTER_BASIS, "nodata": CROPLAND_NODATA,
                 "clip_to_boundary": CROPLAND_CLIP_TO_BOUNDARY,
                 "relocate_anchor": CROPLAND_RELOCATE_ANCHOR,
                 "sampling_identity": _SAMPLING_GRID_KEY,
                 "sampling_strategy": SAMPLING_STRATEGY},
    "weather": {"source": WEATHER_SOURCE, "years": [WEATHER_START_YEAR, WEATHER_END_YEAR],
                "chirps": [CHIRPS_RESOLUTION, CHIRPS_V3_PRODUCT, CHIRPS_V3_STREAM,
                            CHIRPS_V3_FETCH_MODE, CHIRPS_V3_RESOLUTION, CHIRPS_V3_MONTHS]},
    "soil": {"source": SOIL_SOURCE, "external_sha256": (_sha256_file(EXTERNAL_SOIL_FILE) if CHECK_PROVENANCE else None),
             "soilgrids_mode": SOILGRIDS_MODE, "polaris_stat": POLARIS_STAT},
    "model": {"template": TEMPLATE_FILE_NAME, "template_sha256": _sha256_file(TEMPLATE_FILE_PATH),
              "crop": CROP_EXTENSION, "mode": RUN_MODE,
              "treatments": TREATMENT_LIST or list(range(TREATMENT_START, TREATMENT_END + 1)),
              "sequences": [SEQUENCE_START, SEQUENCE_END]},
}
if INITIAL_SOIL_WATER != "template":
    RUN_PROVENANCE["model"]["initial_soil_water"] = [INITIAL_SOIL_WATER, INITIAL_SOIL_WATER_FRACTION]
RUN_CACHE_KEY = hashlib.sha256(
    json.dumps(RUN_PROVENANCE, sort_keys=True, default=str).encode("utf-8")
).hexdigest()[:12]
# Per-point resume folders are content-addressed. The public combined-results
# filename stays stable for downstream scripts, but stale point results cannot
# leak into a changed scientific scenario.
DSSAT_RUN_DIR = os.path.join(RUNS_ROOT_DIR, f"{DSSAT_RUN_NAME}_{RUN_CACHE_KEY}")
# When a DSSATPRO.V48 is available next to the executable, DSSAT resolves
# genotype/species/SDA/CO2 support files from the install directory, so they do
# NOT need copying into every run folder - a big metadata saving at scale
# (thousands of points x ~27 files). Set bundle_genotype_files: true to force
# copying them anyway, for self-contained folders you zip and ship to a machine
# whose DSSATPRO does not point at a matching install.
BUNDLE_GENOTYPE_FILES = bool(cfg_get("bundle_genotype_files", False))
# Link genotype/FileX support files into each run folder by symlink (cheap, no
# data copied) instead of copying. Falls back to a real copy automatically when
# the OS/filesystem does not support symlinks. Set use_symlinks: false to always
# copy (e.g. for folders you zip and ship elsewhere).
USE_SYMLINKS = bool(cfg_get("use_symlinks", True))


def _link_or_copy(src: str, dst: str, use_symlinks: bool = True) -> None:
    """Provision a file into a run folder: symlink (cheap) when use_symlinks, with
    an automatic copy fallback if the OS/filesystem rejects symlinks; otherwise
    copy. No-op if src is missing or dst already exists."""
    if not os.path.exists(src) or os.path.exists(dst):
        return
    if use_symlinks:
        try:
            os.symlink(src, dst)
            return
        except (OSError, NotImplementedError):
            pass
    try:
        shutil.copy2(src, dst)
    except OSError:
        pass


# --- 0.11 Parallelism -------------------------------------------------------
# Core counts are read from config.yml (soil_cores / weather_cores / dssat_cores).
# "auto" (the default) = all logical CPUs minus 1.
# Soil/weather steps are API/IO-bound; dssat step is CPU+disk-bound.
def _resolve_cores(key: str) -> int:
    v = cfg_get(key, "auto")
    if str(v).lower() == "auto" or not str(v).strip():
        return max(1, multiprocessing.cpu_count() - 1)
    return max(1, int(v))


def _resolve_optional_path(path: str) -> str:
    path = str(path or "").strip()
    if not path:
        return ""
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path(INPUT_ROOT_DIR) / p
    return str(p)


def apply_cropland_mask(points_gdf, raster_file: str, grid_spacing_m: float,
                        classes, min_fraction: float = 0,
                        strict: bool = False,
                        filter_basis: str = "cell_fraction",
                        boundary_gdf=None,
                        clip_to_boundary: bool = True,
                        relocate_anchor: bool = False,
                        nodata_as: str = "noncrop"):
    """Attach cropland support and keep eligible cells.

    By default the square represented by each point is intersected with the
    study boundary before cell area and cropland fraction are calculated.
    Optionally move the retained simulation point to the nearest cropland pixel
    centre inside that clipped cell while preserving the point ID and original
    coordinates for auditability.

    ``nodata_as="noncrop"`` counts raster gaps, and any part of a cell beyond the
    raster, as not cropland. ``"exclude"`` leaves them out of the fraction, which
    then overstates ``crop_ha`` where the raster covers only part of a cell.
    """
    def fallback(message: str):
        if strict:
            raise RuntimeError(message)
        print(f"WARNING: {message} Continuing with all grid cells.")
        return points_gdf

    raster_file = _resolve_optional_path(raster_file)
    if not raster_file or not os.path.exists(raster_file):
        return fallback(f"Cropland mask enabled, but cropland_raster_file is missing or not found: '{raster_file}'")

    try:
        import rasterio
        from rasterio.features import geometry_mask
        from rasterio.mask import mask as rio_mask
    except Exception as exc:  # noqa: BLE001
        return fallback(f"Cropland mask enabled, but rasterio is not available: {exc}")

    if not classes:
        return fallback("Cropland mask enabled, but cropland_classes is empty.")

    with rasterio.open(raster_file) as src:
        if src.crs is None:
            return fallback(f"Cropland raster has no CRS: {raster_file}")
        if src.crs.is_geographic:
            return fallback("Cropland raster is longitude/latitude. Reproject it to a meter-based CRS before grid-cell fraction extraction.")

        if globals().get('GRID_BOUNDARY_SELECTION','centre_inside') == 'cell_intersection':
            from pyproj import CRS
            if CRS.from_user_input(src.crs) != CRS.from_user_input(MASTER_GRID_CRS):
                raise ValueError('cell_intersection cropland raster CRS must match master_grid_crs; reproject the raster explicitly')
        print(f"Applying cropland mask from {raster_file} (classes: {', '.join(map(str, classes))})")
        pts_r = points_gdf.to_crs(src.crs)
        boundary_geom = None
        if clip_to_boundary:
            if boundary_gdf is None or len(boundary_gdf) == 0:
                print("WARNING: cropland_clip_to_boundary=true but no study boundary is available; using complete square cells.")
            else:
                boundary_r = boundary_gdf.to_crs(src.crs)
                boundary_geom = (
                    boundary_r.geometry.union_all()
                    if hasattr(boundary_r.geometry, "union_all")
                    else boundary_r.geometry.unary_union
                )
        sample_xy = [(geom.x, geom.y) for geom in pts_r.geometry]
        point_crop = []
        for value in src.sample(sample_xy, indexes=1, masked=True):
            scalar = value[0]
            point_crop.append(
                np.nan if np.ma.is_masked(scalar) else float(scalar in classes)
            )
        half = grid_spacing_m / 2.0
        fractions = []
        domain_areas_ha = []
        nearest_crop_xy = []
        for geom in pts_r.geometry:
            cell = box(geom.x - half, geom.y - half, geom.x + half, geom.y + half)
            domain_cell = cell.intersection(boundary_geom) if boundary_geom is not None else cell
            if domain_cell.is_empty:
                fractions.append(np.nan)
                domain_areas_ha.append(0.0)
                nearest_crop_xy.append(None)
                continue
            domain_areas_ha.append(float(domain_cell.area) / 10000.0)
            try:
                arr, arr_transform = rio_mask(
                    src, [mapping(domain_cell)], crop=True, filled=False
                )
                data = arr[0]
                valid = ~np.ma.getmaskarray(data)
                if src.nodata is not None:
                    valid &= np.asarray(data) != src.nodata
                if not np.any(valid):
                    fractions.append(np.nan)
                    nearest_crop_xy.append(None)
                    continue
                crop_pixels = valid & np.isin(np.asarray(data), classes)
                pixels = valid.sum()
                raster_share = 1.0
                if nodata_as == "noncrop":
                    pixels = geometry_mask([mapping(domain_cell)], data.shape, arr_transform,
                                           invert=True).sum()
                    raster_share = domain_cell.intersection(box(*src.bounds)).area / domain_cell.area
                fractions.append(float(crop_pixels.sum() / pixels * raster_share))
                if relocate_anchor and np.any(crop_pixels):
                    rc = np.argwhere(crop_pixels)
                    xs, ys = rasterio.transform.xy(
                        arr_transform, rc[:, 0], rc[:, 1], offset="center"
                    )
                    xy = np.column_stack([np.asarray(xs), np.asarray(ys)])
                    nearest_crop_xy.append(tuple(xy[np.argmin(
                        (xy[:, 0] - geom.x) ** 2 + (xy[:, 1] - geom.y) ** 2
                    )]))
                else:
                    nearest_crop_xy.append(None)
            except Exception:  # noqa: BLE001
                fractions.append(np.nan)
                nearest_crop_xy.append(None)

    out = points_gdf.copy()
    frac = np.clip(np.asarray(fractions, dtype=float), 0, 1)
    out["crop_frac"] = frac
    out["crop_pct"] = np.round(frac * 100, 4)
    out["full_ha"] = (grid_spacing_m ** 2) / 10000.0
    out["cell_ha"] = np.round(np.asarray(domain_areas_ha, dtype=float), 4)
    out["crop_ha"] = np.round(out["cell_ha"] * out["crop_frac"], 4)
    out["crop_pt"] = np.asarray(point_crop, dtype=float)

    if filter_basis == "point":
        keep = out["crop_pt"].eq(1)
    elif min_fraction <= 0:
        keep = out["crop_frac"].notna() & (out["crop_frac"] > 0)
    else:
        keep = out["crop_frac"].notna() & (out["crop_frac"] >= min_fraction)
    kept = int(keep.sum())
    pct = 100 * kept / len(out) if len(out) else 0
    print(f"Cropland mask retained {kept} of {len(out)} grid cells ({pct:.1f}%).")
    if kept == 0:
        raise RuntimeError("Cropland mask removed all grid cells. Lower cropland_min_fraction or check cropland raster/classes.")

    kept_idx = np.flatnonzero(np.asarray(keep))
    out = out.loc[keep].copy()
    original_wgs = points_gdf.to_crs("EPSG:4326")
    original_xy = np.asarray([[p.x, p.y] for p in original_wgs.geometry])
    out["orig_lon"] = original_xy[kept_idx, 0]
    out["orig_lat"] = original_xy[kept_idx, 1]
    out["anchor_mv"] = 0
    out["anchor_km"] = 0.0
    if relocate_anchor:
        moved_r = pts_r.loc[keep].copy()
        moved_geoms = list(moved_r.geometry)
        for j, source_idx in enumerate(kept_idx):
            target = nearest_crop_xy[source_idx]
            if target is None:
                continue
            old = moved_geoms[j]
            moved_geoms[j] = Point(*target)
            out.iloc[j, out.columns.get_loc("anchor_mv")] = 1
            out.iloc[j, out.columns.get_loc("anchor_km")] = round(
                math.hypot(target[0] - old.x, target[1] - old.y) / 1000.0, 6
            )
        moved_r.geometry = moved_geoms
        out.geometry = moved_r.to_crs(points_gdf.crs).geometry.values
        moved_wgs = out.to_crs("EPSG:4326")
        moved_xy = np.asarray([[p.x, p.y] for p in moved_wgs.geometry])
        if "LONG" in out.columns:
            out["LONG"] = moved_xy[:, 0]
        if "LAT" in out.columns:
            out["LAT"] = moved_xy[:, 1]
    try:
        out.to_file(POINT_SHAPEFILE_PATH)
    except Exception as exc:  # noqa: BLE001
        print(f"WARNING: Could not rewrite cropland-filtered grid shapefile: {exc}")
    return out


SOIL_CORES     = _resolve_cores("soil_cores")
WEATHER_CORES  = _resolve_cores("weather_cores")
DSSAT_CORES    = _resolve_cores("dssat_cores")
print(f"Parallelism: soil={SOIL_CORES}  weather={WEATHER_CORES}  dssat={DSSAT_CORES} core(s)")

# =============================================================================
# SECTION 1 - LOAD HELPER MODULES
# =============================================================================
sys.path.insert(0, PY_SCRIPTS_DIR)
from initial_soil_water import set_initial_soil_water

# Use the installed monorepo packages.
try:
    from cropmodel_data import dssat_path_issue, dssat_settings, repair_input_quality, soil_file_issue, soil_file_warning
except ImportError as exc:
    raise ImportError(
        "This driver requires the fixed-column soil preflight in the updated cropmodel_data package. "
        "Install the corrected local checkout before running; preserve existing caches."
    ) from exc


def _combine_sol_files(individual_sol_dir, combined_sol_path):
    """Combine per-point .SOL files into a single DSSAT soil file."""
    sol_files = sorted(f for f in os.listdir(individual_sol_dir) if f.endswith(".SOL"))
    with open(combined_sol_path, "w", encoding="utf-8") as out_fh:
        out_fh.write("*SOILS: Combined\n")
        for sf in sol_files:
            with open(os.path.join(individual_sol_dir, sf), encoding="utf-8") as in_fh:
                data = in_fh.read()
                first_star = data.find("\n*")
                if first_star == -1:
                    first_star = 0 if data.startswith("*") else len(data)
                else:
                    first_star += 1
                out_fh.write(data[first_star:])
    return len(sol_files)


def apply_soil_repairs(sol_dir, target_ids=None, combined_sol=None):
    """Run optional Step-2 deterministic soil repair on generated .SOL files."""
    if not REPAIR_SOIL_PROFILES:
        return
    import shutil
    import tempfile

    targets = []
    if sol_dir and os.path.isdir(sol_dir):
        if target_ids is None:
            targets = sorted(
                os.path.join(sol_dir, f) for f in os.listdir(sol_dir) if f.endswith(".SOL")
            )
        else:
            seen = set()
            for sid in target_ids:
                s = str(sid)
                if s not in seen:
                    seen.add(s)
                    p = os.path.join(sol_dir, s + ".SOL")
                    if os.path.isfile(p):
                        targets.append(p)

    log_dir = sol_dir if (sol_dir and os.path.isdir(sol_dir)) else (
        os.path.dirname(combined_sol) if combined_sol else "."
    )
    repair_log = os.path.join(log_dir, "soil_repair.log")
    repaired_files = 0
    total_changes = 0
    failed_files = 0

    with tempfile.TemporaryDirectory() as tmp_dir, open(repair_log, "a", encoding="utf-8") as log_fh:
        for src in targets:
            out = os.path.join(tmp_dir, os.path.basename(src))
            try:
                res = repair_input_quality(src, "soil", output_path=out, policy=SOIL_REPAIR_POLICY, in_place=False)
                n_changes = len(res.get("changes", []))
                if n_changes > 0 and os.path.isfile(out):
                    shutil.copyfile(out, src)
                    # The hydraulics record names the file it describes by its hash.
                    if os.path.isfile(src + ".hydraulics.json") and os.path.isfile(out + ".hydraulics.json"):
                        shutil.copyfile(out + ".hydraulics.json", src + ".hydraulics.json")
                    repaired_files += 1
                    total_changes += n_changes
                    log_fh.write(f"{os.path.basename(src)}: {n_changes} change(s)\n")
            except Exception as exc:
                failed_files += 1
                log_fh.write(f"{os.path.basename(src)}: ERROR {exc}\n")

        if combined_sol:
            if targets:
                _combine_sol_files(sol_dir, combined_sol)
            elif os.path.isfile(combined_sol):
                out = os.path.join(tmp_dir, os.path.basename(combined_sol))
                try:
                    res = repair_input_quality(combined_sol, "soil", output_path=out, policy=SOIL_REPAIR_POLICY, in_place=False)
                    n_changes = len(res.get("changes", []))
                    if n_changes > 0 and os.path.isfile(out):
                        shutil.copyfile(out, combined_sol)
                        repaired_files += 1
                        total_changes += n_changes
                        log_fh.write(f"{os.path.basename(combined_sol)}: {n_changes} change(s)\n")
                except Exception as exc:
                    failed_files += 1
                    log_fh.write(f"{os.path.basename(combined_sol)}: ERROR {exc}\n")

    print(
        f"Soil profile repair complete: {repaired_files} file(s) modified "
        f"({total_changes} change(s)), {failed_files} failed. Log: {repair_log}"
    )


def warn_soil_pore_space(directory, ids):
    """Report usable profiles that hold more water than their own density allows."""
    found = [(str(i), soil_file_warning(os.path.join(directory, f"{i}.SOL"))) for i in ids]
    found = [item for item in found if item[1]]
    if found:
        print(f"WARNING: {len(found)} of {len(ids)} soil profile(s) have an impossible saturation. "
              f"Example {found[0][0]}: {found[0][1]}. Set repair_soil_profiles: true to lower "
              "estimated values, or delete these .SOL files to build them again.")


def clean_invalid_soils(directory, ids):
    """Discard only unusable derived profiles so resume can fetch them again.

    Required fixed-column/hydraulic checks apply even when optional download
    checking is disabled. No source rasters or valid profiles are removed.
    """
    for soil_id in ids:
        path = os.path.join(directory, str(soil_id) + ".SOL")
        if os.path.isfile(path):
            issue = soil_file_issue(path)
            if issue:
                print(f"Removing invalid derived soil profile {soil_id}: {issue}")
                os.remove(path)

from cropmodel_data.weather_daymet        import process_weather_daymet
from cropmodel_data.weather_nasapower     import process_weather_nasapower
from cropmodel_data.weather_gridmet       import process_weather_gridmet
from cropmodel_data.weather_openmeteo     import process_weather_openmeteo
from cropmodel_data.weather_nasapower_chirps import process_weather_nasapower_chirps
from cropmodel_data.weather_chirps_v3     import process_weather_nasapower_chirps_v3
from cropmodel_data.weather_agera5        import process_weather_agera5
from cropmodel_data.weather_validation    import is_wth_valid
from inspect import signature as _weather_signature
if not {"start_date", "end_date"}.issubset(_weather_signature(is_wth_valid).parameters):
    raise ImportError(
        "This driver requires the weather-recovery update in cropmodel_data. "
        "After active input jobs finish, install the corrected local checkout and restart Python."
    )
from cropmodel_data.weather_dwd           import process_weather_dwd
from cropmodel_data.weather_eobs          import process_weather_eobs
from cropmodel_data.weather_xavier        import process_weather_xavier
from cropmodel_data.weather_cmfd          import process_weather_cmfd
from cropmodel_data.weather_chelsa_w5e5   import process_weather_chelsa_w5e5
from cropmodel_data.weather_agmip         import process_weather_agmerra, process_weather_agcfsr
from cropmodel_data.weather_silo          import process_weather_silo
from cropmodel_data.weather_prism         import process_weather_prism
from cropmodel_data.weather_mswx          import process_weather_mswx
from cropmodel_data.weather_mswep         import process_weather_mswep
from cropmodel_data.weather_crujra        import process_weather_crujra
from cropmodel_data.weather_terraclimate  import process_weather_terraclimate
from cropmodel_data.weather_repair        import (
    audit_weather_quality,
    repair_weather_date_gaps,
    repair_weather_missing_values,
    repair_weather_temperature_inversions,
)


def weather_required_columns():
    """Fields that the shared validator must require for this provider."""
    core = ("SRAD", "TMAX", "TMIN", "RAIN")
    if str(WEATHER_SOURCE).upper() == "AGERA5":
        return core + ("TDEW", "RH2M", "WIND")
    return core


WEATHER_VALIDATION_END_DATE = f"{WEATHER_END_YEAR:04d}-12-31"
if WEATHER_SOURCE.upper() == "AGERA5":
    from datetime import date, timedelta
    WEATHER_VALIDATION_END_DATE = min(
        date(WEATHER_END_YEAR, 12, 31), date.today() - timedelta(days=10)).isoformat()


def weather_file_is_valid(path, start_yr=None):
    if start_yr is None:
        start_yr = WEATHER_START_YEAR
    try:
        stat = os.stat(path)
    except OSError:
        return False
    repair_inversions = bool(globals().get("REPAIR_WEATHER_TEMPERATURE_INVERSIONS", False))
    key = (str(path), stat.st_size, stat.st_mtime_ns, start_yr, WEATHER_END_YEAR,
           str(WEATHER_VALIDATION_END_DATE), tuple(weather_required_columns()),
           repair_inversions)
    cache = getattr(weather_file_is_valid, "_cache", None)
    if cache is None:
        cache = weather_file_is_valid._cache = {}
    if key not in cache:
        cache[key] = is_wth_valid(path, WEATHER_END_YEAR, start_year=start_yr,
            end_date=WEATHER_VALIDATION_END_DATE, required_columns=weather_required_columns(),
            allow_temperature_inversion=not repair_inversions)
        if len(cache) % 100 == 0:
            print(f"Weather QA: {len(cache)} files checked", flush=True)
    return cache[key]

# Soil sources that write one .SOL per grid point named by the point ID (so
# SOIL_ID == point ID and the per-point combine logic below applies). The other
# sources (SoilGrids / HWSD) map points to shared profile IDs instead.
_PER_POINT_SOIL = ("SSURGO", "GNATSGO", "ISDASOIL", "LUCAS", "SSURGO_ALDERMAN")
# Soil sources that need no pre-downloaded external file (queried online).
_KEYLESS_ONLINE_SOIL = ("SSURGO", "GNATSGO", "ISDASOIL", "SOILGRIDS_ONLINE", "POLARIS", "SSURGO_ALDERMAN")
from cropmodel_data.soil_ssurgo           import process_soils_ssurgo
from cropmodel_data.soil_ssurgo_alderman  import process_soils_ssurgo_alderman
from cropmodel_data.soil_gnatsgo          import process_soils_gnatsgo
from cropmodel_data.soil_isdasoil         import process_soils_isdasoil
from cropmodel_data.soil_lucas            import process_soils_lucas
from cropmodel_data.soil_agmip            import process_soils_agmip
from cropmodel_data.soil_soilgrids        import process_soils_soilgrids
from cropmodel_data.soil_soilgrids_online import process_soils_soilgrids_online
from cropmodel_data.soil_polaris          import process_soils_polaris
from cropmodel_data.soil_hwsd             import process_soils_hwsd
from cropmodel_data.soil_hihydrosoil      import process_soils_hihydrosoil
from cropmodel_data.soil_slga             import process_soils_slga
from cropmodel_data.soil_wise30sec        import process_soils_wise30sec
from cropmodel_data.soil_wosis            import process_soils_wosis


# Optional land-mask-constrained nearest-valid sampling. Model coordinates stay fixed.
from cropmodel_data.spatial_fallback import spatial_fallback_provider, repair_fallback_weather
from cropmodel_data.input_lock import acquire_input_lock, release_input_lock
from cropmodel_data.cache_location import resolve_input_cache_name
_fallback_repair_config = {k: cfg_get(k, None) for k in ("repair_weather_missing_values","repair_weather_date_gaps","repair_weather_temperature_inversions","weather_repair_max_gap_days","weather_repair_window_days","weather_repair_variables","weather_repair_inversion_method","weather_repair_max_inversion_c") if cfg_get(k, None) is not None}
_fallback_options = dict(
    repair=lambda directory, ids: repair_fallback_weather(directory, ids, _fallback_repair_config),
    allow_temperature_inversion=not bool(REPAIR_WEATHER_TEMPERATURE_INVERSIONS),
    enabled=bool(cfg_get("input_fallback_enabled", False)),
    mode=str(cfg_get("input_fallback_mode", "nearest_valid_land")),
    search_step_m=float(cfg_get("input_fallback_search_step_m", 50)),
    land_mask=resolve_config_path(str(cfg_get("input_fallback_land_mask", "")), CODE_ROOT_DIR),
    land_values=list(cfg_get("input_fallback_land_values", [])),
    resolution_fraction=float(cfg_get("input_fallback_resolution_fraction",0)),
    resolution_m=float(cfg_get("input_fallback_resolution_m",GRID_SPACING_METERS)),
    max_distance_m=float(cfg_get("input_fallback_max_distance_m", 500)),
    max_candidates=int(cfg_get("input_fallback_max_candidates", 10000)),
    cell_size_m=(float(cfg_get("input_fallback_resolution_m",GRID_SPACING_METERS)) or None) if bool(cfg_get("input_fallback_within_cell", True)) else None,
    cell_crs=str(cfg_get("input_fallback_cell_crs", "EPSG:5070")),
    log_file=os.path.join(RESULTS_ROOT_DIR, "sampling_fallback.log"),
)
for _provider_name, _provider in list(globals().items()):
    if _provider_name.startswith(("process_weather_", "process_soils_")) and callable(_provider):
        globals()[_provider_name] = spatial_fallback_provider(_provider, _fallback_options)

print(f"Sourcing helper modules from: {PY_SCRIPTS_DIR}")

# =============================================================================
# SECTION 1b - PRE-FLIGHT CHECKS
# =============================================================================
print("Running Pre-flight Checks...")

if not USE_EXISTING_POINT_SHAPEFILE:
    shp = os.path.join(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME)
    if not os.path.exists(shp):
        sys.exit(f"CRITICAL: Boundary shapefile not found: {shp}")

if not os.path.exists(TEMPLATE_FILE_PATH):
    sys.exit(f"CRITICAL: DSSAT Template file not found: {TEMPLATE_FILE_PATH}")

if SOIL_SOURCE == "HWSD":
    for _f, _what in [(HWSD_RASTER_FILE, "raster"), (HWSD_DB_FILE, "database")]:
        if not os.path.exists(_f):
            sys.exit(
                f"CRITICAL: HWSD {_what} file not found: {_f}\n"
                f"Download HWSD v2.0 from FAO and set hwsd_raster_file / "
                f"hwsd_db_file in config.yml."
            )
elif SOIL_SOURCE == "LUCAS":
    if not os.path.exists(LUCAS_CSV):
        sys.exit(
            f"CRITICAL: LUCAS topsoil table not found: {LUCAS_CSV}\n"
            f"Request it free from ESDAC (esdac.jrc.ec.europa.eu) and set "
            f"lucas_csv in config.yml."
        )
elif (SOIL_SOURCE not in _KEYLESS_ONLINE_SOIL
        and not os.path.exists(EXTERNAL_SOIL_FILE)):
    sys.exit(
        f"CRITICAL: External soil file needed for {SOIL_SOURCE} "
        f"but not found at: {EXTERNAL_SOIL_FILE}"
    )

print("All checks passed. Starting pipeline...")

# =============================================================================
# SECTION 2 - HELPER FUNCTIONS
# =============================================================================

from cropmodel_runtime import (
    create_grid_points,
    create_master_grid_points,
    derive_nested_grid_points,
    load_existing_points,
    extend_weather_repeat_single_ignore_partial,
    _write_dssbatch,
    _write_dssbatch_sequence,
    _run_dssat,
    _read_csv_safe,
    _merge_supplemental,
    _build_result_rows,
    _run_simulation,
    _run_one_point
)


# =============================================================================
# UNRESOLVABLE-POINT CACHES (module level so they can be imported and tested)
# =============================================================================

def load_unresolvable_point_ids(cache_path: str) -> set:
    if not cache_path or not os.path.exists(cache_path):
        return set()
    try:
        if cache_path.lower().endswith(".json"):
            with open(cache_path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return {str(k) for k in data.keys()}
            if isinstance(data, list):
                return {str(x) for x in data}
        elif cache_path.lower().endswith(".csv"):
            df = pd.read_csv(cache_path, dtype=str)
            for c in ("ID", "point_id", "id"):
                if c in df.columns:
                    return set(df[c].dropna().astype(str))
    except Exception:
        return set()
    return set()


def load_weather_exclusions(cache_path):
    """Only durable exclusions may suppress retries; legacy failures cannot."""
    ids = load_unresolvable_point_ids(cache_path)
    try:
        with open(cache_path, encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            ids -= {str(pid) for pid, record in data.items()
                    if isinstance(record, dict) and (
                        str(record.get("reason", "")).startswith("failed_after_")
                        or record.get("status") == "retryable")}
    except (OSError, ValueError):
        pass
    return ids


def load_soil_exclusions(cache_path):
    try:
        with open(cache_path, encoding="utf-8") as fh:
            data = json.load(fh)
        return {str(pid) for pid, record in data.items()
                if isinstance(record, dict) and (
                    record.get("status") == "permanent" or (
                        "status" not in record and
                        str(record.get("reason", "")).startswith(("no-soil:", "no-layers:"))))}
    except (OSError, ValueError, AttributeError):
        return set()


def save_unresolvable_point_ids(cache_path: str, new_ids, reasons=None) -> bool:
    ids = [str(x) for x in new_ids if str(x).strip()]
    if not ids:
        return False
    try:
        os.makedirs(os.path.dirname(os.path.abspath(cache_path)), exist_ok=True)
        existing = {}
        if os.path.exists(cache_path):
            try:
                with open(cache_path, "r", encoding="utf-8") as fh:
                    parsed = json.load(fh)
                if isinstance(parsed, dict):
                    existing = parsed
            except Exception:
                existing = {}
        tstr = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(reasons, str):
            reasons = [reasons] * len(ids)
        elif reasons is not None and len(reasons) == 1:
            reasons = list(reasons) * len(ids)
        for i, pid in enumerate(ids):
            rsn = (
                str(reasons[i])
                if reasons is not None and len(reasons) > i and str(reasons[i]).strip()
                else "unresolvable_or_out_of_bounds"
            )
            status = "permanent" if rsn.startswith(("no-soil:", "no-layers:", "no-coverage:", "no-tabular:", "outside_coverage")) else "retryable"
            existing[pid] = {"reason": rsn, "status": status, "updated_at": tstr}
        with open(cache_path, "w", encoding="utf-8") as fh:
            json.dump(existing, fh, indent=2)
        return True
    except Exception:
        return False


def remove_unresolvable_point_ids(cache_path: str, ids_to_remove) -> bool:
    ids_set = set(str(x) for x in ids_to_remove if str(x).strip())
    if not os.path.exists(cache_path) or not ids_set:
        return False
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            orig_len = len(data)
            for pid in ids_set:
                data.pop(pid, None)
            if len(data) != orig_len:
                with open(cache_path, "w", encoding="utf-8") as fh:
                    json.dump(data, fh, indent=2)
            return True
    except Exception:
        return False
    return False


if __name__ == '__main__':
    # Say this before hours of downloads; DSSAT's own message does not name the path.
    _path_issue = None if DOWNLOAD_ONLY or ZIP_FOR_HPC else dssat_path_issue(DSSAT_EXE_PATH)
    if _path_issue:
        print(f"WARNING: {_path_issue}")

    # =============================================================================
    # STEP 0 - CREATE / LOAD GRID POINTS
    # =============================================================================
    print("=" * 60)
    print("STEP 0: PREPARING GRIDFILE / POINTS")
    print("=" * 60)

    os.makedirs(GRIDPOINTS_OUTPUT_DIR, exist_ok=True)

    grid_manifest_path = Path(POINT_SHAPEFILE_PATH).with_suffix(".grid-provenance.json")
    recorded_grid_provenance = None
    try:
        recorded_grid_provenance = json.loads(grid_manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    grid_identity = {"grid": RUN_PROVENANCE["grid"], "cropland": RUN_PROVENANCE["cropland"]}
    boundary_sf = None

    can_reuse_derived = (
        not USE_EXISTING_POINT_SHAPEFILE
        and ((USE_CROPLAND_MASK and REUSE_CROPLAND_GRID)
             or (USE_MASTER_GRID and REUSE_MASTER_GRID))
        and os.path.exists(POINT_SHAPEFILE_PATH)
        and (SAMPLING_STRATEGY is None or all(Path(POINT_SHAPEFILE_PATH).with_suffix(ext).exists()
             for ext in (".cells.gpkg", ".sampling.json")))
        and recorded_grid_provenance == grid_identity)
    if not can_reuse_derived:
        # An interrupted rebuild must not leave a new grid beside the old identity.
        grid_manifest_path.unlink(missing_ok=True)

    if can_reuse_derived:
        print(f"Reusing existing derived grid: {POINT_SHAPEFILE_PATH}")
        gridfile = gpd.read_file(POINT_SHAPEFILE_PATH)
    elif USE_EXISTING_POINT_SHAPEFILE:
        print(f"Using existing point shapefile: {EXISTING_POINT_SHAPEFILE_PATH}")
        gridfile = load_existing_points(EXISTING_POINT_SHAPEFILE_PATH, POINT_SHAPEFILE_PATH)
        if SAMPLING_STRATEGY is not None and ("samp_meth" not in gridfile or
                not gridfile.samp_meth.eq(SAMPLING_STRATEGY).all() or
                not all(Path(POINT_SHAPEFILE_PATH).with_suffix(ext).exists()
                        for ext in (".cells.gpkg", ".sampling.json"))):
            raise ValueError("Existing points must carry matching sampling_strategy and both sampling sidecars; set use_existing_point_shapefile=false to generate them")
    else:
        BOUNDARY_SHAPEFILE_PATH = os.path.join(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME)
        if not os.path.exists(BOUNDARY_SHAPEFILE_PATH):
            sys.exit(f"Shapefile not found: {BOUNDARY_SHAPEFILE_PATH}")

        boundary_sf = gpd.read_file(BOUNDARY_SHAPEFILE_PATH)
        if ENABLE_BOUNDARY_FILTER:
            fstr = ", ".join(map(str, BOUNDARY_FILTER_VALUE))
            print(f"Filtering boundary where {BOUNDARY_FILTER_COLUMN} in [{fstr}]")
            boundary_sf = boundary_sf[
                boundary_sf[BOUNDARY_FILTER_COLUMN].isin(BOUNDARY_FILTER_VALUE)
            ]

        if boundary_sf.empty:
            sys.exit("Filter resulted in 0 features.")

        raw_grid_path = ALL_LAND_POINT_SHAPEFILE_PATH if USE_CROPLAND_MASK else POINT_SHAPEFILE_PATH
        if USE_MASTER_GRID:
            if os.path.exists(MASTER_GRID_PATH) and REUSE_MASTER_GRID:
                if _MASTER_BOUNDARY_KEY:
                    stamp = Path(MASTER_GRID_PATH + '.boundary-key')
                    if not stamp.exists() or stamp.read_text().strip() != _MASTER_BOUNDARY_KEY:
                        raise ValueError('Master boundary identity changed or is missing; set reuse_master_grid=false to regenerate')
                print(f"Reusing master grid: {MASTER_GRID_PATH}")
                master_grid = gpd.read_file(MASTER_GRID_PATH)
            else:
                print(
                    f"Generating {MASTER_GRID_SPACING_METERS} m master grid in "
                    f"{MASTER_GRID_CRS}: {MASTER_GRID_PATH}"
                )
                master_grid = create_master_grid_points(
                    boundary_sf,
                    MASTER_GRID_SPACING_METERS,
                    MASTER_GRID_PATH,
                    grid_crs=MASTER_GRID_CRS,
                    origin_x=MASTER_GRID_ORIGIN_X,
                    origin_y=MASTER_GRID_ORIGIN_Y,
                    grid_boundary_selection=GRID_BOUNDARY_SELECTION,
                    coverage_spacing_m=MASTER_GRID_COVERAGE_SPACING,
                )
                if _MASTER_BOUNDARY_KEY:
                    Path(MASTER_GRID_PATH + '.boundary-key').write_text(_MASTER_BOUNDARY_KEY+'\n')
            print(
                f"Deriving exact nested {GRID_SPACING_METERS} m point subset "
                f"from {len(master_grid)} master point(s)."
            )
            gridfile = derive_nested_grid_points(
                master_grid,
                GRID_SPACING_METERS,
                raw_grid_path,
                master_spacing_m=MASTER_GRID_SPACING_METERS,
                phase_row=MASTER_GRID_PHASE_ROW,
                phase_col=MASTER_GRID_PHASE_COL,
                grid_boundary_selection=GRID_BOUNDARY_SELECTION, boundary_shape=boundary_sf,
            )
        elif SAMPLING_STRATEGY is not None:
            # Generate the actual square lattice in the same CRS as its support,
            # rather than mixing legacy UTM anchors with equal-area squares.
            gridfile = create_master_grid_points(boundary_sf, GRID_SPACING_METERS,
                raw_grid_path, grid_crs=SAMPLING_CELL_CRS,
                origin_x=MASTER_GRID_ORIGIN_X, origin_y=MASTER_GRID_ORIGIN_Y,
                grid_boundary_selection=GRID_BOUNDARY_SELECTION)
        else:
            print(f"Generating independent grid at {GRID_SPACING_METERS} m from: {BOUNDARY_SHAPEFILE_NAME}")
            gridfile = create_grid_points(boundary_sf, GRID_SPACING_METERS, raw_grid_path,
                grid_boundary_selection=GRID_BOUNDARY_SELECTION, grid_crs=MASTER_GRID_CRS)

    if SAMPLING_STRATEGY is not None and not USE_EXISTING_POINT_SHAPEFILE and "samp_meth" not in gridfile.columns:
        gridfile, _ = build_sampling_grid(gridfile,
            resolve_config_path(CROPLAND_RASTER_FILE, CODE_ROOT_DIR), GRID_SPACING_METERS,
            CROPLAND_CLASSES, strategy=SAMPLING_STRATEGY, strata=SAMPLING_STRATA,
            min_fraction=CROPLAND_MIN_FRACTION, boundary=boundary_sf,
            clip_to_boundary=CROPLAND_CLIP_TO_BOUNDARY, cell_crs=SAMPLING_CELL_CRS,
            output_path=POINT_SHAPEFILE_PATH, mask_year=SAMPLING_MASK_YEAR)
    elif USE_CROPLAND_MASK and "crop_pct" not in gridfile.columns:
        gridfile = apply_cropland_mask(
            gridfile,
            CROPLAND_RASTER_FILE,
            GRID_SPACING_METERS,
            CROPLAND_CLASSES,
            CROPLAND_MIN_FRACTION,
            CROPLAND_STRICT,
            CROPLAND_FILTER_BASIS,
            boundary_gdf=boundary_sf,
            clip_to_boundary=CROPLAND_CLIP_TO_BOUNDARY,
            relocate_anchor=CROPLAND_RELOCATE_ANCHOR,
            nodata_as=CROPLAND_NODATA,
        )

    # Without a usable raster the mask keeps all cells and writes no derived grid.
    if not USE_EXISTING_POINT_SHAPEFILE and (
            not USE_CROPLAND_MASK or {"crop_pct", "samp_meth"} & set(gridfile.columns)):
        grid_manifest_path.write_text(
            json.dumps(grid_identity, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )

    print(f"Grid points ready: {len(gridfile)} points")

    # Point files are named by ID, so the caches must also depend on location.
    _cache_points = (gridfile[POINT_ID_COLUMN].astype(str), gridfile[LAT_COLUMN], gridfile[LONG_COLUMN])
    SOIL_BASENAME = resolve_input_cache_name(
        SOIL_ROOT_DIR, SOIL_BASENAME, "soil", *_cache_points,
        cache_identity=_CACHE_IDENTITY, refreshable=RUN_STEP_1_SOILS)
    WEATHER_DIR_NAME = resolve_input_cache_name(
        WEATHER_ROOT_DIR, WEATHER_DIR_NAME, "weather", *_cache_points,
        cache_identity=_CACHE_IDENTITY, refreshable=RUN_STEP_2_WEATHER)
    print(f"Input caches: soil={SOIL_BASENAME}  weather={WEATHER_DIR_NAME}")

    # =============================================================================
    # STEP 1 - SOIL DATA
    # =============================================================================
    print("=" * 60)
    print("STEP 1: PROCESSING SOIL DATA")
    input_soil_lock = acquire_input_lock(os.path.join(SOIL_ROOT_DIR, SOIL_BASENAME + "_individual_SOL"))
    print("=" * 60)

    # Completion exclusions exist even when providers are disabled and inputs are reused.
    soil_unresolvable_file = os.path.join(SOIL_ROOT_DIR,f"{SOIL_BASENAME}_unresolvable.json")
    unresolvable_soil_ids = load_soil_exclusions(soil_unresolvable_file)
    if RUN_STEP_1_SOILS:
        os.makedirs(SOIL_ROOT_DIR, exist_ok=True)
        soilfile_prefix    = os.path.join(SOIL_ROOT_DIR, SOIL_BASENAME)
        soilfile_DSSAT     = soilfile_prefix + ".SOL"
        soilfile_CSV       = soilfile_prefix + ".CSV"
        individual_sol_dir = soilfile_prefix + "_individual_SOL"
        os.makedirs(individual_sol_dir, exist_ok=True)
        soil_unresolvable_file = os.path.join(SOIL_ROOT_DIR, f"{SOIL_BASENAME}_unresolvable.json")
        unresolvable_soil_ids = load_soil_exclusions(soil_unresolvable_file)
        clean_invalid_soils(individual_sol_dir, gridfile[POINT_ID_COLUMN].astype(str))

        # Harvest provider failure CSV if present
        soil_fail_csv = os.path.join(SOIL_ROOT_DIR, f"{SOIL_BASENAME}_download_failures.csv")
        if os.path.exists(soil_fail_csv):
            try:
                fdf = pd.read_csv(soil_fail_csv, dtype=str)
                if not fdf.empty and "ID" in fdf.columns:
                    p_ids = fdf["ID"].dropna().tolist()
                    p_rsn = fdf["reason"].tolist() if "reason" in fdf.columns else ["no_soil_coverage"] * len(p_ids)
                    durable = [(pid, reason) for pid, reason in zip(p_ids, p_rsn)
                               if str(reason).startswith(("no-soil:", "no-layers:"))]
                    p_ids = [x[0] for x in durable]; p_rsn = [x[1] for x in durable]
                    save_unresolvable_point_ids(soil_unresolvable_file, p_ids, p_rsn)
                    unresolvable_soil_ids = load_soil_exclusions(soil_unresolvable_file)
            except Exception:
                pass

        # File naming and provider dispatch are separate contracts.
        if SOIL_SOURCE in ("SSURGO", "GNATSGO", "ISDASOIL", "LUCAS", "SSURGO_ALDERMAN"):
            # These sources all write one Saxton-&-Rawls .SOL per point named by
            # the point ID, so the combine step below is shared. gNATSGO fills
            # SSURGO's US gaps; iSDAsoil = Africa 30 m; LUCAS = EU topsoil.
            all_ids = set(gridfile[POINT_ID_COLUMN].astype(str))
            clean_invalid_soils(individual_sol_dir, all_ids)
            existing_sol = {os.path.splitext(f)[0] for f in os.listdir(individual_sol_dir) if f.endswith(".SOL")}
            accounted_sol = existing_sol | unresolvable_soil_ids
            missing_sol = all_ids - accounted_sol

            if not missing_sol and existing_sol:
                print(
                    f"All {len(gridfile)} soil profiles are accounted for "
                    f"({len(existing_sol & all_ids)} valid .SOL, {len(unresolvable_soil_ids & all_ids)} unresolvable). "
                    f"Skipping {SOIL_SOURCE} processing."
                )
            else:
                _soil_kwargs = dict(
                    grid_points=gridfile,
                    output_dir_csv=soilfile_CSV,
                    output_dir_individual=individual_sol_dir,
                    n_cores=SOIL_CORES,
                    id_col=POINT_ID_COLUMN,
                    lat_col=LAT_COLUMN,
                    long_col=LONG_COLUMN,
                )
                if SOIL_SOURCE == "SSURGO":
                    process_soils_ssurgo(**_soil_kwargs)
                elif SOIL_SOURCE == "SSURGO_ALDERMAN":
                    process_soils_ssurgo_alderman(**_soil_kwargs, STATSGO=STATSGO, standardize_layers=STANDARDIZE_LAYERS)
                elif SOIL_SOURCE == "GNATSGO":
                    process_soils_gnatsgo(**_soil_kwargs)
                elif SOIL_SOURCE == "ISDASOIL":
                    process_soils_isdasoil(**_soil_kwargs)
                elif SOIL_SOURCE == "LUCAS":
                    process_soils_lucas(**_soil_kwargs, lucas_csv=LUCAS_CSV)

                # Re-harvest failure CSV after download attempt
                if os.path.exists(soil_fail_csv):
                    try:
                        fdf = pd.read_csv(soil_fail_csv, dtype=str)
                        if not fdf.empty and "ID" in fdf.columns:
                            p_ids = fdf["ID"].dropna().tolist()
                            p_rsn = fdf["reason"].tolist() if "reason" in fdf.columns else ["no_soil_coverage"] * len(p_ids)
                            save_unresolvable_point_ids(soil_unresolvable_file, p_ids, p_rsn)
                            unresolvable_soil_ids = load_soil_exclusions(soil_unresolvable_file)
                    except Exception:
                        pass

                clean_invalid_soils(individual_sol_dir, all_ids)
                existing_sol = {os.path.splitext(f)[0] for f in os.listdir(individual_sol_dir) if f.endswith(".SOL")}
                missing_after = all_ids - (existing_sol | unresolvable_soil_ids)
                if missing_after:
                    save_unresolvable_point_ids(soil_unresolvable_file, list(missing_after), "failed_or_missing_profile")
                    unresolvable_soil_ids |= missing_after

            _combine_sol_files(individual_sol_dir, soilfile_DSSAT)

        elif SOIL_SOURCE in ("SOILGRIDS_10K", "AGMIP"):
            if not os.path.exists(EXTERNAL_SOIL_FILE):
                sys.exit(f"External soil file not found: {EXTERNAL_SOIL_FILE}")
            _external_sol_fn = process_soils_agmip if SOIL_SOURCE == "AGMIP" else process_soils_soilgrids
            _external_sol_fn(
                grid_points=gridfile,
                source_sol_file=EXTERNAL_SOIL_FILE,
                output_csv_path=soilfile_CSV,
                output_sol_dir=individual_sol_dir,
                id_col=POINT_ID_COLUMN,
            )

        elif SOIL_SOURCE == "SOILGRIDS_ONLINE":
            if SOILGRIDS_CACHE_DIR:
                from cropmodel_data import prepare_soilgrids_cache
                prepare_soilgrids_cache(gridfile, SOILGRIDS_CACHE_DIR,
                    download=SOILGRIDS_CACHE_DOWNLOAD, scope=SOILGRIDS_CACHE_SCOPE,
                    bbox=SOILGRIDS_CACHE_BBOX, buffer_degrees=SOILGRIDS_CACHE_BUFFER_DEGREES)

            # Choose REST (one HTTP request per point, rate-limited) or VRT (GDAL
            # virtual rasters streamed from ISRIC; reads each global raster once and
            # samples all points, so it scales better and avoids rate limits, but
            # needs rasterio). Set via config key `soilgrids_mode`.
            all_ids = set(gridfile[POINT_ID_COLUMN].astype(str))
            clean_invalid_soils(individual_sol_dir, all_ids)
            existing_sol = {os.path.splitext(f)[0] for f in os.listdir(individual_sol_dir) if f.endswith(".SOL")}
            accounted_sol = existing_sol | unresolvable_soil_ids
            missing_sol = all_ids - accounted_sol

            if not missing_sol and existing_sol:
                print(
                    f"All {len(gridfile)} online soil profiles are accounted for "
                    f"({len(existing_sol & all_ids)} valid .SOL, {len(unresolvable_soil_ids & all_ids)} unresolvable). "
                    "Skipping SoilGrids processing."
                )
            else:
                import cropmodel_data.soil_soilgrids_online as _sg_mod
                _sg_mod.USE_REST_API = (SOILGRIDS_MODE != "VRT")
                print(f"SoilGrids online mode: {'VRT' if SOILGRIDS_MODE == 'VRT' else 'REST API'}")
                last_error = None
                new_existing = existing_sol
                for soil_attempt in range(max(1, SOIL_DOWNLOAD_RETRIES)):
                    if not missing_sol:
                        break
                    points_to_fetch = gridfile.loc[gridfile[POINT_ID_COLUMN].astype(str).isin(missing_sol)].reset_index(drop=True)
                    try:
                        process_soils_soilgrids_online(
                            gridfile=points_to_fetch, soilfile_csv_path=soilfile_CSV,
                            output_sol_dir=individual_sol_dir, id_col=POINT_ID_COLUMN)
                    except Exception as exc:
                        last_error = exc
                        print(f"SoilGrids online attempt {soil_attempt + 1}/{max(1, SOIL_DOWNLOAD_RETRIES)} failed: {exc}")
                    clean_invalid_soils(individual_sol_dir, list(missing_sol))
                    new_existing = {os.path.splitext(f)[0] for f in os.listdir(individual_sol_dir) if f.endswith(".SOL")}
                    remove_unresolvable_point_ids(soil_unresolvable_file, list(new_existing & all_ids))
                    missing_sol = all_ids - (new_existing | unresolvable_soil_ids)
                if missing_sol:
                    save_unresolvable_point_ids(soil_unresolvable_file, sorted(missing_sol),
                                               f"failed_after_{max(1, SOIL_DOWNLOAD_RETRIES)}_retries")
                if not (new_existing & all_ids):
                    raise RuntimeError("SOILGRIDS_ONLINE produced no valid .SOL files after bounded retries") from last_error
                # Rebuild the complete point mapping after subset retries.
                pd.DataFrame({POINT_ID_COLUMN: gridfile[POINT_ID_COLUMN].astype(str),
                              "SOIL_ID": gridfile[POINT_ID_COLUMN].astype(str)}).to_csv(soilfile_CSV, index=False)

        elif SOIL_SOURCE == "POLARIS":
            # POLARIS = 30 m probabilistic disaggregation of SSURGO (CONUS).
            # Same output contract as SOILGRIDS_ONLINE: one .SOL per point named
            # by point ID + a CSV, streamed via GDAL /vsicurl. Water limits come
            # from POLARIS's van Genuchten curve (stat=p50 deterministic).
            all_ids = set(gridfile[POINT_ID_COLUMN].astype(str))
            clean_invalid_soils(individual_sol_dir, all_ids)
            existing_sol = {os.path.splitext(f)[0] for f in os.listdir(individual_sol_dir) if f.endswith(".SOL")}
            accounted_sol = existing_sol | unresolvable_soil_ids
            missing_sol = all_ids - accounted_sol

            if not missing_sol and existing_sol:
                print(
                    f"All {len(gridfile)} POLARIS soil profiles are accounted for "
                    f"({len(existing_sol & all_ids)} valid .SOL, {len(unresolvable_soil_ids & all_ids)} unresolvable). "
                    "Skipping POLARIS processing."
                )
            else:
                try:
                    points_to_fetch = gridfile.loc[gridfile[POINT_ID_COLUMN].astype(str).isin(missing_sol)].reset_index(drop=True)
                    process_soils_polaris(
                        gridfile=points_to_fetch if not points_to_fetch.empty else gridfile,
                        soilfile_csv_path=soilfile_CSV,
                        output_sol_dir=individual_sol_dir,
                        id_col=POINT_ID_COLUMN,
                        stat=POLARIS_STAT,
                        cache_dir=POLARIS_CACHE_DIR,
                    )
                except Exception as exc:
                    clean_invalid_soils(individual_sol_dir, all_ids)
                    valid_ids = {
                        os.path.splitext(f)[0]
                        for f in os.listdir(individual_sol_dir)
                        if f.upper().endswith(".SOL")
                    }
                    valid_ids &= {str(x) for x in gridfile[POINT_ID_COLUMN].tolist()}
                    if not valid_ids:
                        raise
                    print(
                        "WARNING: POLARIS extraction failed, but "
                        f"{len(valid_ids)}/{len(gridfile)} existing valid profile(s) "
                        f"are available; missing IDs will be skipped. Cause: {exc}"
                    )
                    if not os.path.exists(soilfile_CSV):
                        pd.DataFrame({
                            POINT_ID_COLUMN: gridfile[POINT_ID_COLUMN].astype(str),
                            "SOIL_ID": gridfile[POINT_ID_COLUMN].astype(str),
                        }).to_csv(soilfile_CSV, index=False)

                clean_invalid_soils(individual_sol_dir, all_ids)
                new_existing = {os.path.splitext(f)[0] for f in os.listdir(individual_sol_dir) if f.endswith(".SOL")}
                missing_after = all_ids - (new_existing | unresolvable_soil_ids)
                if missing_after:
                    # Missing POLARIS reads are retryable, never permanent coverage.
                    remove_unresolvable_point_ids(soil_unresolvable_file, list(missing_after))
                    print(f"POLARIS retryable missing profiles: {len(missing_after)}")

        elif SOIL_SOURCE == "HWSD":
            process_soils_hwsd(
                grid_points=gridfile,
                hwsd_raster_file=HWSD_RASTER_FILE,
                hwsd_db_file=HWSD_DB_FILE,
                output_csv_path=soilfile_CSV,
                output_sol_dir=individual_sol_dir,
                id_col=POINT_ID_COLUMN,
                lat_col=LAT_COLUMN,
                long_col=LONG_COLUMN,
            )
        elif SOIL_SOURCE == "HIHYDROSOIL":
            process_soils_hihydrosoil(
                grid_points=gridfile,
                hihydrosoil_raster_dir=HIHYDROSOIL_RASTER_DIR,
                output_csv_path=soilfile_CSV,
                output_sol_dir=individual_sol_dir,
                id_col=POINT_ID_COLUMN,
                lat_col=LAT_COLUMN,
                long_col=LONG_COLUMN,
            )
        elif SOIL_SOURCE == "SLGA":
            process_soils_slga(
                grid_points=gridfile,
                slga_raster_dir=SLGA_RASTER_DIR,
                output_csv_path=soilfile_CSV,
                output_sol_dir=individual_sol_dir,
                id_col=POINT_ID_COLUMN,
                lat_col=LAT_COLUMN,
                long_col=LONG_COLUMN,
            )
        elif SOIL_SOURCE == "WISE30SEC":
            process_soils_wise30sec(
                grid_points=gridfile,
                wise30sec_raster_dir=WISE30SEC_RASTER_DIR,
                output_csv_path=soilfile_CSV,
                output_sol_dir=individual_sol_dir,
                id_col=POINT_ID_COLUMN,
                lat_col=LAT_COLUMN,
                long_col=LONG_COLUMN,
            )
        elif SOIL_SOURCE == "WOSIS":
            process_soils_wosis(
                grid_points=gridfile,
                wosis_profile_csv=WOSIS_PROFILE_CSV,
                output_csv_path=soilfile_CSV,
                output_sol_dir=individual_sol_dir,
                id_col=POINT_ID_COLUMN,
                lat_col=LAT_COLUMN,
                long_col=LONG_COLUMN,
            )

        else:
            sys.exit(f"Unknown SOIL_SOURCE: {SOIL_SOURCE}")

        if REPAIR_SOIL_PROFILES:
            apply_soil_repairs(
                individual_sol_dir,
                target_ids=gridfile[POINT_ID_COLUMN].astype(str).tolist(),
                combined_sol=soilfile_DSSAT if (SOIL_SOURCE in _PER_POINT_SOIL or os.path.isfile(soilfile_DSSAT)) else None,
            )
        warn_soil_pore_space(individual_sol_dir, gridfile[POINT_ID_COLUMN].astype(str).tolist())

    # =============================================================================
    # STEP 2 - WEATHER DATA
    # =============================================================================
    print("=" * 60)
    release_input_lock(input_soil_lock)
    print("STEP 2: DOWNLOADING WEATHER DATA")
    print("=" * 60)

    weather_dir = os.path.join(WEATHER_ROOT_DIR, WEATHER_DIR_NAME)
    input_weather_lock = acquire_input_lock(weather_dir)
    def apply_weather_repairs(target_ids=None):
        if not os.path.isdir(weather_dir):
            return
        repair_log = os.path.join(weather_dir, "weather_repair.log")

        def flag(summary):
            """Mark a message when problems remain or a file could not be read."""
            if summary.empty:
                return ""
            unread = summary.loc[summary["status"].str.startswith("skipped"), "file"].nunique()
            text = f"{unread} file(s) without a readable daily table were skipped. " if unread else ""
            return "WARNING: " + text if unread or summary["unrepaired_count"].sum() else ""

        if REPAIR_WEATHER_MISSING_VALUES:
            repair_summary = repair_weather_missing_values(
                weather_dir,
                ids=target_ids,
                max_gap_days=WEATHER_REPAIR_MAX_GAP_DAYS,
                window_days=WEATHER_REPAIR_WINDOW_DAYS,
                variables=WEATHER_REPAIR_VARIABLES,
                log_file=repair_log,
            )
            repaired_values = int(repair_summary["repaired_count"].sum()) if not repair_summary.empty else 0
            unrepaired_values = int(repair_summary["unrepaired_count"].sum()) if not repair_summary.empty else 0
            print(
                f"{flag(repair_summary)}Weather missing-value repair complete: "
                f"{repaired_values} value(s) repaired; "
                f"{unrepaired_values} missing value(s) left unrepaired. Log: {repair_log}"
            )

        if REPAIR_WEATHER_DATE_GAPS:
            repair_summary = repair_weather_date_gaps(
                weather_dir,
                ids=target_ids,
                max_gap_days=WEATHER_REPAIR_MAX_GAP_DAYS,
                window_days=WEATHER_REPAIR_WINDOW_DAYS,
                variables=WEATHER_REPAIR_VARIABLES,
                log_file=repair_log,
            )
            repaired_values = int(repair_summary["repaired_count"].sum()) if not repair_summary.empty else 0
            unrepaired_values = int(repair_summary["unrepaired_count"].sum()) if not repair_summary.empty else 0
            print(
                f"{flag(repair_summary)}Weather date-gap repair complete: "
                f"{repaired_values} missing day row(s) inserted; "
                f"{unrepaired_values} missing day row(s) left unrepaired. Log: {repair_log}"
            )

        if REPAIR_WEATHER_TEMPERATURE_INVERSIONS:
            repair_summary = repair_weather_temperature_inversions(
                weather_dir,
                ids=target_ids,
                max_gap_days=WEATHER_REPAIR_MAX_GAP_DAYS,
                window_days=WEATHER_REPAIR_WINDOW_DAYS,
                log_file=repair_log,
                method=WEATHER_REPAIR_INVERSION_METHOD,
                max_inversion_c=WEATHER_REPAIR_MAX_INVERSION_C,
            )
            repaired_values = int(repair_summary["repaired_count"].sum()) if not repair_summary.empty else 0
            unrepaired_values = int(repair_summary["unrepaired_count"].sum()) if not repair_summary.empty else 0
            print(
                f"{flag(repair_summary)}Weather Tmax/Tmin inversion repair complete ({WEATHER_REPAIR_INVERSION_METHOD}, max_inversion_c={WEATHER_REPAIR_MAX_INVERSION_C:.2f}): "
                f"{repaired_values} day(s) repaired; "
                f"{unrepaired_values} inversion day(s) left unrepaired. Log: {repair_log}"
            )

    weather_ids = gridfile[POINT_ID_COLUMN].astype(str)

    # Run configured repairs on existing files before initial validation
    if os.path.isdir(weather_dir):
        apply_weather_repairs(weather_ids.tolist())


    # Completion exclusions exist even when weather download is disabled.
    weather_unresolvable_file = os.path.join(weather_dir,"unresolvable_points.json")
    weather_retryable_file = os.path.join(weather_dir,"retryable_weather_points.json")
    unresolvable_weather_ids = load_weather_exclusions(weather_unresolvable_file)
    if RUN_STEP_2_WEATHER:
        os.makedirs(WEATHER_ROOT_DIR, exist_ok=True)
        os.makedirs(weather_dir, exist_ok=True)

        weather_unresolvable_file = os.path.join(weather_dir, "unresolvable_points.json")
        weather_retryable_file = os.path.join(weather_dir, "retryable_weather_points.json")
        unresolvable_weather_ids = set() if REEVALUATE_UNRESOLVABLE_WEATHER else load_weather_exclusions(weather_unresolvable_file)

        if CHECK_WEATHER_DOWNLOADS:
            print("Verifying existing weather files for validity...")
            valid_mask = weather_ids.map(
                lambda pid: weather_file_is_valid(
                    os.path.join(weather_dir, f"{pid}.WTH")
                )
            )

            now_valid_ids = [pid for pid, valid in zip(weather_ids, valid_mask)
                             if valid]
            if now_valid_ids:
                remove_unresolvable_point_ids(weather_unresolvable_file, now_valid_ids)
                remove_unresolvable_point_ids(weather_retryable_file, now_valid_ids)
                unresolvable_weather_ids = unresolvable_weather_ids - set(now_valid_ids)

            invalid_existing = [
                pid for pid, valid in zip(weather_ids, valid_mask)
                if not valid and pid not in unresolvable_weather_ids and os.path.exists(os.path.join(weather_dir, f"{pid}.WTH"))
            ]
            for pid in invalid_existing:
                os.remove(os.path.join(weather_dir, f"{pid}.WTH"))
            if invalid_existing:
                print(f"Deleted {len(invalid_existing)} invalid existing weather file(s).")
            points_to_process = gridfile.loc[~valid_mask & ~weather_ids.isin(unresolvable_weather_ids)].reset_index(drop=True)
        else:
            existing_wth = {os.path.splitext(f)[0]
                            for f in os.listdir(weather_dir) if f.endswith(".WTH")}
            accounted_wth = existing_wth | unresolvable_weather_ids
            points_to_process = gridfile.loc[~weather_ids.isin(accounted_wth)].reset_index(drop=True)

        def process_weather_points(points):
            log_file    = os.path.join(weather_dir, "download_errors.log")
            common_args = dict(
                shapefile=points,
                start_year=WEATHER_START_YEAR,
                end_year=WEATHER_END_YEAR,
                output_dir=weather_dir,
                id_col=POINT_ID_COLUMN,
                lat_col=LAT_COLUMN,
                lon_col=LONG_COLUMN,
                n_cores=WEATHER_CORES,
                log_file=log_file,
            )
            if WEATHER_SOURCE == "DAYMET":
                process_weather_daymet(**common_args)
            elif WEATHER_SOURCE == "NASA_POWER":
                process_weather_nasapower(**common_args)
            elif WEATHER_SOURCE == "GRIDMET":
                process_weather_gridmet(**common_args, gridmet_cache_dir=GRIDMET_CACHE_DIR)
            elif WEATHER_SOURCE == "OPEN_METEO":
                process_weather_openmeteo(**common_args)
            elif WEATHER_SOURCE == "NASA_POWER_CHIRPS":
                import cropmodel_data.weather_nasapower_chirps as _wc
                _wc.CHIRPS_RESOLUTION = CHIRPS_RESOLUTION
                process_weather_nasapower_chirps(
                    **common_args, chirps_cache_dir=CHIRPS_CACHE_DIR)
            elif WEATHER_SOURCE == "NASA_POWER_CHIRPS_V3":
                if CHIRPS_V3_MONTHS:
                    print(
                        "CHIRPS v3 month subset enabled: "
                        f"{','.join(map(str, CHIRPS_V3_MONTHS))}. "
                        "NASA POWER rainfall fills other months."
                    )
                process_weather_nasapower_chirps_v3(
                    **common_args,
                    chirps_cache_dir=CHIRPS_V3_CACHE_DIR,
                    chirps_product=CHIRPS_V3_PRODUCT,
                    chirps_stream=CHIRPS_V3_STREAM,
                    chirps_fetch_mode=CHIRPS_V3_FETCH_MODE,
                    chirps_resolution=CHIRPS_V3_RESOLUTION,
                    chirps_months=CHIRPS_V3_MONTHS,
                    chirps_gee_project=CHIRPS_GEE_PROJECT,
                )
            elif WEATHER_SOURCE == "AGERA5":
                agera5_args = dict(common_args)
                agera5_args["n_cores"] = AGERA5_MAX_CONCURRENT_REQUESTS
                process_weather_agera5(
                    **agera5_args,
                    agera5_cache_dir=AGERA5_CACHE_DIR,
                    agera5_backend=AGERA5_BACKEND,
                    agera5_data_format=AGERA5_DATA_FORMAT,
                    agera5_timeseries_chunk_degrees=AGERA5_TIMESERIES_CHUNK_DEGREES,
                    cache_only=AGERA5_CACHE_ONLY,
                )
            elif WEATHER_SOURCE == "DWD":
                process_weather_dwd(**common_args, dwd_cache_dir=DWD_CACHE_DIR)
            elif WEATHER_SOURCE == "EOBS":
                process_weather_eobs(
                    **common_args,
                    eobs_nc_dir=EOBS_NC_DIR,
                    eobs_cache_dir=EOBS_CACHE_DIR,
                    eobs_use_cds=EOBS_USE_CDS, eobs_version=EOBS_VERSION,
                )
            elif WEATHER_SOURCE == "XAVIER":
                process_weather_xavier(**common_args, xavier_nc_dir=XAVIER_NC_DIR)
            elif WEATHER_SOURCE == "CMFD":
                process_weather_cmfd(**common_args, cmfd_nc_dir=CMFD_NC_DIR)
            elif WEATHER_SOURCE == "CHELSA_W5E5":
                process_weather_chelsa_w5e5(**common_args, chelsa_nc_dir=CHELSA_NC_DIR)
            elif WEATHER_SOURCE == "AGMERRA":
                process_weather_agmerra(**common_args, agmerra_nc_dir=AGMERRA_NC_DIR)
            elif WEATHER_SOURCE == "AGCFSR":
                process_weather_agcfsr(**common_args, agcfsr_nc_dir=AGCFSR_NC_DIR)
            elif WEATHER_SOURCE == "SILO":
                process_weather_silo(**common_args, silo_nc_dir=SILO_NC_DIR)
            elif WEATHER_SOURCE == "PRISM":
                process_weather_prism(**common_args, prism_cache_dir=PRISM_CACHE_DIR, backend=PRISM_BACKEND, srad_method=PRISM_SRAD_METHOD, point_chunk_size=PRISM_POINT_CHUNK_SIZE)
            elif WEATHER_SOURCE == "MSWX":
                process_weather_mswx(**common_args, mswx_nc_dir=MSWX_NC_DIR)
            elif WEATHER_SOURCE == "MSWEP":
                process_weather_mswep(**common_args, mswep_nc_dir=MSWEP_NC_DIR)
            elif WEATHER_SOURCE == "CRUJRA":
                process_weather_crujra(**common_args, crujra_nc_dir=CRUJRA_NC_DIR)
            elif WEATHER_SOURCE == "TERRACLIMATE":
                process_weather_terraclimate(**common_args, terraclimate_nc_dir=TERRACLIMATE_NC_DIR)
            else:
                sys.exit(f"Unknown WEATHER_SOURCE: {WEATHER_SOURCE}")

        if points_to_process.empty:
            existing_wth = {os.path.splitext(f)[0] for f in os.listdir(weather_dir) if f.endswith(".WTH")}
            print(
                f"All {len(gridfile)} weather files are accounted for "
                f"({len(existing_wth & set(weather_ids))} valid .WTH, {len(unresolvable_weather_ids & set(weather_ids))} unresolvable). "
                "Skipping processing."
            )
        else:
            attempt = 0
            while not points_to_process.empty and attempt < WEATHER_DOWNLOAD_RETRIES:
                if attempt:
                    print(
                        f"Retry {attempt}/{WEATHER_DOWNLOAD_RETRIES}: Downloading "
                        f"{len(points_to_process)} failed/incomplete weather points..."
                    )
                else:
                    print(f"Processing {len(points_to_process)} weather points...")
                try:
                    process_weather_points(points_to_process)
                except Exception as exc:
                    from cropmodel_data.provider_retry import ProviderConnectivityError, provider_transient
                    if not isinstance(exc, ProviderConnectivityError) and not provider_transient(exc):
                        raise
                    msg = (f"Weather provider {WEATHER_SOURCE} attempt {attempt + 1}/"
                           f"{WEATHER_DOWNLOAD_RETRIES} interrupted: {exc}. "
                           "Rechecking completed files before retry.")
                    print(msg)
                    with open(os.path.join(weather_dir, "download_errors.log"), "a", encoding="utf-8") as log:
                        log.write(msg + "\n")
                attempt += 1

                from cropmodel_data.spatial_fallback import provider_outcomes
                _outcomes = provider_outcomes(weather_dir)
                _outside = [str(pid) for pid in points_to_process[POINT_ID_COLUMN]
                            if _outcomes.get(str(pid), {}).get("status") in ("outside_coverage", "no_data")]
                if _outside:
                    save_unresolvable_point_ids(weather_unresolvable_file, _outside, "outside_coverage")
                    remove_unresolvable_point_ids(weather_retryable_file, _outside)
                    unresolvable_weather_ids.update(_outside)
                    points_to_process = points_to_process.loc[~points_to_process[POINT_ID_COLUMN].astype(str).isin(_outside)].reset_index(drop=True)

                # Apply repairs to newly downloaded/extracted points before validation
                apply_weather_repairs(points_to_process[POINT_ID_COLUMN].astype(str).tolist())

                pending_ids = points_to_process[POINT_ID_COLUMN].astype(str)
                if CHECK_WEATHER_DOWNLOADS:
                    valid = pending_ids.map(
                        lambda pid: weather_file_is_valid(
                            os.path.join(weather_dir, f"{pid}.WTH")
                        )
                    )

                    now_valid_ids = [pid for pid, v in zip(pending_ids, valid) if v]
                    if now_valid_ids:
                        remove_unresolvable_point_ids(weather_unresolvable_file, now_valid_ids)
                        remove_unresolvable_point_ids(weather_retryable_file, now_valid_ids)
                        unresolvable_weather_ids = unresolvable_weather_ids - set(now_valid_ids)
                else:
                    valid = pending_ids.map(
                        lambda pid: pid in unresolvable_weather_ids or os.path.exists(os.path.join(weather_dir, f"{pid}.WTH"))
                    )
                points_to_process = points_to_process.loc[~valid.to_numpy()].reset_index(drop=True)
                if (CHECK_WEATHER_DOWNLOADS and not points_to_process.empty
                        and attempt < WEATHER_DOWNLOAD_RETRIES):
                    for pid in points_to_process[POINT_ID_COLUMN].astype(str):
                        invalid_path = os.path.join(weather_dir, f"{pid}.WTH")
                        if os.path.exists(invalid_path):
                            os.remove(invalid_path)
            if not points_to_process.empty:
                failed_wth_ids = points_to_process[POINT_ID_COLUMN].astype(str).tolist()
                recorded = save_unresolvable_point_ids(
                    weather_retryable_file, failed_wth_ids,
                    [f"failed_after_{WEATHER_DOWNLOAD_RETRIES}_retries"] * len(failed_wth_ids)
                )
                if not recorded:
                    raise RuntimeError("Could not save retryable weather failure records")
                remove_unresolvable_point_ids(weather_unresolvable_file, failed_wth_ids)
                print(
                    f"WARNING: Failed to produce valid weather data for "
                    f"{len(points_to_process)} point(s) after "
                    f"{WEATHER_DOWNLOAD_RETRIES} attempt(s). Retryable failures recorded in {os.path.basename(weather_retryable_file)}."
                )

    if AUDIT_WEATHER_QUALITY:
        if os.path.isdir(weather_dir):
            repair_log = os.path.join(weather_dir, "weather_repair.log")
            audit_csv = os.path.join(weather_dir, "weather_quality_audit.csv")
            audit_summary = audit_weather_quality(
                weather_dir,
                ids=gridfile[POINT_ID_COLUMN].astype(str).tolist(),
                audit_csv=audit_csv,
                flatline_days=WEATHER_QUALITY_FLATLINE_DAYS,
                log_file=repair_log,
            )
            print(f"Weather QA audit complete: {len(audit_summary)} finding row(s). Audit CSV: {audit_csv}")
        else:
            print(
                "WARNING: audit_weather_quality is true, but weather "
                f"directory does not exist: {weather_dir}"
            )

    if EXTEND_WEATHER_DATA:
        if os.path.isdir(weather_dir):
            all_wth = [os.path.join(weather_dir, f)
                       for f in os.listdir(weather_dir) if f.endswith(".WTH")]
            print("Checking which files need extension...")

            def _needs_extension(f: str) -> bool:
                try:
                    with open(f, encoding="utf-8") as fh:
                        last = fh.readlines()[-1]
                    m = re.match(r"^\s*(\d+)", last)
                    if not m:
                        return True
                    dc   = int(m.group(1))
                    year = (dc // 1000 if len(str(dc)) > 5
                            else (2000 + dc // 1000 if dc // 1000 < 80 else 1900 + dc // 1000))
                    return year <= WEATHER_END_YEAR
                except Exception:
                    return True

            to_extend = [f for f in all_wth if _needs_extension(f)]
            if to_extend:
                print(f"Extending {len(to_extend)} file(s)...")
                for wth_f in to_extend:
                    extend_weather_repeat_single_ignore_partial(
                        wth_f,
                        ref_start_year=WEATHER_START_YEAR,
                        ref_end_year=WEATHER_REFERENCE_YEAR,
                        target_end_year=WEATHER_END_YEAR,
                    )
            else:
                print("All files already extended.")
        else:
            print(
                "WARNING: extend_weather_data is true, but weather directory "
                f"does not exist: {weather_dir}"
            )

    release_input_lock(input_weather_lock)
    if DOWNLOAD_ONLY:
        coverage = {}
        point_ids = list(gridfile[POINT_ID_COLUMN].astype(str))
        if RUN_STEP_1_SOILS:
            valid = {pid for pid in point_ids if soil_file_issue(os.path.join(individual_sol_dir, pid + ".SOL")) is None}
            excluded = (set(point_ids) & load_soil_exclusions(soil_unresolvable_file)) - valid
            coverage["soil"] = dict(source=SOIL_SOURCE, expected=len(point_ids), valid=len(valid),
                                    excluded=len(excluded), retryable=len(point_ids)-len(valid)-len(excluded))
        if RUN_STEP_2_WEATHER:
            valid = {pid for pid in point_ids if weather_file_is_valid(os.path.join(weather_dir, pid + ".WTH"))}
            excluded = (set(point_ids) & load_weather_exclusions(weather_unresolvable_file)) - valid
            coverage["weather"] = dict(source=WEATHER_SOURCE, expected=len(point_ids), valid=len(valid),
                                       excluded=len(excluded), retryable=len(point_ids)-len(valid)-len(excluded))
        for kind, item in coverage.items():
            print(f"Input coverage {kind}/{item['source']}: {item['valid']}/{item['expected']} valid, "
                  f"{item['excluded']} excluded, {item['retryable']} retryable")
        status_path = os.environ.get("DSSAT_INPUT_STATUS_FILE")
        if status_path:
            tmp = status_path + f".tmp-{os.getpid()}"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(coverage, fh, indent=2)
            os.replace(tmp, status_path)
        incomplete = any(item["retryable"] for item in coverage.values())
        print("=" * 60)
        print("DOWNLOAD-ONLY MODE COMPLETE")
        print("Soil and weather processing finished; DSSAT folders and simulations were not created.")
        print("=" * 60)
        sys.exit(2 if incomplete else 0)

    # =============================================================================
    # STEP 3 - BUILD DSSAT FOLDERS AND RUN SIMULATIONS
    # =============================================================================
    print("=" * 60)
    print("STEP 3: RUNNING DSSAT SIMULATIONS")
    print("=" * 60)

    # Finalize the content address only after soil and weather generation. This
    # prevents resume mode from reusing results when a generated WTH/SOL file,
    # DSSAT executable, DSSATPRO, or genotype/support file changes without a
    # corresponding configuration change.
    _weather_repo = Path(WEATHER_ROOT_DIR) / WEATHER_DIR_NAME
    _soil_folder = Path(SOIL_ROOT_DIR) / f"{SOIL_BASENAME}_individual_SOL"
    _soil_mapping = Path(SOIL_ROOT_DIR) / f"{SOIL_BASENAME}.CSV"
    _support_exts = {".CUL", ".ECO", ".SPE", ".SDA", ".WDA", ".CDE", ".CO2"}
    _support_inputs = [
        path for path in Path(TEMPLATE_DIR).iterdir()
        if path.is_file() and path.suffix.upper() in _support_exts
    ] if Path(TEMPLATE_DIR).is_dir() else []
    _dssat_base = os.environ.get("DSSAT_DIR", os.environ.get("DSSAT_BASE", DSSAT_BASE))
    _install_support = []
    if os.path.isdir(_dssat_base):
        for sub in ("Genotype", "StandardData"):
            s_dir = Path(_dssat_base) / sub
            if s_dir.is_dir():
                _install_support.extend(
                    p for p in s_dir.iterdir()
                    if p.is_file() and p.suffix.upper() in _support_exts
                )
    try:
        import cropmodel_runtime
        _engine_ver = getattr(cropmodel_runtime, "__version__", "unknown")
    except Exception:
        _engine_ver = "unknown"

    RUN_PROVENANCE["implementation"] = {
        "engine_version": _engine_ver,
        "engine_source_sha256": _sha256_file_collection(Path(cropmodel_runtime.__file__).parent.rglob("*.py")),
        "driver_sha256": _sha256_file(__file__),
        "output_metric_schema": 2,
    }
    RUN_PROVENANCE["resolved_inputs"] = {
        "weather_wth_sha256": (_sha256_file_collection(_weather_repo.glob("*.WTH")) if CHECK_PROVENANCE else None),
        "soil_sol_sha256": (_sha256_file_collection(_soil_folder.glob("*.SOL")) if CHECK_PROVENANCE else None),
        "soil_mapping_sha256": (_sha256_file(str(_soil_mapping)) if CHECK_PROVENANCE else None),
        "dssat_executable_sha256": _sha256_file(DSSAT_EXE_PATH),
        "dssatpro_sha256": _sha256_file(
            os.path.join(os.path.dirname(DSSAT_EXE_PATH), "DSSATPRO.V48")
        ),
        "support_files_sha256": _sha256_file_collection(_support_inputs),
        "install_support_sha256": _sha256_file_collection(_install_support),
    }
    if dssat_settings(_dssat_base):  # variables that change results of the Rust version
        RUN_PROVENANCE["resolved_inputs"]["dssat_settings"] = dssat_settings(_dssat_base)
    RUN_CACHE_KEY = hashlib.sha256(
        json.dumps(RUN_PROVENANCE, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()[:12]
    DSSAT_RUN_DIR = os.path.join(RUNS_ROOT_DIR, f"{DSSAT_RUN_NAME}_{RUN_CACHE_KEY}")

    os.makedirs(DSSAT_RUN_DIR, exist_ok=True)

    points = gridfile.copy()
    points[POINT_ID_COLUMN] = points[POINT_ID_COLUMN].astype(str)

    soil_mapping_file      = os.path.join(SOIL_ROOT_DIR, f"{SOIL_BASENAME}.CSV")
    individual_soil_folder = os.path.join(SOIL_ROOT_DIR, f"{SOIL_BASENAME}_individual_SOL")
    weather_repo           = os.path.join(WEATHER_ROOT_DIR, WEATHER_DIR_NAME)

    if os.path.exists(soil_mapping_file):
        print("Loading soil mapping file...")
        soil_map    = pd.read_csv(soil_mapping_file, dtype=str)
        if POINT_ID_COLUMN in soil_map.columns:
            soil_map = soil_map.drop_duplicates(subset=[POINT_ID_COLUMN])
        common_cols = [c for c in set(points.columns) & set(soil_map.columns)
                       if c != POINT_ID_COLUMN]
        if common_cols:
            soil_map = soil_map.drop(columns=common_cols)
        if POINT_ID_COLUMN in soil_map.columns:
            points = points.merge(soil_map, on=POINT_ID_COLUMN, how="left")
    else:
        print("WARNING: Soil mapping CSV not found. Attempting legacy logic.")
        if SOIL_SOURCE in _PER_POINT_SOIL:
            points["SOIL_ID"] = points[POINT_ID_COLUMN]

    if "SOIL_ID" not in points.columns:
        points["SOIL_ID"] = points[POINT_ID_COLUMN] if SOIL_SOURCE in _PER_POINT_SOIL else None
    elif SOIL_SOURCE in _PER_POINT_SOIL:
        points["SOIL_ID"] = points["SOIL_ID"].fillna(points[POINT_ID_COLUMN])

    # --- Precompute run-folder support files ONCE (not per point) ---------------
    # DSSATPRO.V48 lets DSSAT find genotype/SDA/CO2 files in the install dir, so we
    # only copy those ~27 files per point when DSSATPRO is unavailable or the user
    # explicitly wants self-contained folders (BUNDLE_GENOTYPE_FILES).
    _DSSATPRO_SRC      = os.path.join(os.path.dirname(DSSAT_EXE_PATH), "DSSATPRO.V48")
    _DSSATPRO_OK       = os.path.exists(_DSSATPRO_SRC)
    _SUPPORT_EXTS      = {".CUL", ".ECO", ".SPE", ".SDA", ".WDA", ".CDE", ".CO2"}

    dssat_dir = os.environ.get("DSSAT_DIR", os.environ.get("DSSAT_BASE", DSSAT_BASE))

    def _is_custom_or_missing(fname: str) -> bool:
        ext = os.path.splitext(fname)[1].upper()
        stock_folder = "Genotype" if ext in {".CUL", ".ECO", ".SPE"} else "StandardData"
        stock_path = os.path.join(dssat_dir, stock_folder, fname)
        if not os.path.exists(stock_path):
            return True
        local_path = os.path.join(TEMPLATE_DIR, fname)
        if os.path.getsize(local_path) != os.path.getsize(stock_path):
            return True
        import hashlib
        def get_hash(p):
            try:
                with open(p, "rb") as fh:
                    return hashlib.md5(fh.read()).hexdigest()
            except Exception:
                return ""
        if get_hash(local_path) != get_hash(stock_path):
            return True
        return False

    # Genotype/support files ALWAYS come from the shared template dir, never the
    # DSSAT48 install: every run folder gets the .CUL/.ECO/.SPE/.SDA/.WDA/.CDE that
    # live in TEMPLATE_DIR, so the local copy overrides whatever DSSATPRO would
    # otherwise resolve from DSSAT48. Linked by symlink (USE_SYMLINKS, cheap) with
    # an automatic copy fallback. To add a crop, drop its files into TEMPLATE_DIR.
    copy_support = BUNDLE_GENOTYPE_FILES or not _DSSATPRO_OK
    _SUPPORT_FILES     = []
    for f in os.listdir(TEMPLATE_DIR):
        if os.path.splitext(f)[1].upper() in _SUPPORT_EXTS:
            if copy_support or _is_custom_or_missing(f):
                _SUPPORT_FILES.append(f)

    # Symlink for local runs; force a real copy when building a portable bundle
    # (ZIP_FOR_HPC / bundle_genotype_files) - symlinks don't survive the move.
    _SUPPORT_SYMLINK   = USE_SYMLINKS and not ZIP_FOR_HPC and not BUNDLE_GENOTYPE_FILES
    print(f"Provisioning {len(_SUPPORT_FILES)} genotype/support file(s) per run "
          f"from {TEMPLATE_DIR} ({'symlink' if _SUPPORT_SYMLINK else 'copy'}).")


    def _create_folders_and_files(i: int) -> None:
        """Build one DSSAT run folder for row i of the points GeoDataFrame."""
        row              = points.iloc[i]
        ID               = str(row[POINT_ID_COLUMN])
        assigned_soil_id = str(row["SOIL_ID"]) if pd.notna(row.get("SOIL_ID")) else None

        point_dir = os.path.join(DSSAT_RUN_DIR, ID)
        os.makedirs(point_dir, exist_ok=True)

        if assigned_soil_id is None:
            with open(os.path.join(point_dir, "SOIL.SOL"), "w", encoding="utf-8") as fh:
                fh.write("*SOIL ERROR\nNo Soil ID assigned\n")
            return

        if SOIL_SOURCE in _PER_POINT_SOIL:
            src_fname          = f"{ID}.SOL"
            hmx_replacement_id = ID
        else:
            src_fname          = f"{assigned_soil_id}.SOL"
            hmx_replacement_id = assigned_soil_id

        src_sol = os.path.join(individual_soil_folder, src_fname)
        dst_sol = os.path.join(point_dir, "SOIL.SOL")
        if os.path.exists(src_sol):
            shutil.copy2(src_sol, dst_sol)
        else:
            with open(dst_sol, "w", encoding="utf-8") as fh:
                fh.write(f"*SOIL ERROR\nSource missing: {src_fname}\n")

        try:
            with open(TEMPLATE_FILE_PATH, encoding="utf-8") as fh:
                content = fh.read()
            # --- Soil ID substitution ---
            # Preferred: the unambiguous 8-char SID00000 placeholder that occupies
            # ONLY the *FIELDS ID_SOIL column (so it can never collide with the
            # weather/field placeholders). Legacy fallback: the older SOIL_ID /
            # ID_SOIL tokens, for templates not yet migrated.
            if "SID00000" in content:
                content = content.replace("SID00000", hmx_replacement_id)
            elif TEMPLATE_SOIL_ID_PLACEHOLDER in content:
                if f"   {TEMPLATE_SOIL_ID_PLACEHOLDER}" in content:
                    content = content.replace(f"   {TEMPLATE_SOIL_ID_PLACEHOLDER}", hmx_replacement_id.ljust(10))
                else:
                    content = content.replace(TEMPLATE_SOIL_ID_PLACEHOLDER, hmx_replacement_id)
            elif "ID_SOIL" in content:
                if "   ID_SOIL" in content:
                    content = content.replace("   ID_SOIL", hmx_replacement_id.ljust(10))
                else:
                    content = content.replace("ID_SOIL", hmx_replacement_id)
            # --- Weather station (WSTA) substitution ---
            # DSSAT opens <WSTA>.WTH from the run folder. Preferred: the unambiguous
            # 8-char WID00000 placeholder (replaced with the point ID, e.g. so it
            # resolves to 00000001.WTH). Legacy fallback: patch the WSTA-column
            # 00000000 -- the token right after the 8-char ID_FIELD -- which leaves
            # ID_FIELD's own 00000000 untouched.
            if "WID00000" in content:
                content = content.replace("WID00000", ID[:8].ljust(8))
            else:
                content = re.sub(
                    r'(?m)^( \d+\s+\S{8}\s+)00000000(\s)',
                    lambda m: m.group(1) + ID[:8].ljust(8) + m.group(2),
                    content,
                )
            if INITIAL_SOIL_WATER == "soil_fraction":
                content = set_initial_soil_water(content, dst_sol, INITIAL_SOIL_WATER_FRACTION)
            # Substitute real per-point coordinates into every *FIELDS tier-2 line.
            # Preserve placeholder widths so DSSAT's fixed-column parser stays aligned.
            def _fit_field(value, width, digits):
                try:
                    value = float(value)
                except Exception:
                    return None
                if not math.isfinite(value):
                    return None
                out = f"{value:{width}.0f}" if digits == 0 else f"{value:{width}.{digits}f}"
                return out if len(out) == width else None

            def _wth_elev_default():
                wth = os.path.join(weather_repo, f"{ID}.WTH")
                try:
                    with open(wth, encoding="utf-8", errors="ignore") as wh:
                        lines = [next(wh, "") for _ in range(3)]
                    if len(lines) >= 3 and lines[1].lstrip().startswith("@"):
                        header = lines[1].split()
                        values = lines[2].split()
                        if "ELEV" in header:
                            idx = header.index("ELEV")
                            if idx < len(values):
                                elev = float(values[idx])
                                if math.isfinite(elev):
                                    return elev
                except Exception:
                    pass
                return -99.0

            s_lat = _fit_field(row.get(LAT_COLUMN), 8, 3)
            s_lon = _fit_field(row.get(LONG_COLUMN), 9, 3)
            s_elev = _fit_field(_wth_elev_default(), 4, 0)

            field_rows = False
            lines = content.splitlines(keepends=True)
            for index, line in enumerate(lines):
                if line.startswith(("@", "*")):
                    field_rows = line.startswith("@L") and "XCRD" in line and "YCRD" in line
                elif field_rows and line[:2].strip().isdigit():
                    if s_lat is None or s_lon is None:
                        raise ValueError(f"Missing field coordinates for {ID}")
                    lines[index] = line[:2] + "       LONGITUDE        LATITUDE" + line[34:]
            content = "".join(lines)

            def _replace_field_coordinates(match):
                line = match.group(0)
                if s_lat is not None:
                    line = line.replace("LATITUDE", s_lat, 1)
                if s_lon is not None:
                    line = line.replace("LONGITUDE", s_lon, 1)
                if s_elev is not None:
                    line = line.replace("ELEV", s_elev, 1)
                return line

            content = re.sub(
                r"(?m)^(?=.*LATITUDE)(?=.*LONGITUDE).*$",
                _replace_field_coordinates,
                content,
            )

            with open(os.path.join(point_dir, TEMPLATE_FILE_NAME), "w", encoding="utf-8") as fh:
                fh.write(content)
        except Exception as exc:
            print(f"Warning: could not write experiment file for {ID}: {exc}")

        # Copy DSSATPRO.V48 into the run folder so DSSAT resolves the genotype /
        # support directory paths (which point to the DSSAT48 installation root).
        if _DSSATPRO_OK:
            dssat_pro_dst = os.path.join(point_dir, "DSSATPRO.V48")
            if not os.path.exists(dssat_pro_dst):
                try:
                    os.link(_DSSATPRO_SRC, dssat_pro_dst)
                except OSError:
                    shutil.copy2(_DSSATPRO_SRC, dssat_pro_dst)

        wth_src = os.path.join(weather_repo, f"{ID}.WTH")
        wth_dst = os.path.join(point_dir, f"{ID}.WTH")
        if os.path.exists(wth_src) and not os.path.exists(wth_dst):
            try:
                os.symlink(wth_src, wth_dst)
            except (OSError, NotImplementedError):
                shutil.copy2(wth_src, wth_dst)

        # Genotype / support files (cultivar, ecotype, species, SDA, CO2, ...). Only
        # bundled when DSSATPRO can't resolve them or the user forces it; otherwise
        # skipped entirely (precomputed _SUPPORT_FILES is empty). Hard-link to save
        # disk + metadata; fall back to copy across filesystems.
        for fname in _SUPPORT_FILES:
            _link_or_copy(os.path.join(TEMPLATE_DIR, fname),
                          os.path.join(point_dir, fname), _SUPPORT_SYMLINK)


    if not RESUME_DSSAT_RUNS:
        all_ids       = points[POINT_ID_COLUMN].tolist()
        existing_dirs = [
            d for d in os.listdir(DSSAT_RUN_DIR)
            if os.path.isdir(os.path.join(DSSAT_RUN_DIR, d)) and d in all_ids
        ]
        if existing_dirs:
            print(f"Deleting {len(existing_dirs)} old simulation folders...")
            for d in existing_dirs:
                shutil.rmtree(os.path.join(DSSAT_RUN_DIR, d), ignore_errors=True)

    from python_scripts.scenario_completion import restore_aggregate_points, publish_completion, validate_cached_point_results, point_input_signatures, start_completion, atomic_json
    _expected_treatments = list(TREATMENT_LIST) if TREATMENT_LIST else list(range(TREATMENT_START, TREATMENT_END + 1))
    _point_signatures = point_input_signatures(gridfile, POINT_ID_COLUMN, _soil_folder, _weather_repo) if CHECK_PROVENANCE else {}
    if RESUME_DSSAT_RUNS:
        restore_aggregate_points(FINAL_RESULTS_PATH, DSSAT_RUN_DIR, RUN_PROVENANCE,
                                 _expected_treatments, points[POINT_ID_COLUMN].astype(str), _point_signatures)
    validate_cached_point_results(DSSAT_RUN_DIR, points[POINT_ID_COLUMN].astype(str), _expected_treatments)
    if RUN_DSSAT_EXECUTION:
        start_completion(FINAL_RESULTS_PATH)
    print("Building DSSAT run folders...")
    for i in range(len(points)):
        _create_folders_and_files(i)

    # =============================================================================
    # STEP 3 (continued) - EXECUTE DSSAT
    # =============================================================================

    all_ids = points[POINT_ID_COLUMN].tolist()

    if RUN_DSSAT_EXECUTION:
        ids_to_run = all_ids
        if RESUME_DSSAT_RUNS:
            ids_to_run = [
                ID for ID in all_ids
                if not os.path.exists(
                    os.path.join(DSSAT_RUN_DIR, ID, f"results_{ID}.csv")
                )
            ]

        def write_input_error(ID: str, reason: str) -> None:
            point_dir = os.path.join(DSSAT_RUN_DIR, ID)
            os.makedirs(point_dir, exist_ok=True)
            log_path = os.path.join(point_dir, "_run_error.log")
            line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] ID {ID}: INPUT: {reason}"
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write(line + "\n")

        def soil_input_issue(ID: str) -> Optional[str]:
            return soil_file_issue(os.path.join(DSSAT_RUN_DIR, ID, "SOIL.SOL"))

        def weather_input_issue(ID: str) -> Optional[str]:
            f = os.path.join(DSSAT_RUN_DIR, ID, f"{ID}.WTH")
            if not os.path.exists(f):
                return f"{os.path.basename(f)} is missing"
            if os.path.getsize(f) == 0:
                return f"{os.path.basename(f)} is empty"
            required = weather_required_columns()
            if not weather_file_is_valid(f):
                return (
                    f"{os.path.basename(f)} has missing or invalid required forcing "
                    f"({'/'.join(required)})"
                )
            return None

        def clear_run_diagnostics(ids_list: list[str]) -> None:
            artifacts = [
                "_run_error.log", "dssat_A_stdout_stderr.log", "dssat_B_stdout_stderr.log",
                "dssat_Q_stdout_stderr.log", "ERROR.OUT", "WARNING.OUT", "INFO.OUT",
                "Summary.OUT", "summary.csv"
            ]
            for ID in ids_list:
                for art in artifacts:
                    f_art = os.path.join(DSSAT_RUN_DIR, ID, art)
                    if os.path.exists(f_art):
                        try:
                            os.remove(f_art)
                        except Exception:
                            pass
                res_f = os.path.join(DSSAT_RUN_DIR, ID, f"results_{ID}.csv")
                if os.path.exists(res_f):
                    try:
                        os.remove(res_f)
                    except Exception:
                        pass

        if ids_to_run:
            clear_run_diagnostics(ids_to_run)

            valid_ids = []
            skipped_input_ids = []
            from typing import Optional
            for ID in ids_to_run:
                issue = soil_input_issue(ID)
                if issue is None:
                    issue = weather_input_issue(ID)
                if issue is not None:
                    write_input_error(ID, issue)
                    skipped_input_ids.append(ID)
                else:
                    valid_ids.append(ID)

            if skipped_input_ids:
                print(f"Skipping {len(skipped_input_ids)} point(s) with invalid DSSAT inputs; see _run_error.log in each folder.")
                print(f"  Invalid input IDs: {', '.join(skipped_input_ids[:20])}" +
                      (f" ... (+{len(skipped_input_ids) - 20} more)" if len(skipped_input_ids) > 20 else ""))

            ids_to_run = valid_ids

        print(f"Starting DSSAT execution for {len(ids_to_run)} point(s)...")

        from concurrent.futures import ProcessPoolExecutor, as_completed

        # On macOS/Windows the default start method is 'spawn', which re-imports
        # this module in each worker and triggers the pool submission code again.
        # Using 'fork' avoids that for a pure command-line pipeline.
        import multiprocessing as _mp
        import platform
        _mp_ctx = None
        if hasattr(_mp, "get_context"):
            if platform.system() == "Windows":
                _mp_ctx = _mp.get_context("spawn")
            else:
                try:
                    _mp_ctx = _mp.get_context("fork")
                except ValueError:
                    _mp_ctx = _mp.get_context("spawn")

        # Package the task arguments for the top-level helper
        tasks = []
        for ID in ids_to_run:
            row = points[points[POINT_ID_COLUMN] == ID].iloc[0]
            row_dict = row.to_dict()
            tasks.append({
                "ID": ID,
                "row_dict": row_dict,
                "dssat_run_dir": DSSAT_RUN_DIR,
                "crop_extension": CROP_EXTENSION,
                "template_file_name": TEMPLATE_FILE_NAME,
                "template_file_path": TEMPLATE_FILE_PATH,
                "run_mode": RUN_MODE,
                "treatment_start": TREATMENT_START,
                "treatment_end": TREATMENT_END,
                "treatment_list": TREATMENT_LIST,
                "sequence_start": SEQUENCE_START,
                "sequence_end": SEQUENCE_END,
                "weather_start_year": WEATHER_START_YEAR,
                "weather_end_year": WEATHER_END_YEAR,
                "dssat_exe_path": DSSAT_EXE_PATH,
                "dssat_root": dssat_dir,
            })

        # Include already-completed point CSVs when resuming. Previously a
        # fully resumed run had no new futures, so ``all_results`` stayed empty
        # and the pipeline incorrectly reported that no results existed.
        all_results = []
        if RESUME_DSSAT_RUNS:
            for ID in all_ids:
                cached_path = os.path.join(DSSAT_RUN_DIR, ID, f"results_{ID}.csv")
                if not os.path.exists(cached_path):
                    continue
                try:
                    cached = pd.read_csv(
                        cached_path,
                        dtype={
                            "point_id": str,
                            "soil_profile_id": str,
                            "weather_station_id": str,
                            "dssat_file_id": str,
                        },
                    )
                    if not cached.empty:
                        all_results.append(cached)
                except Exception as exc:
                    print(f"WARNING: could not read cached result for ID {ID}: {exc}")

        with ProcessPoolExecutor(max_workers=DSSAT_CORES,
                                 mp_context=_mp_ctx) as pool:
            futures = {pool.submit(_run_one_point, t): t["ID"] for t in tasks}
            for fut in as_completed(futures):
                ID = futures[fut]
                try:
                    res = fut.result()
                    if res is not None and not res.empty:
                        all_results.append(res)
                except Exception as exc:
                    print(f"ERROR on ID {ID}: {exc}")

        produced_ids = [
            ID for ID in all_ids
            if os.path.exists(os.path.join(DSSAT_RUN_DIR, ID, f"results_{ID}.csv"))
        ]
        produced_set = set(produced_ids)
        failed_ids = [ID for ID in all_ids if ID not in produced_set]
        if failed_ids:
            print(
                f"WARNING: {len(failed_ids)} of {len(all_ids)} point(s) produced "
                "no results_<ID>.csv."
            )
            print(
                f"  Failed IDs: {', '.join(failed_ids[:20])}"
                + (f" ... (+{len(failed_ids) - 20} more)" if len(failed_ids) > 20 else "")
            )
            print(f"  See _run_error.log in each failed folder under: {DSSAT_RUN_DIR}")

        failed_archive_created = False
        if ARCHIVE_FAILED_RUN_FOLDERS:
            failed_archive_created = archive_failed_run_folders(failed_ids)

        os.makedirs(FINAL_OUTPUT_DIR, exist_ok=True)
        if all_results:
            final_data = pd.concat(all_results, ignore_index=True)
            point_cols = [c for c in [
                "MROW", "MCOL", "MSPACE_M", "SAMP_M", "NEST_F",
                "crop_frac", "crop_pct", "crop_pt", "crop_ha", "cell_ha", "full_ha",
                "orig_lat", "orig_lon", "anchor_mv", "anchor_km",
                "cell_id", "samp_meth", "samp_ver", "stratum", "sample_n",
                "weight_ha", "cell_crop", "known_frac",
            ] if c in gridfile.columns]
            if point_cols and POINT_ID_COLUMN in gridfile.columns:
                point_attrs = gridfile[[POINT_ID_COLUMN] + point_cols].copy()
                point_attrs = point_attrs.rename(columns={POINT_ID_COLUMN: "point_id"})
                point_attrs["point_id"] = point_attrs["point_id"].astype(str)
                final_data["point_id"] = final_data["point_id"].astype(str)
                final_data = final_data.drop(columns=[c for c in point_cols if c in final_data], errors="ignore")
                final_data = final_data.merge(point_attrs, on="point_id", how="left")
                if "cell_ha" in final_data.columns:
                    final_data["gridcell_area_ha"] = final_data["cell_ha"]
                if "crop_ha" in final_data.columns:
                    final_data["cropland_ha"] = final_data["crop_ha"]
                if {"final_grain_kg_ha", "cropland_ha"}.issubset(final_data.columns):
                    final_data["final_grain_production_kg"] = (
                        final_data["final_grain_kg_ha"] * final_data["cropland_ha"]
                    )
                if {"top_weight_kg_ha", "cropland_ha"}.issubset(final_data.columns):
                    final_data["top_weight_production_kg"] = (
                        final_data["top_weight_kg_ha"] * final_data["cropland_ha"]
                    )
            _result_stage = FINAL_RESULTS_PATH + f".{os.getpid()}.tmp"
            final_data.to_csv(_result_stage, index=False, na_rep="")
            os.replace(_result_stage, FINAL_RESULTS_PATH)
            publish_completion(FINAL_RESULTS_PATH, final_data, gridfile[POINT_ID_COLUMN].astype(str), _expected_treatments,
                               unresolvable_soil_ids | unresolvable_weather_ids, RUN_PROVENANCE, _point_signatures)
            atomic_json(RUN_PROVENANCE, FINAL_RESULTS_PATH + ".manifest.json")
            print(f"Results combined -> {FINAL_RESULTS_PATH}")
        else:
            diagnostic_location = (
                FAILED_RUN_ARCHIVE_PATH
                if ARCHIVE_FAILED_RUN_FOLDERS and failed_archive_created
                else DSSAT_RUN_DIR
            )
            raise RuntimeError(
                "DSSAT execution produced zero point results. Per-point run "
                f"diagnostics are available at: {diagnostic_location}"
            )

        if CLEANUP_RUN_FOLDERS:
            cleanup_ids = list(all_ids)
            if (ARCHIVE_FAILED_RUN_FOLDERS and failed_ids
                    and not failed_archive_created):
                failed_set = set(failed_ids)
                cleanup_ids = [ID for ID in all_ids if ID not in failed_set]
                print(
                    "Failed-run ZIP was not created; preserving failed folders "
                    "uncompressed and cleaning successful folders only."
                )
            print(
                f"Cleanup: deleting {len(cleanup_ids)} per-point run folder(s) "
                f"under {DSSAT_RUN_DIR}"
            )
            for ID in cleanup_ids:
                d = os.path.join(DSSAT_RUN_DIR, ID)
                if os.path.isdir(d):
                    shutil.rmtree(d, ignore_errors=True)

    else:
        # ==========================================================================
        # HPC PREP MODE - folders built, no execution
        # ==========================================================================
        print("=" * 60)
        print("  HPC PREP MODE COMPLETE")
        print("=" * 60)

        metadata_path = os.path.join(DSSAT_RUN_DIR, "README_CONFIG.txt")
        with open(metadata_path, "w", encoding="utf-8") as fh:
            fh.write("=" * 60 + "\n")
            fh.write(f"DSSAT RUN CONFIGURATION: {datetime.now()}\n")
            fh.write("=" * 60 + "\n")
            fh.write(f"Project Name:    {PROJECT_NAME}\n")
            fh.write(f"Resolution:      {RESOLUTION_TAG} ({GRID_SPACING_METERS} meters)\n")
            fh.write(f"Grid/Shapefile:  {POINT_SHAPEFILE_NAME}\n")
            fh.write(f"Scenario ID:     {SCENARIO_ID}\n")
            fh.write(f"Run Folder Name: {DSSAT_RUN_NAME}\n")
            fh.write(f"Weather Folder:  {WEATHER_DIR_NAME}\n")
            fh.write(f"Soil Folder:     {SOIL_BASENAME}\n")
            fh.write("\n--- DATA SOURCES ---\n")
            fh.write(f"Weather Source:  {WEATHER_SOURCE}\n")
            fh.write(f"Years:           {WEATHER_START_YEAR} - {WEATHER_END_YEAR}\n")
            fh.write(f"Weather Extended?: {EXTEND_WEATHER_DATA} "
                     f"(Ref Year: {WEATHER_REFERENCE_YEAR})\n")
            fh.write(f"Soil Source:     {SOIL_SOURCE}\n")
            fh.write("\n--- SIMULATION SETTINGS ---\n")
            fh.write(f"Mode:            {RUN_MODE}\n")
            fh.write(f"Treatments:      {TREATMENT_RUN_LABEL}\n")
            fh.write(f"Sequences:       {SEQUENCE_START} - {SEQUENCE_END}\n")
            fh.write(f"Template File:   {TEMPLATE_FILE_NAME}\n")
            fh.write("\n--- PATHS ---\n")
            fh.write(f"Soil Map CSV:    {soil_mapping_file}\n")
        print(f"Metadata written -> {metadata_path}")

        if ZIP_FOR_HPC:
            print(f"Zipping run directory: {DSSAT_RUN_NAME}")
            zip_path = DSSAT_RUN_DIR + ".zip"
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
                for root, dirs, files in os.walk(DSSAT_RUN_DIR):
                    for file in files:
                        abs_path = os.path.join(root, file)
                        arc_path = os.path.relpath(abs_path, os.path.dirname(DSSAT_RUN_DIR))
                        zf.write(abs_path, arc_path)
            if os.path.exists(zip_path):
                print("Zip created successfully. Deleting uncompressed folder...")
                shutil.rmtree(DSSAT_RUN_DIR, ignore_errors=True)
                print(f"READY: {zip_path}")
            else:
                print("ERROR: Zip file not created. Original folder preserved.")
        else:
            print(f"Folders created in: {DSSAT_RUN_DIR}")
            print("DSSAT execution skipped. Transfer this directory to your HPC.")

    # =============================================================================
    # STEP 4 - VISUALIZE RESULTS
    # =============================================================================
    # Single-point validation runs do not need a spatial yield map.
    if RUN_DSSAT_EXECUTION and len(gridfile) > 1 and os.path.exists(FINAL_RESULTS_PATH):
        print("=" * 60)
        print("STEP 4: VISUALIZING RESULTS")
        print("=" * 60)

        # Visualization is best-effort: the results CSV is already written and
        # combined by this point, so a plotting failure must NEVER abort the run or
        # the sweep loop. (Parity: the same guard wraps STEP 4 in
        # dssat_main_pipeline.R via tryCatch - AGENTS S2.)
        try:
            import matplotlib.pyplot as plt
            import matplotlib.cm as cm

            # A reused grid bypasses Step 0's boundary load. The backdrop is
            # optional so missing geometry cannot suppress a valid point map.
            plot_boundary = boundary_sf
            try:
                if plot_boundary is None and not USE_EXISTING_POINT_SHAPEFILE:
                    boundary_path = os.path.join(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME)
                    if os.path.exists(boundary_path):
                        plot_boundary = gpd.read_file(boundary_path)
                        if ENABLE_BOUNDARY_FILTER:
                            plot_boundary = plot_boundary[
                                plot_boundary[BOUNDARY_FILTER_COLUMN].isin(BOUNDARY_FILTER_VALUE)
                            ]
                if plot_boundary is not None and not plot_boundary.empty:
                    plot_boundary = plot_boundary.to_crs(4326)
                else:
                    plot_boundary = None
            except Exception as exc:
                print(f"Map boundary unavailable; plotting points only: {exc}")
                plot_boundary = None

            sim_data = pd.read_csv(FINAL_RESULTS_PATH)

            avg_yield = (
                sim_data
                .dropna(subset=["longitude", "latitude", "final_grain_kg_ha"])
                .groupby(["point_id", "latitude", "longitude"], as_index=False)
                ["final_grain_kg_ha"].mean()
            )

            if avg_yield.empty:
                print("No yield data available for mapping.")
            else:
                fig, ax = plt.subplots(figsize=(10, 8))
                if plot_boundary is not None:
                    plot_boundary.plot(ax=ax, facecolor="0.94", edgecolor="black", linewidth=0.5)
                sc = ax.scatter(
                    avg_yield["longitude"],
                    avg_yield["latitude"],
                    c=avg_yield["final_grain_kg_ha"],
                    cmap="YlGn",
                    s=60,
                    edgecolors="none",
                    alpha=0.85,
                )
                plt.colorbar(sc, ax=ax, label="Mean Grain Yield (kg/ha)")
                ax.set_title(f"Simulated Yield - {DSSAT_RUN_NAME}", fontsize=13)
                ax.set_xlabel("Longitude")
                ax.set_ylabel("Latitude")
                ax.set_aspect("equal")
                plt.tight_layout()
                os.makedirs(FINAL_OUTPUT_DIR, exist_ok=True)
                fig.savefig(FINAL_PLOT_PATH, dpi=150)
                plt.close(fig)
                print(f"Yield map saved -> {FINAL_PLOT_PATH}")

        except Exception as exc:
            print(f"Visualization skipped (non-fatal): {exc}")
