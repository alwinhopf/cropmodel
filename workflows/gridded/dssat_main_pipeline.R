#=======================================================================
#   DSSAT PIPELINE SCRIPT — Spatial / Gridded Crop Modeling
#   Modular soil & weather download, folder building, local or HPC run
#=======================================================================
#
# HOW TO GET STARTED (beginners):
#   1. Open this script in RStudio and click SOURCE.
#   2. Set DSSAT_EXE in your R console first (one-time):
#        Sys.setenv(DSSAT_EXE = "/path/to/dscsm048")           # Linux/macOS
#        Sys.setenv(DSSAT_EXE = "C:/DSSAT48/DSCSM048.exe")    # Windows
#   3. Download the demo boundary shapefile (one-time, see README):
#        mkdir -p shapefile
#        curl -L -o shapefile/tl_2024_us_state.zip \
#          "https://www2.census.gov/geo/tiger/TIGER2024/STATE/tl_2024_us_state.zip"
#        unzip -o shapefile/tl_2024_us_state.zip -d shapefile
#   4. Place a DSSAT template file in dssat_templates/ and set TEMPLATE_FILE_NAME below.
#
# --- THREE WAYS TO DEFINE YOUR SPATIAL DOMAIN ---
#
#  MODE A — Regular grid (DEFAULT for demo): the pipeline creates a regular
#            grid of points at GRID_SPACING_METERS spacing that falls inside
#            the boundary you specify in BOUNDARY_SHAPEFILE_NAME / STATE_NAME_FILTER.
#            Set USE_EXISTING_POINT_SHAPEFILE <- FALSE  (default)
#
#  MODE B — Custom shapefile (your own field/farm/study area): supply any
#            point or polygon shapefile — polygons are auto-converted to
#            centroids. Set:
#              USE_EXISTING_POINT_SHAPEFILE <- TRUE
#              EXISTING_POINT_SHAPEFILE_PATH <- "path/to/your/points.shp"
#            Useful for: field boundaries, research station coordinates,
#            administrative units, or any pre-defined point set.
#
#  MODE C — Cropland-only points from CDL/NLCD (run on farmland only):
#            First run the two landcover helper scripts to build a cropland
#            point shapefile, then feed it to this pipeline via MODE B.
#            See README section "Optional: run only on cropland" for the
#            full step-by-step workflow.
#
# All three modes produce the same pipeline inputs (a standardised point
# shapefile with ID / LAT / LONG columns), so Steps 1-4 are identical
# regardless of how you defined your spatial domain.
#=======================================================================

#-----------------------------------------------------------------------
# SECTION 0: MASTER CONFIGURATION
#-----------------------------------------------------------------------

# --- 1. Path & Platform Detection ---
# FUNCTION: Robustly detect the directory where this script is located
detect_project_dir <- function() {
  # A. Try RStudio API (Interactive Mode)
  if (requireNamespace("rstudioapi", quietly = TRUE) && rstudioapi::isAvailable()) {
    path <- tryCatch(dirname(rstudioapi::getSourceEditorContext()$path), error = function(e) NA)
    if (!is.na(path) && path != "") return(path)
  }
  
  # B. Try Command Line Arguments (Rscript / HPC Mode)
  args <- commandArgs(trailingOnly = FALSE)
  file_arg <- grep("--file=", args, value = TRUE)
  if (length(file_arg) > 0) {
    return(dirname(normalizePath(sub("--file=", "", file_arg))))
  }
  
  # C. Fallback to Current Working Directory
  return(getwd())
}

MAIN_PROJECT_DIR <- detect_project_dir()
CODE_ROOT_DIR <- MAIN_PROJECT_DIR
local_cropmodel_library <- Sys.getenv("CROPMODEL_R_LIBRARY",unset="")
if(nzchar(local_cropmodel_library)) {
  if(!dir.exists(local_cropmodel_library)) stop("Selected CROPMODEL_R_LIBRARY does not exist: ",local_cropmodel_library)
  .libPaths(c(local_cropmodel_library,.libPaths()))
}

message(sprintf("Running engine code from: %s", CODE_ROOT_DIR))

# Detect Operating System for DSSAT Executable
os_system <- Sys.info()["sysname"]

if (os_system == "Windows") {
  # Standard Windows install location
  DSSAT_BASE    <- "C:/DSSAT48"
  DSSAT_EXE_NAME <- "DSCSM048.exe"
} else {
  # macOS / Linux: DSSAT must be compiled from source. No official installer.
  # See README.md → "Installing DSSAT on macOS (Apple Silicon)" for the full tutorial.
  # Quick summary for macOS Apple Silicon (M1/M2/M3/M4/M5):
  #
  #   brew install gcc cmake git
  #   git clone https://github.com/DSSAT/dssat-csm-os.git dssat_csm_os
  #   git clone https://github.com/DSSAT/dssat-csm-data.git dssat_csm_data
  #   mkdir -p ~/Documents/GitHub/DSSAT48
  #   cp -r ~/Documents/GitHub/dssat_csm_data/. ~/Documents/GitHub/DSSAT48/
  #   cd ~/Documents/GitHub/dssat_csm_os && mkdir build && cd build
  #   cmake .. -DCMAKE_BUILD_TYPE=RELEASE \
  #            -DCMAKE_Fortran_COMPILER=$(which gfortran) -G "Unix Makefiles"
  #   make -j$(sysctl -n hw.logicalcpu)
  #   cp bin/dscsm048 ~/Documents/GitHub/DSSAT48/dscsm048
  #   chmod +x ~/Documents/GitHub/DSSAT48/dscsm048
  #   cp ~/Documents/GitHub/DSSAT48/{MODEL.ERR,OUTPUT.CDE,DATA.CDE} \
  #      ~/Documents/GitHub/DSSAT48/StandardData/
  #   sed 's|/usr/local|/Users/YOUR_USERNAME/Documents/GitHub/DSSAT48|g' \
  #       ~/Documents/GitHub/dssat_csm_os/Data/DSSATPRO.L48 \
  #       > ~/Documents/GitHub/DSSAT48/DSSATPRO.L48
  #   echo 'export PATH="/Users/YOUR_USERNAME/Documents/GitHub/DSSAT48:$PATH"' >> ~/.zprofile
  #   source ~/.zprofile
  #
  # Override path without editing this file:
  #   Sys.setenv(DSSAT_EXE = "/Users/YOUR_USERNAME/Documents/GitHub/DSSAT48/dscsm048")
  #
  # Linux system-wide: change DSSAT_BASE to "/opt/DSSAT48"
  DSSAT_BASE    <- "~/Documents/GitHub/DSSAT48"
  DSSAT_EXE_NAME <- "dscsm048"
}

# A sibling checkout is the portable developer/workspace layout on every OS.
sibling_dssat <- file.path(dirname(CODE_ROOT_DIR), "DSSAT48")
if (dir.exists(sibling_dssat)) DSSAT_BASE <- sibling_dssat

# Environment-variable override (recommended — keeps paths out of version control):
#   Sys.setenv(DSSAT_EXE  = "/full/path/to/dscsm048")   # overrides both BASE + NAME
#   Sys.setenv(DSSAT_BASE = "/path/to/DSSAT48")          # overrides base folder only
DSSAT_BASE <- Sys.getenv("DSSAT_BASE", unset = DSSAT_BASE)

# --- Shared central config (config.yml) ---
# DSSAT_CONFIG_FILE may name a partial override merged over the repository file.
local({
  loader_dir <- tryCatch(dirname(this.path::this.path()), error = function(e) getwd())
  for (cand in c(file.path(CODE_ROOT_DIR, "config_loader.R"),
                 file.path(loader_dir, "config_loader.R"),
                 "config_loader.R")) {
    if (file.exists(cand)) { source(cand); break }
  }
})
if (!exists("cfg_get")) stop("Could not load config_loader.R from ", CODE_ROOT_DIR)

# Dispatch before DSSAT-specific setup and dependency/executable discovery.
if (identical(tolower(as.character(cfg_get("model", "dssat"))), "daycent")) {
  study <- as.character(cfg_get("daycent_study_config", ""))
  if (!nzchar(study)) stop("DayCent requires daycent_study_config")
  if (!grepl("^([A-Za-z]:|/|~)", study)) study <- file.path(CODE_ROOT_DIR, study)
  result <- cropmodelruntime::run_daycent_study(normalizePath(study, mustWork=TRUE))
  cat(jsonlite::toJSON(result, auto_unbox=TRUE, pretty=TRUE), "\n")
  if (length(result$failures) || (!is.null(result$failed) && result$failed > 0)) stop("DayCent study has failed sites")
  if (!interactive()) quit(save="no", status=0L)
  stop("DayCent study complete; run from Rscript for batch execution", call.=FALSE)
}

resolve_config_path <- function(path, base = CODE_ROOT_DIR) {
  path <- trimws(as.character(if (is.null(path)) "" else path))
  if (!nzchar(path)) return("")
  if (grepl("^([A-Za-z]:|/|\\\\\\\\|~)", path)) return(normalizePath(path, mustWork = FALSE))
  normalizePath(file.path(base, path), mustWork = FALSE)
}

DSSAT_BASE <- Sys.getenv(
  "DSSAT_BASE",
  unset = resolve_config_path(cfg_get("dssat_base", DSSAT_BASE), CODE_ROOT_DIR)
)
# A DSSAT folder that has only the Rust version (dssat-csm) works as well.
.rust_exe_name <- if (os_system == "Windows") "dssat-csm.exe" else "dssat-csm"
if (!file.exists(file.path(DSSAT_BASE, DSSAT_EXE_NAME)) && file.exists(file.path(DSSAT_BASE, .rust_exe_name))) {
  DSSAT_EXE_NAME <- .rust_exe_name
}
DSSAT_EXE_NAME <- as.character(cfg_get("dssat_executable_name", DSSAT_EXE_NAME))

# --- Project-root aware paths (portable across machines/HPC) ---
# CODE_ROOT_DIR holds code/templates/static resources. OUTPUT_ROOT_DIR holds
# generated model artifacts (gridpoints, weather, soils, run folders, results).
# This lets consuming projects use the engine without filling the engine repo.
INPUT_ROOT_DIR  <- resolve_config_path(cfg_get("input_root_dir", CODE_ROOT_DIR), CODE_ROOT_DIR)
OUTPUT_ROOT_DIR <- resolve_config_path(cfg_get("output_root_dir", CODE_ROOT_DIR), CODE_ROOT_DIR)
PROJECT_ROOT <- OUTPUT_ROOT_DIR
R_SCRIPTS_DIR <- file.path(CODE_ROOT_DIR, "r_scripts")
SHAPEFILE_DIR <- resolve_config_path(cfg_get("shapefile_dir", file.path(INPUT_ROOT_DIR, "shapefile")), CODE_ROOT_DIR)
GRIDPOINTS_DIR <- resolve_config_path(cfg_get("gridpoints_dir", file.path(OUTPUT_ROOT_DIR, "gridpoints")), CODE_ROOT_DIR)
WEATHER_ROOT_DIR <- resolve_config_path(cfg_get("weather_root_dir", file.path(OUTPUT_ROOT_DIR, "weather")), CODE_ROOT_DIR)
SOIL_ROOT_DIR <- resolve_config_path(cfg_get("soil_root_dir", file.path(OUTPUT_ROOT_DIR, "soil")), CODE_ROOT_DIR)
RUNS_ROOT_DIR <- resolve_config_path(cfg_get("runs_root_dir", file.path(OUTPUT_ROOT_DIR, "dssat_runs")), CODE_ROOT_DIR)
RESULTS_ROOT_DIR <- resolve_config_path(cfg_get("results_root_dir", file.path(OUTPUT_ROOT_DIR, "results")), CODE_ROOT_DIR)

message(sprintf("Engine input/static root: %s", INPUT_ROOT_DIR))
message(sprintf("Engine generated-output root: %s", OUTPUT_ROOT_DIR))

# --- 2. Project Settings ---
# PROJECT_NAME: short label used in folder/file naming. No spaces.
PROJECT_NAME      <- cfg_get("project_name", "dssat_spatial_demo")
# Grid spacing in meters. Larger = fewer points = faster demo.
# Suggested: 50000 (50 km) for a first test; 5000–10000 for production runs.
GRID_SPACING_METERS <- cfg_get("grid_spacing_meters", 50000)
# Crop module extension — "MZ" = maize, "WH" = wheat, "SB" = soybean, etc.
CROP_EXTENSION    <- cfg_get("crop_extension", "MZ")

# --- 2b. Optional: Run folder naming (decouple inputs vs runs) ---
# Keep weather/soil/gridpoint folder names tied to PROJECT_NAME/RESOLUTION/SOURCE,
# but allow the DSSAT run folder name (under dssat_runs/) to be anything you want.
RUN_TAG <- cfg_get("run_tag", "")            # e.g. "run1", "calibA"; set "" to keep default naming
RUN_NAME_STYLE <- cfg_get("run_name_style", "grid")  # "grid"     => <GRID_BASE_NAME>_<RUN_TAG>
                             #              e.g., dssat_spatial_demo_50km_run1
                             # "scenario" => <GRID_BASE_NAME>_<WEATHER>_<SOIL>_<RUN_TAG>
                             #              e.g., dssat_spatial_demo_50km_DAYMET_SSURGO_run1
RUN_NAME_OVERRIDE <- cfg_get("run_name_override", "")  # if non-empty, this exact name is used for the run folder


# --- 2a. Spatial domain: choose ONE of the three modes (A / B / C) ---
#
# MODE A (DEFAULT): generate a regular grid from a boundary polygon.
#   Set USE_EXISTING_POINT_SHAPEFILE <- FALSE and configure the boundary
#   settings in section 2b below.
#
# MODE B: supply your own point or polygon shapefile.
#   Set USE_EXISTING_POINT_SHAPEFILE <- TRUE and point
#   EXISTING_POINT_SHAPEFILE_PATH at your file.
#   The pipeline auto-converts polygons to centroids, re-projects to
#   WGS84, and normalises IDs — so any shapefile format works.
#   Examples:
#     "gridpoints/my_field_centroids.shp"     # farm/field polygons
#     "gridpoints/study_sites.shp"            # research station points
#     "gridpoints/my_state_cropland_5k.shp"   # CDL-derived cropland grid
#                                             # (built with the landcover helpers)
#
# MODE C (CDL/NLCD cropland only):
#   Run r_scripts/landcover_raster.R then r_scripts/landcover_raster_to_gridpoints.R
#   to build a cropland point shapefile, then use MODE B to feed it here.
#   See README → "Optional: run only on cropland" for the full walkthrough.
USE_EXISTING_POINT_SHAPEFILE  <- cfg_get("use_existing_point_shapefile", FALSE)   # TRUE = MODE B/C; FALSE = MODE A (demo default)
EXISTING_POINT_SHAPEFILE_PATH <- cfg_get("existing_point_shapefile_path",
                                         file.path(GRIDPOINTS_DIR, "my_points.shp"))  # MODE B/C only

# Optional persistent master lattice. When enabled, every target grid is an
# exact row/column subset of one fixed-origin master grid. FALSE preserves the
# legacy independent point placement; existing point files remain a third mode.
USE_MASTER_GRID <- isTRUE(as.logical(cfg_get("use_master_grid", FALSE)))
MASTER_GRID_SPACING_METERS <- as.integer(cfg_get("master_grid_spacing_meters", 1000))
MASTER_GRID_CRS <- as.character(cfg_get("master_grid_crs", "EPSG:6933"))
MASTER_GRID_ORIGIN_X <- as.numeric(cfg_get("master_grid_origin_x", 0))
MASTER_GRID_ORIGIN_Y <- as.numeric(cfg_get("master_grid_origin_y", 0))
MASTER_GRID_PHASE_ROW <- as.integer(cfg_get("master_grid_phase_row", 0))
MASTER_GRID_PHASE_COL <- as.integer(cfg_get("master_grid_phase_col", 0))
MASTER_GRID_PATH_CONFIG <- trimws(as.character(cfg_get("master_grid_path", "")))
REUSE_MASTER_GRID <- isTRUE(as.logical(cfg_get("reuse_master_grid", TRUE)))
GRID_BOUNDARY_SELECTION <- as.character(cfg_get("grid_boundary_selection","centre_inside"))
if(!GRID_BOUNDARY_SELECTION %in% c("centre_inside","cell_intersection")) stop("grid_boundary_selection must be centre_inside or cell_intersection")
MASTER_GRID_COVERAGE_SPACING <- cfg_get("master_grid_coverage_spacing_m",NULL)
if(is.null(MASTER_GRID_COVERAGE_SPACING)) MASTER_GRID_COVERAGE_SPACING <- GRID_SPACING_METERS
if(GRID_BOUNDARY_SELECTION == "cell_intersection") {
  if(USE_EXISTING_POINT_SHAPEFILE) stop("cell_intersection cannot generate cells from an existing arbitrary point shapefile")
  if(!is.finite(MASTER_GRID_COVERAGE_SPACING) || MASTER_GRID_COVERAGE_SPACING<GRID_SPACING_METERS) stop("master_grid_coverage_spacing_m must cover the target grid width")
}

if (USE_MASTER_GRID && USE_EXISTING_POINT_SHAPEFILE) {
  stop("use_master_grid and use_existing_point_shapefile are mutually exclusive; enable only one point-generation mode.",
       call. = FALSE)
}
if (USE_MASTER_GRID) {
  ratio <- GRID_SPACING_METERS / MASTER_GRID_SPACING_METERS
  if (is.na(MASTER_GRID_SPACING_METERS) || MASTER_GRID_SPACING_METERS <= 0 ||
      ratio < 1 || abs(ratio - round(ratio)) > 1e-9) {
    stop(sprintf(
      "grid_spacing_meters (%g) must be an integer multiple of master_grid_spacing_meters (%g).",
      GRID_SPACING_METERS, MASTER_GRID_SPACING_METERS
    ), call. = FALSE)
  }
}

# --- 2b. Boundary settings (MODE A only — ignored when USE_EXISTING_POINT_SHAPEFILE = TRUE) ---
# BOUNDARY_SHAPEFILE_NAME: path relative to shapefile/ folder.
#   Default uses the US Census TIGER/Line state boundaries (download instructions in README).
BOUNDARY_SHAPEFILE_NAME  <- cfg_get("boundary_shapefile_name", "tl_2024_us_state.shp")
# Set ENABLE_BOUNDARY_FILTER = TRUE to restrict the grid to one or more states/regions.
# BOUNDARY_FILTER_COLUMN: the attribute column to filter on (e.g., "NAME" for state name,
#                         "STUSPS" for two-letter abbreviation).
ENABLE_BOUNDARY_FILTER   <- cfg_get("enable_boundary_filter", TRUE)
BOUNDARY_FILTER_COLUMN   <- cfg_get("boundary_filter_column", "NAME")
# STATE_NAME_FILTER: one or more values to keep. Must match BOUNDARY_FILTER_COLUMN exactly.
# Demo: Montana at 50 km spacing yields ~60 grid points — fast for a first test.
STATE_NAME_FILTER        <- as.character(cfg_get("state_name_filter", c("Iowa")))

# --- 2d. Optional cropland mask ---
# If enabled, grid cells are filtered to cropland-bearing cells before soil,
# weather, and DSSAT execution. The shapefile carries short field names because
# ESRI Shapefile truncates names longer than 10 characters:
#   crop_frac = cropland fraction [0-1]
#   crop_pct  = cropland percent [0-100]
#   crop_ha   = cropland hectares in the grid cell
#   full_ha   = complete square grid-cell hectares
#   cell_ha   = grid-cell hectares inside the study boundary (when clipped)
USE_CROPLAND_MASK <- isTRUE(as.logical(cfg_get("use_cropland_mask", FALSE)))
CROPLAND_RASTER_FILE <- as.character(cfg_get("cropland_raster_file", ""))
CROPLAND_CLASSES <- as.integer(unlist(cfg_get("cropland_classes", c(82))))
CROPLAND_MIN_FRACTION <- as.numeric(cfg_get("cropland_min_fraction", 0))
CROPLAND_STRICT <- isTRUE(as.logical(cfg_get("cropland_strict", FALSE)))
REUSE_CROPLAND_GRID <- isTRUE(as.logical(cfg_get("reuse_cropland_grid", TRUE)))
CROPLAND_CLIP_TO_BOUNDARY <- isTRUE(as.logical(cfg_get("cropland_clip_to_boundary", TRUE)))
CROPLAND_RELOCATE_ANCHOR <- isTRUE(as.logical(cfg_get("cropland_relocate_anchor", FALSE)))
CROPLAND_NODATA <- tolower(trimws(as.character(cfg_get("cropland_nodata", "noncrop"))))
if (!CROPLAND_NODATA %in% c("noncrop", "exclude"))
  stop("cropland_nodata must be 'noncrop' or 'exclude'.", call. = FALSE)
CROPLAND_FILTER_BASIS <- tolower(trimws(as.character(cfg_get("cropland_filter_basis", "cell_fraction"))))
SAMPLING_STRATEGY <- cfg_get("sampling_strategy", NULL)
SAMPLING_STRATA <- cfg_get("sampling_strata", 5)
SAMPLING_CELL_CRS <- cfg_get("sampling_cell_crs", NULL)
if(is.null(SAMPLING_CELL_CRS)) SAMPLING_CELL_CRS <- MASTER_GRID_CRS
SAMPLING_MASK_YEAR <- cfg_get("sampling_mask_year", 2024)
if(!is.null(SAMPLING_STRATEGY)) {
  SAMPLING_STRATEGY <- cropmodelruntime::sampling_strategy(SAMPLING_STRATEGY)
  if(!USE_CROPLAND_MASK || CROPLAND_FILTER_BASIS!="cell_fraction")
    stop("Explicit sampling_strategy requires use_cropland_mask=true and cropland_filter_basis=cell_fraction")
  if(CROPLAND_RELOCATE_ANCHOR) stop("Choose sampling_strategy instead of cropland_relocate_anchor")
  if(!is.finite(SAMPLING_STRATA) || SAMPLING_STRATA!=as.integer(SAMPLING_STRATA) || SAMPLING_STRATA<1 || SAMPLING_STRATA>32)
    stop("sampling_strata must be an integer in 1..32")
  if(USE_MASTER_GRID && sf::st_crs(SAMPLING_CELL_CRS)!=sf::st_crs(MASTER_GRID_CRS))
    stop("sampling_cell_crs must match master_grid_crs for a master lattice")
}
if (!(CROPLAND_FILTER_BASIS %in% c("cell_fraction", "point"))) {
  stop("cropland_filter_basis must be 'cell_fraction' or 'point'.", call. = FALSE)
}

# --- 2c. Auto-Names & Naming Convention ---
if (GRID_SPACING_METERS < 1000) { 
  RESOLUTION_TAG <- paste0(GRID_SPACING_METERS, "m") 
} else { 
  RESOLUTION_TAG <- paste0(GRID_SPACING_METERS / 1000, "km") 
}

# 1. Base Grid Identity (Location + Resolution)
GRID_BASE_NAME <- paste0(PROJECT_NAME, "_", RESOLUTION_TAG)
BOUNDARY_FILTER_VALUE <- STATE_NAME_FILTER

# 2. Weather Settings
# WEATHER_SOURCE: "DAYMET" (North America, best for US), "NASA_POWER" (global),
#                 "GRIDMET" (US, high-res; requires extra packages)
WEATHER_SOURCE     <- cfg_get("weather_source", "DAYMET")
# Keep the date range short for a first test (longer ranges = more downloads).
WEATHER_START_YEAR <- cfg_get("weather_start_year", 1982) #note: nasa_power not suitable/available before 1984
WEATHER_END_YEAR   <- cfg_get("weather_end_year", 1983)
# NASA_POWER_CHIRPS only: CHIRPS rainfall resolution "p25" (~28km, default)
# or "p05" (~5.5km, much larger download).
CHIRPS_RESOLUTION  <- as.character(cfg_get("chirps_resolution", "p25"))
# NASA_POWER_CHIRPS_V3 only: CHIRPS v3 rainfall product/options.
# product: "rnl" = rain-gauge-adjusted final rainfall; "sat" = satellite-only.
# fetch_mode: monthly_netcdf is much smaller per request than yearly_netcdf.
CHIRPS_V3_PRODUCT    <- as.character(cfg_get("chirps_v3_product", "rnl"))
CHIRPS_V3_STREAM     <- as.character(cfg_get("chirps_v3_stream", "final"))
CHIRPS_V3_FETCH_MODE <- as.character(cfg_get("chirps_v3_fetch_mode", "monthly_netcdf"))
CHIRPS_V3_RESOLUTION <- as.character(cfg_get("chirps_v3_resolution", "p05"))
CHIRPS_V3_MONTHS_RAW <- cfg_get("chirps_v3_months", NULL)
CHIRPS_V3_MONTHS <- if (is.null(CHIRPS_V3_MONTHS_RAW) || length(CHIRPS_V3_MONTHS_RAW) == 0) {
  NULL
} else {
  .m <- suppressWarnings(as.integer(unlist(CHIRPS_V3_MONTHS_RAW, use.names = FALSE)))
  .m <- unique(.m[!is.na(.m)])
  if (length(.m) == 0) NULL else .m
}
CHIRPS_GEE_PROJECT  <- as.character(cfg_get("chirps_gee_project", ""))
CHIRPS_DOWNLOAD_TIMEOUT <- cfg_get("chirps_download_timeout", NULL)

