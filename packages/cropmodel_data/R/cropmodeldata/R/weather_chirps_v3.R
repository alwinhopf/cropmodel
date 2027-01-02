# File: weather_chirps_v3.R
# ---------------------------------------------------------------------------
# CHIRPS v3 daily rainfall extraction and NASA POWER hybrid.
#
# extract_chirps_v3_rainfall() returns per-point named daily rainfall vectors
# keyed by DSSAT DATE (YYYYDOY). process_weather_nasapower_chirps_v3() uses
# those vectors to replace NASA POWER rainfall while keeping all other weather
# variables from NASA POWER. Mirrors weather_chirps_v3.py.
# ---------------------------------------------------------------------------

.chirps_v3_config <- function(key, default) {
  if (exists(".cropmodeldata_config_get", mode = "function")) {
    .cropmodeldata_config_get(paste0("weather.chirps_v3.", key), default)
  } else if (requireNamespace("cropmodeldata", quietly = TRUE) &&
             exists(".cropmodeldata_config_get", asNamespace("cropmodeldata"), inherits = FALSE)) {
    get(".cropmodeldata_config_get", asNamespace("cropmodeldata"))(paste0("weather.chirps_v3.", key), default)
  } else {
    default
  }
}

.chirps_v3_lat_limit <- function() {
  if (exists(".cropmodeldata_config_number", mode = "function")) {
    .cropmodeldata_config_number("weather.chirps_v3.latitude_limit", 60)
  } else if (requireNamespace("cropmodeldata", quietly = TRUE) &&
             exists(".cropmodeldata_config_number", asNamespace("cropmodeldata"), inherits = FALSE)) {
    get(".cropmodeldata_config_number", asNamespace("cropmodeldata"))("weather.chirps_v3.latitude_limit", 60)
  } else {
    60
  }
}

.chirps_v3_nodata <- function() {
  if (exists(".cropmodeldata_config_number", mode = "function")) {
    .cropmodeldata_config_number("weather.chirps_v3.nodata", -9999)
  } else if (requireNamespace("cropmodeldata", quietly = TRUE) &&
             exists(".cropmodeldata_config_number", asNamespace("cropmodeldata"), inherits = FALSE)) {
    get(".cropmodeldata_config_number", asNamespace("cropmodeldata"))("weather.chirps_v3.nodata", -9999)
  } else {
    -9999
  }
}

.chirps_v3_options <- function(product = NULL, stream = NULL,
                               fetch_mode = NULL, resolution = NULL) {
  product <- tolower(if (is.null(product)) .chirps_v3_config("product", "rnl") else product)
  stream <- tolower(if (is.null(stream)) .chirps_v3_config("stream", "final") else stream)
  fetch_mode <- tolower(if (is.null(fetch_mode)) .chirps_v3_config("fetch_mode", "monthly_netcdf") else fetch_mode)
  resolution <- tolower(if (is.null(resolution)) .chirps_v3_config("resolution", "p05") else resolution)
  if (!product %in% c("rnl", "sat")) stop("chirps_product must be 'rnl' or 'sat'.", call. = FALSE)
  if (!stream %in% c("final", "prelim")) stop("chirps_stream must be 'final' or 'prelim'.", call. = FALSE)
  if (!fetch_mode %in% c("monthly_netcdf", "yearly_netcdf", "gee", "remote_cog")) {
    stop("chirps_fetch_mode must be 'monthly_netcdf', 'yearly_netcdf', 'gee', or 'remote_cog'.", call. = FALSE)
  }
  if (resolution != "p05") {
    stop("CHIRPS v3 daily data is currently supported only at resolution 'p05'.", call. = FALSE)
  }
  if (stream == "prelim" && product != "sat") {
    stop("CHIRPS v3 preliminary daily data is available only for product 'sat'.", call. = FALSE)
  }
  if (stream == "prelim" && fetch_mode %in% c("monthly_netcdf", "gee", "remote_cog")) {
    stop("CHIRPS v3 preliminary daily NetCDF is currently exposed only byYear.", call. = FALSE)
  }
  list(product = product, stream = stream, fetch_mode = fetch_mode, resolution = resolution)
}

