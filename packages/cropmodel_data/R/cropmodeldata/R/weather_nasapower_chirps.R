# File: weather_nasapower_chirps.R
# ---------------------------------------------------------------------------
# HYBRID weather source: NASA POWER (all variables) + CHIRPS (rainfall).
#
# NASA POWER is global and provides every DSSAT variable, but its rainfall is
# coarse (~0.5deg). CHIRPS is daily, ~0.05deg, 1981-present, station-blended,
# and far better for precipitation (especially tropics / semi-arid: Africa,
# India). This fetches NASA POWER per point and REPLACES the RAIN column with
# CHIRPS within its 50S-50N coverage, falling back to NASA POWER rain outside
# that band or over CHIRPS no-data cells, so output stays global.
#
# CHIRPS netCDF: https://data.chc.ucsb.edu/products/CHIRPS/v2.0/global_daily/netcdf/
# Cite: Funk et al. 2015, Sci. Data 2:150066.
#
# Mirrors process_weather_nasapower() but takes an extra `chirps_cache_dir`
# argument (like GridMET's cache dir). Resolution via global CHIRPS_RESOLUTION
# ("p05" default or "p25").
# ---------------------------------------------------------------------------

.chirps_valid_netcdf <- function(path) {
  if (!file.exists(path) || is.na(file.info(path)$size) || file.info(path)$size == 0) return(FALSE)
  tryCatch({
    r <- suppressWarnings(terra::rast(path))
    if (terra::nlyr(r) < 1) return(FALSE)
    e <- terra::ext(r)
    xy <- matrix(c((e[1] + e[2]) / 2, (e[3] + e[4]) / 2), ncol = 2)
    invisible(terra::extract(r[[1]], xy))
    TRUE
  }, error = function(e) {
    message(sprintf("  Invalid/corrupt CHIRPS NetCDF %s: %s",
                    basename(path), conditionMessage(e)))
    FALSE
  })
}

.download_valid_chirps <- function(url, dest, timeout = NULL) {
  if (file.exists(dest) && .chirps_valid_netcdf(dest)) return(TRUE)
  if (file.exists(dest)) {
    message(sprintf("  Removing corrupt cached CHIRPS file: %s", basename(dest)))
    unlink(dest)
  }
  tmp <- paste0(dest, ".part-", Sys.getpid())
  unlink(tmp)
  old_timeout <- getOption("timeout")
  chirps_timeout <- .get_chirps_download_timeout(timeout, default_val = 3600)
  options(timeout = max(chirps_timeout, old_timeout))
  on.exit(options(timeout = old_timeout), add = TRUE)
  ok <- tryCatch({
    .provider_retry(function() utils::download.file(url, tmp, mode = "wb", quiet = TRUE),
                    attempts = 3L, delay_seconds = 2)
    TRUE
  }, error = function(e) {
    message("  CHIRPS download failed: ", conditionMessage(e))
    FALSE
  })
  if (!ok || !.chirps_valid_netcdf(tmp)) {
    unlink(tmp)
    return(FALSE)
  }
  file.rename(tmp, dest)
}