# 3. Soil Settings
# SOIL_SOURCE: "SSURGO"          — US only, queries USDA SDA web service per point
#              "SOILGRIDS_10K"   — global, reads a pre-downloaded master .SOL file
#              "AGMIP"           — global AgMIP/Han DSSAT-ready 5 arc-min .SOL file
#              "SOILGRIDS_ONLINE"— global, queries SoilGrids REST API per point
#              "POLARIS"         — US 30 m, streams POLARIS GeoTIFF tiles per point
SOIL_SOURCE        <- cfg_get("soil_source", "SOILGRIDS_10K")
STATSGO            <- isTRUE(as.logical(cfg_get("statsgo", FALSE)))
STANDARDIZE_LAYERS <- isTRUE(as.logical(cfg_get("standardize_layers", FALSE)))
# EXTERNAL_SOIL_FILE: needed when SOIL_SOURCE is "SOILGRIDS_10K" or "AGMIP".
# Pre-formatted DSSAT-ready .SOL files at 5 arc-min / ~10 km (by country):
#   Harvard Dataverse: https://dataverse.harvard.edu/dataset.xhtml?persistentId=doi:10.7910/DVN/1PEEY0
# Based on: Han et al. (2019) Environ. Model. Softw. 119:70-83
#   https://doi.org/10.1016/j.envsoft.2019.05.012
# Download the country file you need, place it under SoilGrids/, and adjust the path below.
EXTERNAL_SOIL_FILE <- cfg_get("external_soil_file",
                              file.path(INPUT_ROOT_DIR, "SoilGrids", "US.SOL"))
# SOILGRIDS_ONLINE only: "REST" (JSON API, rate-limited) or "VRT" (GDAL virtual
# rasters via terra; batch-friendly, better coverage). Drives USE_REST_API.
SOILGRIDS_MODE     <- toupper(cfg_get("soilgrids_mode", "REST"))
# POLARIS only (CONUS 30 m): statistic layer to build the profile from. "p50"
# (median) is the deterministic drop-in; p5/p95 are reserved for a future soil-
# uncertainty ensemble. Optional polaris_cache_dir caches the GeoTIFF tiles.
POLARIS_STAT       <- cfg_get("polaris_stat", "p50")
POLARIS_CACHE_DIR  <- { .v <- cfg_get("polaris_cache_dir", ""); if (nzchar(.v)) .v else NULL }
# HWSD only: paths to the FAO HWSD v2.0 raster (SMU IDs) + SQLite database,
# downloaded once from FAO (blank = script defaults under HWSD/).
HWSD_RASTER_FILE   <- cfg_get("hwsd_raster_file",
                              file.path(INPUT_ROOT_DIR, "HWSD", "HWSD2.bil"))
HWSD_DB_FILE       <- cfg_get("hwsd_db_file",
                              file.path(INPUT_ROOT_DIR, "HWSD", "HWSD2.sqlite"))
# E-OBS only: folder of pre-downloaded E-OBS NetCDFs (tx/tn/rr/qq...). Set
# eobs_use_cds: true to fetch an area subset via the Copernicus CDS instead.
EOBS_NC_DIR        <- cfg_get("eobs_nc_dir",
                              file.path(INPUT_ROOT_DIR, "eobs_netcdf"))
EOBS_USE_CDS       <- isTRUE(as.logical(cfg_get("eobs_use_cds", FALSE)))
# Xavier (Brazil) / CMFD (China) only: folders of pre-downloaded NetCDFs.
XAVIER_NC_DIR      <- cfg_get("xavier_nc_dir", file.path(INPUT_ROOT_DIR, "xavier_netcdf"))
CMFD_NC_DIR        <- cfg_get("cmfd_nc_dir", file.path(INPUT_ROOT_DIR, "cmfd_netcdf"))
# Large local/cache-backed weather products.
CHELSA_NC_DIR      <- cfg_get("chelsa_nc_dir", file.path(INPUT_ROOT_DIR, "chelsa_w5e5_netcdf"))
AGMERRA_NC_DIR     <- cfg_get("agmerra_nc_dir", file.path(INPUT_ROOT_DIR, "agmerra_netcdf"))
AGCFSR_NC_DIR      <- cfg_get("agcfsr_nc_dir", file.path(INPUT_ROOT_DIR, "agcfsr_netcdf"))
SILO_NC_DIR        <- cfg_get("silo_nc_dir", file.path(INPUT_ROOT_DIR, "silo_netcdf"))
PRISM_CACHE_DIR    <- cfg_get("prism_cache_dir", file.path(INPUT_ROOT_DIR, "prism_cache"))
PRISM_BACKEND      <- cfg_get("prism_backend", "acis")
PRISM_SRAD_METHOD <- cfg_get("prism_srad_method", "bristow_campbell")
PRISM_POINT_CHUNK_SIZE <- as.integer(cfg_get("prism_point_chunk_size", 32))
EOBS_VERSION <- as.character(cfg_get("eobs_version", "30.0e"))
MSWX_NC_DIR        <- cfg_get("mswx_nc_dir", file.path(INPUT_ROOT_DIR, "mswx_netcdf"))
MSWEP_NC_DIR       <- cfg_get("mswep_nc_dir", file.path(INPUT_ROOT_DIR, "mswep_netcdf"))
CRUJRA_NC_DIR      <- cfg_get("crujra_nc_dir", file.path(INPUT_ROOT_DIR, "crujra_netcdf"))
TERRACLIMATE_NC_DIR <- cfg_get("terraclimate_nc_dir", file.path(INPUT_ROOT_DIR, "terraclimate_netcdf"))
# LUCAS (Europe) only: the downloaded ESDAC LUCAS topsoil table (CSV/XLSX).
LUCAS_CSV          <- cfg_get("lucas_csv", file.path(INPUT_ROOT_DIR, "LUCAS", "lucas_topsoil.csv"))
# Local/cache-backed soil products.
HIHYDROSOIL_RASTER_DIR <- cfg_get("hihydrosoil_raster_dir", file.path(INPUT_ROOT_DIR, "HiHydroSoil"))
SLGA_RASTER_DIR        <- cfg_get("slga_raster_dir", file.path(INPUT_ROOT_DIR, "SLGA"))
WISE30SEC_RASTER_DIR   <- cfg_get("wise30sec_raster_dir", file.path(INPUT_ROOT_DIR, "WISE30sec"))
WOSIS_PROFILE_CSV      <- cfg_get("wosis_profile_csv", file.path(INPUT_ROOT_DIR, "WoSIS", "wosis_processed_profiles.csv"))

# 4. Construct Dynamic Folder Names
# > Soil & Weather folders: Named by [Location]_[Resolution]_[Source]
 .boundary_config <- .CONFIG
.boundary_config$shapefile_dir <- SHAPEFILE_DIR
.boundary_config$boundary_shapefile_name <- BOUNDARY_SHAPEFILE_NAME
.BOUNDARY_GRID_KEY <- cropmodelruntime::grid_boundary_key(.boundary_config,CODE_ROOT_DIR)
.master_boundary_config <- .boundary_config
.master_boundary_config$grid_spacing_meters <- MASTER_GRID_SPACING_METERS
.master_boundary_config$master_grid_phase_row <- 0
.master_boundary_config$master_grid_phase_col <- 0
.master_boundary_config$master_grid_coverage_spacing_m <- MASTER_GRID_COVERAGE_SPACING
.MASTER_BOUNDARY_KEY <- cropmodelruntime::grid_boundary_key(.master_boundary_config,CODE_ROOT_DIR)
if(nzchar(.BOUNDARY_GRID_KEY)) GRID_BASE_NAME <- paste0(GRID_BASE_NAME,"_",.BOUNDARY_GRID_KEY)
.SAMPLING_GRID_KEY <- ""
if(!is.null(SAMPLING_STRATEGY)) {
  if(USE_EXISTING_POINT_SHAPEFILE) {
    .sampling_parts <- paste0("sampling_strategy=",SAMPLING_STRATEGY)
    for(.ext in c(".shp",".dbf",".prj",".cells.gpkg",".sampling.json")) {
      .path <- paste0(tools::file_path_sans_ext(EXISTING_POINT_SHAPEFILE_PATH),.ext)
      if(!file.exists(.path)) stop("Existing points must carry matching sampling_strategy and both sampling sidecars; missing ",.path)
      .sampling_parts <- c(.sampling_parts,paste0(.ext,"=",digest::digest(file=.path,algo="sha256",serialize=FALSE)))
    }
    .SAMPLING_GRID_KEY <- digest::digest(paste0(paste(.sampling_parts,collapse="\n"),"\n"),algo="sha256",serialize=FALSE)
  } else {
    .sampling_config <- .boundary_config
    .sampling_config$sampling_strategy <- SAMPLING_STRATEGY
    .sampling_config$sampling_strata <- SAMPLING_STRATA
    .sampling_config$sampling_cell_crs <- SAMPLING_CELL_CRS
    .sampling_config$sampling_mask_year <- SAMPLING_MASK_YEAR
    .sampling_config$cropland_raster_file <- resolve_config_path(CROPLAND_RASTER_FILE,CODE_ROOT_DIR)
    .SAMPLING_GRID_KEY <- cropmodelruntime::sampling_grid_identity(.sampling_config,CODE_ROOT_DIR)
  }
  GRID_BASE_NAME <- paste0(GRID_BASE_NAME,"_sg",substr(.SAMPLING_GRID_KEY,1,16))
}
.CACHE_IDENTITY <- gsub("[^A-Za-z0-9_-]", "_", trimws(as.character(cfg_get("cache_identity", ""))))
.CACHE_SUFFIX <- if (nzchar(.CACHE_IDENTITY)) paste0("_", substr(.CACHE_IDENTITY, 1L, 48L)) else ""
.sampling_key <- cropmodeldata::fallback_policy_key(list(input_fallback_resolution_fraction=cfg_get("input_fallback_resolution_fraction",0),input_fallback_resolution_m=cfg_get("input_fallback_resolution_m",GRID_SPACING_METERS),input_fallback_mode=cfg_get("input_fallback_mode","nearest_valid_land"),input_fallback_search_step_m=cfg_get("input_fallback_search_step_m",50),input_fallback_enabled=cfg_get("input_fallback_enabled",FALSE), input_fallback_land_mask=cfg_get("input_fallback_land_mask",""), input_fallback_land_values=cfg_get("input_fallback_land_values",list()), input_fallback_max_distance_m=cfg_get("input_fallback_max_distance_m",500), input_fallback_max_candidates=cfg_get("input_fallback_max_candidates",10000), input_fallback_within_cell=cfg_get("input_fallback_within_cell",TRUE), input_fallback_cell_crs=cfg_get("input_fallback_cell_crs","EPSG:5070")))
if(nzchar(.sampling_key) && !endsWith(.CACHE_IDENTITY,.sampling_key)) .CACHE_SUFFIX <- paste0(.CACHE_SUFFIX,"_",.sampling_key)
SOIL_BASENAME <- paste0(GRID_BASE_NAME, "_", SOIL_SOURCE, .CACHE_SUFFIX)
WEATHER_DIR_NAME <- paste0(GRID_BASE_NAME, "_", WEATHER_SOURCE, .CACHE_SUFFIX)

# > Scenario ID (used for tracing back to input folders)
SCENARIO_ID <- paste0(GRID_BASE_NAME, "_", WEATHER_SOURCE, "_", SOIL_SOURCE)

# > DSSAT Run Folder: configurable name under dssat_runs/
#   Default (if RUN_TAG and RUN_NAME_OVERRIDE are empty): <SCENARIO_ID>
#   If RUN_TAG set: name becomes either <GRID_BASE_NAME>_<RUN_TAG> or <SCENARIO_ID>_<RUN_TAG> depending on RUN_NAME_STYLE
DEFAULT_RUN_NAME <- SCENARIO_ID

if (nzchar(RUN_NAME_OVERRIDE)) {
  DSSAT_RUN_NAME <- RUN_NAME_OVERRIDE
} else if (nzchar(RUN_TAG)) {
  if (RUN_NAME_STYLE == "scenario") {
    DSSAT_RUN_NAME <- paste0(SCENARIO_ID, "_", RUN_TAG)
  } else {
    DSSAT_RUN_NAME <- paste0(GRID_BASE_NAME, "_", RUN_TAG)
  }
} else {
  DSSAT_RUN_NAME <- DEFAULT_RUN_NAME
}

# Make sure the folder name is filesystem-friendly
DSSAT_RUN_NAME <- gsub("[^A-Za-z0-9_\\-]", "_", DSSAT_RUN_NAME)

# --- Paths (Dynamic) ---
GRIDPOINTS_SUBDIR <- "gridpoints"
CENTRAL_SOIL_DIR <- SOIL_ROOT_DIR
CENTRAL_WEATHER_DIR <- WEATHER_ROOT_DIR
RESULTS_SUBDIR <- "results"
# Downloaded source-data caches (reanalysis grids, station pulls) live under the
# INPUT/engine root, NOT the per-study OUTPUT root. The raw grids are independent
# of which study consumes them, so keeping them with the engine lets every output
# project reuse one cache instead of re-downloading (e.g. GridMET 1984-2025) per
# study. These dirs are gitignored — they hold large generated downloads.
PROVIDER_CACHE_ROOT <- resolve_config_path(cfg_get("provider_cache_root", ""), INPUT_ROOT_DIR)
if (!nzchar(PROVIDER_CACHE_ROOT)) PROVIDER_CACHE_ROOT <- INPUT_ROOT_DIR
SOILGRIDS_CACHE_DIR <- resolve_config_path(Sys.getenv("SOILGRIDS_CACHE_DIR", unset=cfg_get("soilgrids_cache_dir", "")), PROVIDER_CACHE_ROOT)
SOILGRIDS_CACHE_DOWNLOAD <- as.logical(cfg_get("soilgrids_cache_download", FALSE))
SOILGRIDS_CACHE_SCOPE <- tolower(cfg_get("soilgrids_cache_scope", "region"))
SOILGRIDS_CACHE_BBOX <- cfg_get("soilgrids_cache_bbox", list())
SOILGRIDS_CACHE_BUFFER_DEGREES <- as.numeric(cfg_get("soilgrids_cache_buffer_degrees", 0.02))
if (nzchar(SOILGRIDS_CACHE_DIR)) Sys.setenv(SOILGRIDS_CACHE_DIR=SOILGRIDS_CACHE_DIR)
GRIDMET_CACHE_DIR <- file.path(PROVIDER_CACHE_ROOT, "gridmet_netcdf_cache")
CHIRPS_CACHE_DIR <- file.path(PROVIDER_CACHE_ROOT, "chirps_netcdf_cache")
CHIRPS_V3_CACHE_DIR <- file.path(PROVIDER_CACHE_ROOT, "chirps_v3_netcdf_cache")
AGERA5_CACHE_DIR <- file.path(PROVIDER_CACHE_ROOT, "agera5_netcdf_cache")
AGERA5_MAX_CONCURRENT_REQUESTS <- as.integer(cfg_get("agera5_max_concurrent_requests", 4))
if (is.na(AGERA5_MAX_CONCURRENT_REQUESTS) || AGERA5_MAX_CONCURRENT_REQUESTS < 1L) {
  stop("agera5_max_concurrent_requests must be at least 1.")
}
AGERA5_BACKEND <- tolower(as.character(cfg_get("agera5_backend", "timeseries")))
if (!AGERA5_BACKEND %in% c("gridded", "timeseries")) {
  stop("agera5_backend must be 'gridded' or 'timeseries'.")
}
AGERA5_DATA_FORMAT <- tolower(as.character(cfg_get("agera5_data_format", "csv")))
AGERA5_TIMESERIES_CHUNK_DEGREES <- as.numeric(cfg_get("agera5_timeseries_chunk_degrees", 0.1))
if (!is.finite(AGERA5_TIMESERIES_CHUNK_DEGREES) || AGERA5_TIMESERIES_CHUNK_DEGREES <= 0) {
  stop("agera5_timeseries_chunk_degrees must be a positive number.")
}
DWD_CACHE_DIR    <- file.path(PROVIDER_CACHE_ROOT, "dwd_station_cache")
EOBS_CACHE_DIR   <- file.path(PROVIDER_CACHE_ROOT, "eobs_cds_cache")

# Input Paths
GRIDPOINTS_OUTPUT_DIR <- GRIDPOINTS_DIR
ALL_LAND_POINT_SHAPEFILE_NAME <- paste0(GRID_BASE_NAME, ".shp")
CROPLAND_GRID_TAG <- ""
if (USE_CROPLAND_MASK) {
  class_tag <- paste(CROPLAND_CLASSES, collapse = "-")
  min_tag <- gsub("\\.", "p", format(CROPLAND_MIN_FRACTION, trim = TRUE, scientific = FALSE))
  CROPLAND_GRID_TAG <- gsub(
    "[^A-Za-z0-9_\\-]", "_",
    paste0("_cropland_", class_tag, "_min", min_tag,
           "_basis", CROPLAND_FILTER_BASIS,
           "_clip", as.integer(CROPLAND_CLIP_TO_BOUNDARY),
           "_move", as.integer(CROPLAND_RELOCATE_ANCHOR))
  )
}
POINT_SHAPEFILE_NAME <- paste0(GRID_BASE_NAME, CROPLAND_GRID_TAG, ".shp")
ALL_LAND_POINT_SHAPEFILE_PATH <- file.path(GRIDPOINTS_OUTPUT_DIR, ALL_LAND_POINT_SHAPEFILE_NAME)
POINT_SHAPEFILE_PATH <- file.path(GRIDPOINTS_OUTPUT_DIR, POINT_SHAPEFILE_NAME)
MASTER_RESOLUTION_TAG <- if (MASTER_GRID_SPACING_METERS < 1000) {
  paste0(MASTER_GRID_SPACING_METERS, "m")
} else {
  paste0(format(MASTER_GRID_SPACING_METERS / 1000, trim = TRUE, scientific = FALSE), "km")
}
MASTER_PROJECT_TAG <- gsub("[^A-Za-z0-9_\\-]", "_", trimws(PROJECT_NAME))
MASTER_GRID_PATH <- if (nzchar(MASTER_GRID_PATH_CONFIG)) {
  resolve_config_path(MASTER_GRID_PATH_CONFIG, OUTPUT_ROOT_DIR)
} else {
  file.path(GRIDPOINTS_OUTPUT_DIR,
            paste0(MASTER_PROJECT_TAG, "_master_", MASTER_RESOLUTION_TAG, if(nzchar(.BOUNDARY_GRID_KEY)) paste0("_",.BOUNDARY_GRID_KEY) else "", ".gpkg"))
}

# Run & Output Paths
DSSAT_RUN_DIR <- file.path(RUNS_ROOT_DIR, DSSAT_RUN_NAME)
FINAL_OUTPUT_DIR <- RESULTS_ROOT_DIR
FINAL_RESULTS_PATH <- file.path(FINAL_OUTPUT_DIR, paste0(DSSAT_RUN_NAME, "_results.csv"))
FINAL_PLOT_PATH <- file.path(FINAL_OUTPUT_DIR, paste0(DSSAT_RUN_NAME, "_yield_map.png"))
FAILED_RUN_ARCHIVE_PATH <- file.path(
  FINAL_OUTPUT_DIR, paste0(DSSAT_RUN_NAME, "_failed_run_folders.zip")
)

POINT_ID_COLUMN <- "ID"
LAT_COLUMN <- "LAT"
LONG_COLUMN <- "LONG"

# --- 4a. Weather Extension Settings ---
EXTEND_WEATHER_DATA <- isTRUE(as.logical(cfg_get("extend_weather_data", FALSE)))     # Set to FALSE to disable filling partial years
WEATHER_REFERENCE_YEAR <- as.integer(cfg_get("weather_reference_year", 2025))  # The historic year used to clone data for filling gaps
REPAIR_WEATHER_MISSING_VALUES <- isTRUE(as.logical(cfg_get("repair_weather_missing_values", FALSE)))
REPAIR_WEATHER_DATE_GAPS <- isTRUE(as.logical(cfg_get("repair_weather_date_gaps", FALSE)))
REPAIR_WEATHER_TEMPERATURE_INVERSIONS <- isTRUE(as.logical(cfg_get("repair_weather_temperature_inversions", FALSE)))
REPAIR_SOIL_PROFILES <- isTRUE(as.logical(cfg_get("repair_soil_profiles", FALSE)))
SOIL_REPAIR_POLICY <- list(
  truncate_bedrock = isTRUE(as.logical(cfg_get("soil_repair_truncate_bedrock", TRUE))),
  normalize_texture = isTRUE(as.logical(cfg_get("soil_repair_normalize_texture", TRUE))),
  saturation_gap = isTRUE(as.logical(cfg_get("soil_repair_saturation_gap", TRUE))),
  bulk_density_floor = isTRUE(as.logical(cfg_get("soil_repair_bulk_density_floor", TRUE))),
  site_spacing = isTRUE(as.logical(cfg_get("soil_repair_site_spacing", TRUE))),
  compact_slmh = isTRUE(as.logical(cfg_get("soil_repair_compact_slmh", TRUE))),
  pore_space = isTRUE(as.logical(cfg_get("soil_repair_pore_space", TRUE)))
)
WEATHER_REPAIR_INVERSION_METHOD <- as.character(cfg_get("weather_repair_inversion_method", "neighbor"))
WEATHER_REPAIR_MAX_INVERSION_C <- as.numeric(cfg_get("weather_repair_max_inversion_c", 2.0))
AGERA5_CACHE_ONLY <- isTRUE(as.logical(cfg_get("agera5_cache_only", FALSE)))
REEVALUATE_UNRESOLVABLE_WEATHER <- isTRUE(as.logical(cfg_get("reevaluate_unresolvable_weather", FALSE)))
AUDIT_WEATHER_QUALITY <- isTRUE(as.logical(cfg_get("audit_weather_quality", FALSE)))
WEATHER_REPAIR_MAX_GAP_DAYS <- as.integer(cfg_get("weather_repair_max_gap_days", 3))
WEATHER_REPAIR_WINDOW_DAYS <- as.integer(cfg_get("weather_repair_window_days", 2))
WEATHER_QUALITY_FLATLINE_DAYS <- as.integer(cfg_get("weather_quality_flatline_days", 10))
WEATHER_REPAIR_VARIABLES <- as.character(unlist(cfg_get(
  "weather_repair_variables",
  c("SRAD", "TMAX", "TMIN", "RAIN", "TDEW", "RH2M", "WIND")
), use.names = FALSE))

# Soil/weather placeholders in the *FIELDS data row of the FileX template:
#   SID00000 -> per-point soil ID   (preferred; 8-char, ID_SOIL column only)
#   WID00000 -> per-point weather/WSTA ID (preferred; 8-char, WSTA column only)
# Legacy templates may instead use SOIL_ID / ID_SOIL for soil and 00000000 for
# WSTA; both engines still handle those as a fallback (see HANDLE EXPERIMENT FILE).
TEMPLATE_SOIL_ID_PLACEHOLDER <- as.character(cfg_get("template_soil_id_placeholder", "SOIL_ID"))
INITIAL_SOIL_WATER <- tolower(trimws(as.character(cfg_get("initial_soil_water", "template"))))
INITIAL_SOIL_WATER_FRACTION <- as.numeric(unlist(cfg_get("initial_soil_water_fraction", 1.0)))
if (!INITIAL_SOIL_WATER %in% c("template", "soil_fraction"))
  stop("initial_soil_water must be 'template' or 'soil_fraction'.", call. = FALSE)

# --- 5. DSSAT Settings ---
CONFIGURED_DSSAT_EXE <- resolve_config_path(cfg_get("dssat_exe_path", ""), CODE_ROOT_DIR)
DSSAT_EXE_PATH <- if (nzchar(CONFIGURED_DSSAT_EXE)) CONFIGURED_DSSAT_EXE else file.path(DSSAT_BASE, DSSAT_EXE_NAME)
DSSAT_EXE_PATH <- Sys.getenv("DSSAT_EXE", unset = DSSAT_EXE_PATH)
TEMPLATE_DIR <- resolve_config_path(Sys.getenv("DSSAT_TEMPLATE_DIR", unset =
  cfg_get("template_dir", system.file("templates", package = "cropmodelruntime"))), CODE_ROOT_DIR)
TEMPLATE_FILE_NAME <- cfg_get("template_file_name", "UFGA8201.MZX")  # DEMO PLACEHOLDER — replace with your own experiment file
                                       # UFGA8201.MZX is a maize file bundled with DSSAT for testing only.
                                       # Any valid DSSAT experiment file works (.MZX, .WHX, .SBX, etc.)
                                       # Match the extension to your CROP_EXTENSION setting above.
TEMPLATE_FILE_PATH <- file.path(TEMPLATE_DIR, TEMPLATE_FILE_NAME)