.chirps_v3_file_info <- function(year, month = NULL, product = NULL,
                                 stream = NULL, fetch_mode = NULL,
                                 resolution = NULL) {
  opt <- .chirps_v3_options(product, stream, fetch_mode, resolution)
  if (opt$fetch_mode == "monthly_netcdf") {
    if (is.null(month)) stop("month is required for monthly_netcdf.", call. = FALSE)
    fname <- sprintf("chirps-v3.0.%d.%02d.days_%s.nc", as.integer(year),
                     as.integer(month), opt$resolution)
    base_url <- .chirps_v3_config("base_url", "https://data.chc.ucsb.edu/products/CHIRPS/v3.0/daily")
    url <- sprintf("%s/%s/%s/netcdf/byMonth/%s", base_url,
                   opt$stream, opt$product, fname)
  } else {
    version <- if (opt$stream == "prelim") "v3.0_prelim" else "v3.0"
    fname <- sprintf("chirps-%s.%s.%d.days_%s.nc", version, opt$product,
                     as.integer(year), opt$resolution)
    base_url <- .chirps_v3_config("base_url", "https://data.chc.ucsb.edu/products/CHIRPS/v3.0/daily")
    url <- sprintf("%s/%s/%s/netcdf/byYear/%s", base_url,
                   opt$stream, opt$product, fname)
  }
  list(fname = fname, url = url, options = opt)
}

.chirps_v3_cache_path <- function(cache_dir, fname, product, stream, fetch_mode) {
  out_dir <- file.path(cache_dir, sprintf("v3_%s_%s_%s", stream, product, fetch_mode))
  dir.create(out_dir, recursive = TRUE, showWarnings = FALSE)
  file.path(out_dir, fname)
}

.chirps_v3_valid_netcdf <- function(path) !is.na(.netcdf_last_day(path))

.get_chirps_download_timeout <- function(timeout = NULL, default_val = NULL) {
  if (!is.null(timeout) && !is.na(timeout)) {
    return(as.integer(timeout))
  }
  cfg_val <- .cropmodeldata_config_number("weather.chirps_v3.download_timeout_seconds", NA)
  if (!is.na(cfg_val)) return(as.integer(cfg_val))
  # Legacy fallback for older scripts.
  opt_val <- getOption("cropmodeldata.timeout")
  if (!is.null(opt_val)) {
    val <- suppressWarnings(as.integer(opt_val))
    if (!is.na(val)) return(val)
  }
  if (is.null(default_val) || is.na(default_val)) default_val <- 14400
  default_val
}

# The satellite product (sat) starts in June 1998 (yearly files) or June 2000 (monthly).
.chirps_v3_sat_first_year <- 2000L

# Local path of one CHIRPS v3 daily NetCDF, downloaded or refreshed when needed.
#
# Returns NULL only for a period CHIRPS has not published yet, or one before the
# satellite product starts; an outage raises, so it never looks like missing rain.
.download_chirps_v3_file <- function(year, month, cache_dir, product, stream,
                                     fetch_mode, resolution, timeout = NULL) {
  info <- .chirps_v3_file_info(year, month, product, stream, fetch_mode, resolution)
  dest <- .chirps_v3_cache_path(cache_dir, info$fname, product, stream, fetch_mode)
  label <- if (!is.null(month)) sprintf("%d-%02d", year, month) else as.character(year)
  if (!file.exists(dest))
    message(sprintf("  Downloading CHIRPS v3 %s/%s %s (%s)...", stream, product, label, resolution))
  first <- as.Date(sprintf("%d-%02d-01", year, if (is.null(month)) 1L else month))
  last <- seq(first, by = if (is.null(month)) "year" else "month", length.out = 2)[2] - 1
  path <- tryCatch(
    .period_file(info$url, dest, .netcdf_last_day, first, last,
                 total_seconds = .get_chirps_download_timeout(timeout, default_val = 14400)),
    dssat_file_missing = function(e) {
      if (stream == "prelim")
        .stop_file_missing("CHIRPS v3 keeps preliminary data only until the final product replaces it; ",
                           "use stream 'final' for ", label, " (", conditionMessage(e), ")")
      if (product != "sat" || year > .chirps_v3_sat_first_year) stop(e)
      NULL
    })
  if (is.null(path))
    message(sprintf("  CHIRPS v3 %s/%s has no data for %s%s; the base source's rain is kept for it.",
                    stream, product, label, if (year > .chirps_v3_sat_first_year) " yet" else ""))
  path
}