.process_weather_nasapower_chirps_batch <- function(shapefile, start_year, end_year,
                                             output_dir, id_col, lat_col, lon_col,
                                             n_cores, log_file, chirps_cache_dir,
                                             timeout = NULL, checked = new.env(parent = emptyenv())) {
  provider_prepare_output(output_dir, "process_weather_nasapower_chirps")

  res <- if (exists("CHIRPS_RESOLUTION")) CHIRPS_RESOLUTION else "p25"
  chirps_lat_limit <- 50.0
  chirps_nodata <- -9999

  message(sprintf("--- Starting NASA-POWER + CHIRPS(%s) Hybrid (Years: %d-%d) ---",
                  res, start_year, end_year))

  start_date_str <- paste0(start_year, "-01-01")
  current_year <- lubridate::year(Sys.Date())
  if (end_year == current_year) {
    end_date_str <- as.character(Sys.Date() - 2)
    message(sprintf("End year is current year. Fetching up to: %s", end_date_str))
  } else {
    end_date_str <- paste0(end_year, "-12-31")
  }

  dir.create(output_dir, showWarnings = FALSE, recursive = TRUE)
  dir.create(chirps_cache_dir, showWarnings = FALSE, recursive = TRUE)

  # Extract coordinates and IDs robustly
  coords_list <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  ids <- coords_list$ids
  lats <- coords_list$lats
  lons <- coords_list$lons

  # --- 1. CHIRPS: download yearly netCDFs and extract per-point daily rain ---
  # chirps_rain[[point_id]] is a named numeric vector keyed by "YYYYDOY".
  chirps_rain <- setNames(vector("list", length(ids)), ids)
  in_band <- abs(lats) <= chirps_lat_limit
  if (any(in_band)) {
    base_urls <- c(
      "https://data.chc.ucsb.edu/products/CHIRPS/v2.0/global_daily/netcdf",
      "https://data.chc.ucsb.edu/products/CHIRPS-2.0/global_daily/netcdf"
    )
    # Do not ask GDAL to sample outside the CHIRPS raster extent. Besides
    # producing meaningless no-data rows, remote NetCDF drivers emit
    # arrayStartIdx out-of-range warnings for those coordinates.
    extract_ids <- ids[in_band]
    pts <- terra::vect(data.frame(lon = lons[in_band], lat = lats[in_band]),
                       geom = c("lon", "lat"), crs = "EPSG:4326")
    for (yr in start_year:end_year) {
      fname <- sprintf("chirps-v2.0.%d.days_%s.nc", yr, res)
      dest  <- file.path(chirps_cache_dir, fname)
      if (!exists(dest, envir = checked, inherits = FALSE)) {
        if (!file.exists(dest) || !.chirps_valid_netcdf(dest)) {
          message(sprintf("  Downloading CHIRPS %d (%s)... (large; cached after first run)", yr, res))
          for (base_url in base_urls) {
            url <- sprintf("%s/%s/%s", base_url, res, fname)
            if (.download_valid_chirps(url, dest, timeout = timeout)) {
              break
            }
          }
        }
        assign(dest, file.exists(dest) && .chirps_valid_netcdf(dest), envir = checked)
      }
      if (!get(dest, envir = checked)) next
      tryCatch({
        r <- suppressWarnings(terra::rast(dest))                      # one layer per day
        tvals <- terra::time(r)
        if (all(is.na(tvals))) {
          # Fall back to layer names if time() is unset.
          tvals <- as.Date(gsub(".*?(\\d{4}\\.\\d{2}\\.\\d{2}).*", "\\1",
                                names(r)), format = "%Y.%m.%d")
        }
        date_codes <- sprintf("%d%03d", lubridate::year(tvals),
                              lubridate::yday(tvals))
        ex <- suppressWarnings(terra::extract(r, pts, ID = FALSE))     # rows=points, cols=days
        ex <- as.matrix(ex)
        ex[ex <= chirps_nodata] <- NA
        for (j in seq_along(extract_ids)) {
          vals <- ex[j, ]
          keep <- !is.na(vals)
          if (any(keep)) {
            v <- setNames(as.numeric(vals[keep]), date_codes[keep])
            chirps_rain[[extract_ids[j]]] <- c(chirps_rain[[extract_ids[j]]], v)
          }
        }
      }, error = function(e)
        message(sprintf("  CHIRPS %d extraction failed: %s", yr, conditionMessage(e))))
    }
  } else {
    message("  All points outside CHIRPS coverage (|lat| > 50); using NASA-POWER rain.")
  }

  nasa_params <- c("T2M_MAX", "T2M_MIN", "ALLSKY_SFC_SW_DWN", "PRECTOTCORR",
                   "T2MDEW", "RH2M", "WS2M")

  message(sprintf("Processing %d point(s) (NASA-POWER + CHIRPS merge)...", length(ids)))

  # --- 2. NASA POWER per point + CHIRPS rain merge (serial; get_power is the
  #        network bottleneck and nasapower self-throttles) ---
  for (i in seq_len(nrow(shapefile))) {
    latitude  <- lats[i]; longitude <- lons[i]; point_id <- ids[i]
    output_file <- file.path(output_dir, sprintf("%s.WTH", point_id))
    if (.weather_file_current(output_file, start_date_str, end_date_str)) next

    tryCatch({
      weather_data <- .hybrid_cached_power(output_dir, point_id, latitude, longitude, start_date_str, end_date_str)
      cached_wind <- !is.null(weather_data)
      if (!cached_wind) {
        power_data <- .provider_retry(function() nasapower::get_power(
          community = "AG", lonlat = c(longitude, latitude),
          pars = nasa_params, dates = c(start_date_str, end_date_str),
          temporal_api = "DAILY"))
        if (nrow(power_data) == 0) stop("No data returned from NASA-POWER.")

        weather_data <- power_data %>%
          dplyr::rename(SRAD = ALLSKY_SFC_SW_DWN, TMAX = T2M_MAX, TMIN = T2M_MIN,
                        RAIN = PRECTOTCORR, TDEW = T2MDEW, RH2M = RH2M, WIND = WS2M) %>%
          dplyr::mutate(DATE = sprintf("%d%03d", YEAR, DOY)) %>%
          dplyr::mutate(dplyr::across(dplyr::where(is.numeric), ~ ifelse(. == -999, -99, .)))

      }
      # Merge CHIRPS rainfall over NASA-POWER rain (within coverage band).
      n_chirps <- 0
      cr <- chirps_rain[[point_id]]
      if (abs(latitude) <= chirps_lat_limit && !is.null(cr) && length(cr) > 0) {
        idx <- match(weather_data$DATE, names(cr))
        hit <- !is.na(idx)
        weather_data$RAIN[hit] <- as.numeric(cr[idx[hit]])
        n_chirps <- sum(hit)
      }

      # NASA POWER occasionally returns a true NA rather than its documented
      # -999 sentinel for an otherwise complete day. Keep the WTH numeric so it
      # can be validated, repaired (when enabled), or rejected cleanly by DSSAT.
      weather_data <- .normalize_weather_missing_values(
        weather_data,
        point_id = point_id,
        output_file = output_file,
        output_dir = output_dir,
        source_label = "NASA_POWER_CHIRPS"
      )

      rain_src <- if (n_chirps > 0)
        sprintf("CHIRPS(%s) where available, %d days; NASA-POWER otherwise", res, n_chirps)
      else "NASA-POWER (CHIRPS unavailable here)"

      trimmed <- .weather_trim_latency(weather_data, end_date_str)
      weather_data <- trimmed$data
      weather_validate_daily_forcing(weather_data, start_date_str, trimmed$end, allow_temperature_inversion = TRUE)
      weather_data$TAVG <- (weather_data$TMAX + weather_data$TMIN) / 2
      tav <- mean(weather_data$TAVG, na.rm = TRUE)
      monthly_temps <- weather_data %>% dplyr::group_by(YEAR, MM) %>%
        dplyr::summarise(TAVG_MON = mean(TAVG, na.rm = TRUE), .groups = "drop")
      annual_amps <- monthly_temps %>% dplyr::group_by(YEAR) %>%
        dplyr::summarise(AMP_YR = max(TAVG_MON) - min(TAVG_MON), .groups = "drop")
      amp <- mean(annual_amps$AMP_YR, na.rm = TRUE)

      wth_header <- sprintf(
        "$WEATHER DATA: NASA-POWER + CHIRPS rain (Point ID: %s) [%s]\n@ INSI      LAT      LONG  ELEV   TAV   AMP REFHT WNDHT\n  NAPC %8.4f %9.4f   -99 %5.1f %5.1f   2.0   2.0\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
        point_id, rain_src, latitude, longitude, tav, amp)

      # Shared formatting preserves the DSSAT separator and checks width.

      weather_lines <- with(weather_data, sprintf(
        "%7s%s%s%s%s%s%s%s",
        DATE, .format_wth_value(SRAD), .format_wth_value(TMAX), .format_wth_value(TMIN),
        .format_wth_value(RAIN), .format_wth_value(TDEW), .format_wth_value(RH2M), .format_wth_value(if (cached_wind) WIND else .weather_wind_run(WIND))))
      weather_lines <- gsub("-99.0", "  -99", weather_lines, fixed = TRUE)
      weather_atomic_write(c(wth_header, weather_lines), output_file)

    }, error = function(e) {
      if (inherits(e, "dssat_connectivity_error")) stop(e)
      error_message <- sprintf(
        "\n--- ERROR on task %d ---\nFailed point ID: %s\nCoords: Lat: %.3f, Lon: %.3f\nError: %s\n",
        i, point_id, latitude, longitude, conditionMessage(e))
      cat(error_message); write(error_message, file = log_file, append = TRUE)
    })
  }

  message(sprintf("\nNASA-POWER + CHIRPS processing complete. Check '%s'.\n", output_dir))
}

# Bound live rainfall histories and skip completed points before extraction.
process_weather_nasapower_chirps <- function(shapefile, start_year, end_year,
    output_dir, id_col, lat_col, lon_col, n_cores, log_file, chirps_cache_dir,
    timeout = NULL, chunk_size = 128L) {
  if (length(chunk_size) != 1L || !is.finite(chunk_size) || chunk_size < 1L || chunk_size != floor(chunk_size))
    stop("chunk_size must be a positive integer")
  last_day <- if (end_year == as.integer(format(Sys.Date(), "%Y"))) Sys.Date() - 2 else as.Date(paste0(end_year, "-12-31"))
  pending <- which(!vapply(file.path(output_dir, paste0(shapefile[[id_col]], ".WTH")), .weather_file_current,
                           logical(1), start = paste0(start_year, "-01-01"), end = last_day))
  checked <- new.env(parent = emptyenv())
  for (batch in split(pending, ceiling(seq_along(pending) / chunk_size))) {
    .process_weather_nasapower_chirps_batch(shapefile[batch, , drop = FALSE], start_year, end_year,
      output_dir, id_col, lat_col, lon_col, n_cores, log_file, chirps_cache_dir, timeout, checked)
  }
  invisible(NULL)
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