# --- 6. Run Mode ---
RUN_MODE <- cfg_get("run_mode", "experiment") #experiment or sequence
TREATMENT_START <- as.integer(cfg_get("treatment_start", 1))
TREATMENT_END <- as.integer(cfg_get("treatment_end", 4))
legacy_treatments_key <- cfg_get("treatments", NULL)
if (!is.null(legacy_treatments_key)) {
  stop("Config key 'treatments' is ambiguous in the gridded engine. ",
       "Use treatment_start/treatment_end for a contiguous range, or ",
       "treatment_list for explicit non-contiguous treatment IDs.",
       call. = FALSE)
}
TREATMENT_LIST <- cfg_get("treatment_list", NULL)
if (!is.null(TREATMENT_LIST)) {
  TREATMENT_LIST <- suppressWarnings(as.integer(unlist(TREATMENT_LIST, use.names = FALSE)))
  TREATMENT_LIST <- unique(TREATMENT_LIST[!is.na(TREATMENT_LIST)])
}
if (is.null(TREATMENT_LIST)) TREATMENT_LIST <- integer(0)
if (is.na(TREATMENT_START) || is.na(TREATMENT_END)) {
  stop("treatment_start and treatment_end must be valid integers.", call. = FALSE)
}
if (TREATMENT_END < TREATMENT_START) {
  stop(sprintf("treatment_end (%d) must be >= treatment_start (%d).",
               TREATMENT_END, TREATMENT_START), call. = FALSE)
}
if (length(TREATMENT_LIST) && any(TREATMENT_LIST < 1L)) {
  stop("treatment_list must contain positive integer treatment IDs.", call. = FALSE)
}
TREATMENT_RUN_LABEL <- if (length(TREATMENT_LIST)) {
  paste(TREATMENT_LIST, collapse = ",")
} else {
  sprintf("%d-%d", TREATMENT_START, TREATMENT_END)
}
SEQUENCE_START <- cfg_get("sequence_start", 1)
SEQUENCE_END <- cfg_get("sequence_end", 1)

# --- 6b. HPC Settings ---
# Set to TRUE to zip the run folder and delete the original (for cloud upload)
ZIP_FOR_HPC <- isTRUE(as.logical(cfg_get("zip_for_hpc", FALSE)))

# --- 7. Switches ---
RUN_STEP_1_SOILS <- isTRUE(as.logical(cfg_get("run_step_1_soils", TRUE))) # Set to FALSE to only use already downloaded soil files
RUN_STEP_2_WEATHER <- isTRUE(as.logical(cfg_get("run_step_2_weather", TRUE)))  # Set to FALSE to only use already downloaded weather files
CHECK_PROVENANCE <- isTRUE(as.logical(cfg_get("check_provenance", TRUE)))
DOWNLOAD_ONLY <- isTRUE(as.logical(cfg_get("download_only", FALSE))) # Stop after input processing; never create DSSAT run folders
RUN_DSSAT_EXECUTION <- isTRUE(as.logical(cfg_get("run_dssat_execution", TRUE))) # Set to FALSE for HPC preparation
CLEANUP_RUN_FOLDERS <- isTRUE(as.logical(cfg_get("cleanup_run_folders", FALSE))) # Set to TRUE to delete all simulation folders after run
ARCHIVE_FAILED_RUN_FOLDERS <- isTRUE(as.logical(cfg_get("archive_failed_run_folders", FALSE)))
RESUME_DSSAT_RUNS <- isTRUE(as.logical(cfg_get("resume_dssat_runs", FALSE))) # Set to TRUE to skip creation of new folders

archive_failed_run_folders <- function(failed_ids) {
  failed_ids <- unique(as.character(failed_ids))
  dir.create(FINAL_OUTPUT_DIR, showWarnings = FALSE, recursive = TRUE)

  if (!length(failed_ids)) {
    if (file.exists(FAILED_RUN_ARCHIVE_PATH)) {
      unlink(FAILED_RUN_ARCHIVE_PATH, force = TRUE)
      message("Removed stale failed-run archive: ", FAILED_RUN_ARCHIVE_PATH)
    }
    return(TRUE)
  }

  available_ids <- failed_ids[dir.exists(file.path(DSSAT_RUN_DIR, failed_ids))]
  if (!length(available_ids)) {
    warning(paste(
      "Failed-run archiving was requested, but none of the failed point",
      "folders exist; no ZIP was written."
    ))
    return(FALSE)
  }

  tmp_path <- paste0(FAILED_RUN_ARCHIVE_PATH, ".tmp.zip")
  manifest_path <- file.path(DSSAT_RUN_DIR, "FAILED_IDS.txt")
  old_wd <- getwd()
  on.exit({
    setwd(old_wd)
    if (file.exists(manifest_path)) unlink(manifest_path, force = TRUE)
    if (file.exists(tmp_path)) unlink(tmp_path, force = TRUE)
  }, add = TRUE)

  tryCatch({
    if (file.exists(tmp_path)) unlink(tmp_path, force = TRUE)
    writeLines(failed_ids, manifest_path, useBytes = TRUE)
    setwd(DSSAT_RUN_DIR)
    utils::zip(
      zipfile = tmp_path,
      files = c("FAILED_IDS.txt", available_ids),
      flags = "-r9X"
    )
    setwd(old_wd)
    if (!file.exists(tmp_path) || is.na(file.info(tmp_path)$size) || file.info(tmp_path)$size <= 0) {
      stop("ZIP command did not create a non-empty archive")
    }
    if (file.exists(FAILED_RUN_ARCHIVE_PATH)) unlink(FAILED_RUN_ARCHIVE_PATH, force = TRUE)
    if (!file.rename(tmp_path, FAILED_RUN_ARCHIVE_PATH)) {
      stop("could not move the completed ZIP into the results folder")
    }
    message(sprintf("Archived %d failed run folder(s) -> %s",
                    length(available_ids), FAILED_RUN_ARCHIVE_PATH))
    missing_count <- length(failed_ids) - length(available_ids)
    if (missing_count > 0) {
      warning(sprintf("%d failed point folder(s) were absent and could not be included in the ZIP.",
                      missing_count))
    }
    TRUE
  }, error = function(e) {
    warning(sprintf(
      "Could not archive failed run folders: %s. Failed folders will be preserved uncompressed.",
      conditionMessage(e)
    ))
    FALSE
  })
}

# Validation and retry controls
CHECK_WEATHER_DOWNLOADS <- isTRUE(as.logical(cfg_get("check_weather_downloads", FALSE)))
WEATHER_DOWNLOAD_RETRIES <- as.integer(cfg_get("weather_download_retries", 3))
CHECK_SOIL_DOWNLOADS <- isTRUE(as.logical(cfg_get("check_soil_downloads", FALSE)))
SOIL_DOWNLOAD_RETRIES <- as.integer(cfg_get("soil_download_retries", 3))


# Performance: when DSSATPRO.V48 sits next to the executable, DSSAT resolves
# genotype/SDA/CO2 files from the install dir, so they need not be copied into
# every run folder (big metadata saving at scale). Copy them only when shipping
# folders elsewhere (ZIP_FOR_HPC), when forced, or when no DSSATPRO is present.
BUNDLE_GENOTYPE_FILES <- isTRUE(as.logical(cfg_get("bundle_genotype_files", FALSE)))
COPY_SUPPORT_FILES <- BUNDLE_GENOTYPE_FILES || ZIP_FOR_HPC ||
  !file.exists(file.path(dirname(DSSAT_EXE_PATH), "DSSATPRO.V48"))

is_custom_or_missing <- function(fname, template_dir, dssat_dir) {
  ext <- toupper(tools::file_ext(fname))
  stock_folder <- if (ext %in% c("CUL", "ECO", "SPE")) "Genotype" else "StandardData"
  stock_path <- file.path(dssat_dir, stock_folder, fname)
  if (!file.exists(stock_path)) {
    return(TRUE)
  }
  local_path <- file.path(template_dir, fname)
  if (!file.exists(local_path)) {
    return(FALSE)
  }
  if (file.info(local_path)$size != file.info(stock_path)$size) {
    return(TRUE)
  }
  
  # Compare MD5
  get_hash <- function(p) {
    tryCatch({
      as.character(tools::md5sum(p))
    }, error = function(e) "")
  }
  
  if (get_hash(local_path) != get_hash(stock_path)) {
    return(TRUE)
  }
  return(FALSE)
}

# Precompute support files to copy
all_templates <- list.files(TEMPLATE_DIR, pattern = "\\.(WDA|SDA|CUL|ECO|SPE|CDE|CO2)$", full.names = FALSE, ignore.case = TRUE)
if (COPY_SUPPORT_FILES) {
  SUPPORT_FILES <- all_templates
  message("Genotype files resolution: BUNDLE_GENOTYPE_FILES/ZIP_FOR_HPC or no DSSATPRO.V48 (copying all support files).")
} else {
  SUPPORT_FILES <- character()
  for (f in all_templates) {
    if (is_custom_or_missing(f, TEMPLATE_DIR, DSSAT_BASE)) {
      SUPPORT_FILES <- c(SUPPORT_FILES, f)
    }
  }
  message(sprintf("Genotype files resolved via DSSATPRO.V48. Copying %d custom/missing support file(s) per point.", length(SUPPORT_FILES)))
}

# --- 8. Parallel ---
# Core counts are read from config.yml (soil_cores / weather_cores / dssat_cores).
# "auto" (the default) = all logical CPUs minus 1, which is appropriate for most
# workloads. Set an explicit integer in config.yml to tune per stage:
#   - soil/weather steps are API/IO-bound  → can benefit from MORE than n_physical_cores
#   - DSSAT step is CPU+disk-bound          → stay at or below n_physical_cores
# makeCluster/parLapply (PSOCK, not fork) is used throughout the main pipeline,
# so all core counts work correctly on Windows, Linux, and macOS.
resolve_cores <- function(key, default_n) {
  v <- cfg_get(key, "auto")
  if (identical(v, "auto") || is.null(v) || !nzchar(as.character(v)))
    return(max(1L, default_n))
  max(1L, as.integer(v))
}
default_cores <- max(1L, parallel::detectCores(logical = TRUE) - 1L)
SOIL_CORES    <- resolve_cores("soil_cores",    default_cores)
WEATHER_CORES <- resolve_cores("weather_cores", default_cores)
DSSAT_CORES   <- resolve_cores("dssat_cores",   default_cores)
message(sprintf("Parallelism: soil=%d  weather=%d  dssat=%d core(s)",
                SOIL_CORES, WEATHER_CORES, DSSAT_CORES))


#-----------------------------------------------------------------------
# SECTION 1: LOAD LIBRARIES & HELPERS
#-----------------------------------------------------------------------
message("Loading libraries...")

# Every CRAN package the pipeline attaches when it sources its helper modules.
# All helper modules are sourced at startup (some share helper functions), so
# the FULL set must be present for `source()` to succeed — that is why we check
# them all up front rather than only the selected weather/soil source's deps.
packages_needed <- c(
  # --- core pipeline ---
  "sf", "lubridate", "foreach", "doParallel", "parallel", "DSSAT", "stringr",
  "dplyr", "ggplot2", "tibble", "R.utils", "processx", "pbapply", "tools",
  "rstudioapi", "zoo",
  # --- weather / soil helper modules (attached at source time) ---
  "nasapower", "daymetr", "terra", "ncdf4", "httr", "jsonlite", "tidyr",
  "readr", "soilDB", "cropmodeldata", "cropmodelruntime"
)
# Source-specific packages that are loaded LAZILY inside their module (so
# sourcing the file never needs them) — require them only when that source is
# actually selected, so e.g. a Daymet user is never asked to install RSQLite.
if (WEATHER_SOURCE == "AGERA5" || (WEATHER_SOURCE == "EOBS" && EOBS_USE_CDS)) {
  packages_needed <- c(packages_needed, "ecmwfr")
}
if (SOIL_SOURCE == "HWSD")      packages_needed <- c(packages_needed, "DBI", "RSQLite")

# Packages installed from GitHub rather than CRAN (name -> repo). None are
# currently required beyond the shared DSSAT helper packages — the GRIDMET
# module downloads netCDF directly via httr + terra, so no climateR dependency.
# Add entries here only if a helper module genuinely `library()`s another
# GitHub-only package.
github_pkgs <- list()

# ---------------------------------------------------------------------------
# ensure_packages(): install any missing packages (prompting first in an
# interactive session, auto-installing in batch/Rscript), then attach them all.
# This makes "Source" in RStudio self-bootstrapping instead of erroring on the
# first missing dependency.
#
# Windows/macOS gotcha this handles: install.packages() defaults to
# pkgType = "both", so for packages whose CRAN *source* is newer than the
# *binary* (sf, terra, soilDB, ...) it tries to COMPILE from source — which
# needs Rtools + system GDAL/GEOS/PROJ and typically fails. We therefore force
# type = "binary" on Windows/macOS (with a source fallback), and route installs
# through renv::install() when an renv project is active so they land in the
# project library rather than fighting the renv shim.
# ---------------------------------------------------------------------------

# Make sure a real CRAN mirror is set (a bare "@CRAN@" makes installs prompt /
# fail in non-interactive Rscript sessions).
.repos <- getOption("repos")
if (is.null(.repos) || is.na(.repos["CRAN"]) || .repos["CRAN"] == "@CRAN@") {
  options(repos = c(CRAN = "https://cloud.r-project.org"))
}

# Prefer CRAN binaries on Windows/macOS; Linux CRAN has no binaries (use source).
.is_binary_platform <- .Platform$OS.type == "windows" ||
                       Sys.info()[["sysname"]] == "Darwin"
.install_type <- if (.is_binary_platform) "binary" else "source"
# renv sets RENV_PROJECT when a project is active; route installs through it.
.renv_active <- nzchar(Sys.getenv("RENV_PROJECT")) &&
                requireNamespace("renv", quietly = TRUE)

# Install a single package (CRAN name or, if github_repo given, a GitHub repo),
# preferring binaries and falling back to source if the binary path fails.
.install_one <- function(pkg, github_repo = NULL) {
  stop("Runtime package installation is disabled. Restore renv.lock before running.",
       call. = FALSE)
}

ensure_packages <- function(pkgs, github = list()) {
  pkgs    <- unique(pkgs)
  missing <- pkgs[!vapply(pkgs, requireNamespace, logical(1), quietly = TRUE)]

  if (length(missing) > 0) {
    message("\nThe following required R package(s) are not installed:\n  ",
            paste(missing, collapse = ", "), "\n")
    stop("Install the missing third-party packages and use workflows/scripts/install_local.R. ",
         "Runtime installation is disabled because it is not reproducible.", call. = FALSE)
  }

  # Attach everything; collect (don't stop on) any that still won't load.
  failed <- pkgs[!vapply(pkgs, function(p)
    suppressWarnings(suppressMessages(
      require(p, character.only = TRUE, quietly = TRUE))), logical(1))]
  if (length(failed) > 0)
    stop("These package(s) could not be installed/loaded automatically:\n  ",
         paste(failed, collapse = ", "),
         sprintf("\nTry installing them manually as binaries, e.g.:\n  %s",
                 if (.renv_active)
                   sprintf("renv::install(c(%s), type = \"binary\")",
                           paste(sprintf('"%s"', failed), collapse = ", "))
                 else
                   sprintf("install.packages(c(%s), type = \"binary\")",
                           paste(sprintf('"%s"', failed), collapse = ", "))),
         "\nthen re-run.", call. = FALSE)
}

ensure_packages(packages_needed, github = github_pkgs)

options(DSSAT.CSM = DSSAT_EXE_PATH)
sf_use_s2(FALSE)

if (WEATHER_SOURCE == "GRIDMET") {
  dir.create(GRIDMET_CACHE_DIR, recursive = TRUE, showWarnings = FALSE)
}

# --- Load Helper Scripts (Robust Search) ---
possible_script_dirs <- c(
  R_SCRIPTS_DIR,
  tryCatch(dirname(rstudioapi::getSourceEditorContext()$path), error = function(e) NA),
  getwd(),
  MAIN_PROJECT_DIR
)

# Weather/soil helpers now come from the cropmodeldata package (loaded below); only
# the landcover helpers remain in r_scripts/, so detect the dir via one of those.
SCRIPT_DIR <- NA
for (dir in possible_script_dirs) {
  if (!is.na(dir) && dir != "" && file.exists(file.path(dir, "landcover_raster.R"))) {
    SCRIPT_DIR <- dir
    break
  }
}

if (is.na(SCRIPT_DIR)) {
  stop("Landcover helper scripts (landcover_raster.R, etc.) not found. Expected them under <repo_root>/r_scripts/. Please check your folder layout and paths.")
}
message(sprintf("Using landcover helper scripts from: %s", SCRIPT_DIR))

library(cropmodeldata)  # [cropmodeldata] shared weather/soil sources
library(cropmodelruntime) # [cropmodelruntime] shared gridded run engine
if (!all(c("soil_file_issue", "soil_file_warning", "dssat_path_issue", "dssat_settings") %in%
         getNamespaceExports("cropmodeldata")) ||
    !"dssat_root" %in% names(formals(cropmodelruntime::run_simulation))) {
  stop("This driver requires the updated cropmodeldata and cropmodelruntime packages. ",
       "Install the corrected local checkout and restart R before running; preserve existing caches.",
       call. = FALSE)
}
if (!"resolve_input_cache_name" %in% getNamespaceExports("cropmodeldata")) {
  stop("This driver requires location-specific input caches in the updated cropmodeldata package. ",
       "Install the corrected local checkout and restart R before running; preserve existing caches.",
       call. = FALSE)
}
# Say this before hours of downloads; DSSAT's own message does not name the path.
.path_issue <- if (DOWNLOAD_ONLY || ZIP_FOR_HPC) NULL else dssat_path_issue(DSSAT_EXE_PATH)
if (!is.null(.path_issue)) message("WARNING: ", .path_issue)

ensure_cropmodeldata_chirps_v3 <- function() {
  if (!identical(WEATHER_SOURCE, "NASA_POWER_CHIRPS_V3")) {
    return(invisible(TRUE))
  }

  ns <- asNamespace("cropmodeldata")
  has_namespace_v3 <- exists("process_weather_nasapower_chirps_v3", ns, inherits = FALSE) &&
    exists(".extract_coords", ns, inherits = FALSE) &&
    exists(".normalize_weather_missing_values", ns, inherits = FALSE)
  if (has_namespace_v3) {
    process_weather_nasapower_chirps_v3 <<-
      get("process_weather_nasapower_chirps_v3", envir = ns)
    return(invisible(TRUE))
  }

  if (!exists("process_weather_nasapower_chirps_v3", mode = "function")) {
    stop("process_weather_nasapower_chirps_v3 is not available. ",
         "Reinstall/update the cropmodeldata R package from the local checkout ",
         "using workflows/scripts/install_local.R.",
         call. = FALSE)
  }
  invisible(TRUE)
}
ensure_cropmodeldata_chirps_v3()

# Soil sources that write one Saxton-&-Rawls .SOL per grid point named by point
# ID (so SOIL_ID == point ID and the per-point combine logic applies).
PER_POINT_SOIL <- c("SSURGO", "GNATSGO", "ISDASOIL", "LUCAS", "SSURGO_ALDERMAN")
# Soil sources needing no pre-downloaded external file (queried online).
KEYLESS_ONLINE_SOIL <- c("SSURGO", "GNATSGO", "ISDASOIL", "SOILGRIDS_ONLINE", "POLARIS", "SSURGO_ALDERMAN")
# [cropmodeldata] source(file.path(SCRIPT_DIR, "weather_daymet.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "weather_nasapower.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "weather_gridmet.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "weather_openmeteo.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "weather_nasapower_chirps.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "weather_agera5.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "soil_ssurgo.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "soil_soilgrids.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "soil_soilgrids_online.R"))
# [cropmodeldata] source(file.path(SCRIPT_DIR, "soil_hwsd.R"))

# --- Helper: format_SQL_in_statement ---
format_SQL_in_statement <- function(x) {
  if (is.null(x) || length(x) == 0) return("('')")
  cleaned <- unique(na.omit(x))
  if (length(cleaned) == 0) return("('')")
  paste0("(", paste(paste0("'", cleaned, "'"), collapse = ","), ")")
}

# --- Helper: Delete Numbered Folders ---
delete_numbered_folders <- function(ids) {
  dirs <- list.dirs(full.names = TRUE, recursive = FALSE)
  numbered_dirs <- dirs[basename(dirs) %in% ids]
  if(length(numbered_dirs) > 0) {
    message(sprintf("Deleting %d old simulation folders...", length(numbered_dirs)))
    for (attempt in 1:5) {
      sapply(numbered_dirs, unlink, recursive = TRUE, force = TRUE)
      remaining <- numbered_dirs[dir.exists(numbered_dirs)]
      if (length(remaining) == 0) break
      Sys.sleep(1)
    }
  }
}

# --- Helper: Validate Weather File ---
if (!all(c("start_date", "end_date") %in% names(formals(cropmodeldata::is_wth_valid)))) {
  stop("This driver requires the weather-recovery update in cropmodeldata. ",
       "After active input jobs finish, install the corrected local checkout into the study library and restart R.",
       call. = FALSE)
}
weather_required_columns <- function() {
  core <- c("SRAD", "TMAX", "TMIN", "RAIN")
  if (identical(toupper(WEATHER_SOURCE), "AGERA5")) {
    c(core, "TDEW", "RH2M", "WIND")
  } else {
    core
  }
}

WEATHER_VALIDATION_END_DATE <- as.Date(sprintf("%04d-12-31", WEATHER_END_YEAR))
if (toupper(WEATHER_SOURCE) == "AGERA5") {
  WEATHER_VALIDATION_END_DATE <- min(WEATHER_VALIDATION_END_DATE, Sys.Date() - 10)
}

is_wth_valid <- function(id, dir, end_yr, start_yr = NULL) {
  if (is.null(start_yr)) start_yr <- WEATHER_START_YEAR
  path <- file.path(dir, paste0(id, ".WTH"))
  info <- file.info(path)
  if (is.na(info$size) || info$size <= 0) return(FALSE)
  scope <- environment(is_wth_valid)
  cache <- get0("weather_validation_cache", envir = scope, inherits = FALSE)
  if (is.null(cache)) {
    cache <- new.env(parent = emptyenv())
    cache$count <- 0L
    cache$started <- proc.time()[[3]]
    assign("weather_validation_cache", cache, envir = scope)
  }
  repair_inversions <- isTRUE(get0("REPAIR_WEATHER_TEMPERATURE_INVERSIONS", ifnotfound = FALSE, inherits = TRUE))
  key <- paste(path, info$size, as.numeric(info$mtime), start_yr, end_yr,
               WEATHER_VALIDATION_END_DATE, paste(weather_required_columns(), collapse = ","),
               repair_inversions, sep = "|")
  if (exists(key, cache, inherits = FALSE)) return(cache[[key]])
  valid <- cropmodeldata::is_wth_valid(path, end_year = end_yr, start_year = start_yr,
    end_date = WEATHER_VALIDATION_END_DATE, required_columns = weather_required_columns(),
    allow_temperature_inversion = !repair_inversions)
  cache[[key]] <- valid
  cache$count <- cache$count + 1L
  if (cache$count %% 100L == 0L) message(sprintf(
    "Weather QA: %d files checked in %.1f seconds", cache$count, proc.time()[[3]] - cache$started))
  valid
}

# --- Helper: Clean Invalid Soil Files ---
clean_invalid_soils <- function(dir, ids) {
  if (!dir.exists(dir)) return(invisible(NULL))
  for (id in ids) {
    f <- file.path(dir, paste0(id, ".SOL"))
    if (!file.exists(f)) next
    issue <- cropmodeldata::soil_file_issue(f)
    if (!is.null(issue)) {
      message(sprintf("Removing invalid derived soil profile %s: %s", id, issue))
      if (unlink(f) != 0L || file.exists(f)) stop("Cannot remove invalid derived soil profile: ", f)
    }
  }
}

# --- Helper: Report profiles that hold more water than their own density allows ---
warn_soil_pore_space <- function(dir, ids) {
  found <- lapply(ids, function(id) cropmodeldata::soil_file_warning(file.path(dir, paste0(id, ".SOL"))))
  bad <- which(lengths(found) > 0L)
  if (length(bad)) message(sprintf(paste(
    "WARNING: %d of %d soil profile(s) have an impossible saturation. Example %s: %s.",
    "Set repair_soil_profiles: true to lower estimated values, or delete these .SOL files to build them again."),
    length(bad), length(ids), ids[bad[1]], found[[bad[1]]]))
}

clear_run_diagnostics <- function(ids) {
  artifacts <- c("_run_error.log", "dssat_A_stdout_stderr.log", "dssat_B_stdout_stderr.log",
                 "dssat_Q_stdout_stderr.log", "ERROR.OUT", "WARNING.OUT", "INFO.OUT",
                 "Summary.OUT", "summary.csv")
  for (id in ids) {
    dir_path <- if (exists("DSSAT_RUN_DIR") && nzchar(DSSAT_RUN_DIR) && dir.exists(file.path(DSSAT_RUN_DIR, id))) {
      file.path(DSSAT_RUN_DIR, id)
    } else {
      id
    }
    unlink(file.path(dir_path, artifacts), force = TRUE)
    unlink(file.path(dir_path, paste0("results_", id, ".csv")), force = TRUE)
  }
}