# Whether CHIRPS may still have to publish this month.
.chirps_v3_unpublished <- function(year, month) {
  Sys.Date() - as.Date(sprintf("%d-%02d-01", year, month)) <= 31L + .weather_latency_days
}

.chirps_v3_months_for_range <- function(start_year, end_year, months = NULL) {
  today <- Sys.Date()
  if (!is.null(months)) {
    months <- unique(as.integer(months))
    if (any(is.na(months)) || any(months < 1L | months > 12L)) {
      stop("chirps_months values must be calendar months 1..12.", call. = FALSE)
    }
  }
  rows <- list()
  for (yr in seq.int(as.integer(start_year), as.integer(end_year))) {
    if (yr > lubridate::year(today)) next
    last_month <- if (yr == lubridate::year(today)) lubridate::month(today) else 12L
    for (mo in seq_len(last_month)) {
      if (!is.null(months) && !mo %in% months) next
      rows[[length(rows) + 1L]] <- c(year = yr, month = mo)
    }
  }
  if (!length(rows)) return(NULL)
  do.call(rbind, rows)
}

.chirps_v3_cog_dates <- function(year, months = NULL) {
  start <- as.Date(sprintf("%d-01-01", year))
  end <- min(as.Date(sprintf("%d-12-31", year)), Sys.Date() - 2)
  if (start > end) return(as.Date(character()))
  dates <- seq(start, end, by = "1 day")
  if (!is.null(months)) dates <- dates[lubridate::month(dates) %in% as.integer(months)]
  dates
}

.recover_chirps_v3_cog_failures <- function(vals, ok, dates, pid, lat, lon, year,
                                            product, stream, cache_dir) {
  # Returns the completed values; attribute "unpublished" marks days still to come.
  failed <- which(ok != 1)
  if (!length(failed)) return(vals)
  months <- as.integer(format(dates, "%m"))
  for (month in sort(unique(months[failed]))) {
    positions <- failed[months[failed] == month]
    codes <- format(dates[positions], "%Y%j")
    message(sprintf("  Recovering %d failed CHIRPS COG reads for %s from %s/%s monthly NetCDF %d-%02d...",
                    length(positions), pid, stream, product, year, month))
    path <- .download_chirps_v3_file(year, month, cache_dir, product, stream,
                                    "monthly_netcdf", "p05")
    if (is.null(path)) {
      if (.chirps_v3_unpublished(year, month)) {
        attr(vals, "unpublished") <- TRUE
        next
      }
      stop(sprintf("CHIRPS COG recovery unavailable for %s: %s",
                   pid, paste(codes, collapse = ", ")), call. = FALSE)
    }
    r <- terra::rast(path)
    recovered_dates <- format(as.Date(terra::time(r)), "%Y%j")
    selected <- match(codes, recovered_dates)
    if (anyDuplicated(recovered_dates) || anyNA(selected)) {
      stop(sprintf("CHIRPS COG recovery missing dates for %s: %s", pid,
                   paste(codes, collapse = ", ")), call. = FALSE)
    }
    recovered <- as.numeric(terra::extract(r[[selected]], matrix(c(lon, lat), ncol = 2))[1, ])
    recovered[!is.na(recovered) & recovered <= .chirps_v3_nodata()] <- NA_real_
    if (any(is.infinite(recovered) | recovered < 0, na.rm = TRUE)) {
      stop(sprintf("Invalid CHIRPS rainfall during COG recovery for %s", pid), call. = FALSE)
    }
    vals[positions] <- recovered
  }
  vals
}

