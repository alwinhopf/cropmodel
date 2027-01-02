# File: weather_nasapower_chirps.R
# ---------------------------------------------------------------------------
# HYBRID weather source: NASA POWER (all variables) + CHIRPS (rainfall).
#
# NASA POWER is global and provides every DSSAT variable, but its rainfall is
# coarse (~0.5deg). CHIRPS is daily, ~0.05deg, 1981-present, station-blended,
# and far better for precipitation (especially tropics / semi-arid: Africa,
# India). This fetches NASA POWER and REPLACES the RAIN column with CHIRPS
# within its 50S-50N coverage, falling back to NASA POWER rain only outside that
# band, over CHIRPS no-data cells and on days CHIRPS has not published yet. The
# run stops when CHIRPS cannot be reached.
#
# CHIRPS netCDF: https://data.chc.ucsb.edu/products/CHIRPS/v2.0/global_daily/netcdf/
# Cite: Funk et al. 2015, Sci. Data 2:150066.
#
# Mirrors weather_nasapower_chirps.py. Resolution via global CHIRPS_RESOLUTION
# ("p25" default or "p05").
# ---------------------------------------------------------------------------

.chirps_lat_limit <- 50.0
.chirps_nodata <- -9999
.chirps_last_year <- 2026L    # production of version 2 ended with December 2026
.chirps_base_urls <- c(
  "https://data.chc.ucsb.edu/products/CHIRPS/v2.0/global_daily/netcdf",
  "https://data.chc.ucsb.edu/products/CHIRPS-2.0/global_daily/netcdf"
)

.chirps_valid_netcdf <- function(path) !is.na(.netcdf_last_day(path))

# Local path of one CHIRPS yearly NetCDF; an outage or a missing file raises. `timeout`
# limits one whole transfer, in seconds.
.chirps_year_file <- function(year, resolution, cache_dir, timeout = NULL) {
  name <- sprintf("chirps-v2.0.%d.days_%s.nc", year, resolution)
  dest <- file.path(cache_dir, name)
  if (!file.exists(dest))
    message(sprintf("  Downloading CHIRPS %d (%s)... (large; cached after first run)", year, resolution))
  .period_file(sprintf("%s/%s/%s", .chirps_base_urls, resolution, name), dest, .netcdf_last_day,
               sprintf("%d-01-01", year), sprintf("%d-12-31", year),
               total_seconds = if (is.null(timeout)) 0 else timeout)
}

# Daily rain of each point from CHIRPS NetCDF files: a list by point id of values named
# by DATE code (YYYYDOY). No-data days are left out.
.chirps_extract <- function(files, points, nodata) {
  rain <- stats::setNames(vector("list", nrow(points)), points$id)
  pts <- terra::vect(points[c("lon", "lat")], geom = c("lon", "lat"), crs = "EPSG:4326")
  for (path in files) {
    layers <- suppressWarnings(terra::rast(path))
    codes <- format(.netcdf_days(layers), "%Y%j")
    values <- as.matrix(suppressWarnings(terra::extract(layers, pts, ID = FALSE)))
    values[values <= nodata] <- NA
    for (k in seq_len(nrow(points))) {
      keep <- !is.na(values[k, ])
      rain[[k]] <- c(rain[[k]], stats::setNames(as.numeric(values[k, keep]), codes[keep]))
    }
  }
  rain
}

process_weather_nasapower_chirps <- function(shapefile, start_year, end_year,
    output_dir, id_col, lat_col, lon_col, n_cores, log_file, chirps_cache_dir,
    timeout = NULL, chunk_size = 128L) {
  if (length(chunk_size) != 1L || !is.finite(chunk_size) || chunk_size < 1L || chunk_size != floor(chunk_size))
    stop("chunk_size must be a positive integer")
  provider_prepare_output(output_dir, "process_weather_nasapower_chirps")
  resolution <- if (exists("CHIRPS_RESOLUTION")) CHIRPS_RESOLUTION else "p25"
  message(sprintf("--- Starting NASA-POWER + CHIRPS(%s) Hybrid (Years: %d-%d) ---",
                  resolution, start_year, end_year))
  period <- .published_period(start_year, end_year, 2)
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2])
  points <- points[order(.power_cell(points$lat, points$lon)), , drop = FALSE]
  files <- NULL
  if (any(abs(points$lat) <= .chirps_lat_limit)) {
    years <- as.integer(format(period, "%Y"))
    if (years[2] > .chirps_last_year)
      stop("CHIRPS v2 ended with December 2026, so there is no CHIRPS v2 rain for ", years[2],
           ". Use CHIRPS v3 (NASA_POWER_CHIRPS_V3) or end the period in 2026.")
    for (year in years[1]:years[2])
      files <- c(files, .chirps_year_file(year, resolution, chirps_cache_dir, timeout))
  } else if (nrow(points)) {
    message("  All points outside CHIRPS coverage (|lat| > 50); using NASA-POWER rain.")
  }
  # Rain histories are held in memory for one batch of points at a time.
  for (batch in split(seq_len(nrow(points)), (seq_len(nrow(points)) - 1L) %/% chunk_size)) {
    .write_chirps_batch(points[batch, , drop = FALSE], files, period, resolution,
                        output_dir, n_cores, log_file)
  }
  message(sprintf("\nNASA-POWER + CHIRPS processing complete. Check '%s'.\n", output_dir))
  invisible(NULL)
}