write_input_error <- function(id, reason) {
  dir_path <- if (exists("DSSAT_RUN_DIR") && nzchar(DSSAT_RUN_DIR) && dir.exists(file.path(DSSAT_RUN_DIR, id))) {
    file.path(DSSAT_RUN_DIR, id)
  } else {
    id
  }
  dir.create(dir_path, showWarnings = FALSE, recursive = TRUE)
  line <- sprintf("[%s] ID %s: INPUT: %s", format(Sys.time()), id, reason)
  con <- file(file.path(dir_path, "_run_error.log"), open = "w", encoding = "UTF-8")
  writeLines(line, con = con)
  close(con)
}

soil_input_issue <- function(id) {
  dir_path <- if (exists("DSSAT_RUN_DIR") && nzchar(DSSAT_RUN_DIR) && dir.exists(file.path(DSSAT_RUN_DIR, id))) {
    file.path(DSSAT_RUN_DIR, id)
  } else {
    id
  }
  # Shared fixed-column reader also rejects legacy shifted cached layer rows.
  return(cropmodeldata::soil_file_issue(file.path(dir_path, "SOIL.SOL")))
}

weather_input_issue <- function(id) {
  dir_path <- if (exists("DSSAT_RUN_DIR") && nzchar(DSSAT_RUN_DIR) && dir.exists(file.path(DSSAT_RUN_DIR, id))) {
    file.path(DSSAT_RUN_DIR, id)
  } else {
    id
  }
  f <- file.path(dir_path, paste0(id, ".WTH"))
  if (!file.exists(f)) return(paste0(basename(f), " is missing"))
  if (file.info(f)$size == 0) return(paste0(basename(f), " is empty"))
  required <- weather_required_columns()
  repair_inversions <- isTRUE(get0("REPAIR_WEATHER_TEMPERATURE_INVERSIONS", ifnotfound = FALSE, inherits = TRUE))
  if (!cropmodeldata::is_wth_valid(
    f,
    end_year = WEATHER_END_YEAR,
    start_year = WEATHER_START_YEAR,
    end_date = WEATHER_VALIDATION_END_DATE,
    required_columns = required,
    allow_temperature_inversion = !repair_inversions
  )) {
    return(sprintf("%s has missing or invalid required forcing (%s)",
                   basename(f), paste(required, collapse = "/")))
  }
  NULL
}


# --- VALIDATION BLOCK (Place after Section 1) ---
message("Running Pre-flight Checks...")

# 1. Check Boundary File
#if (!file.exists(file.path(MAIN_PROJECT_DIR, BOUNDARY_SHAPEFILE_NAME))) {
#  stop(sprintf("CRITICAL: Boundary shapefile not found: %s", BOUNDARY_SHAPEFILE_NAME))
#}
# 1. Check Boundary File (only needed when we are generating a grid from a boundary)
if (!USE_EXISTING_POINT_SHAPEFILE) {
  if (!file.exists(file.path(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME))) {
    stop(sprintf("CRITICAL: Boundary shapefile not found: %s", BOUNDARY_SHAPEFILE_NAME))
  }
}

# 2. Check Template File
if (!file.exists(TEMPLATE_FILE_PATH)) {
  stop(sprintf("CRITICAL: DSSAT Template file not found: %s", TEMPLATE_FILE_PATH))
}

# 3. Check soil input files
if (SOIL_SOURCE == "HWSD") {
  for (f in c(HWSD_RASTER_FILE, HWSD_DB_FILE)) {
    if (!file.exists(f))
      stop(sprintf("CRITICAL: HWSD file not found: %s\nDownload HWSD v2.0 from FAO and set hwsd_raster_file / hwsd_db_file in config.yml.", f))
  }
} else if (SOIL_SOURCE == "LUCAS") {
  if (!file.exists(LUCAS_CSV))
    stop(sprintf("CRITICAL: LUCAS topsoil table not found: %s\nRequest it free from ESDAC (esdac.jrc.ec.europa.eu) and set lucas_csv in config.yml.", LUCAS_CSV))
} else if (!(SOIL_SOURCE %in% KEYLESS_ONLINE_SOIL) && !file.exists(EXTERNAL_SOIL_FILE)) {
  stop(sprintf("CRITICAL: External soil file needed for %s but not found at: %s", SOIL_SOURCE, EXTERNAL_SOIL_FILE))
}

message("All checks passed. Starting pipeline...")

#-----------------------------------------------------------------------
# --- DEPRECATED (legacy): extend_weather_smart_single ---
# Superseded by extend_weather_repeat_single_ignore_partial.
# Retained for reference only. Do NOT call directly.
extend_weather_smart_single <- function(f, reference_year) {
  
  # --- STAGE 1: FAST READ ---
  lines <- readLines(f, encoding = "UTF-8")
  
  # 1. Identify data start
  data_start_idx <- grep("^\\s*[0-9]+", lines)[1]
  if(is.na(data_start_idx)) return(NULL) # Skip empty
  
  header_lines <- lines[1:(data_start_idx - 1)]
  data_lines_raw <- lines[data_start_idx:length(lines)]
  
  # 2. Fast text sanitization
  data_lines_clean <- gsub("NA", " -99 ", data_lines_raw, fixed = TRUE)
  data_lines_clean <- gsub("NaN", " -99 ", data_lines_clean, fixed = TRUE)
  
  # 3. Read data
  d <- tryCatch({
    read.table(text = data_lines_clean, header = FALSE, fill = TRUE, 
               colClasses = "numeric", na.strings = c("-99", "-99.0", "-99.00"))
  }, error = function(e) return(NULL))
  
  if(is.null(d) || nrow(d) == 0) return(NULL)
  
  # --- STAGE 2: VECTORIZED INTERPOLATION ---
  if (any(is.na(d))) {
    d[, -1] <- lapply(d[, -1], function(x) {
      if (all(is.na(x))) return(rep(-99.0, length(x))) 
      if (!any(is.na(x))) return(x) 
      zoo::na.approx(x, rule = 2) 
    })
  }
  
  # --- STAGE 3: LOGIC & EXTENSION ---
  last_val <- tail(d[,1], 1)
  if(is.na(last_val)) return(NULL)
  date_str <- as.character(as.integer(last_val))
  
  if (nchar(date_str) == 5) {
    current_year_full <- ifelse(as.numeric(substr(date_str, 1, 2)) < 80, 
                                2000 + as.numeric(substr(date_str, 1, 2)), 
                                1900 + as.numeric(substr(date_str, 1, 2)))
    last_ddd <- as.numeric(substr(date_str, 3, 5))
    year_format <- "YYDDD"
    date_fmt <- "%05d"
  } else {
    current_year_full <- as.numeric(substr(date_str, 1, 4))
    last_ddd <- as.numeric(substr(date_str, 5, 7))
    year_format <- "YYYYDDD"
    date_fmt <- "%07d"
  }
  
  # Extract Reference Data
  #ref_yy_short <- reference_year %% 100
  #if (year_format == "YYDDD") {
  #  ref_start_year <- ref_yy_short * 1000
  #  ref_end_year <- (ref_yy_short + 1) * 1000
  #} else {
  #  ref_start_year <- reference_year * 1000
  #  ref_end_year <- (reference_year + 1) * 1000
  #}
  
  #ref_data <- d[d[,1] > ref_start_year & d[,1] < ref_end_year, ]
  #if(nrow(ref_data) == 0) ref_data <- d[1:min(365, nrow(d)), ]
  
  # --- NEW: Pick reference data only from *complete* years (365/366 days) ---
  # Build year / doy vectors depending on date format
  if (year_format == "YYDDD") {
    yrs <- floor(d[,1] / 1000)
    yrs_resolved <- ifelse(yrs < 80, 2000 + yrs, 1900 + yrs)
  } else {
    yrs_resolved <- floor(d[,1] / 1000)
  }
  doy_vals <- d[,1] %% 1000
  
  # compute counts per year and expected days (handle leap-year)
  is_leap <- function(yr) (yr %% 4 == 0 & yr %% 100 != 0) | (yr %% 400 == 0)
  years_unique <- sort(unique(yrs_resolved))
  complete_years <- c()
  for (yr in years_unique) {
    expected_days <- if (is_leap(yr)) 366 else 365
    actual_days <- sum(yrs_resolved == yr, na.rm = TRUE)
    if (actual_days == expected_days) complete_years <- c(complete_years, yr)
  }
  
  # Choose ref_data from only complete years.
  # Prefer user-specified reference_year if it's complete; else choose the most
  # recent complete year before or equal to reference_year; else choose last complete year.
  chosen_ref_year <- NULL
  if (length(complete_years) > 0) {
    if (reference_year %in% complete_years) {
      chosen_ref_year <- reference_year
    } else {
      # pick the latest complete year <= reference_year, if any
      prior_candidates <- complete_years[complete_years <= reference_year]
      if (length(prior_candidates) > 0) chosen_ref_year <- max(prior_candidates)
      else chosen_ref_year <- max(complete_years)  # fallback to latest available complete year
    }
    # slice ref_data for chosen_ref_year
    if (year_format == "YYDDD") {
      yy_short <- chosen_ref_year %% 100
      ref_start <- yy_short * 1000
      ref_end   <- (yy_short + 1) * 1000
    } else {
      ref_start <- chosen_ref_year * 1000
      ref_end   <- (chosen_ref_year + 1) * 1000
    }
    ref_data <- d[d[,1] > ref_start & d[,1] < ref_end, , drop = FALSE]
  } else {
    # NO complete years found — fall back to previous behavior (first 365 rows)
    ref_data <- d[1:min(365, nrow(d)), , drop = FALSE]
  }
  
  # Prepare Extension Rows
  rows_to_add <- list()
  is_leap <- function(yr) (yr %% 4 == 0 & yr %% 100 != 0) | (yr %% 400 == 0)
  days_in_current_year <- if(is_leap(current_year_full)) 366 else 365
  
  if (last_ddd < days_in_current_year) {
    rows_needed <- days_in_current_year - last_ddd
    filler <- ref_data[rep(seq_len(nrow(ref_data)), length.out = rows_needed), ]
    start_fill_doy <- last_ddd + 1
    doy_seq <- start_fill_doy + (1:nrow(filler)) - 1
    new_dates <- if(year_format=="YYDDD") (current_year_full %% 100)*1000 + doy_seq else current_year_full*1000 + doy_seq
    filler[, 1] <- new_dates
    rows_to_add[[1]] <- filler
  }
  
  # Phase B: Add Buffer Year
  next_year_full <- current_year_full + 1
  days_in_next <- if(is_leap(next_year_full)) 366 else 365
  buffer <- ref_data[rep(seq_len(nrow(ref_data)), length.out = days_in_next), ]
  doy_seq <- 1:nrow(buffer)
  new_dates <- if(year_format=="YYDDD") (next_year_full %% 100)*1000 + doy_seq else next_year_full*1000 + doy_seq
  buffer[, 1] <- new_dates
  rows_to_add[[2]] <- buffer
  
  final_df <- rbind(d, do.call(rbind, rows_to_add))
  
  # --- STAGE 4: VECTORIZED FORMATTING ---
  date_col_str <- sprintf(date_fmt, as.integer(final_df[,1]))
  val_cols_list <- lapply(final_df[, -1], function(col) {
    col[is.na(col)] <- -99.0
    sprintf("%6.1f", col)
  })
  formatted_body <- do.call(paste, c(list(date_col_str), val_cols_list, list(sep = "")))
  
  con <- file(f, open = "w", encoding = "UTF-8")
  writeLines(c(header_lines, formatted_body), con = con)
  close(con)
  return(TRUE)
}

resolve_optional_path <- function(path) {
  path <- trimws(as.character(if (is.null(path)) "" else path))
  if (!nzchar(path)) return("")
  if (grepl("^([A-Za-z]:|/|\\\\\\\\|~)", path)) return(normalizePath(path, mustWork = FALSE))
  normalizePath(file.path(INPUT_ROOT_DIR, path), mustWork = FALSE)
}

apply_cropland_mask <- function(points_sf, raster_file, grid_spacing_m, classes,
                                min_fraction = 0, strict = FALSE,
                                filter_basis = "cell_fraction",
                                boundary_sf = NULL,
                                clip_to_boundary = TRUE,
                                relocate_anchor = FALSE,
                                nodata_as = "noncrop") {
  fallback <- function(text) {
    if (strict) stop(text, call. = FALSE)
    message("WARNING: ", text, " Continuing with all grid cells.")
    points_sf
  }

  raster_file <- resolve_optional_path(raster_file)
  if (!nzchar(raster_file) || !file.exists(raster_file)) {
    return(fallback(sprintf("Cropland mask enabled, but cropland_raster_file is missing or not found: '%s'", raster_file)))
  }
  if (!requireNamespace("terra", quietly = TRUE)) {
    return(fallback("Cropland mask enabled, but package 'terra' is not installed."))
  }
  if (length(classes) == 0 || any(is.na(classes))) {
    return(fallback("Cropland mask enabled, but cropland_classes is empty or invalid."))
  }

  r <- tryCatch(terra::rast(raster_file), error = function(e) e)
  if (inherits(r, "error")) {
    return(fallback(sprintf("Could not read cropland raster '%s': %s", raster_file, r$message)))
  }
  if (terra::is.lonlat(r)) {
    return(fallback("Cropland raster is longitude/latitude. Reproject it to a meter-based CRS before grid-cell fraction extraction."))
  }

  if(get0("GRID_BOUNDARY_SELECTION",ifnotfound="centre_inside") == "cell_intersection" &&
     !isTRUE(sf::st_crs(terra::crs(r)) == sf::st_crs(MASTER_GRID_CRS))) stop("cell_intersection cropland raster CRS must match master_grid_crs; reproject the raster explicitly")
  message(sprintf("Applying cropland mask from %s (classes: %s)", raster_file, paste(classes, collapse = ", ")))
  pts_r <- st_transform(points_sf, terra::crs(r))
  xy <- st_coordinates(pts_r)
  boundary_geom <- NULL
  if (isTRUE(clip_to_boundary)) {
    if (is.null(boundary_sf) || !nrow(boundary_sf)) {
      message("WARNING: cropland_clip_to_boundary=true but no study boundary is available; using complete square cells.")
    } else {
      boundary_geom <- sf::st_union(sf::st_make_valid(sf::st_transform(boundary_sf, terra::crs(r))))
    }
  }
  point_values <- terra::extract(
    r, terra::vect(pts_r), ID = FALSE, raw = TRUE
  )
  point_values <- if (ncol(point_values) >= 1L) {
    as.numeric(point_values[, 1])
  } else {
    rep(NA_real_, nrow(pts_r))
  }
  point_crop <- ifelse(is.na(point_values), NA_real_, as.numeric(point_values %in% classes))
  half <- grid_spacing_m / 2
  # "noncrop": raster gaps, and any part of a cell beyond the raster, count as not
  # cropland. "exclude" leaves them out, which overstates crop_ha there.
  raster_box <- sf::st_as_sfc(sf::st_bbox(c(
    xmin = terra::xmin(r), ymin = terra::ymin(r), xmax = terra::xmax(r), ymax = terra::ymax(r)),
    crs = sf::st_crs(pts_r)))
  stats <- lapply(seq_len(nrow(pts_r)), function(i) {
    x <- xy[i, 1]; y <- xy[i, 2]
    cell_geom <- sf::st_sfc(sf::st_polygon(list(matrix(c(
      x - half, y - half, x + half, y - half,
      x + half, y + half, x - half, y + half,
      x - half, y - half
    ), ncol = 2, byrow = TRUE))), crs = sf::st_crs(pts_r))
    domain_geom <- if (is.null(boundary_geom)) cell_geom else {
      suppressWarnings(sf::st_intersection(cell_geom, boundary_geom))
    }
    if (!length(domain_geom) || all(sf::st_is_empty(domain_geom))) {
      return(list(frac = NA_real_, cell_ha = 0, nearest = c(NA_real_, NA_real_)))
    }
    domain_geom <- sf::st_union(domain_geom)
    domain_ha <- as.numeric(sf::st_area(domain_geom)) / 10000
    domain_v <- terra::vect(domain_geom)
    cell_r <- tryCatch({
      cropped <- terra::crop(r, domain_v, snap = "out")
      # Pixel centres decide, as in rasterize() below and in rasterio. The default also
      # keeps pixels that only touch the edge, which overstates the cropland fraction.
      terra::mask(cropped, domain_v, touches = FALSE)
    }, error = function(e) NULL)
    if (is.null(cell_r) || terra::ncell(cell_r) == 0) {
      return(list(frac = NA_real_, cell_ha = domain_ha, nearest = c(NA_real_, NA_real_)))
    }
    vals <- terra::values(cell_r, mat = FALSE, na.rm = TRUE)
    if (length(vals) == 0) {
      return(list(frac = NA_real_, cell_ha = domain_ha, nearest = c(NA_real_, NA_real_)))
    }
    nearest <- c(NA_real_, NA_real_)
    if (isTRUE(relocate_anchor)) {
      all_vals <- terra::values(cell_r, mat = FALSE)
      crop_cells <- which(!is.na(all_vals) & all_vals %in% classes)
      if (length(crop_cells)) {
        crop_xy <- terra::xyFromCell(cell_r, crop_cells)
        nearest <- crop_xy[which.min((crop_xy[, 1] - x)^2 + (crop_xy[, 2] - y)^2), ]
      }
    }
    frac <- mean(vals %in% classes)
    if (nodata_as == "noncrop") {
      inside <- terra::rasterize(domain_v, terra::rast(cell_r), field = 1, background = 0)
      on_raster <- suppressWarnings(sf::st_intersection(domain_geom, raster_box))
      frac <- sum(vals %in% classes) / sum(terra::values(inside, mat = FALSE)) *
        sum(as.numeric(sf::st_area(on_raster))) / sum(as.numeric(sf::st_area(domain_geom)))
    }
    list(frac = frac, cell_ha = domain_ha, nearest = nearest)
  })
  frac <- vapply(stats, `[[`, numeric(1), "frac")
  domain_ha <- vapply(stats, `[[`, numeric(1), "cell_ha")
  nearest_xy <- do.call(rbind, lapply(stats, `[[`, "nearest"))
  frac[is.nan(frac)] <- NA_real_
  frac <- pmax(0, pmin(1, frac))

  out <- points_sf
  out$crop_frac <- frac
  out$crop_pct <- round(100 * frac, 4)
  out$full_ha <- (grid_spacing_m^2) / 10000
  out$cell_ha <- round(domain_ha, 4)
  out$crop_ha <- round(out$cell_ha * frac, 4)
  out$crop_pt <- point_crop

  if (filter_basis == "point") {
    keep <- !is.na(out$crop_pt) & out$crop_pt == 1
  } else {
    keep <- !is.na(out$crop_frac)
    if (min_fraction <= 0) keep <- keep & out$crop_frac > 0 else keep <- keep & out$crop_frac >= min_fraction
  }
  kept <- sum(keep)
  message(sprintf("Cropland mask retained %d of %d grid cells (%.1f%%).",
                  kept, nrow(out), if (nrow(out) > 0) 100 * kept / nrow(out) else 0))
  if (kept == 0) stop("Cropland mask removed all grid cells. Lower cropland_min_fraction or check cropland raster/classes.", call. = FALSE)

  original_wgs <- sf::st_transform(points_sf, 4326)
  original_xy <- sf::st_coordinates(original_wgs)
  out <- out[keep, ]
  out$orig_lon <- original_xy[keep, 1]
  out$orig_lat <- original_xy[keep, 2]
  out$anchor_mv <- 0L
  out$anchor_km <- 0
  if (isTRUE(relocate_anchor)) {
    moved_r <- pts_r[keep, ]
    kept_rows <- which(keep)
    moved_xy <- sf::st_coordinates(moved_r)
    targets <- nearest_xy[kept_rows, , drop = FALSE]
    can_move <- is.finite(targets[, 1]) & is.finite(targets[, 2])
    moved_xy[can_move, ] <- targets[can_move, , drop = FALSE]
    sf::st_geometry(moved_r) <- sf::st_sfc(
      lapply(seq_len(nrow(moved_xy)), function(i) sf::st_point(moved_xy[i, ])),
      crs = sf::st_crs(pts_r)
    )
    out$anchor_mv[can_move] <- 1L
    old_xy <- xy[kept_rows, , drop = FALSE]
    out$anchor_km[can_move] <- round(sqrt(rowSums(
      (targets[can_move, , drop = FALSE] - old_xy[can_move, , drop = FALSE])^2
    )) / 1000, 6)
    sf::st_geometry(out) <- sf::st_geometry(sf::st_transform(moved_r, sf::st_crs(points_sf)))
    moved_wgs_xy <- sf::st_coordinates(sf::st_transform(out, 4326))
    if ("LONG" %in% names(out)) out$LONG <- moved_wgs_xy[, 1]
    if ("LAT" %in% names(out)) out$LAT <- moved_wgs_xy[, 2]
  }
  tryCatch(
    sf::st_write(out, POINT_SHAPEFILE_PATH, append = FALSE, delete_layer = TRUE, quiet = TRUE),
    error = function(e) message("WARNING: Could not rewrite cropland-filtered grid shapefile: ", e$message)
  )
  out
}

#-----------------------------------------------------------------------
# STEP 0: CREATE GRIDFILE
#-----------------------------------------------------------------------
# STEP 0: CREATE GRIDFILE
#-----------------------------------------------------------------------

# Optional native R twin; wrap every public point provider through one contract.
.fallback_mask <- as.character(cfg_get("input_fallback_land_mask", ""))
if (nzchar(.fallback_mask) && !grepl("^([A-Za-z]:|/|\\\\)", .fallback_mask))
  .fallback_mask <- file.path(CODE_ROOT_DIR, .fallback_mask)
 .fallback_repair_config <- setNames(lapply(c("repair_weather_missing_values","repair_weather_date_gaps","repair_weather_temperature_inversions","weather_repair_max_gap_days","weather_repair_window_days","weather_repair_variables","weather_repair_inversion_method","weather_repair_max_inversion_c"), function(k) cfg_get(k, NULL)), c("repair_weather_missing_values","repair_weather_date_gaps","repair_weather_temperature_inversions","weather_repair_max_gap_days","weather_repair_window_days","weather_repair_variables","weather_repair_inversion_method","weather_repair_max_inversion_c"))
.fallback_options <- list(
  repair = function(directory, ids) cropmodeldata::repair_fallback_weather(directory, ids, .fallback_repair_config),
  allow_temperature_inversion = !isTRUE(REPAIR_WEATHER_TEMPERATURE_INVERSIONS),
  enabled = isTRUE(as.logical(cfg_get("input_fallback_enabled", FALSE))),
  mode = as.character(cfg_get("input_fallback_mode", "nearest_valid_land")),
  search_step_m = as.numeric(cfg_get("input_fallback_search_step_m", 50)),
  land_mask = .fallback_mask,
  land_values = unlist(cfg_get("input_fallback_land_values", list())),
  resolution_fraction = as.numeric(cfg_get("input_fallback_resolution_fraction",0)),
  resolution_m = as.numeric(cfg_get("input_fallback_resolution_m",GRID_SPACING_METERS)),
  max_distance_m = as.numeric(cfg_get("input_fallback_max_distance_m", 500)),
  max_candidates = as.integer(cfg_get("input_fallback_max_candidates", 10000)),
  cell_size_m = if (isTRUE(as.logical(cfg_get("input_fallback_within_cell", TRUE)))) { .size <- as.numeric(cfg_get("input_fallback_resolution_m",GRID_SPACING_METERS)); if(.size>0) .size else NULL } else NULL,
  cell_crs = as.character(cfg_get("input_fallback_cell_crs", "EPSG:5070")),
  log_file = file.path(RESULTS_ROOT_DIR, "sampling_fallback.log"))
for (.provider_name in grep("^process_(weather|soils)_", getNamespaceExports("cropmodeldata"), value=TRUE))
  assign(.provider_name, cropmodeldata::spatial_fallback_provider(getExportedValue("cropmodeldata", .provider_name), .fallback_options))

message("STEP 0: PREPARING GRIDFILE / POINTS")
dir.create(OUTPUT_ROOT_DIR, recursive = TRUE, showWarnings = FALSE)
setwd(OUTPUT_ROOT_DIR)
dir.create(GRIDPOINTS_OUTPUT_DIR, recursive = TRUE, showWarnings = FALSE)

.hash_file_set <- function(path) {
  path <- path[!is.na(path) & nzchar(path) & file.exists(path)]
  if (!length(path)) return(NA_character_)
  files <- unlist(lapply(path, function(p) {
    if (tolower(tools::file_ext(p)) == "shp") {
      list.files(dirname(p), pattern = paste0("^", tools::file_path_sans_ext(basename(p)), "[.]"),
                 full.names = TRUE)
    } else p
  }), use.names = FALSE)
  files <- sort(unique(files[file.info(files)$isdir %in% FALSE]))
  if (!length(files)) return(NA_character_)
  paste(paste0(basename(files), "=", unname(tools::md5sum(files))), collapse = ":")
}
.BOUNDARY_HASH <- .hash_file_set(file.path(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME))
# The mask reads a relative raster path from the input root, the sampler from the code root.
.CROPLAND_RASTER_HASH <- .hash_file_set(if (nzchar(CROPLAND_RASTER_FILE)) resolve_config_path(
  CROPLAND_RASTER_FILE, if (is.null(SAMPLING_STRATEGY)) INPUT_ROOT_DIR else CODE_ROOT_DIR) else "")