# Rain at each row of `xy` (lon, lat) from one daily COG, or NULL when it stays unreadable.
.chirps_v3_cog_day <- function(url, xy) {
  settings <- c(GDAL_HTTP_CONNECTTIMEOUT = "10", GDAL_HTTP_TIMEOUT = "45",
                GDAL_HTTP_MAX_RETRY = "1", GDAL_DISABLE_READDIR_ON_OPEN = "EMPTY_DIR")
  previous <- Sys.getenv(names(settings), unset = NA_character_)
  on.exit({
    Sys.unsetenv(names(previous)[is.na(previous)])
    if (any(!is.na(previous))) do.call(Sys.setenv, as.list(previous[!is.na(previous)]))
  })
  do.call(Sys.setenv, as.list(settings))
  for (attempt in 1:2) {
    values <- tryCatch(as.numeric(suppressWarnings(terra::extract(terra::rast(url), xy))[, 1]),
                       error = function(e) NULL)
    if (!is.null(values) || attempt == 2L) return(values)
    Sys.sleep(1)
  }
}

# A point's cached year of rain, or NULL when it is absent or lacks some of the days.
.chirps_v3_read_cog_cache <- function(path, codes) {
  if (!file.exists(path)) return(NULL)
  cached <- tryCatch(utils::read.csv(path, stringsAsFactors = FALSE), error = function(e) NULL)
  if (is.null(cached) || !identical(as.character(cached$DATE), codes)) return(NULL)
  as.numeric(cached$RAIN)
}

# Daily rain read straight from the daily COGs; each day is opened once for all points.
.extract_chirps_v3_rain_remote_cog <- function(points, start_year, end_year, chirps_cache_dir,
                                               product, stream, months, n_cores = NULL) {
  base_url <- .chirps_v3_config("base_url", "https://data.chc.ucsb.edu/products/CHIRPS/v3.0/daily")
  month_tag <- if (is.null(months)) "all" else {
    paste0("m", paste(sprintf("%02d", sort(unique(as.integer(months)))), collapse = "-"))
  }
  if (is.null(n_cores)) {
    cores <- parallel::detectCores()
    n_cores <- if (is.na(cores)) 2L else min(8L, max(1L, cores - 1L))
  }
  cl <- NULL
  on.exit(if (!is.null(cl)) parallel::stopCluster(cl), add = TRUE)
  rain <- stats::setNames(vector("list", nrow(points)), points$id)
  for (year in start_year:end_year) {
    dates <- .chirps_v3_cog_dates(year, months)
    if (!length(dates)) next
    codes <- format(dates, "%Y%j")
    paths <- file.path(chirps_cache_dir, sprintf("cog_cache_%.5f_%.5f_%s_%s_%d_%s.csv",
                                                 points$lat, points$lon, product, stream, year, month_tag))
    years <- lapply(paths, .chirps_v3_read_cog_cache, codes = codes)
    pending <- which(vapply(years, is.null, logical(1)))
    if (length(pending)) {
      urls <- sprintf("/vsicurl/%s/%s/%s/cogs/%d/chirps-v3.0.%s.%s.cog", base_url, stream, product, year,
                      product, format(dates, "%Y.%m.%d"))
      xy <- as.matrix(points[pending, c("lon", "lat")])
      if (is.null(cl) && n_cores > 1L) cl <- parallel::makeCluster(n_cores)
      days <- if (is.null(cl)) lapply(urls, .chirps_v3_cog_day, xy = xy) else
        parallel::clusterApplyLB(cl, urls, .chirps_v3_cog_day, xy = xy)
      ok <- !vapply(days, is.null, logical(1))
      days[!ok] <- list(rep(NA_real_, length(pending)))
      values <- matrix(unlist(days), nrow = length(pending))
      values[!is.na(values) & values <= .chirps_v3_nodata()] <- NA_real_
      for (k in seq_along(pending)) {
        point <- points[pending[k], ]
        series <- .recover_chirps_v3_cog_failures(values[k, ], ok, dates, point$id, point$lat, point$lon,
                                                  year, product, stream, chirps_cache_dir)
        # A year with unpublished days is fetched again next time.
        if (is.null(attr(series, "unpublished"))) {
          stage <- paste0(paths[pending[k]], ".part")
          utils::write.csv(data.frame(DATE = codes, RAIN = series), stage, row.names = FALSE)
          file.rename(stage, paths[pending[k]])
        }
        years[[pending[k]]] <- as.numeric(series)
      }
    }
    for (k in seq_along(years)) {
      keep <- !is.na(years[[k]])
      rain[[k]] <- c(rain[[k]], stats::setNames(years[[k]][keep], codes[keep]))
    }
  }
  rain
}