.write_chirps_batch <- function(points, files, period, resolution, output_dir, n_cores, log_file) {
  # CHIRPS covers 50S-50N only; GDAL warns about samples outside its extent.
  covered <- points[abs(points$lat) <= .chirps_lat_limit, , drop = FALSE]
  rain <- if (length(files) && nrow(covered)) .chirps_extract(files, covered, .chirps_nodata)
  .power_write_points(points, period[1], period[2], output_dir, n_cores, log_file, rain = rain,
    list(source = "NASA-POWER + CHIRPS rain", insi = "NAPC", tag = "NASA_POWER_CHIRPS",
         rain_label = sprintf("CHIRPS(%s)", resolution), rain_name = "CHIRPS"))
}

.hybrid_cached_power <- function(output_dir, id, lat, lon, start, end) {
  # Preserve the entire grid/sampling suffix. Never search unrelated caches.
  name <- basename(output_dir)
  if (!grepl("NASA_POWER_CHIRPS", name, fixed = TRUE)) return(NULL)
  base <- sub("NASA_POWER_CHIRPS", "NASA_POWER", name, fixed = TRUE)
  path <- file.path(dirname(output_dir), base, paste0(id, ".WTH"))
  if (!file.exists(path)) return(NULL)
  tryCatch({
    parsed <- .weather_repair_parse_wth(path)
    if (parsed$status != "ok" || !grepl("NASA-POWER", parsed$lines[1], fixed = TRUE) ||
        grepl("CHIRPS", parsed$lines[1], fixed = TRUE)) return(NULL)
    header <- grep("^@\\s+INSI", parsed$lines)[1]
    if (is.na(header)) return(NULL)
    meta <- strsplit(trimws(parsed$lines[header + 1L]), "\\s+")[[1]]
    if (length(meta) != 8L) return(NULL)
    values <- suppressWarnings(as.numeric(meta[c(2,3,7,8)]))
    if (any(!is.finite(values)) || abs(values[1] - lat) > 0.000051 ||
        abs(values[2] - lon) > 0.000051 || any(values[3:4] != 2)) return(NULL)
    dat <- parsed$dat
    expected <- format(seq(as.Date(start), as.Date(end), by = "day"), "%Y%j")
    if (anyDuplicated(dat$DATE) || !all(expected %in% dat$DATE)) return(NULL)
    dat <- dat[match(expected, dat$DATE), , drop = FALSE]
    if (any(!is.finite(as.matrix(dat[, .weather_repair_default_vars]))) ||
        any(dat$WIND < 0) || any(dat$RH2M < 0 | dat$RH2M > 100)) return(NULL)
    weather_validate_daily_forcing(dat, start, end, allow_temperature_inversion = TRUE)
    dates <- dat$..DATE_OBJ
    dat$YEAR <- as.integer(format(dates, "%Y")); dat$MM <- as.integer(format(dates, "%m"))
    dat
  }, error = function(e) NULL)
}
.hybrid_cached_power <- function(output_dir, id, lat, lon, start, end) {
  # Preserve the entire grid/sampling suffix. Never search unrelated caches.
  name <- basename(output_dir)
  if (!grepl("NASA_POWER_CHIRPS", name, fixed = TRUE)) return(NULL)
  base <- sub("NASA_POWER_CHIRPS", "NASA_POWER", name, fixed = TRUE)
  path <- file.path(dirname(output_dir), base, paste0(id, ".WTH"))
  if (!file.exists(path)) return(NULL)
  tryCatch({
    parsed <- .weather_repair_parse_wth(path)
    if (parsed$status != "ok" || !grepl("NASA-POWER", parsed$lines[1], fixed = TRUE) ||
        grepl("CHIRPS", parsed$lines[1], fixed = TRUE)) return(NULL)
    header <- grep("^@\\s+INSI", parsed$lines)[1]
    if (is.na(header)) return(NULL)
    meta <- strsplit(trimws(parsed$lines[header + 1L]), "\\s+")[[1]]
    if (length(meta) != 8L) return(NULL)
    values <- suppressWarnings(as.numeric(meta[c(2,3,7,8)]))
    if (any(!is.finite(values)) || abs(values[1] - lat) > 0.000051 ||
        abs(values[2] - lon) > 0.000051 || any(values[3:4] != 2)) return(NULL)
    dat <- parsed$dat
    expected <- format(seq(as.Date(start), as.Date(end), by = "day"), "%Y%j")
    if (anyDuplicated(dat$DATE) || !all(expected %in% dat$DATE)) return(NULL)
    dat <- dat[match(expected, dat$DATE), , drop = FALSE]
    if (any(!is.finite(as.matrix(dat[, .weather_repair_default_vars]))) ||
        any(dat$WIND < 0) || any(dat$RH2M < 0 | dat$RH2M > 100)) return(NULL)
    weather_validate_daily_forcing(dat, start, end, allow_temperature_inversion = TRUE)
    dates <- dat$..DATE_OBJ
    dat$YEAR <- as.integer(format(dates, "%Y")); dat$MM <- as.integer(format(dates, "%m"))
    dat
  }, error = function(e) NULL)
}