# Settings and input files behind the saved grid; a grid made from others is rebuilt.
# Python keeps its own identity in the same file, so each driver rebuilds the other's grid.
GRID_MANIFEST_PATH <- paste0(tools::file_path_sans_ext(POINT_SHAPEFILE_PATH), ".grid-provenance.json")
.grid_identity <- as.character(jsonlite::toJSON(list(
  driver = "R",
  grid = list(spacing_m = GRID_SPACING_METERS, boundary = .BOUNDARY_HASH,
              filter = if (ENABLE_BOUNDARY_FILTER) list(BOUNDARY_FILTER_COLUMN, BOUNDARY_FILTER_VALUE),
              master = if (USE_MASTER_GRID) list(
                spacing_m = MASTER_GRID_SPACING_METERS, crs = MASTER_GRID_CRS,
                origin = c(MASTER_GRID_ORIGIN_X, MASTER_GRID_ORIGIN_Y),
                phase = c(MASTER_GRID_PHASE_ROW, MASTER_GRID_PHASE_COL), path = MASTER_GRID_PATH)),
  cropland = if (USE_CROPLAND_MASK) list(
    raster = .CROPLAND_RASTER_HASH, classes = CROPLAND_CLASSES, min_fraction = CROPLAND_MIN_FRACTION,
    filter_basis = CROPLAND_FILTER_BASIS, nodata = CROPLAND_NODATA,
    clip_to_boundary = CROPLAND_CLIP_TO_BOUNDARY, relocate_anchor = CROPLAND_RELOCATE_ANCHOR,
    sampling_identity = .SAMPLING_GRID_KEY, sampling_strategy = SAMPLING_STRATEGY)
), auto_unbox = TRUE, pretty = TRUE, digits = NA, null = "null", na = "null"))
.recorded_grid_identity <- if (file.exists(GRID_MANIFEST_PATH))
  paste(readLines(GRID_MANIFEST_PATH, warn = FALSE, encoding = "UTF-8"), collapse = "\n") else ""

gridfile <- NULL
boundary_sf <- NULL
can_reuse_derived <- !USE_EXISTING_POINT_SHAPEFILE &&
  ((USE_CROPLAND_MASK && REUSE_CROPLAND_GRID) ||
   (USE_MASTER_GRID && REUSE_MASTER_GRID)) && file.exists(POINT_SHAPEFILE_PATH)
if (can_reuse_derived && !identical(.recorded_grid_identity, enc2utf8(.grid_identity))) {
  message("Saved grid was made with other settings, input files or an older version; rebuilding it: ", POINT_SHAPEFILE_PATH)
  can_reuse_derived <- FALSE
}
if(!is.null(SAMPLING_STRATEGY)) can_reuse_derived <- can_reuse_derived &&
  all(file.exists(paste0(tools::file_path_sans_ext(POINT_SHAPEFILE_PATH),c(".cells.gpkg",".sampling.json"))))
if (can_reuse_derived) {
  candidate_grid <- st_read(POINT_SHAPEFILE_PATH, quiet = TRUE)
  master_fields_ok <- !USE_MASTER_GRID ||
    (all(c("MROW", "MCOL", "MSPACE_M", "SAMP_M") %in% names(candidate_grid)) &&
     all(candidate_grid$MSPACE_M == MASTER_GRID_SPACING_METERS) &&
     all(candidate_grid$SAMP_M == GRID_SPACING_METERS))
  if (master_fields_ok) {
    message(sprintf("Reusing existing derived grid: %s", POINT_SHAPEFILE_PATH))
    gridfile <- candidate_grid
  } else {
    message("Existing derived grid does not match the master-grid settings; regenerating it.")
  }
}
# An interrupted rebuild must not leave a new grid beside the old identity.
if (is.null(gridfile)) unlink(GRID_MANIFEST_PATH)

if (is.null(gridfile) && USE_EXISTING_POINT_SHAPEFILE) {
  message(sprintf("Using existing point shapefile: %s", EXISTING_POINT_SHAPEFILE_PATH))
  gridfile <- load_existing_points(EXISTING_POINT_SHAPEFILE_PATH, POINT_SHAPEFILE_PATH,
                                   id_col = POINT_ID_COLUMN, lat_col = LAT_COLUMN, lon_col = LONG_COLUMN)
  if(!is.null(SAMPLING_STRATEGY) && (!("samp_meth" %in% names(gridfile)) ||
     !all(gridfile$samp_meth==SAMPLING_STRATEGY) ||
     !all(file.exists(paste0(tools::file_path_sans_ext(POINT_SHAPEFILE_PATH),c(".cells.gpkg",".sampling.json"))))))
    stop("Existing points must carry matching sampling_strategy and both sampling sidecars; set use_existing_point_shapefile=false to generate them")
} else if (is.null(gridfile)) {
  BOUNDARY_SHAPEFILE_PATH <- file.path(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME)
  
  if (!file.exists(BOUNDARY_SHAPEFILE_PATH)) stop(paste("Shapefile not found at:", BOUNDARY_SHAPEFILE_PATH))
  
  boundary_sf <- st_read(BOUNDARY_SHAPEFILE_PATH)
  
  if (ENABLE_BOUNDARY_FILTER) {
    filter_string <- paste(BOUNDARY_FILTER_VALUE, collapse = ", ")
    message(sprintf("Filtering boundary where %s is in: [%s]", BOUNDARY_FILTER_COLUMN, filter_string))
    boundary_sf <- boundary_sf[boundary_sf[[BOUNDARY_FILTER_COLUMN]] %in% BOUNDARY_FILTER_VALUE, ]
    if (nrow(boundary_sf) == 0) stop("Filter resulted in 0 features.")
  }
  raw_grid_path <- if (USE_CROPLAND_MASK) ALL_LAND_POINT_SHAPEFILE_PATH else POINT_SHAPEFILE_PATH
  if (USE_MASTER_GRID) {
    if (file.exists(MASTER_GRID_PATH) && REUSE_MASTER_GRID) {
      if(nzchar(.MASTER_BOUNDARY_KEY)) {
        stamp<-paste0(MASTER_GRID_PATH,".boundary-key")
        if(!file.exists(stamp) || !identical(trimws(paste(readLines(stamp,warn=FALSE),collapse="")),.MASTER_BOUNDARY_KEY)) stop("Master boundary identity changed or is missing; set reuse_master_grid=false to regenerate")
      }
      message(sprintf("Reusing master grid: %s", MASTER_GRID_PATH))
      master_grid <- st_read(MASTER_GRID_PATH, quiet = TRUE)
    } else {
      message(sprintf("Generating %sm master grid in %s: %s",
                      MASTER_GRID_SPACING_METERS, MASTER_GRID_CRS, MASTER_GRID_PATH))
      master_grid <- create_master_grid_points(
        boundary_sf, MASTER_GRID_SPACING_METERS, MASTER_GRID_PATH,
        grid_crs = MASTER_GRID_CRS,
        origin_x = MASTER_GRID_ORIGIN_X,
        origin_y = MASTER_GRID_ORIGIN_Y,
        grid_boundary_selection = GRID_BOUNDARY_SELECTION,
        coverage_spacing_m = MASTER_GRID_COVERAGE_SPACING
      )
      if(nzchar(.MASTER_BOUNDARY_KEY)) writeLines(.MASTER_BOUNDARY_KEY,paste0(MASTER_GRID_PATH,".boundary-key"))
    }
    message(sprintf("Deriving exact nested %sm point subset from %d master point(s).",
                    GRID_SPACING_METERS, nrow(master_grid)))
    gridfile <- derive_nested_grid_points(
      master_grid, GRID_SPACING_METERS, raw_grid_path,
      master_spacing_meters = MASTER_GRID_SPACING_METERS,
      phase_row = MASTER_GRID_PHASE_ROW,
      phase_col = MASTER_GRID_PHASE_COL,
      grid_boundary_selection = GRID_BOUNDARY_SELECTION, boundary_shape = boundary_sf
    )
  } else if(!is.null(SAMPLING_STRATEGY)) {
    gridfile <- create_master_grid_points(boundary_sf,GRID_SPACING_METERS,raw_grid_path,
      grid_crs=SAMPLING_CELL_CRS,origin_x=MASTER_GRID_ORIGIN_X,origin_y=MASTER_GRID_ORIGIN_Y,
      grid_boundary_selection=GRID_BOUNDARY_SELECTION)
  } else {
    message(sprintf("Generating independent grid points at %sm spacing from boundary: %s",
                    GRID_SPACING_METERS, BOUNDARY_SHAPEFILE_NAME))
    gridfile <- create_grid_points(boundary_sf, GRID_SPACING_METERS, raw_grid_path,
      grid_boundary_selection=GRID_BOUNDARY_SELECTION,grid_crs=MASTER_GRID_CRS)
  }
}

if(!is.null(SAMPLING_STRATEGY) && !USE_EXISTING_POINT_SHAPEFILE && !("samp_meth" %in% names(gridfile))) {
  gridfile <- cropmodelruntime::build_sampling_grid(gridfile,
    resolve_config_path(CROPLAND_RASTER_FILE,CODE_ROOT_DIR),GRID_SPACING_METERS,CROPLAND_CLASSES,
    strategy=SAMPLING_STRATEGY,strata=SAMPLING_STRATA,min_fraction=CROPLAND_MIN_FRACTION,
    boundary=boundary_sf,clip_to_boundary=CROPLAND_CLIP_TO_BOUNDARY,cell_crs=SAMPLING_CELL_CRS,
    output_path=POINT_SHAPEFILE_PATH,mask_year=SAMPLING_MASK_YEAR)$points
} else if (USE_CROPLAND_MASK && !("crop_pct" %in% names(gridfile))) {
  gridfile <- apply_cropland_mask(
    points_sf = gridfile,
    raster_file = CROPLAND_RASTER_FILE,
    grid_spacing_m = GRID_SPACING_METERS,
    classes = CROPLAND_CLASSES,
    min_fraction = CROPLAND_MIN_FRACTION,
    strict = CROPLAND_STRICT,
    filter_basis = CROPLAND_FILTER_BASIS,
    boundary_sf = boundary_sf,
    clip_to_boundary = CROPLAND_CLIP_TO_BOUNDARY,
    relocate_anchor = CROPLAND_RELOCATE_ANCHOR,
    nodata_as = CROPLAND_NODATA
  )
}

# Without a usable raster the mask keeps all cells and writes no derived grid.
if (!USE_EXISTING_POINT_SHAPEFILE &&
    (!USE_CROPLAND_MASK || any(c("crop_pct", "samp_meth") %in% names(gridfile)))) {
  writeLines(enc2utf8(.grid_identity), GRID_MANIFEST_PATH, useBytes = TRUE)
}

message(sprintf("Grid points ready: %d point(s)", nrow(gridfile)))

# Point files are named by ID, so the caches must also depend on location.
SOIL_BASENAME <- cropmodeldata::resolve_input_cache_name(
  SOIL_ROOT_DIR, SOIL_BASENAME, "soil",
  gridfile[[POINT_ID_COLUMN]], gridfile[[LAT_COLUMN]], gridfile[[LONG_COLUMN]],
  cache_identity = .CACHE_IDENTITY, refreshable = isTRUE(RUN_STEP_1_SOILS))
WEATHER_DIR_NAME <- cropmodeldata::resolve_input_cache_name(
  WEATHER_ROOT_DIR, WEATHER_DIR_NAME, "weather",
  gridfile[[POINT_ID_COLUMN]], gridfile[[LAT_COLUMN]], gridfile[[LONG_COLUMN]],
  cache_identity = .CACHE_IDENTITY, refreshable = isTRUE(RUN_STEP_2_WEATHER))
message(sprintf("Input caches: soil=%s  weather=%s", SOIL_BASENAME, WEATHER_DIR_NAME))

# Helper functions for unresolvable/offline point caching
load_unresolvable_point_ids <- function(cache_path) {
  if (is.null(cache_path) || !nzchar(cache_path) || !file.exists(cache_path)) return(character(0))
  tryCatch({
    if (grepl("\\.json$", cache_path, ignore.case = TRUE)) {
      dat <- jsonlite::fromJSON(cache_path)
      if (is.character(dat)) return(unique(as.character(dat)))
      if (is.list(dat) && !is.data.frame(dat)) return(unique(as.character(names(dat))))
    } else if (grepl("\\.csv$", cache_path, ignore.case = TRUE)) {
      d <- utils::read.csv(cache_path, stringsAsFactors = FALSE, colClasses = "character")
      col <- intersect(c("ID", "point_id", "id"), names(d))
      if (length(col)) return(unique(as.character(d[[col[1]]])))
    }
    character(0)
  }, error = function(e) character(0))
}

load_weather_exclusions <- function(cache_path) {
  ids <- load_unresolvable_point_ids(cache_path)
  data <- tryCatch(jsonlite::fromJSON(cache_path, simplifyVector = FALSE), error = function(e) NULL)
  if (is.list(data) && !is.null(names(data))) {
    retryable <- names(data)[vapply(data, function(record) {
      is.list(record) && (isTRUE(startsWith(as.character(record$reason), "failed_after_")) ||
                          identical(record$status, "retryable"))
    }, logical(1))]
    ids <- setdiff(ids, retryable)
  }
  ids
}

# Legacy generic/no-coverage records may hide network or extraction errors.
# Only explicitly classified new records, or documented no-soil/no-layer
# responses, can suppress later attempts. Old ambiguous records retry once.
load_soil_exclusions <- function(cache_path) {
  data <- tryCatch(jsonlite::fromJSON(cache_path, simplifyVector = FALSE), error = function(e) NULL)
  if (!is.list(data) || is.null(names(data))) return(character())
  names(data)[vapply(data, function(x) {
    is.list(x) && (identical(x$status, "permanent") ||
      (is.null(x$status) && grepl("^no-(soil|layers):", as.character(if (is.null(x$reason)) "" else x$reason))))
  }, logical(1))]
}

save_unresolvable_point_ids <- function(cache_path, new_ids, reasons = NULL) {
  new_ids <- as.character(new_ids)
  new_ids <- new_ids[nzchar(new_ids)]
  if (length(new_ids) == 0) return(invisible(FALSE))
  tryCatch({
    dir.create(dirname(cache_path), recursive = TRUE, showWarnings = FALSE)
    existing_data <- list()
    if (file.exists(cache_path)) {
      tryCatch({
        parsed <- jsonlite::fromJSON(cache_path)
        if (is.list(parsed) && !is.data.frame(parsed)) existing_data <- parsed
      }, error = function(e) {})
    }
    tstr <- format(Sys.time(), "%Y-%m-%d %H:%M:%S")
    if (length(reasons) == 1L) reasons <- rep(reasons, length(new_ids))
    for (i in seq_along(new_ids)) {
      pid <- new_ids[i]
      rsn <- if (!is.null(reasons) && length(reasons) >= i && nzchar(as.character(reasons[i]))) {
        as.character(reasons[i])
      } else {
        "unresolvable_or_out_of_bounds"
      }
      status <- if (grepl("^no-(soil|layers|coverage|tabular):|^outside_coverage", rsn)) "permanent" else "retryable"
      existing_data[[pid]] <- list(reason = rsn, status = status, updated_at = tstr)
    }
    jsonlite::write_json(existing_data, cache_path, pretty = TRUE, auto_unbox = TRUE)
    invisible(TRUE)
  }, error = function(e) invisible(FALSE))
}

remove_unresolvable_point_ids <- function(cache_path, ids_to_remove) {
  ids_to_remove <- as.character(ids_to_remove)
  ids_to_remove <- ids_to_remove[nzchar(ids_to_remove)]
  if (!file.exists(cache_path) || !length(ids_to_remove)) return(invisible(FALSE))
  tryCatch({
    parsed <- jsonlite::fromJSON(cache_path)
    if (is.list(parsed) && !is.data.frame(parsed)) {
      orig_len <- length(parsed)
      for (id in ids_to_remove) parsed[[id]] <- NULL
      if (length(parsed) != orig_len) {
        jsonlite::write_json(parsed, cache_path, pretty = TRUE, auto_unbox = TRUE)
      }
      return(invisible(TRUE))
    }
  }, error = function(e) {})
  invisible(FALSE)
}