# Google Earth Engine is reached through the Python package.
.extract_chirps_v3_rain_gee <- function(points, start_year, end_year, chirps_cache_dir,
                                        product, stream, months, gee_project = NULL) {
  input <- tempfile(fileext = ".csv"); output <- tempfile(fileext = ".json")
  on.exit(unlink(c(input, output)), add = TRUE)
  utils::write.csv(points[c("id", "lat", "lon")], input, row.names = FALSE)
  text <- function(value) if (is.null(value) || !nzchar(value)) "None" else
    as.character(jsonlite::toJSON(value, auto_unbox = TRUE))
  code <- sprintf(paste0("from cropmodel_data.weather_chirps_v3 import _extract_chirps_v3_rain_cli as run; ",
                         "run(%s, %d, %d, %s, %s, 'gee', %s, %s, gee_project=%s)"),
                  text(input), as.integer(start_year), as.integer(end_year), text(product), text(stream),
                  text(chirps_cache_dir), text(output), text(gee_project))
  script <- tempfile(fileext = ".py")
  on.exit(unlink(script), add = TRUE)
  writeLines(code, script, useBytes = TRUE)
  log <- suppressWarnings(system2(.python_path(), shQuote(script), stdout = TRUE, stderr = TRUE))
  status <- attr(log, "status")
  if (!is.null(status) && status != 0 || !file.exists(output)) {
    stop(sprintf("Python Earth Engine extraction failed:\n%s", paste(log, collapse = "\n")), call. = FALSE)
  }
  lapply(jsonlite::fromJSON(output, simplifyVector = FALSE)[points$id], function(series) {
    values <- vapply(series, as.numeric, numeric(1))
    if (is.null(months)) return(values)
    values[as.integer(format(as.Date(names(values), "%Y%j"), "%m")) %in% months]
  })
}

