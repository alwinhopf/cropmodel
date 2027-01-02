# File: weather_eobs.R   (R twin of python/cropmodeldata/weather_eobs.py)
#
# Weather source: E-OBS (ECA&D European gridded daily observations) -> DSSAT .WTH.
#
# WHY: E-OBS is the standard high-resolution (0.1°, ~11 km) daily gauge-based
# gridded dataset for Europe, 1950-present, and (unlike most gridded products)
# includes daily GLOBAL RADIATION (qq) so DSSAT's SRAD comes straight from data.
#
# E-OBS variables (one NetCDF per variable): tx/tn/tg (°C), rr (mm),
# qq (global radiation, W/m²), fg (wind m/s), hu (relative humidity %).
#
# ACCESS — two modes:
#   (A) LOCAL (default, no key): point eobs_nc_dir at pre-downloaded E-OBS NetCDF
#       files (www.ecad.eu/download/ensembles/download.php).
#   (B) CDS (optional, eobs_use_cds=TRUE): complete variable download via the Copernicus
#       CDS dataset "insitu-gridded-observations-europe" (needs ~/.cdsapirc, like
#       AgERA5). Uses ecmwfr and the shared setup_cds_credentials() helper.
#
# The NetCDF extraction (.eobs_extract_points) and .WTH writer (.eobs_write_wth)
# are isolated from any network/credential dependency and unit-testable.

# DSSAT var -> filename token used to locate the E-OBS NetCDF for that variable.
EOBS_VARS <- c(TMAX = "tx", TMIN = "tn", TMEAN = "tg", RAIN = "rr",
               SRAD = "qq", WIND = "fg", RH2M = "hu")


.eobs_tdew_from_rh <- function(tmean_c, rh_pct) {
  rh <- pmin(pmax(rh_pct, 1), 100)
  a <- 17.625; b <- 243.04
  gamma <- log(rh / 100) + (a * tmean_c) / (b + tmean_c)
  (b * gamma) / (a - gamma)
}

.eobs_find_var_file <- function(eobs_nc_dir, token) {
  hit <- weather_find_nc_files(eobs_nc_dir, token)
  if (length(hit)) hit else NA_character_
}

.eobs_download_cds <- function(token, year_start, year_end, area, cache_dir,
                               cds_user = "ecmwfr", version = "30.0e") {
  dir.create(cache_dir, recursive = TRUE, showWarnings = FALSE)
  area <- round(as.numeric(area), 6)
  if (length(area) != 4 || area[1] < area[3] || area[2] > area[4]) stop("E-OBS area must be N,W,S,E")
  version <- gsub("_", ".", version, fixed=TRUE)
  dest <- file.path(cache_dir, sprintf("eobs_v3_full_%s_%s_0.1deg.nc", token, version))
  valid <- function(path) tryCatch({
    if (!file.exists(path)) return(FALSE)
    ras <- terra::rast(path)
    terra::nlyr(ras) > 0 && any(!is.na(terra::time(ras)))
  }, error = function(e) FALSE)
  if (valid(dest)) return(dest)
  guard <- filelock::lock(paste0(dest,".lock"),timeout=240000)
  if (is.null(guard)) stop("E-OBS cache lock timed out")
  on.exit(filelock::unlock(guard),add=TRUE)
  if (valid(dest)) return(dest)

  .cropmodeldata_ensure_cds_credentials(user = cds_user, require_ecmwfr = TRUE)
  name_map <- c(
    tx = "maximum_temperature",
    tn = "minimum_temperature",
    tg = "mean_temperature",
    rr = "precipitation_amount",
    qq = "surface_shortwave_downwelling_radiation",
    fg = "wind_speed",
    hu = "relative_humidity"
  )
  req <- list(
    dataset_short_name = "insitu-gridded-observations-europe",
    product_type = "ensemble_mean",
    variable = unname(if (token %in% names(name_map)) name_map[[token]] else token),
    grid_resolution = "0_1deg",
    licence_type = "restricted_research_licence",
    version = gsub(".", "_", version, fixed = TRUE),
    target = basename(dest)
  )

  stage <- tempfile(".eobs-",tmpdir=cache_dir)
  extract_dir <- tempfile(".eobs-unzip-",tmpdir=cache_dir)
  on.exit({unlink(stage);unlink(extract_dir,recursive=TRUE)},add=TRUE)
  req$target <- basename(stage)
  # A failure stops the run: a skipped variable would be written as -99 in every file.
  .provider_retry(function() ecmwfr::wf_request(
    request = req, user = cds_user, transfer = TRUE, path = cache_dir, verbose = FALSE))
  candidate <- stage
  if (file.exists(stage) && identical(readBin(stage,"raw",n=4),as.raw(c(80,75,3,4)))) {
    members <- utils::unzip(stage,list=TRUE)$Name
    members <- members[grepl("\\.nc$",members,ignore.case=TRUE)]
    if (length(members) != 1L) stop("E-OBS variable archive must contain exactly one NetCDF")
    dir.create(extract_dir)
    utils::unzip(stage,files=members,exdir=extract_dir,junkpaths=TRUE)
    candidate <- file.path(extract_dir,basename(members))
  }
  if (valid(candidate)) {
    if (!file.rename(candidate, dest)) stop("Cannot publish E-OBS cache")
    return(dest)
  }
  stop(sprintf("E-OBS CDS download failed (%s): no data file returned", token))
}