#-----------------------------------------------------------------------
# STEP 1: SOIL DATA
#-----------------------------------------------------------------------
message("STEP 1: PROCESSING SOIL DATA")
.input_soil_lock <- cropmodeldata::acquire_input_lock(file.path(SOIL_ROOT_DIR, paste0(SOIL_BASENAME, "_individual_SOL")))
# Completion exclusions exist even when providers are disabled and inputs are reused.
soil_unresolvable_file <- file.path(CENTRAL_SOIL_DIR,paste0(SOIL_BASENAME,"_unresolvable.json"))
unresolvable_soil_ids <- load_soil_exclusions(soil_unresolvable_file)
if (RUN_STEP_1_SOILS) {
  dir.create(CENTRAL_SOIL_DIR, showWarnings = FALSE, recursive = TRUE)
  # Uses new naming: [Location]_[Res]_[Source]
  soilfile_path_prefix <- file.path(CENTRAL_SOIL_DIR, SOIL_BASENAME)
  
  soilfile_DSSAT <- paste0(soilfile_path_prefix, ".SOL")
  soilfile_CSV <- paste0(soilfile_path_prefix, ".CSV")
  individual_sol_output_folder <- paste0(soilfile_path_prefix, "_individual_SOL")
  dir.create(individual_sol_output_folder, recursive = TRUE, showWarnings = FALSE)
  soil_unresolvable_file <- file.path(CENTRAL_SOIL_DIR, paste0(SOIL_BASENAME, "_unresolvable.json"))
  unresolvable_soil_ids <- load_soil_exclusions(soil_unresolvable_file)
  clean_invalid_soils(individual_sol_output_folder, as.character(gridfile[[POINT_ID_COLUMN]]))

  # Check for provider-generated failure CSV and harvest permanent failures
  soil_fail_csv <- file.path(CENTRAL_SOIL_DIR, paste0(SOIL_BASENAME, "_download_failures.csv"))
  if (file.exists(soil_fail_csv)) {
    tryCatch({
      fdf <- utils::read.csv(soil_fail_csv, stringsAsFactors = FALSE, colClasses = "character")
      if (nrow(fdf) > 0 && "ID" %in% names(fdf)) {
        p_ids <- as.character(fdf$ID)
        p_rsn <- if ("reason" %in% names(fdf)) as.character(fdf$reason) else rep("no_soil_coverage", length(p_ids))
        durable <- grepl("^no-(soil|layers):", p_rsn)
        p_ids <- p_ids[durable]; p_rsn <- p_rsn[durable]
        save_unresolvable_point_ids(soil_unresolvable_file, p_ids, p_rsn)
        unresolvable_soil_ids <- load_soil_exclusions(soil_unresolvable_file)
      }
    }, error = function(e) {})
  }
  
  # File naming and provider dispatch are separate contracts.
  if (SOIL_SOURCE %in% c("SSURGO", "GNATSGO", "ISDASOIL", "LUCAS", "SSURGO_ALDERMAN")) {
    # All of these write one Saxton-&-Rawls .SOL per point named by point ID, so
    # the combine/retry logic is shared. gNATSGO fills SSURGO's US gaps;
    # iSDAsoil = Africa 30 m; LUCAS = EU topsoil (needs lucas_csv).
    .soil_fn <- switch(SOIL_SOURCE,
      SSURGO   = process_soils_ssurgo,
      SSURGO_ALDERMAN = function(g, c, i, n, id, la, lo, fm)
                          process_soils_ssurgo_alderman(
                            g, c, i, n, id, la, lo, fm,
                            log_file = file.path(
                              dirname(c),
                              paste0(tools::file_path_sans_ext(basename(c)), "_soil.log")
                            ),
                            STATSGO = STATSGO,
                            standardize_layers = STANDARDIZE_LAYERS
                          ),
      GNATSGO  = process_soils_gnatsgo,
      ISDASOIL = process_soils_isdasoil,
      LUCAS    = function(gridfile, csv, indiv, cores, idc, latc, lonc, fmt)
                   process_soils_lucas(gridfile, csv, indiv, cores, idc, latc, lonc, fmt, lucas_csv = LUCAS_CSV))
    ids <- as.character(gridfile[[POINT_ID_COLUMN]])
    clean_invalid_soils(individual_sol_output_folder, ids)
    
    max_retries <- max(1L, SOIL_DOWNLOAD_RETRIES)
    retry_count <- 0
    ids <- as.character(gridfile[[POINT_ID_COLUMN]])
    
    # Define combine helper
    combine_sol_files_local <- function(input_folder, output_file_path) {
      sol_files <- list.files(path = input_folder, pattern = "\\.SOL$", full.names = TRUE)
      out_con <- file(output_file_path, open = "wt", encoding = "UTF-8")
      cat("*SOILS: Combined\n", file = out_con)
      for (f in sol_files) {
        lines <- readLines(f, warn = FALSE, encoding = "UTF-8")
        start <- grep("^\\*", lines)[1]
        if(!is.na(start)) writeLines(lines[start:length(lines)], out_con)
      }
      close(out_con)
    }

    existing_files <- tools::file_path_sans_ext(list.files(individual_sol_output_folder, pattern = "\\.SOL$"))
    accounted_ids <- union(existing_files, unresolvable_soil_ids)
    missing_ids <- setdiff(ids, accounted_ids)

    if (length(missing_ids) == 0 && length(existing_files) > 0) {
      message(sprintf("All %d soil profiles are accounted for (%d valid .SOL, %d unresolvable). Skipping %s processing.",
                      length(ids), length(intersect(ids, existing_files)),
                      length(intersect(ids, unresolvable_soil_ids)), SOIL_SOURCE))
      combine_sol_files_local(individual_sol_output_folder, soilfile_DSSAT)
    } else {
      repeat {
        .soil_fn(gridfile, soilfile_CSV, individual_sol_output_folder, SOIL_CORES,
                 POINT_ID_COLUMN, LAT_COLUMN, LONG_COLUMN, format_SQL_in_statement)

        clean_invalid_soils(individual_sol_output_folder, ids)
        combine_sol_files_local(individual_sol_output_folder, soilfile_DSSAT)
        
        retry_count <- retry_count + 1
        
        clean_invalid_soils(individual_sol_output_folder, ids)

        # Refresh failure harvest
        if (file.exists(soil_fail_csv)) {
          tryCatch({
            fdf <- utils::read.csv(soil_fail_csv, stringsAsFactors = FALSE, colClasses = "character")
            if (nrow(fdf) > 0 && "ID" %in% names(fdf)) {
              p_ids <- as.character(fdf$ID)
              p_rsn <- if ("reason" %in% names(fdf)) as.character(fdf$reason) else rep("no_soil_coverage", length(p_ids))
              save_unresolvable_point_ids(soil_unresolvable_file, p_ids, p_rsn)
              unresolvable_soil_ids <- load_soil_exclusions(soil_unresolvable_file)
            }
          }, error = function(e) {})
        }

        existing_files <- tools::file_path_sans_ext(list.files(individual_sol_output_folder, pattern = "\\.SOL$"))
        accounted_ids <- union(existing_files, unresolvable_soil_ids)
        missing_ids <- setdiff(ids, accounted_ids)
        missing_count <- length(missing_ids)

        if (missing_count == 0) {
          if (length(unresolvable_soil_ids) > 0) {
            message(sprintf("%s: %d valid profile(s) ready; %d unresolvable point(s) recorded in %s.",
                            SOIL_SOURCE, length(intersect(ids, existing_files)),
                            length(intersect(ids, unresolvable_soil_ids)), basename(soil_unresolvable_file)))
          }
          break
        } else if (retry_count < max_retries) {
          message(sprintf("%s: %d profiles missing%s. Retrying %d/%d...",
                          SOIL_SOURCE,
                          missing_count,
                          if (CHECK_SOIL_DOWNLOADS) "/invalid" else "",
                          retry_count,
                          max_retries))
        } else {
          save_unresolvable_point_ids(soil_unresolvable_file, missing_ids,
                                      paste0("failed_after_", max_retries, "_retries"))
          warning(sprintf("%s: %d profile(s) still missing%s after %d retries. Missing IDs recorded as unresolvable and skipped during DSSAT execution.",
                          SOIL_SOURCE,
                          missing_count,
                          if (CHECK_SOIL_DOWNLOADS) "/invalid" else "",
                          max_retries))
          break
        }
      }
    }
    
  } else if (SOIL_SOURCE %in% c("SOILGRIDS_10K", "AGMIP")) {
    if (!file.exists(EXTERNAL_SOIL_FILE)) stop("External soil file not found.")
    .external_sol_fn <- if (SOIL_SOURCE == "AGMIP") process_soils_agmip else process_soils_soilgrids
    .external_sol_fn(gridfile, EXTERNAL_SOIL_FILE, soilfile_CSV,
                     output_sol_dir = individual_sol_output_folder,
                     id_col = POINT_ID_COLUMN)
  } else if (SOIL_SOURCE == "SOILGRIDS_ONLINE") {
    if (nzchar(SOILGRIDS_CACHE_DIR)) {
      if (!"prepare_soilgrids_cache" %in% getNamespaceExports("cropmodeldata"))
        stop("Installed cropmodeldata lacks SoilGrids cache integration; install the updated package.")
      cropmodeldata::prepare_soilgrids_cache(gridfile, SOILGRIDS_CACHE_DIR,
        download=SOILGRIDS_CACHE_DOWNLOAD, scope=SOILGRIDS_CACHE_SCOPE,
        bbox=SOILGRIDS_CACHE_BBOX, buffer_degrees=SOILGRIDS_CACHE_BUFFER_DEGREES)
    }

    ids <- as.character(gridfile[[POINT_ID_COLUMN]])
    clean_invalid_soils(individual_sol_output_folder, ids)
    sg_log <- file.path(individual_sol_output_folder, "soil_processing_errors.log")
    # Historical SKIPPED records may be transient raster-read failures.
    # Only load_soil_exclusions() can classify a point as permanent.
    existing_files <- tools::file_path_sans_ext(list.files(individual_sol_output_folder, pattern = "\\.SOL$"))
    accounted_ids <- union(existing_files, unresolvable_soil_ids)
    missing_mask <- !(ids %in% accounted_ids)
    points_to_process <- gridfile[missing_mask, ]
    
    if (nrow(points_to_process) == 0) {
      message(sprintf("All %d online soil profiles are accounted for (%d valid .SOL, %d unresolvable). Skipping SoilGrids processing.",
                      length(ids), length(intersect(ids, existing_files)),
                      length(intersect(ids, unresolvable_soil_ids))))
    } else {
      USE_REST_API <<- (SOILGRIDS_MODE != "VRT")
      message(sprintf("SoilGrids online mode: %s. Processing %d missing points...",
                      if (SOILGRIDS_MODE == "VRT") "VRT" else "REST API", nrow(points_to_process)))
                      
      max_retries <- max(1L, SOIL_DOWNLOAD_RETRIES)
      retry_count <- 0
      
      while (nrow(points_to_process) > 0 && retry_count < max_retries) {
        if (retry_count > 0) {
          message(sprintf("Retry %d/%d: Fetching %d failed online soil points...",
                          retry_count, max_retries, nrow(points_to_process)))
        }
        
        ok <- tryCatch({
          process_soils_soilgrids_online(points_to_process, soilfile_CSV,
                                         output_sol_dir = individual_sol_output_folder,
                                         id_col = POINT_ID_COLUMN)
          TRUE
        }, error = function(e) {
          warning(sprintf("SoilGrids online extraction failed for this retry batch (%d point(s)): %s",
                          nrow(points_to_process), conditionMessage(e)))
          FALSE
        })
        
        retry_count <- retry_count + 1
        
        ids_left <- as.character(points_to_process[[POINT_ID_COLUMN]])
        clean_invalid_soils(individual_sol_output_folder, ids_left)
        existing_left <- tools::file_path_sans_ext(list.files(individual_sol_output_folder, pattern = "\\.SOL$"))
        accounted_left <- union(existing_left, unresolvable_soil_ids)
        points_to_process <- points_to_process[!(ids_left %in% accounted_left), ]
      }
      
      if (nrow(points_to_process) > 0) {
        save_unresolvable_point_ids(soil_unresolvable_file, points_to_process[[POINT_ID_COLUMN]],
                                    paste0("failed_after_", max_retries, "_retries"))
        warning(sprintf("Failed to successfully download soil data for %d points after %d retries.",
                        nrow(points_to_process), max_retries))
      }
    }

    valid_online_ids <- tools::file_path_sans_ext(list.files(individual_sol_output_folder, pattern = "\\.SOL$"))
    valid_online_ids <- intersect(ids, valid_online_ids)
    missing_online_ids <- setdiff(ids, valid_online_ids)
    if (length(valid_online_ids) == 0) {
      stop("SOILGRIDS_ONLINE produced no valid .SOL files. Check SoilGrids connectivity, coordinates, or try SOILGRIDS_10K / SSURGO.",
           call. = FALSE)
    }
    if (length(missing_online_ids) > 0) {
      message(sprintf("SOILGRIDS_ONLINE: %d/%d valid profile(s) available; missing IDs will be skipped during DSSAT execution: %s",
                      length(valid_online_ids), length(ids),
                      paste(head(missing_online_ids, 20), collapse = ", ")))
    }
    
    # Always write/rebuild the complete CSV mapping since we might have run a subset
    mapping_df <- data.frame(ID = gridfile[[POINT_ID_COLUMN]], SOIL_ID = gridfile[[POINT_ID_COLUMN]])
    colnames(mapping_df)[1] <- POINT_ID_COLUMN
    write.csv(mapping_df, soilfile_CSV, row.names = FALSE)

  } else if (SOIL_SOURCE == "POLARIS") {
    # POLARIS = 30 m probabilistic disaggregation of SSURGO (CONUS). Same output
    # contract as SOILGRIDS_ONLINE: one .SOL per point named by point ID + a CSV,
    # streamed via GDAL /vsicurl. Water limits come from POLARIS's van Genuchten
    # curve (stat=p50 deterministic). Resume by skipping points already on disk.
    ids <- as.character(gridfile[[POINT_ID_COLUMN]])
    clean_invalid_soils(individual_sol_output_folder, ids)
    existing_files <- tools::file_path_sans_ext(
      list.files(individual_sol_output_folder, pattern = "\\.SOL$"))
    accounted_ids <- union(existing_files, unresolvable_soil_ids)
    points_to_process <- gridfile[!(ids %in% accounted_ids), ]

    if (nrow(points_to_process) == 0) {
      message(sprintf("All %d POLARIS soil profiles are accounted for (%d valid .SOL, %d unresolvable). Skipping POLARIS processing.",
                      length(ids), length(intersect(ids, existing_files)),
                      length(intersect(ids, unresolvable_soil_ids))))
    } else {
      message(sprintf("POLARIS (statistic=%s): processing %d missing point(s)...",
                      POLARIS_STAT, nrow(points_to_process)))
      tryCatch({
        process_soils_polaris(points_to_process, soilfile_CSV,
                              output_sol_dir = individual_sol_output_folder,
                              id_col = POINT_ID_COLUMN,
                              stat = POLARIS_STAT, cache_dir = POLARIS_CACHE_DIR)
      }, error = function(e) {
        warning(sprintf("POLARIS extraction failed for this batch (%d point(s)): %s",
                        nrow(points_to_process), conditionMessage(e)))
      })
      clean_invalid_soils(individual_sol_output_folder, ids)
      # Mark points that still failed as unresolvable
      new_existing <- tools::file_path_sans_ext(
        list.files(individual_sol_output_folder, pattern = "\\.SOL$"))
      failed_ids <- setdiff(points_to_process[[POINT_ID_COLUMN]], new_existing)
      if (length(failed_ids) > 0) {
        remove_unresolvable_point_ids(soil_unresolvable_file, failed_ids)
        message(sprintf("POLARIS retryable missing profiles: %d", length(failed_ids)))
      }
    }

    valid_ids <- intersect(ids, tools::file_path_sans_ext(
      list.files(individual_sol_output_folder, pattern = "\\.SOL$")))
    if (length(valid_ids) == 0) {
      stop("POLARIS produced no valid .SOL files. Check connectivity, coordinates (CONUS only), or try SSURGO.",
           call. = FALSE)
    }
    missing_ids <- setdiff(ids, valid_ids)
    if (length(missing_ids) > 0) {
      message(sprintf("POLARIS: %d/%d valid profile(s) available; missing IDs will be skipped: %s",
                      length(valid_ids), length(ids),
                      paste(head(missing_ids, 20), collapse = ", ")))
    }
    mapping_df <- data.frame(ID = gridfile[[POINT_ID_COLUMN]], SOIL_ID = gridfile[[POINT_ID_COLUMN]])
    colnames(mapping_df)[1] <- POINT_ID_COLUMN
    write.csv(mapping_df, soilfile_CSV, row.names = FALSE)

  } else if (SOIL_SOURCE == "HWSD") {
    process_soils_hwsd(gridfile, HWSD_RASTER_FILE, HWSD_DB_FILE,
                       output_csv_path = soilfile_CSV,
                       output_sol_dir = individual_sol_output_folder,
                       id_col = POINT_ID_COLUMN,
                       lat_col = LAT_COLUMN, long_col = LONG_COLUMN)
  } else if (SOIL_SOURCE == "HIHYDROSOIL") {
    process_soils_hihydrosoil(gridfile, HIHYDROSOIL_RASTER_DIR,
                              output_csv_path = soilfile_CSV,
                              output_sol_dir = individual_sol_output_folder,
                              id_col = POINT_ID_COLUMN,
                              lat_col = LAT_COLUMN, long_col = LONG_COLUMN)
  } else if (SOIL_SOURCE == "SLGA") {
    process_soils_slga(gridfile, SLGA_RASTER_DIR,
                       output_csv_path = soilfile_CSV,
                       output_sol_dir = individual_sol_output_folder,
                       id_col = POINT_ID_COLUMN,
                       lat_col = LAT_COLUMN, long_col = LONG_COLUMN)
  } else if (SOIL_SOURCE == "WISE30SEC") {
    process_soils_wise30sec(gridfile, WISE30SEC_RASTER_DIR,
                            output_csv_path = soilfile_CSV,
                            output_sol_dir = individual_sol_output_folder,
                            id_col = POINT_ID_COLUMN,
                            lat_col = LAT_COLUMN, long_col = LONG_COLUMN)
  } else if (SOIL_SOURCE == "WOSIS") {
    process_soils_wosis(gridfile, WOSIS_PROFILE_CSV,
                        output_csv_path = soilfile_CSV,
                        output_sol_dir = individual_sol_output_folder,
                        id_col = POINT_ID_COLUMN,
                        lat_col = LAT_COLUMN, long_col = LONG_COLUMN)
  } else { stop("Unknown SOIL_SOURCE") }

  apply_soil_repairs <- function(sol_dir, target_ids = NULL, combined_sol = NULL) {
    if (!isTRUE(REPAIR_SOIL_PROFILES)) return(invisible(NULL))
    targets <- character(0)
    if (nzchar(sol_dir) && dir.exists(sol_dir)) {
      if (is.null(target_ids)) {
        targets <- sort(list.files(sol_dir, pattern = "\\.SOL$", full.names = TRUE))
      } else {
        cand <- file.path(sol_dir, paste0(unique(as.character(target_ids)), ".SOL"))
        targets <- cand[file.exists(cand)]
      }
    }
    log_dir <- if (nzchar(sol_dir) && dir.exists(sol_dir)) sol_dir else dirname(combined_sol)
    repair_log <- file.path(log_dir, "soil_repair.log")
    tmp_dir <- tempfile("soil_repair_")
    dir.create(tmp_dir, recursive = TRUE, showWarnings = FALSE)
    on.exit(unlink(tmp_dir, recursive = TRUE, force = TRUE), add = TRUE)

    repaired_files <- 0L
    total_changes <- 0L
    failed_files <- 0L
    log_lines <- character(0)

    repair_one <- function(src_path) {
      out_path <- file.path(tmp_dir, basename(src_path))
      res <- tryCatch(
        cropmodeldata::repair_input_quality(
          src_path, "soil", output_path = out_path,
          policy = SOIL_REPAIR_POLICY, in_place = FALSE
        ),
        error = function(e) list(.err = conditionMessage(e))
      )
      if (!is.null(res$.err)) {
        failed_files <<- failed_files + 1L
        log_lines <<- c(log_lines, sprintf("%s: ERROR %s", basename(src_path), res$.err))
        return(invisible(NULL))
      }
      n_changes <- length(res$changes)
      if (n_changes > 0L && file.exists(out_path)) {
        file.copy(out_path, src_path, overwrite = TRUE)
        # The hydraulics record names the file it describes by its hash.
        records <- paste0(c(out_path, src_path), ".hydraulics.json")
        if (all(file.exists(records))) file.copy(records[1], records[2], overwrite = TRUE)
        repaired_files <<- repaired_files + 1L
        total_changes <<- total_changes + n_changes
        log_lines <<- c(log_lines, sprintf("%s: %d change(s)", basename(src_path), n_changes))
      }
    }

    for (src in targets) repair_one(src)

    if (!is.null(combined_sol) && nzchar(combined_sol)) {
      if (length(targets) > 0L) {
        all_sol <- sort(list.files(sol_dir, pattern = "\\.SOL$", full.names = TRUE))
        out_con <- file(combined_sol, open = "wt", encoding = "UTF-8")
        tryCatch({
          cat("*SOILS: Combined\n", file = out_con)
          for (f in all_sol) {
            ls <- readLines(f, warn = FALSE, encoding = "UTF-8")
            starts <- grep("^\\*", ls)
            if (length(starts) > 0L) {
              start <- if (length(starts) >= 2L && grepl("^\\*SOILS", ls[starts[1L]], ignore.case = TRUE)) starts[2L] else starts[1L]
              writeLines(ls[start:length(ls)], out_con)
            }
          }
        }, finally = close(out_con))
      } else if (file.exists(combined_sol)) {
        repair_one(combined_sol)
      }
    }

    if (length(log_lines) > 0L) {
      cat(paste0(log_lines, "\n"), file = repair_log, append = TRUE)
    }
    message(sprintf(
      "Soil profile repair complete: %d file(s) modified (%d change(s)), %d failed. Log: %s",
      repaired_files, total_changes, failed_files, repair_log
    ))
  }

  if (isTRUE(REPAIR_SOIL_PROFILES)) {
    .combined_target <- if ((SOIL_SOURCE %in% PER_POINT_SOIL) || file.exists(soilfile_DSSAT)) soilfile_DSSAT else NULL
    apply_soil_repairs(
      sol_dir = individual_sol_output_folder,
      target_ids = as.character(gridfile[[POINT_ID_COLUMN]]),
      combined_sol = .combined_target
    )
  }
  warn_soil_pore_space(individual_sol_output_folder, as.character(gridfile[[POINT_ID_COLUMN]]))
}

#-----------------------------------------------------------------------
# STEP 2: WEATHER DATA
#-----------------------------------------------------------------------
cropmodeldata::release_input_lock(.input_soil_lock)
message("STEP 2: DOWNLOADING WEATHER DATA")
output_dir <- file.path(CENTRAL_WEATHER_DIR, WEATHER_DIR_NAME)
.input_weather_lock <- cropmodeldata::acquire_input_lock(output_dir)
apply_weather_repairs <- function(target_ids = NULL) {
  if (!dir.exists(output_dir)) return()
  repair_log <- file.path(output_dir, "weather_repair.log")

  # Mark a message when problems remain or a file could not be read.
  flag <- function(summary) {
    unread <- length(unique(summary$file[startsWith(as.character(summary$status), "skipped")]))
    if (!unread && !sum(summary$unrepaired_count, na.rm = TRUE)) return("")
    paste0("WARNING: ", if (unread) sprintf("%d file(s) without a readable daily table were skipped. ", unread))
  }

  if (REPAIR_WEATHER_MISSING_VALUES) {
    repair_summary <- cropmodeldata::repair_weather_missing_values(
      weather_dir = output_dir,
      ids = target_ids,
      max_gap_days = WEATHER_REPAIR_MAX_GAP_DAYS,
      window_days = WEATHER_REPAIR_WINDOW_DAYS,
      variables = WEATHER_REPAIR_VARIABLES,
      log_file = repair_log
    )
    repaired_values <- sum(repair_summary$repaired_count, na.rm = TRUE)
    unrepaired_values <- sum(repair_summary$unrepaired_count, na.rm = TRUE)
    message(sprintf(
      "%sWeather missing-value repair complete: %d value(s) repaired; %d missing value(s) left unrepaired. Log: %s",
      flag(repair_summary), repaired_values, unrepaired_values, repair_log
    ))
  }

  if (REPAIR_WEATHER_DATE_GAPS) {
    repair_summary <- cropmodeldata::repair_weather_date_gaps(
      weather_dir = output_dir,
      ids = target_ids,
      max_gap_days = WEATHER_REPAIR_MAX_GAP_DAYS,
      window_days = WEATHER_REPAIR_WINDOW_DAYS,
      variables = WEATHER_REPAIR_VARIABLES,
      log_file = repair_log
    )
    repaired_values <- sum(repair_summary$repaired_count, na.rm = TRUE)
    unrepaired_values <- sum(repair_summary$unrepaired_count, na.rm = TRUE)
    message(sprintf(
      "%sWeather date-gap repair complete: %d missing day row(s) inserted; %d missing day row(s) left unrepaired. Log: %s",
      flag(repair_summary), repaired_values, unrepaired_values, repair_log
    ))
  }

  if (REPAIR_WEATHER_TEMPERATURE_INVERSIONS) {
    repair_summary <- cropmodeldata::repair_weather_temperature_inversions(
      weather_dir = output_dir,
      ids = target_ids,
      max_gap_days = WEATHER_REPAIR_MAX_GAP_DAYS,
      window_days = WEATHER_REPAIR_WINDOW_DAYS,
      log_file = repair_log,
      method = WEATHER_REPAIR_INVERSION_METHOD,
      max_inversion_c = WEATHER_REPAIR_MAX_INVERSION_C
    )
    repaired_values <- sum(repair_summary$repaired_count, na.rm = TRUE)
    unrepaired_values <- sum(repair_summary$unrepaired_count, na.rm = TRUE)
    message(sprintf(
      "%sWeather Tmax/Tmin inversion repair complete (%s, max_inversion_c=%.2f): %d day(s) repaired; %d inversion day(s) left unrepaired. Log: %s",
      flag(repair_summary), WEATHER_REPAIR_INVERSION_METHOD, WEATHER_REPAIR_MAX_INVERSION_C,
      repaired_values, unrepaired_values, repair_log
    ))
  }
}

# --- SMART RESUME BLOCK ---
ids <- as.character(gridfile[[POINT_ID_COLUMN]])

# Run configured repairs on existing files before validation
if (dir.exists(output_dir)) {
  apply_weather_repairs(ids)
}


# Completion exclusions exist even when weather download is disabled.
weather_unresolvable_file <- file.path(output_dir,"unresolvable_points.json")
weather_retryable_file <- file.path(output_dir,"retryable_weather_points.json")
unresolvable_weather_ids <- load_weather_exclusions(weather_unresolvable_file)
if (RUN_STEP_2_WEATHER) {
  dir.create(CENTRAL_WEATHER_DIR, showWarnings = FALSE, recursive = TRUE)
  
  # Uses new naming: [Location]_[Res]_[Source]
  if (!dir.exists(output_dir)) dir.create(output_dir, recursive = TRUE)
  
  weather_unresolvable_file <- file.path(output_dir, "unresolvable_points.json")
  weather_retryable_file <- file.path(output_dir, "retryable_weather_points.json")
  unresolvable_weather_ids <- if (REEVALUATE_UNRESOLVABLE_WEATHER) character(0) else load_weather_exclusions(weather_unresolvable_file)

  if (CHECK_WEATHER_DOWNLOADS) {
    message("Verifying existing weather files for validity...")
    valid_mask <- vapply(ids, function(id) {
      is_wth_valid(id, output_dir, WEATHER_END_YEAR)
    }, logical(1))

    now_valid_ids <- ids[valid_mask]
    if (length(now_valid_ids) > 0) {
      remove_unresolvable_point_ids(weather_unresolvable_file, now_valid_ids)
      remove_unresolvable_point_ids(weather_retryable_file, now_valid_ids)
      unresolvable_weather_ids <- setdiff(unresolvable_weather_ids, now_valid_ids)
    }

    missing_mask <- !valid_mask
    invalid_existing <- ids[missing_mask & !(ids %in% unresolvable_weather_ids) & file.exists(file.path(output_dir, paste0(ids, ".WTH")))]
    if (length(invalid_existing) > 0) {
      message(sprintf("Deleting %d invalid existing weather file(s) before retry: %s",
                      length(invalid_existing), paste(head(invalid_existing, 20), collapse = ", ")),
              if (length(invalid_existing) > 20) sprintf(" ... (+%d more)", length(invalid_existing) - 20) else "")
      unlink(file.path(output_dir, paste0(invalid_existing, ".WTH")), force = TRUE)
    }
  } else {
    existing_files <- tools::file_path_sans_ext(list.files(output_dir, pattern = "\\.WTH$"))
    accounted <- union(existing_files, unresolvable_weather_ids)
    missing_mask <- !(ids %in% accounted)
  }
  points_to_process <- gridfile[missing_mask & !(ids %in% unresolvable_weather_ids), ]
  
  if (nrow(points_to_process) == 0) {
    existing_wth <- tools::file_path_sans_ext(list.files(output_dir, pattern = "\\.WTH$"))
    message(sprintf("All %d weather files are accounted for (%d valid .WTH, %d unresolvable). Skipping weather processing.",
                    length(ids), length(intersect(ids, existing_wth)), length(intersect(ids, unresolvable_weather_ids))))
  } else {
    log_file <- file.path(output_dir, "download_errors.log")
    
    max_retries <- max(1L, WEATHER_DOWNLOAD_RETRIES)
    retry_count <- 0
    
    while (nrow(points_to_process) > 0 && retry_count < max_retries) {
      if (retry_count > 0) {
        message(sprintf("Retry %d/%d: Downloading %d failed/incomplete weather points...", 
                        retry_count, max_retries, nrow(points_to_process)))
      } else {
        message(sprintf("Processing %d weather points...", nrow(points_to_process)))
      }
      
      common_args <- list(shapefile = points_to_process, 
                          start_year = WEATHER_START_YEAR, 
                          end_year = WEATHER_END_YEAR, 
                          output_dir = output_dir, 
                          id_col = POINT_ID_COLUMN, 
                          lat_col = LAT_COLUMN, 
                          lon_col = LONG_COLUMN, 
                          n_cores = WEATHER_CORES, 
                          log_file = log_file)
      
      tryCatch({
      if (WEATHER_SOURCE == "DAYMET") do.call(process_weather_daymet, common_args)
      else if (WEATHER_SOURCE == "NASA_POWER") do.call(process_weather_nasapower, common_args)
      else if (WEATHER_SOURCE == "GRIDMET") do.call(process_weather_gridmet, c(common_args, list(gridmet_cache_dir = GRIDMET_CACHE_DIR)))
      else if (WEATHER_SOURCE == "OPEN_METEO") do.call(process_weather_openmeteo, common_args)
      else if (WEATHER_SOURCE == "NASA_POWER_CHIRPS") {
        CHIRPS_RESOLUTION <<- if (exists("CHIRPS_RESOLUTION")) CHIRPS_RESOLUTION else "p25"
        do.call(process_weather_nasapower_chirps,
                c(common_args, list(chirps_cache_dir = CHIRPS_CACHE_DIR,
                                    timeout = CHIRPS_DOWNLOAD_TIMEOUT)))
      }
      else if (WEATHER_SOURCE == "NASA_POWER_CHIRPS_V3") {
        if (!is.null(CHIRPS_V3_MONTHS)) {
          message(sprintf("CHIRPS v3 month subset enabled: %s. NASA POWER rainfall fills other months.",
                          paste(CHIRPS_V3_MONTHS, collapse = ",")))
        }
        do.call(process_weather_nasapower_chirps_v3,
                c(common_args, list(chirps_cache_dir = CHIRPS_V3_CACHE_DIR,
                                    chirps_product = CHIRPS_V3_PRODUCT,
                                    chirps_stream = CHIRPS_V3_STREAM,
                                    chirps_fetch_mode = CHIRPS_V3_FETCH_MODE,
                                    chirps_resolution = CHIRPS_V3_RESOLUTION,
                                    chirps_months = CHIRPS_V3_MONTHS,
                                    chirps_gee_project = CHIRPS_GEE_PROJECT,
                                    timeout = CHIRPS_DOWNLOAD_TIMEOUT)))
      }
      else if (WEATHER_SOURCE == "AGERA5")
        {
          agera5_args <- common_args
          agera5_args$n_cores <- AGERA5_MAX_CONCURRENT_REQUESTS
          do.call(process_weather_agera5, c(agera5_args, list(
            agera5_cache_dir = AGERA5_CACHE_DIR,
            agera5_backend = AGERA5_BACKEND,
            agera5_data_format = AGERA5_DATA_FORMAT,
            agera5_timeseries_chunk_degrees = AGERA5_TIMESERIES_CHUNK_DEGREES,
            cache_only = AGERA5_CACHE_ONLY
          )))
        }
      else if (WEATHER_SOURCE == "DWD")
        do.call(process_weather_dwd, c(common_args, list(dwd_cache_dir = DWD_CACHE_DIR)))
      else if (WEATHER_SOURCE == "EOBS")
        do.call(process_weather_eobs, c(common_args, list(eobs_nc_dir = EOBS_NC_DIR,
                                                          eobs_cache_dir = EOBS_CACHE_DIR,
                                                          eobs_use_cds = EOBS_USE_CDS, eobs_version = EOBS_VERSION)))
      else if (WEATHER_SOURCE == "XAVIER")
        do.call(process_weather_xavier, c(common_args, list(xavier_nc_dir = XAVIER_NC_DIR)))
      else if (WEATHER_SOURCE == "CMFD")
        do.call(process_weather_cmfd, c(common_args, list(cmfd_nc_dir = CMFD_NC_DIR)))
      else if (WEATHER_SOURCE == "CHELSA_W5E5")
        do.call(process_weather_chelsa_w5e5, c(common_args, list(chelsa_nc_dir = CHELSA_NC_DIR)))
      else if (WEATHER_SOURCE == "AGMERRA")
        do.call(process_weather_agmerra, c(common_args, list(agmerra_nc_dir = AGMERRA_NC_DIR)))
      else if (WEATHER_SOURCE == "AGCFSR")
        do.call(process_weather_agcfsr, c(common_args, list(agcfsr_nc_dir = AGCFSR_NC_DIR)))
      else if (WEATHER_SOURCE == "SILO")
        do.call(process_weather_silo, c(common_args, list(silo_nc_dir = SILO_NC_DIR)))
      else if (WEATHER_SOURCE == "PRISM")
        do.call(process_weather_prism, c(common_args, list(prism_cache_dir = PRISM_CACHE_DIR,
                                                         backend = PRISM_BACKEND, srad_method = PRISM_SRAD_METHOD, point_chunk_size = PRISM_POINT_CHUNK_SIZE)))
      else if (WEATHER_SOURCE == "MSWX")
        do.call(process_weather_mswx, c(common_args, list(mswx_nc_dir = MSWX_NC_DIR)))
      else if (WEATHER_SOURCE == "MSWEP")
        do.call(process_weather_mswep, c(common_args, list(mswep_nc_dir = MSWEP_NC_DIR)))
      else if (WEATHER_SOURCE == "CRUJRA")
        do.call(process_weather_crujra, c(common_args, list(crujra_nc_dir = CRUJRA_NC_DIR)))
      else if (WEATHER_SOURCE == "TERRACLIMATE")
        do.call(process_weather_terraclimate, c(common_args, list(terraclimate_nc_dir = TERRACLIMATE_NC_DIR)))

      }, error = function(e) {
        # Catch only transient provider failures. Configuration/logic errors stay fatal.
        transient <- inherits(e, "dssat_connectivity_error") ||
          cropmodeldata:::.provider_transient(e)
        if (!transient) stop(e)
        msg <- sprintf("Weather provider %s attempt %d/%d interrupted: %s. Rechecking completed files before retry.",
                       WEATHER_SOURCE, retry_count + 1L, max_retries, conditionMessage(e))
        write(msg, file = log_file, append = TRUE)
        warning(msg, call. = FALSE)
      })

      retry_count <- retry_count + 1
      
      .outcomes <- cropmodeldata::provider_outcomes(output_dir)
      .outside <- as.character(points_to_process[[POINT_ID_COLUMN]])
      .outside <- .outside[vapply(.outside, function(id) isTRUE(.outcomes[[id]]$status %in% c("outside_coverage", "no_data")), logical(1))]
      if (length(.outside)) {
        save_unresolvable_point_ids(weather_unresolvable_file, .outside, "outside_coverage")
        remove_unresolvable_point_ids(weather_retryable_file, .outside)
        unresolvable_weather_ids <- union(unresolvable_weather_ids, .outside)
        points_to_process <- points_to_process[!as.character(points_to_process[[POINT_ID_COLUMN]]) %in% .outside,,drop=FALSE]
      }

      # Run configured repairs on newly written points before checking validity
      apply_weather_repairs(points_to_process[[POINT_ID_COLUMN]])

      if (CHECK_WEATHER_DOWNLOADS) {
        ids_left <- as.character(points_to_process[[POINT_ID_COLUMN]])
        valid_mask <- vapply(ids_left, function(id) {
          is_wth_valid(id, output_dir, WEATHER_END_YEAR)
        }, logical(1))

        now_valid_ids <- ids_left[valid_mask]
        if (length(now_valid_ids) > 0) {
          remove_unresolvable_point_ids(weather_unresolvable_file, now_valid_ids)
          remove_unresolvable_point_ids(weather_retryable_file, now_valid_ids)
          unresolvable_weather_ids <- setdiff(unresolvable_weather_ids, now_valid_ids)
        }

        points_to_process <- points_to_process[!valid_mask & !(ids_left %in% unresolvable_weather_ids), ]

        # Provider writers deliberately skip an existing path. Remove only the
        # files that just failed validation before another attempt; otherwise
        # every advertised retry is a no-op against the same invalid cache.
        if (nrow(points_to_process) > 0 && retry_count < max_retries) {
          retry_ids <- as.character(points_to_process[[POINT_ID_COLUMN]])
          retry_paths <- file.path(output_dir, paste0(retry_ids, ".WTH"))
          retry_paths <- retry_paths[file.exists(retry_paths)]
          if (length(retry_paths) > 0) unlink(retry_paths, force = TRUE)
        }
      } else {
        existing_files <- tools::file_path_sans_ext(list.files(output_dir, pattern = "\\.WTH$"))
        ids_left <- as.character(points_to_process[[POINT_ID_COLUMN]])
        accounted_left <- union(existing_files, unresolvable_weather_ids)
        points_to_process <- points_to_process[!(ids_left %in% accounted_left), ]
      }
    }
    
    if (nrow(points_to_process) > 0) {
      recorded <- save_unresolvable_point_ids(weather_retryable_file, points_to_process[[POINT_ID_COLUMN]],
                                  rep(paste0("failed_after_", max_retries, "_retries"), nrow(points_to_process)))
      if (!isTRUE(recorded)) stop("Could not save retryable weather failure records")
      remove_unresolvable_point_ids(weather_unresolvable_file, points_to_process[[POINT_ID_COLUMN]])
      warning(sprintf("Retryable failure to download weather data for %d points after %d retries. Recorded in %s and skipped during DSSAT execution.",
                      nrow(points_to_process), max_retries, basename(weather_retryable_file)))
    }
  }
}