extract_chirps_v3_rainfall <- function(shapefile, start_year, end_year,
                                       id_col, lat_col, lon_col,
                                       chirps_cache_dir,
                                       product = NULL, stream = NULL,
                                       fetch_mode = NULL, resolution = NULL,
                                       months = NULL, gee_project = NULL,
                                       timeout = NULL, n_cores = NULL) {
  opt <- .chirps_v3_options(product, stream, fetch_mode, resolution)
  if (!is.null(months)) {
    months <- sort(unique(as.integer(months)))
    if (any(is.na(months)) || any(months < 1L | months > 12L)) {
      stop("chirps_months/months values must be calendar months 1..12.", call. = FALSE)
    }
  }
  dir.create(chirps_cache_dir, showWarnings = FALSE, recursive = TRUE)
  coords <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  points <- data.frame(id = coords$ids, lat = coords$lats, lon = coords$lons, stringsAsFactors = FALSE)
  out <- stats::setNames(vector("list", nrow(points)), points$id)
  points <- points[abs(points$lat) <= .chirps_v3_lat_limit(), , drop = FALSE]
  if (!nrow(points)) {
    message("  All points outside CHIRPS v3 coverage (|lat| > 60); using fallback rainfall.")
    return(out)
  }

  if (opt$fetch_mode == "remote_cog") {
    message("  Extracting CHIRPS v3 rainfall remotely from COGs in parallel...")
    out[points$id] <- .extract_chirps_v3_rain_remote_cog(
      points, start_year, end_year, chirps_cache_dir, opt$product, opt$stream, months, n_cores)
    return(out)
  }
  if (opt$fetch_mode == "gee") {
    message("  Extracting CHIRPS v3 rainfall via Google Earth Engine...")
    out[points$id] <- .extract_chirps_v3_rain_gee(
      points, start_year, end_year, chirps_cache_dir, opt$product, opt$stream, months, gee_project)
    return(out)
  }

  files <- character()
  if (opt$fetch_mode == "monthly_netcdf") {
    month_rows <- .chirps_v3_months_for_range(start_year, end_year, months = months)
    if (!is.null(month_rows) && nrow(month_rows) > 0) {
      for (i in seq_len(nrow(month_rows))) {
        p <- .download_chirps_v3_file(month_rows[i, "year"], month_rows[i, "month"],
                                      chirps_cache_dir, opt$product, opt$stream,
                                      opt$fetch_mode, opt$resolution, timeout = timeout)
        if (!is.null(p) && file.exists(p)) files <- c(files, p)
      }
    }
  } else {
    if (!is.null(months)) {
      stop("chirps_months/months is only supported with monthly_netcdf.", call. = FALSE)
    }
    current_year <- lubridate::year(Sys.Date())
    for (yr in seq.int(as.integer(start_year), min(as.integer(end_year), current_year))) {
      p <- .download_chirps_v3_file(yr, NULL, chirps_cache_dir, opt$product,
                                    opt$stream, opt$fetch_mode, opt$resolution, timeout = timeout)
      if (!is.null(p) && file.exists(p)) files <- c(files, p)
    }
  }
  if (!length(files)) {
    message("  No CHIRPS v3 files available; using fallback rainfall.")
    return(out)
  }

  message(sprintf("  Extracting CHIRPS v3 %s/%s rainfall for %d point(s) from %d file(s)...",
                  opt$stream, opt$product, nrow(points), length(files)))
  out[points$id] <- .chirps_extract(files, points, .chirps_v3_nodata())
  out
}

process_weather_nasapower_chirps_v3 <- function(shapefile, start_year, end_year,
                                                output_dir, id_col, lat_col, lon_col,
                                                n_cores, log_file, chirps_cache_dir,
                                                chirps_product = NULL,
                                                chirps_stream = NULL,
                                                chirps_fetch_mode = NULL,
                                                chirps_resolution = NULL,
                                                chirps_months = NULL,
                                                chirps_gee_project = NULL,
                                                timeout = NULL) {
  provider_prepare_output(output_dir, "process_weather_nasapower_chirps_v3")
  opt <- .chirps_v3_options(chirps_product, chirps_stream,
                            chirps_fetch_mode, chirps_resolution)
  message(sprintf("--- Starting NASA-POWER + CHIRPS-v3 %s/%s (%s, Years: %d-%d) ---",
                  opt$stream, opt$product, opt$fetch_mode, start_year, end_year))
  period <- .published_period(start_year, end_year, 2)
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2])
  if (!nrow(points)) {
    message("All weather files already exist. Skipping CHIRPS-v3 processing.")
    return(invisible(NULL))
  }
  years <- as.integer(format(period, "%Y"))
  rain <- extract_chirps_v3_rainfall(
    points, years[1], years[2], "id", "lat", "lon", chirps_cache_dir,
    product = opt$product, stream = opt$stream,
    fetch_mode = opt$fetch_mode, resolution = opt$resolution,
    months = chirps_months, gee_project = chirps_gee_project,
    timeout = timeout, n_cores = n_cores
  )
  .power_write_points(points, period[1], period[2], output_dir, n_cores, log_file, rain = rain,
    list(source = "NASA-POWER + CHIRPS-v3 rain", insi = "NCV3", tag = "NASA_POWER_CHIRPS_V3",
         rain_label = sprintf("CHIRPS-v3 %s/%s", opt$stream, opt$product), rain_name = "CHIRPS-v3"))
  message(sprintf("\nNASA-POWER + CHIRPS-v3 processing complete. Check '%s'.\n", output_dir))
  invisible(NULL)
}