# --- Per-point daily series ({pid -> named vector by YYYYDOY}) for one var ----
.eobs_extract_points <- function(path, dssat_var, ids, pts_vect, year_start, year_end) {
  kind <- switch(dssat_var, TMAX = "temp", TMIN = "temp", TMEAN = "temp", SRAD = "srad", RAIN = "rain", WIND = "wind", RH2M = "rh")
  weather_extract_netcdf_series(path, ids, pts_vect, year_start, year_end, kind, wind_height_m = if (kind == "wind") 10 else NULL)
}


# --- .WTH writer (shared format with the other weather modules) ---------------
.eobs_write_wth <- function(df, pid, lat, lon, output_dir, allow_temperature_inversion = FALSE) {
  weather_write_wth(df, pid, lat, lon, output_dir, "E-OBS", "EOBS", wndht = 10,
                    allow_temperature_inversion = allow_temperature_inversion)
}


# --- Public entry point -------------------------------------------------------
process_weather_eobs <- function(shapefile, start_year, end_year, output_dir,
                                 id_col, lat_col, lon_col, n_cores, log_file,
                                 eobs_nc_dir = "", eobs_cache_dir = "",
                                 eobs_use_cds = FALSE, eobs_version = "30.0e") {
  provider_prepare_output(output_dir, "process_weather_eobs")
  dir.create(output_dir, recursive = TRUE, showWarnings = FALSE)
  end_year <- min(end_year, as.integer(format(Sys.Date(), "%Y")))

  coords <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  ids <- coords$ids
  lats <- coords$lats
  lons <- coords$lons
  pts_vect <- terra::vect(data.frame(lon = lons, lat = lats),
                          geom = c("lon", "lat"), crs = "EPSG:4326")

  message(sprintf("--- Starting E-OBS Processing (Years: %d-%d) ---", start_year, end_year))

  if (isTRUE(eobs_use_cds)) {
    if (!nzchar(eobs_cache_dir)) eobs_cache_dir <- file.path(output_dir, "eobs_cache")
    pad <- 0.2
    area <- c(max(lats) + pad, min(lons) - pad, min(lats) - pad, max(lons) + pad)
    message("  E-OBS via Copernicus CDS (requires a configured CDS token).")
    var_paths <- lapply(EOBS_VARS, function(tok) {
      .eobs_download_cds(tok, start_year, end_year, area, eobs_cache_dir, version = eobs_version)
    })
    names(var_paths) <- names(EOBS_VARS)
  } else {
    if (!nzchar(eobs_nc_dir) || !dir.exists(eobs_nc_dir))
      stop("E-OBS local mode needs eobs_nc_dir pointing at a folder of E-OBS NetCDF ",
           "files (tx/tn/rr/qq...). Download from www.ecad.eu.")
    var_paths <- lapply(EOBS_VARS, function(tok) .eobs_find_var_file(eobs_nc_dir, tok))
    names(var_paths) <- names(EOBS_VARS)
  }
  if (all(is.na(var_paths[["TMAX"]])) || all(is.na(var_paths[["TMIN"]])))
    stop("E-OBS requires at least tx (TMAX) and tn (TMIN) NetCDF files.")

  per_var <- list()
  for (v in names(EOBS_VARS)) {
    p <- var_paths[[v]]
    if (all(is.na(p))) {
      message(sprintf("  E-OBS: no file for %s (%s); it will be written as -99.", v, EOBS_VARS[[v]]))
      next
    }
    per_var[[v]] <- .eobs_extract_points(p, v, ids, pts_vect, start_year, end_year)
  }

  expected_end <- .last_local_day(per_var, end_year, intersect(c("TMAX", "TMIN", "RAIN", "SRAD"), names(per_var)))
  written <- 0
  for (k in seq_along(ids)) {
    pid <- ids[k]; lat <- lats[k]; lon <- lons[k]
    tryCatch({
      tmax <- per_var[["TMAX"]][[pid]]; tmin <- per_var[["TMIN"]][[pid]]
      if (is.null(tmax) || length(tmax) == 0) {
        record_provider_outcome(output_dir, pid, "no_data", "No E-OBS values at this point")
        stop("No E-OBS data extracted for this point (outside grid / land mask).")
      }
      dates <- names(tmax)
      grab <- function(v) { s <- per_var[[v]][[pid]]; if (is.null(s)) rep(NA_real_, length(dates)) else as.numeric(s[dates]) }
      df <- data.frame(
        DATE = dates,
        YEAR = as.integer(substr(dates, 1, 4)),
        MM   = as.integer(format(as.Date(dates, "%Y%j"), "%m")),
        TMAX = as.numeric(tmax),
        TMIN = grab("TMIN"), RAIN = grab("RAIN"),
        SRAD = grab("SRAD"), WIND = grab("WIND"), RH2M = grab("RH2M"),
        stringsAsFactors = FALSE)
      tmean <- grab("TMEAN")
      df$TDEW <- if (all(is.na(tmean)) || all(is.na(df$RH2M))) -99 else .eobs_tdew_from_rh(tmean, df$RH2M)
      df <- df[!is.na(df$TMAX) & !is.na(df$TMIN), ]
      weather_validate_daily_forcing(df, sprintf("%d-01-01", start_year), expected_end, allow_temperature_inversion = TRUE)
      .eobs_write_wth(df, pid, lat, lon, output_dir, allow_temperature_inversion = TRUE)
      written <- written + 1
    }, error = function(e) {
      msg <- sprintf("\n--- ERROR ---\nE-OBS point %s (%.3f,%.3f): %s\n", pid, lat, lon, conditionMessage(e))
      cat(msg); write(msg, file = log_file, append = TRUE)
    })
  }
  message(sprintf("\nE-OBS processing complete: %d/%d points written to '%s'.\n", written, length(ids), output_dir))
}