if (AUDIT_WEATHER_QUALITY) {
  if (dir.exists(output_dir)) {
    ids <- as.character(gridfile[[POINT_ID_COLUMN]])
    repair_log <- file.path(output_dir, "weather_repair.log")
    audit_csv <- file.path(output_dir, "weather_quality_audit.csv")
    audit_summary <- cropmodeldata::audit_weather_quality(
      weather_dir = output_dir,
      ids = ids,
      audit_csv = audit_csv,
      flatline_days = WEATHER_QUALITY_FLATLINE_DAYS,
      log_file = repair_log
    )
    message(sprintf(
      "Weather QA audit complete: %d finding row(s). Audit CSV: %s",
      nrow(audit_summary), audit_csv
    ))
  } else {
    warning(sprintf(
      "audit_weather_quality is TRUE, but weather directory does not exist: %s",
      output_dir
    ))
  }
}

# === WEATHER EXTENSION LOGIC (PARALLEL) ===
if (EXTEND_WEATHER_DATA) {
  if (dir.exists(output_dir)) {
    all_wth_files <- list.files(output_dir, pattern = "\\.WTH$", full.names = TRUE)
    message("Checking which files need extension...")
    
    files_to_extend <- Filter(function(f) {
      tryCatch({
        last_line <- tail(readLines(f, n = -1, encoding = "UTF-8"), 1)
        if (length(last_line) == 0) return(TRUE) 
        last_date_str <- regmatches(last_line, regexpr("^\\s*\\d+", last_line))
        if (length(last_date_str) == 0) return(TRUE)
        last_date_num <- as.numeric(last_date_str)
        if (last_date_num > 99999) last_year <- floor(last_date_num / 1000) 
        else {
          yr_short <- floor(last_date_num / 1000)
          last_year <- ifelse(yr_short < 80, 2000 + yr_short, 1900 + yr_short)
        }
        return(last_year <= WEATHER_END_YEAR)
      }, error = function(e) TRUE) 
    }, all_wth_files)
    
    if(length(files_to_extend) > 0) {
      message(sprintf("Running Fast Extension on %d files...", length(files_to_extend)))
      cl <- makeCluster(WEATHER_CORES)
      #clusterExport(cl, c("extend_weather_smart_single", "WEATHER_REFERENCE_YEAR"), envir = environment())
      #clusterEvalQ(cl, library(zoo)) 
      #parLapply(cl, files_to_extend, function(f) {
      #  extend_weather_smart_single(f, WEATHER_REFERENCE_YEAR)
      #})
      # Export the new function and parameters into the cluster
      clusterExport(cl, c("extend_weather_repeat_single_ignore_partial", 
                          "WEATHER_REFERENCE_YEAR",
                          "WEATHER_END_YEAR", 
                          "WEATHER_START_YEAR"), 
                    envir = environment())
      clusterEvalQ(cl, { library(zoo) }) 
      
      # Choose reference start/end years (assumes WEATHER_START_YEAR..WEATHER_REFERENCE_YEAR inclusive is your historic block)
      #ref_start_year <- WEATHER_START_YEAR
      #ref_end_year   <- WEATHER_REFERENCE_YEAR   # e.g., 1984..2025 if WEATHER_REFERENCE_YEAR == 2025
      
      #parLapply(cl, files_to_extend, function(f) {
      # call the new repeater: f, ref_start, ref_end, target_end_year
      #  extend_weather_repeat_single(f, ref_start_year, ref_end_year, WEATHER_END_YEAR)
      #})
      parLapply(cl, files_to_extend, function(f) {
        extend_weather_repeat_single_ignore_partial(
          f,
          ref_start_year = WEATHER_START_YEAR,
          ref_end_year   = WEATHER_REFERENCE_YEAR,
          target_end_year = WEATHER_END_YEAR
        )
      })
      
      stopCluster(cl)
    } else {
      message("All files appear to be already extended.")
    }
  } else {
    warning(sprintf(
      "extend_weather_data is TRUE, but weather directory does not exist: %s",
      output_dir
    ))
  }
}

cropmodeldata::release_input_lock(.input_weather_lock)
if (DOWNLOAD_ONLY) {
  coverage <- list()
  point_ids <- as.character(gridfile[[POINT_ID_COLUMN]])
  if (RUN_STEP_1_SOILS) {
    valid <- vapply(point_ids, function(id) is.null(soil_file_issue(
      file.path(individual_sol_output_folder, paste0(id, ".SOL")))), logical(1))
    excluded <- point_ids %in% load_soil_exclusions(soil_unresolvable_file) & !valid
    coverage$soil <- list(source = SOIL_SOURCE, expected = length(point_ids), valid = sum(valid),
                          excluded = sum(excluded), retryable = sum(!valid & !excluded))
  }
  if (RUN_STEP_2_WEATHER) {
    valid <- vapply(point_ids, function(id) is_wth_valid(id, output_dir, WEATHER_END_YEAR), logical(1))
    excluded <- point_ids %in% load_weather_exclusions(weather_unresolvable_file) & !valid
    coverage$weather <- list(source = WEATHER_SOURCE, expected = length(point_ids), valid = sum(valid),
                             excluded = sum(excluded), retryable = sum(!valid & !excluded))
  }
  for (kind in names(coverage)) {
    x <- coverage[[kind]]
    message(sprintf("Input coverage %s/%s: %d/%d valid, %d excluded, %d retryable",
      kind, x$source, x$valid, x$expected, x$excluded, x$retryable))
  }
  status_path <- Sys.getenv("DSSAT_INPUT_STATUS_FILE", "")
  if (nzchar(status_path)) {
    tmp <- paste0(status_path, ".tmp-", Sys.getpid())
    jsonlite::write_json(coverage, tmp, auto_unbox = TRUE, pretty = TRUE)
    if (!file.rename(tmp, status_path)) stop("Cannot publish input coverage status")
  }
  incomplete <- any(vapply(coverage, function(x) x$retryable > 0L, logical(1)))
  message(paste(rep("=", 60), collapse = ""))
  message("DOWNLOAD-ONLY MODE COMPLETE")
  message("Soil and weather processing finished; DSSAT folders and simulations were not created.")
  message(paste(rep("=", 60), collapse = ""))
  quit(save = "no", status = if (incomplete) 2L else 0L)
}

#-----------------------------------------------------------------------
# STEP 3: RUN SIMULATIONS (RENAMING TO SOIL.SOL)
#-----------------------------------------------------------------------
message("STEP 3: RUNNING DSSAT SIMULATIONS")

# Content-address the per-point run root from the merged configuration and the
# actual file-backed scientific inputs. The combined output filename remains
# stable, while stale point OUT files cannot leak into a changed scenario.
.hash_object <- function(x) {
  tf <- tempfile(fileext = ".rds")
  on.exit(unlink(tf), add = TRUE)
  saveRDS(x, tf, version = 3)
  unname(tools::md5sum(tf)[[1]])
}
RUN_PROVENANCE <- list(
  schema = 2L,
  config = .CONFIG,
  existing_points = .hash_file_set(EXISTING_POINT_SHAPEFILE_PATH),
  boundary = .BOUNDARY_HASH,
  cropland = .CROPLAND_RASTER_HASH,
  template = .hash_file_set(TEMPLATE_FILE_PATH),
  external_soil = if (CHECK_PROVENANCE) .hash_file_set(EXTERNAL_SOIL_FILE) else NULL,
  resolved_inputs = list(
    weather_wth = if (CHECK_PROVENANCE) .hash_file_set(list.files(output_dir, pattern = "[.]WTH$", full.names = TRUE)) else NULL,
    soil_sol = if (CHECK_PROVENANCE) .hash_file_set(list.files(
      file.path(CENTRAL_SOIL_DIR, paste0(SOIL_BASENAME, "_individual_SOL")),
      pattern = "[.]SOL$", full.names = TRUE
    )) else NULL,
    soil_mapping = if (CHECK_PROVENANCE) .hash_file_set(file.path(CENTRAL_SOIL_DIR, paste0(SOIL_BASENAME, ".CSV"))) else NULL,
    dssat_executable = .hash_file_set(DSSAT_EXE_PATH),
    dssatpro = .hash_file_set(file.path(dirname(DSSAT_EXE_PATH), "DSSATPRO.V48")),
    support_files = .hash_file_set(list.files(
      TEMPLATE_DIR, pattern = "[.](CUL|ECO|SPE|SDA|WDA|CDE|CO2)$",
      full.names = TRUE, ignore.case = TRUE
    )),
    install_support_sha256 = .hash_file_set(unlist(lapply(
      c("Genotype", "StandardData"),
      function(subd) {
        d <- file.path(DSSAT_BASE, subd)
        if (dir.exists(d)) {
          list.files(d, pattern = "[.](CUL|ECO|SPE|SDA|WDA|CDE|CO2)$", full.names = TRUE, ignore.case = TRUE)
        } else {
          character()
        }
      }
    )))
  )
)

# Variables that change results of the Rust version -- matches Python
if (length(dssat_settings(DSSAT_BASE))) {
  RUN_PROVENANCE$resolved_inputs$dssat_settings <- as.list(dssat_settings(DSSAT_BASE))
}

# Implementation identity -- matches Python twin's RUN_PROVENANCE["implementation"]
.engine_ver <- tryCatch(
  as.character(utils::packageVersion("cropmodelruntime")),
  error = function(e) "unknown"
)
RUN_PROVENANCE[["implementation"]] <- list(
  engine_version       = .engine_ver,
  engine_implementation = .hash_object(lapply(sort(ls(asNamespace("cropmodelruntime"), all.names = TRUE)), function(n) {
    x <- get(n, asNamespace("cropmodelruntime"))
    if (is.function(x)) list(deparse(formals(x)), deparse(body(x))) else NULL
  })),
  output_metric_schema = 2L
)

RUN_CACHE_KEY <- substr(.hash_object(RUN_PROVENANCE), 1L, 12L)
DSSAT_RUN_DIR <- paste0(DSSAT_RUN_DIR, "_", RUN_CACHE_KEY)

# Check config
if (!exists("TEMPLATE_SOIL_ID_PLACEHOLDER")) TEMPLATE_SOIL_ID_PLACEHOLDER <- "SOIL_ID"

if (!dir.exists(DSSAT_RUN_DIR)) dir.create(DSSAT_RUN_DIR, recursive = TRUE)
setwd(DSSAT_RUN_DIR)

# Ensure points ID is character
points <- gridfile 
points[[POINT_ID_COLUMN]] <- as.character(points[[POINT_ID_COLUMN]])

# --- 3.1. Load Soil Mapping ---
soil_mapping_file <- file.path(CENTRAL_SOIL_DIR, paste0(SOIL_BASENAME, ".CSV"))

if(file.exists(soil_mapping_file)) {
  message("Loading soil mapping file...")
  soil_map <- read.csv(soil_mapping_file, colClasses = "character")
  soil_map[[POINT_ID_COLUMN]] <- as.character(soil_map[[POINT_ID_COLUMN]])
  common_cols <- setdiff(intersect(names(points), names(soil_map)), POINT_ID_COLUMN)
  if(length(common_cols) > 0) soil_map <- soil_map[, !names(soil_map) %in% common_cols]
  # The soil mapping CSV is a per-LAYER table (many rows per point id). We only
  # need point-level attributes (SOIL_ID, coords) here — the full profile lives
  # in each point's .SOL file — so collapse to ONE row per id before joining.
  # Without this, left_join() does a one-to-many expansion that multiplies
  # `points` into one-row-per-soil-layer (e.g. 23 points -> 317 rows), which
  # then runs DSSAT many redundant times per folder in parallel (racing on the
  # same dir) and breaks the per-point coordinate lookup.
  if (anyDuplicated(soil_map[[POINT_ID_COLUMN]])) {
    n_before <- nrow(soil_map)
    soil_map <- soil_map[!duplicated(soil_map[[POINT_ID_COLUMN]]), , drop = FALSE]
    message(sprintf("Soil mapping has %d layer-rows for %d points; collapsed to one row per point.",
                    n_before, nrow(soil_map)))
  }
  points <- left_join(points, soil_map, by = POINT_ID_COLUMN)
} else {
  message("WARNING: Soil mapping CSV not found. Attempting legacy logic.")
  if (SOIL_SOURCE %in% PER_POINT_SOIL) points$SOIL_ID <- points[[POINT_ID_COLUMN]]
}

# --- 3.1b. CRITICAL FIX FOR SSURGO / MISSING COLUMNS ---
if (!("SOIL_ID" %in% names(points))) {
  if (SOIL_SOURCE %in% PER_POINT_SOIL) {
    message(sprintf("%s Mode: Defaulting SOIL_ID to Grid Point ID.", SOIL_SOURCE))
    points$SOIL_ID <- points[[POINT_ID_COLUMN]]
  } else {
    message("WARNING: SOIL_ID column missing. Initializing as NA.")
    points$SOIL_ID <- NA_character_
  }
} else if (SOIL_SOURCE %in% PER_POINT_SOIL) {
  missing_soil <- is.na(points$SOIL_ID)
  if (any(missing_soil)) {
    points$SOIL_ID[missing_soil] <- points[[POINT_ID_COLUMN]][missing_soil]
  }
}

individual_soil_folder <- file.path(CENTRAL_SOIL_DIR, paste0(SOIL_BASENAME, "_individual_SOL"))
weather_repo <- file.path(CENTRAL_WEATHER_DIR, WEATHER_DIR_NAME) 

# --- 3.2. Clean folders if not resuming ---
if (!RESUME_DSSAT_RUNS) {
  delete_numbered_folders(points[[POINT_ID_COLUMN]])
}

# --- 3.3. Create Folders Function ---
source(file.path(R_SCRIPTS_DIR, "initial_soil_water.R"), local = TRUE)
create_folders_and_files <- function(i) {
  ID <- points[[POINT_ID_COLUMN]][i]       
  assigned_soil_id <- points$SOIL_ID[i]    
  
  dir.create(ID, showWarnings = FALSE)
  
  if (is.na(assigned_soil_id)) {
    con <- file(file.path(ID, "SOIL.SOL"), open = "w", encoding = "UTF-8")
    writeLines(c("*SOIL ERROR", "No Soil ID assigned"), con = con)
    close(con)
    return(NULL)
  }
  
  if (SOIL_SOURCE %in% PER_POINT_SOIL) {
    source_filename <- paste0(ID, ".SOL")
    hmx_replacement_id <- ID
  } else {
    source_filename <- paste0(assigned_soil_id, ".SOL")
    hmx_replacement_id <- assigned_soil_id
  }
  
  # 1. HANDLE SOIL FILE 
  src_path <- file.path(individual_soil_folder, source_filename)
  dest_path <- file.path(ID, "SOIL.SOL")
  if (file.exists(src_path)) file.copy(src_path, dest_path, overwrite = TRUE)
  else {
    con <- file(dest_path, open = "w", encoding = "UTF-8")
    writeLines(c("*SOIL ERROR", paste("Source missing:", source_filename)), con = con)
    close(con)
  }
  
  # 2. HANDLE EXPERIMENT FILE
  tryCatch({
    content <- readLines(TEMPLATE_FILE_PATH, encoding = "UTF-8")
    # --- Soil ID substitution ---
    # Preferred: the unambiguous 8-char SID00000 placeholder that occupies ONLY the
    # *FIELDS ID_SOIL column. Legacy fallback: the older SOIL_ID / ID_SOIL tokens.
    # (Mirrors the Python engine so R/Python output stays in parity - AGENTS.md S5.)
    if (any(grepl("SID00000", content, fixed=TRUE))) {
      content <- gsub("SID00000", hmx_replacement_id, content, fixed = TRUE)
    } else if (!any(grepl(TEMPLATE_SOIL_ID_PLACEHOLDER, content, fixed=TRUE))) {
      if(any(grepl("ID_SOIL", content, fixed=TRUE))) {
        if (any(grepl("   ID_SOIL", content, fixed=TRUE))) {
          content <- gsub("   ID_SOIL", sprintf("%-10s", hmx_replacement_id), content, fixed = TRUE)
        } else {
          content <- gsub("ID_SOIL", hmx_replacement_id, content, fixed = TRUE)
        }
      }
    } else {
      if (any(grepl("   SOIL_ID", content, fixed=TRUE))) {
        content <- gsub("   SOIL_ID", sprintf("%-10s", hmx_replacement_id), content, fixed = TRUE)
      } else {
        content <- gsub(TEMPLATE_SOIL_ID_PLACEHOLDER, hmx_replacement_id, content, fixed = TRUE)
      }
    }
    # --- Weather station (WSTA) substitution ---
    # Preferred: the unambiguous WID00000 placeholder. Legacy fallback: the blanket
    # 00000000 -> point ID (kept for un-migrated templates). With WID00000 present
    # the blanket is skipped, so ID_FIELD's own 00000000 is preserved exactly as in
    # the Python engine.
    if (any(grepl("WID00000", content, fixed=TRUE))) {
      content <- gsub("WID00000", ID, content, fixed = TRUE)
    } else {
      content <- gsub("00000000", ID, content, fixed = TRUE)
    }
    content <- gsub(tools::file_path_sans_ext(TEMPLATE_FILE_NAME), ID, content, fixed = TRUE)
    if (INITIAL_SOIL_WATER == "soil_fraction")
      content <- set_initial_soil_water(content, dest_path, INITIAL_SOIL_WATER_FRACTION)

    # Substitute real per-point coordinates into the *FIELDS tier-2 line so DSSAT
    # does not log "Error reading latitude/longitude/elevation". The template
    # placeholders (LATITUDE/LONGITUDE/ELEV) are right-justified at their field
    # edges, so each is swapped for a SAME-LENGTH number to preserve the
    # fixed-width column alignment. Every field-level data line that carries the
    # LATITUDE/LONGITUDE placeholders is edited — "ELEV" also appears in the @L
    # header, so a global replace would corrupt it. Anything unexpected (bad
    # coord, width overflow) leaves the placeholder untouched: never fatal.
    content <- tryCatch({
      field_rows <- FALSE
      for (j in seq_along(content)) {
        line <- content[j]
        if (grepl("^[@*]", line)) {
          field_rows <- startsWith(line, "@L") && grepl("XCRD", line) && grepl("YCRD", line)
        } else if (field_rows && grepl("^ *[0-9]+$", substr(line, 1, 2))) {
          content[j] <- paste0(substr(line, 1, 2), "       LONGITUDE        LATITUDE", substring(line, 35))
        }
      }
      fld_idx <- which(grepl("LATITUDE", content, fixed = TRUE) &
                       grepl("LONGITUDE", content, fixed = TRUE))
      if (length(fld_idx) >= 1) {
        lat  <- suppressWarnings(as.numeric(points[[LAT_COLUMN]][i]))
        lon  <- suppressWarnings(as.numeric(points[[LONG_COLUMN]][i]))
        elev <- -99  # DSSAT "missing"; valid number so no read error
        wth_src <- file.path(weather_repo, paste0(ID, ".WTH"))
        if (file.exists(wth_src)) {
          hdr <- readLines(wth_src, n = 4, warn = FALSE, encoding = "UTF-8")
          h_i <- grep("\\bELEV\\b", hdr)
          if (length(h_i) >= 1 && h_i[1] < length(hdr)) {
            nm <- strsplit(trimws(sub("^@", "", hdr[h_i[1]])), "\\s+")[[1]]
            vl <- strsplit(trimws(hdr[h_i[1] + 1]), "\\s+")[[1]]
            ec <- which(nm == "ELEV")
            if (length(ec) == 1 && ec <= length(vl)) {
              e <- suppressWarnings(as.numeric(vl[ec]))
              if (is.finite(e) && e > -90) elev <- e
            }
          }
        }
        # format to EXACTLY the placeholder width, else skip (keep alignment)
        fit <- function(x, width, digits) {
          s <- formatC(x, format = "f", digits = digits, width = width)
          if (nchar(s) == width) s else NULL
        }
        s_lat <- if (is.finite(lat)) fit(lat, 8, 3) else NULL  # "LATITUDE"  = 8
        s_lon <- if (is.finite(lon)) fit(lon, 9, 3) else NULL  # "LONGITUDE" = 9
        if (is.null(s_lat) || is.null(s_lon)) stop("Missing field coordinates for ", ID)
        s_ele <- fit(elev, 4, 0)                               # "ELEV"      = 4
        for (field_line_idx in fld_idx) {
          line <- content[field_line_idx]
          if (!is.null(s_lat)) line <- sub("LATITUDE",  s_lat, line, fixed = TRUE)
          if (!is.null(s_lon)) line <- sub("LONGITUDE", s_lon, line, fixed = TRUE)
          if (!is.null(s_ele)) line <- sub("ELEV",      s_ele, line, fixed = TRUE)
          content[field_line_idx] <- line
        }
      }
      content
    })

    con <- file(file.path(ID, paste0(ID, ".", tools::file_ext(TEMPLATE_FILE_NAME))), open = "w", encoding = "UTF-8")
    writeLines(content, con = con)
    close(con)
  }, error = function(e) return(NULL))
  
  # 3. HANDLE WEATHER FILE
  wth <- file.path(weather_repo, paste0(ID, ".WTH"))
  if (file.exists(wth)) file.copy(wth, file.path(ID, basename(wth)))
  
  # 4. EXTRAS — genotype/SDA/CO2 files (only copy files listed in SUPPORT_FILES).
  if (length(SUPPORT_FILES) > 0) {
    files_to_copy <- file.path(TEMPLATE_DIR, SUPPORT_FILES)
    file.copy(files_to_copy, ID, overwrite = TRUE)
  }
}

source(file.path(R_SCRIPTS_DIR, "scenario_completion.R"), local = TRUE)
.expected_treatments <- if (length(TREATMENT_LIST)) as.integer(TREATMENT_LIST) else seq.int(TREATMENT_START, TREATMENT_END)
.point_signatures <- if (CHECK_PROVENANCE) point_input_signatures(gridfile, POINT_ID_COLUMN,
  file.path(CENTRAL_SOIL_DIR,paste0(SOIL_BASENAME,"_individual_SOL")),output_dir) else list()
if (RESUME_DSSAT_RUNS) restore_aggregate_points(FINAL_RESULTS_PATH, DSSAT_RUN_DIR,
  RUN_PROVENANCE, .expected_treatments, as.character(points[[POINT_ID_COLUMN]]), .point_signatures)

validate_cached_point_results(DSSAT_RUN_DIR, as.character(points[[POINT_ID_COLUMN]]), .expected_treatments)

if (RUN_DSSAT_EXECUTION) start_completion(FINAL_RESULTS_PATH)

# --- 3.4. Execute Folder Creation ---
message("Creating/verifying simulation folders...")
ids_to_create_indices <- 1:nrow(points)
if (RESUME_DSSAT_RUNS) {
  completed_mask <- file.exists(file.path(points[[POINT_ID_COLUMN]], paste0("results_", points[[POINT_ID_COLUMN]], ".csv")))
  ids_to_create_indices <- which(!completed_mask)
}
if (length(ids_to_create_indices) > 0) {
  cl <- makeCluster(SOIL_CORES)
  on.exit(tryCatch(stopCluster(cl), error = function(e) NULL), add = TRUE)
  clusterExport(cl, varlist = c("points", "SOIL_SOURCE", "PER_POINT_SOIL", "individual_soil_folder", "TEMPLATE_FILE_PATH", "create_folders_and_files", "TEMPLATE_FILE_NAME", "TEMPLATE_SOIL_ID_PLACEHOLDER", "POINT_ID_COLUMN", "weather_repo", "TEMPLATE_DIR", "SUPPORT_FILES", "LAT_COLUMN", "LONG_COLUMN", "INITIAL_SOIL_WATER", "INITIAL_SOIL_WATER_FRACTION", "set_initial_soil_water", "read_water_limits", "limits_between", ".isw_rows", ".isw_column"), envir = environment())
  parLapply(cl, ids_to_create_indices, create_folders_and_files)
  stopCluster(cl)
  on.exit()  # clear the guard — cluster stopped cleanly
}

# --- 3.5. Run Simulations ---
# --- 3.6. Parallel Execution ---
all_ids <- points[[POINT_ID_COLUMN]]

if (RUN_DSSAT_EXECUTION) {
  message("Starting DSSAT execution...")
  ids_to_run <- all_ids
  
  if (RESUME_DSSAT_RUNS) {
    check_file_exists <- function(ID) file.exists(file.path(ID, paste0("results_", ID, ".csv")))
    completed_mask <- unlist(pblapply(all_ids, check_file_exists))
    ids_to_run <- all_ids[!completed_mask]
  }
  
  if(length(ids_to_run) > 0) {
    clear_run_diagnostics(ids_to_run)

    input_ok <- vapply(ids_to_run, function(id) {
      issue <- soil_input_issue(id)
      if (is.null(issue)) issue <- weather_input_issue(id)
      if (!is.null(issue)) {
        write_input_error(id, issue)
        return(FALSE)
      }
      TRUE
    }, logical(1))

    skipped_input_ids <- ids_to_run[!input_ok]
    if (length(skipped_input_ids) > 0) {
      message(sprintf("Skipping %d point(s) with invalid DSSAT inputs; see _run_error.log in each folder.",
                      length(skipped_input_ids)))
      message("  Invalid input IDs: ", paste(head(skipped_input_ids, 20), collapse = ", "),
              if (length(skipped_input_ids) > 20) sprintf(" ... (+%d more)", length(skipped_input_ids) - 20) else "")
    }
    ids_to_run <- ids_to_run[input_ok]
  }

  if(length(ids_to_run) > 0) {
    cl <- makeCluster(DSSAT_CORES)
    on.exit(tryCatch(stopCluster(cl), error = function(e) NULL), add = TRUE)
    clusterEvalQ(cl, { library(cropmodelruntime) })
    SUPPORTS_TREATMENT_LIST <- "treatment_list" %in% names(formals(cropmodelruntime::run_simulation))
    if (length(TREATMENT_LIST) && !SUPPORTS_TREATMENT_LIST) {
      stop("This config sets treatment_list, but the installed cropmodelruntime package ",
           "does not support explicit treatment lists. Reinstall/update cropmodelruntime ",
           "before running; falling back to a contiguous range would change the run.",
           call. = FALSE)
    }
    run_simulation_wrapper <- function(ID) {
      args <- list(
        ID = ID,
        dssat_run_dir = DSSAT_RUN_DIR,
        crop_extension = CROP_EXTENSION,
        template_file_name = TEMPLATE_FILE_NAME,
        template_file_path = TEMPLATE_FILE_PATH,
        run_mode = RUN_MODE,
        treatment_start = TREATMENT_START,
        treatment_end = TREATMENT_END,
        sequence_start = SEQUENCE_START,
        sequence_end = SEQUENCE_END,
        weather_start_year = WEATHER_START_YEAR,
        weather_end_year = WEATHER_END_YEAR,
        dssat_exe_path = DSSAT_EXE_PATH,
        dssat_root = DSSAT_BASE,
        cleanup_run_folders = CLEANUP_RUN_FOLDERS,
        points_df = points
      )
      if (length(TREATMENT_LIST)) args$treatment_list <- TREATMENT_LIST
      tryCatch(
        do.call(cropmodelruntime::run_simulation, args),
        error = function(e) {
          # run_simulation already records the full cause in the point folder.
          # Returning NULL keeps one bad cell from aborting every other worker.
          NULL
        }
      )
    }
    clusterExport(cl, c("DSSAT_RUN_DIR", "CROP_EXTENSION", "TEMPLATE_FILE_NAME",
                        "TEMPLATE_FILE_PATH", "RUN_MODE", "TREATMENT_START",
                        "TREATMENT_END", "TREATMENT_LIST", "SUPPORTS_TREATMENT_LIST",
                        "SEQUENCE_START", "SEQUENCE_END",
                        "WEATHER_START_YEAR", "WEATHER_END_YEAR", "DSSAT_EXE_PATH", "DSSAT_BASE",
                        "CLEANUP_RUN_FOLDERS", "points"),
                  envir = globalenv())
    parLapply(cl, ids_to_run, run_simulation_wrapper)
    stopCluster(cl)
    on.exit()  # clear guard — cluster stopped cleanly

    # --- Loud per-point failure report ---
    # run_simulation() runs in parallel workers whose message()/error output is
    # invisible in the parent console, so a failed point leaves no trace except a
    # missing results_<ID>.csv. Surface that here instead of silently combining
    # nothing. Each failed folder also contains a '_run_error.log' with the cause.
    produced  <- file.exists(file.path(ids_to_run, paste0("results_", ids_to_run, ".csv")))
    failed_ids <- ids_to_run[!produced]
    if (length(failed_ids) > 0) {
      message(sprintf("Retrying %d DSSAT point(s) serially after parallel failure: %s",
                      length(failed_ids), paste(head(failed_ids, 20), collapse = ", ")),
              if (length(failed_ids) > 20) sprintf(" ... (+%d more)", length(failed_ids) - 20) else "")
      invisible(lapply(failed_ids, run_simulation_wrapper))
      produced <- file.exists(file.path(ids_to_run, paste0("results_", ids_to_run, ".csv")))
    }
    failed_ids <- ids_to_run[!produced]
    if (length(failed_ids) > 0) {
      message(sprintf("WARNING: %d of %d point(s) produced NO results_<ID>.csv.",
                      length(failed_ids), length(ids_to_run)))
      message("  Failed IDs: ", paste(head(failed_ids, 20), collapse = ", "),
              if (length(failed_ids) > 20) sprintf(" ... (+%d more)", length(failed_ids) - 20) else "")
      message("  Cause is logged in '_run_error.log' inside each failed folder under:\n    ", DSSAT_RUN_DIR)
    } else {
      message(sprintf("All %d point(s) produced results.", length(ids_to_run)))
    }
  }

  # Include invalid-input skips as well as DSSAT execution failures. Both leave
  # a point folder without results_<ID>.csv and may contain useful diagnostics.
  failed_ids <- all_ids[
    !file.exists(file.path(DSSAT_RUN_DIR, all_ids, paste0("results_", all_ids, ".csv")))
  ]
  failed_archive_created <- FALSE
  if (ARCHIVE_FAILED_RUN_FOLDERS) {
    failed_archive_created <- archive_failed_run_folders(failed_ids)
  }

  # --- 3.7. Combine Results ---
  if (!dir.exists(FINAL_OUTPUT_DIR)) dir.create(FINAL_OUTPUT_DIR, recursive = TRUE)

  combine_results <- function(folder_ids) {
    col_spec <- cols(point_id = col_character(), soil_profile_id = col_character(),
                     weather_station_id = col_character(), dssat_file_id = col_character(),
                     .default = col_guess())
    paths <- file.path(folder_ids, paste0("results_", folder_ids, ".csv"))
    exists_mask <- file.exists(paths)
    if (!any(exists_mask)) return(tibble::tibble())
    bind_rows(lapply(paths[exists_mask], function(p)
      tryCatch(read_csv(p, show_col_types = FALSE, col_types = col_spec),
               error = function(e) { message("WARNING: could not read ", p, ": ", e$message); NULL })
    ))
  }

  final_data <- combine_results(all_ids)
  if (!is.null(final_data) && nrow(final_data) > 0) {
    point_attrs <- st_drop_geometry(gridfile)
    keep_cols <- intersect(c(
      POINT_ID_COLUMN, "MROW", "MCOL", "MSPACE_M", "SAMP_M", "NEST_F",
      "crop_frac", "crop_pct", "crop_pt", "crop_ha", "cell_ha", "full_ha",
      "orig_lat", "orig_lon", "anchor_mv", "anchor_km",
      "cell_id", "samp_meth", "samp_ver", "stratum", "sample_n",
      "weight_ha", "cell_crop", "known_frac"
    ), names(point_attrs))
    if (length(keep_cols) > 1) {
      point_attrs <- point_attrs[, keep_cols, drop = FALSE]
      names(point_attrs)[names(point_attrs) == POINT_ID_COLUMN] <- "point_id"
      point_attrs$point_id <- as.character(point_attrs$point_id)
      final_data <- final_data[, setdiff(names(final_data), setdiff(names(point_attrs), "point_id")), drop=FALSE]
      final_data <- dplyr::left_join(final_data, point_attrs, by = "point_id")
      if ("cell_ha" %in% names(final_data)) final_data$gridcell_area_ha <- final_data$cell_ha
      if ("crop_ha" %in% names(final_data)) final_data$cropland_ha <- final_data$crop_ha
      if (all(c("final_grain_kg_ha", "cropland_ha") %in% names(final_data))) {
        final_data$final_grain_production_kg <- final_data$final_grain_kg_ha * final_data$cropland_ha
      }
      if (all(c("top_weight_kg_ha", "cropland_ha") %in% names(final_data))) {
        final_data$top_weight_production_kg <- final_data$top_weight_kg_ha * final_data$cropland_ha
      }
    }
    .result_stage <- tempfile(".results-", tmpdir = dirname(FINAL_RESULTS_PATH))
    write_csv(final_data, .result_stage)
    if (!file.rename(.result_stage, FINAL_RESULTS_PATH)) stop("Could not publish combined results")
    publish_completion(FINAL_RESULTS_PATH, final_data, as.character(gridfile[[POINT_ID_COLUMN]]), .expected_treatments,
                       union(unresolvable_soil_ids, unresolvable_weather_ids), RUN_PROVENANCE, .point_signatures)
    .manifest_stage <- tempfile(".manifest-",tmpdir=dirname(FINAL_RESULTS_PATH))
    jsonlite::write_json(RUN_PROVENANCE, .manifest_stage,auto_unbox=TRUE,pretty=TRUE,null="null")
    if(!file.rename(.manifest_stage,paste0(FINAL_RESULTS_PATH,".manifest.json"))) stop("Could not publish scenario identity")
    message(sprintf("Results combined: %d rows -> %s", nrow(final_data), FINAL_RESULTS_PATH))
  } else {
    diagnostic_location <- if (ARCHIVE_FAILED_RUN_FOLDERS && failed_archive_created) {
      FAILED_RUN_ARCHIVE_PATH
    } else {
      DSSAT_RUN_DIR
    }
    stop(
      "DSSAT execution produced zero point results. Per-point run diagnostics are available at: ",
      diagnostic_location,
      call. = FALSE
    )
  }

  # --- 3.8. Optional cleanup of per-point run folders --------------------------
  # When CLEANUP_RUN_FOLDERS is TRUE, delete the per-point simulation subfolders
  # (and all of their DSSAT I/O) now that the combined summary CSV has been
  # written — so a large sweep does not leave thousands of folders cluttering the
  # drive. Guarded on the combined CSV actually existing on disk: if the combine
  # step produced nothing, the folders are KEPT so the failure can be diagnosed.
  # The per-scenario results CSV (FINAL_RESULTS_PATH) lives under
  # RESULTS_ROOT_DIR, outside DSSAT_RUN_DIR, so it survives the cleanup.
  if (CLEANUP_RUN_FOLDERS) {
    if (file.exists(FINAL_RESULTS_PATH)) {
      cleanup_ids <- all_ids
      if (ARCHIVE_FAILED_RUN_FOLDERS && length(failed_ids) > 0 && !failed_archive_created) {
        cleanup_ids <- setdiff(all_ids, failed_ids)
        message(paste(
          "Failed-run ZIP was not created; preserving failed folders",
          "uncompressed and cleaning successful folders only."
        ))
      }
      point_dirs <- file.path(DSSAT_RUN_DIR, cleanup_ids)
      point_dirs <- point_dirs[dir.exists(point_dirs)]
      if (length(point_dirs) > 0) {
        message(sprintf("Cleanup: deleting %d per-point run folder(s) under %s",
                        length(point_dirs), DSSAT_RUN_DIR))
        for (attempt in 1:5) {
          unlink(point_dirs, recursive = TRUE, force = TRUE)
          remaining <- point_dirs[dir.exists(point_dirs)]
          if (length(remaining) == 0) break
          Sys.sleep(1)
        }
        remaining <- point_dirs[dir.exists(point_dirs)]
        if (length(remaining) > 0) {
          warning(sprintf("Cleanup incomplete: could not delete %d folder(s) due to Windows file locks: %s",
                          length(remaining), paste(head(remaining, 5), collapse = ", ")))
        }
      }
    } else {
      message("Cleanup requested, but the combined results CSV was not written — keeping run folders for troubleshooting.")
    }
  }

} else {
  # ============================================================================
  # HPC PREP MODE (Folders Created, No Execution)
  # ============================================================================
  message(paste(rep("=", 60), collapse = ""))
  message(" HPC PREP MODE COMPLETE")
  message(paste(rep("=", 60), collapse = ""))
  
  # --- WRITE RUN METADATA ---
  metadata_file <- file.path(DSSAT_RUN_DIR, "README_CONFIG.txt")
  metadata_content <- c(
    "============================================================",
    sprintf("DSSAT RUN CONFIGURATION: %s", Sys.time()),
    "============================================================",
    sprintf("Project Name:      %s", PROJECT_NAME),
    sprintf("Resolution:        %s (%d meters)", RESOLUTION_TAG, GRID_SPACING_METERS),
    sprintf("Grid/Shapefile:    %s", POINT_SHAPEFILE_NAME),
    sprintf("Scenario ID:       %s", SCENARIO_ID),
    sprintf("Run Folder Name:   %s", DSSAT_RUN_NAME),
    sprintf("Weather Folder:    %s", WEATHER_DIR_NAME),
    sprintf("Soil Folder:       %s", SOIL_BASENAME),
    "",
    "--- DATA SOURCES ---",
    sprintf("Weather Source:    %s", WEATHER_SOURCE),
    sprintf("Years:             %d - %d", WEATHER_START_YEAR, WEATHER_END_YEAR),
    sprintf("Weather Extended?: %s (Ref Year: %s)", EXTEND_WEATHER_DATA, WEATHER_REFERENCE_YEAR),
    sprintf("Soil Source:       %s", SOIL_SOURCE),
    "",
    "--- SIMULATION SETTINGS ---",
    sprintf("Mode:              %s", RUN_MODE),
    sprintf("Treatments:        %s", TREATMENT_RUN_LABEL),
    sprintf("Sequences:         %d - %d", SEQUENCE_START, SEQUENCE_END),
    sprintf("Template File:     %s", TEMPLATE_FILE_NAME),
    "",
    "--- PATHS ---",
    sprintf("Soil Map CSV:      %s", soil_mapping_file)
  )
  metadata_con <- file(metadata_file, open = "w", encoding = "UTF-8")
  writeLines(metadata_content, con = metadata_con)
  close(metadata_con)
  message("Metadata file created.")
  
  if (ZIP_FOR_HPC) {
    message(sprintf("Zipping run directory for HPC upload: %s", DSSAT_RUN_NAME))
    
    # 1. Setup paths
    parent_dir <- dirname(DSSAT_RUN_DIR)
    folder_name <- basename(DSSAT_RUN_DIR)
    zip_file_name <- paste0(folder_name, ".zip")
    zip_full_path <- file.path(parent_dir, zip_file_name)
    
    # 2. Change dir to parent to avoid absolute paths in the zip
    # We do NOT capture getwd() here because it is the folder we are about to delete.
    setwd(parent_dir)
    
    tryCatch({
      # 3. Zip the folder
      utils::zip(zip_file_name, files = folder_name, flags = "-r")
      
      # 4. Verify and Delete Original
      if (file.exists(zip_file_name)) {
        message("Zip created successfully. Deleting uncompressed folder to save space...")
        unlink(folder_name, recursive = TRUE)
        message(sprintf("READY: %s", zip_full_path))
      } else {
        message("ERROR: Zip file was not created. Original folder preserved.")
      }
      
    }, error = function(e) {
      message(sprintf("Error during zipping: %s", e$message))
    }, finally = {
      # 5. Return to Project Root (Safest location)
      setwd(OUTPUT_ROOT_DIR)
    })
    
  } else {
    message(sprintf("Folders and Input Files created in: %s", DSSAT_RUN_DIR))
    message("DSSAT execution skipped. You can now transfer this directory to your HPC.")
  }
  
  message("Note: DSSBatch.V48 files are usually generated at runtime. Ensure your HPC script handles batch file creation if needed.")
}

#-----------------------------------------------------------------------
# STEP 4: VISUALIZE RESULTS
# Single-point runs skip maps.                   
if (RUN_DSSAT_EXECUTION && nrow(gridfile) > 1L) {
  message(sprintf("\n%s\nSTEP 4: VISUALIZING RESULTS\n%s", paste(rep("=", 60), collapse = ""), paste(rep("=", 60), collapse = "")))
  
  library(readr); library(dplyr); library(ggplot2); library(sf); library(tools)
  file_path <- FINAL_RESULTS_PATH

  # Visualization is best-effort: the results CSV is already written and combined
  # by this point, so a plotting failure (bad geometry, missing boundary_sf, a
  # treatment with all-NA yields, ...) must NEVER abort the run or the sweep loop.
  # (Parity: the same guard wraps STEP 4 in dssat_main_pipeline.py - AGENTS S2.)
  tryCatch({
  if (file.exists(file_path)) {
    message("Loading results for final plot...")
    sim_data <- read_csv(file_path, show_col_types = FALSE) 
    
    avg_yield_data_by_treatment <- sim_data %>%
      filter(!is.na(longitude) & !is.na(latitude)) %>%
      group_by(point_id, latitude, longitude, treatment) %>% 
      summarise(avg_grain_yield = mean(final_grain_kg_ha, na.rm = TRUE), .groups = 'drop') %>%
      filter(!is.na(avg_grain_yield))
    
    unique_treatments <- unique(avg_yield_data_by_treatment$treatment)
    
    # Reusing a derived grid skips Step 0's boundary load. Load an optional
    # backdrop here, and still render point maps when no boundary is available.
    boundary_sf_4326 <- tryCatch({
      plot_boundary <- boundary_sf
      if (is.null(plot_boundary) && !USE_EXISTING_POINT_SHAPEFILE) {
        boundary_path <- file.path(SHAPEFILE_DIR, BOUNDARY_SHAPEFILE_NAME)
        if (file.exists(boundary_path)) {
          plot_boundary <- st_read(boundary_path, quiet = TRUE)
          if (ENABLE_BOUNDARY_FILTER) {
            plot_boundary <- plot_boundary[
              plot_boundary[[BOUNDARY_FILTER_COLUMN]] %in% BOUNDARY_FILTER_VALUE, ]
          }
        }
      }
      if (!is.null(plot_boundary) && nrow(plot_boundary) > 0) {
        st_transform(plot_boundary, 4326)
      } else NULL
    }, error = function(e) {
      message("Map boundary unavailable; plotting points only: ", conditionMessage(e))
      NULL
    })

    for (trt in unique_treatments) {
      message(sprintf("--- Generating map for Treatment %d ---", trt))
      data_for_this_plot <- avg_yield_data_by_treatment %>% filter(treatment == trt)
      avg_yield_data_sf <- st_as_sf(data_for_this_plot, coords = c("longitude", "latitude"), crs = 4326)

      yield_map <- ggplot() +
        (if (!is.null(boundary_sf_4326))
          geom_sf(data = boundary_sf_4326, fill = "grey90", color = "black", linewidth = 0.5)) +
        geom_sf(data = avg_yield_data_sf, aes(color = avg_grain_yield), alpha = 0.8, size = 2.5) +
        scale_color_viridis_c(option = "plasma", name = "Avg. Yield (kg/ha)") +
        coord_sf(crs = 4326) +
        labs(title = sprintf("Average Simulated Grain Yield (Treatment %d)", trt),
             subtitle = paste(sprintf("Weather Data: %s (%d-%d)", WEATHER_SOURCE, WEATHER_START_YEAR, WEATHER_END_YEAR), sep = "\n")) +
        theme_minimal() +
        theme(panel.background = element_rect(fill = "aliceblue", color = NA))

      base_plot_path <- tools::file_path_sans_ext(FINAL_PLOT_PATH)
      new_plot_path <- sprintf("%s_treatment%d.png", base_plot_path, trt)
      ggsave(new_plot_path, yield_map, width = 10, height = 8, dpi = 300)
      message(paste("Plot saved to:", new_plot_path))
    }
  } else {
    message(paste("Plotting skipped: '", file_path, "' not found. Did simulations run correctly?"))
  }
  }, error = function(e) {
    message(sprintf("Visualization skipped (non-fatal): %s", conditionMessage(e)))
  })
  message(sprintf("\n%s\nPIPELINE FINISHED!\n%s", paste(rep("*", 60), collapse = ""), paste(rep("*", 60), collapse = "")))
} else {
  message("Skipping Visualization (HPC Prep Mode)")
}
