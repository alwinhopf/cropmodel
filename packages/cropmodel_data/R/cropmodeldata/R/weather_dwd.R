# File: weather_dwd.R   (R twin of python/cropmodeldata/weather_dwd.py)
#
# Weather source: DWD (Deutscher Wetterdienst) Open Data — daily climate station
# observations for Germany -> DSSAT .WTH.
#
# WHY: for German / Central-European sites the national service's quality-
# controlled gauge network beats a global reanalysis. The daily "kl" product
# gives max/min/mean temperature, precipitation, sunshine duration, wind,
# humidity and vapour pressure directly.
#
# ACCESS (fully open, no key): https://opendata.dwd.de/ (CDC). DSSAT's daily
# SOLAR RADIATION is estimated from sunshine duration (SDK) with the
# Angstrom-Prescott relation (FAO-56); where SDK is missing, SRAD is -99.
#
# Coverage: Germany.

DWD_KL_URL <- "https://opendata.dwd.de/climate_environment/CDC/observations_germany/climate/daily/kl/"
DWD_STATION_DESC <- "KL_Tageswerte_Beschreibung_Stationen.txt"


# --- Solar radiation from sunshine duration (Angstrom-Prescott / FAO-56) ------
.dwd_extraterrestrial <- function(lat_deg, doy) {
  extraterrestrial_radiation(lat_deg, doy)
}

.dwd_srad_from_sunshine <- function(lat_deg, doy, sunshine_h, a_s = 0.25, b_s = 0.50) {
  e <- .dwd_extraterrestrial(lat_deg, doy)
  N <- 24 / pi * e$ws
  frac <- ifelse(N > 0, pmin(pmax(sunshine_h / N, 0), 1), 0)
  Rs <- (a_s + b_s * frac) * e$Ra
  Rs <- pmin(pmax(Rs, 0), 0.8 * e$Ra)
  ifelse(is.na(sunshine_h), NA_real_, Rs)
}

.dwd_tdew_from_vp <- function(vpm_hpa) {
  ln <- ifelse(vpm_hpa > 0, log(vpm_hpa / 6.1094), NA_real_)
  (243.04 * ln) / (17.625 - ln)
}


# --- Station metadata + per-station daily data (cached on disk) ---------------
.dwd_stations <- function(cache_dir) {
  local <- .refreshed_file(paste0(DWD_KL_URL, "historical/", DWD_STATION_DESC), file.path(cache_dir, DWD_STATION_DESC),
                           function(path) isTRUE(startsWith(readLines(path, n = 1L, warn = FALSE), "Stations_id")))
  lines <- readLines(local, encoding = "latin1", warn = FALSE)
  rows <- list()
  for (ln in lines[-(1:2)]) {                       # skip header + dashed rule
    if (!nzchar(trimws(ln))) next
    # First 6 fields are whitespace-delimited numbers; the station name follows.
    parts <- strsplit(trimws(ln), "\\s+")[[1]]
    if (length(parts) < 6) next
    sid <- suppressWarnings(as.integer(parts[1]))
    von <- suppressWarnings(as.integer(parts[2]))
    bis <- suppressWarnings(as.integer(parts[3]))
    elev <- suppressWarnings(as.numeric(parts[4]))
    lat <- suppressWarnings(as.numeric(parts[5]))
    lon <- suppressWarnings(as.numeric(parts[6]))
    if (is.na(sid) || is.na(lat) || is.na(lon)) next
    rows[[length(rows) + 1]] <- data.frame(
      station_id = sprintf("%05d", sid), von = von, bis = bis,
      elev = elev, lat = lat, lon = lon, stringsAsFactors = FALSE)
  }
  if (length(rows) == 0) return(data.frame())
  do.call(rbind, rows)
}

.dwd_historical_index <- function(cache_dir) {
  zip_names <- function(path) {
    html <- paste(readLines(path, warn = FALSE), collapse = "\n")
    regmatches(html, gregexpr("(?<=href=\")tageswerte_KL_[^\"]+_hist\\.zip", html, perl = TRUE))[[1]]
  }
  # The names contain the last day, so they change when DWD extends the files.
  names <- zip_names(.refreshed_file(paste0(DWD_KL_URL, "historical/"), file.path(cache_dir, "_hist_index.html"),
                                     function(path) length(zip_names(path)) > 0))
  idx <- list()
  for (n in names) {
    p <- strsplit(n, "_")[[1]]
    if (length(p) >= 3) idx[[sprintf("%05d", as.integer(p[3]))]] <- n
  }
  idx
}

# Daily frame of a DWD product zip; empty when it holds no product. An unreadable zip raises.
.dwd_parse_product <- function(zip_path) {
  files <- utils::unzip(zip_path, list = TRUE)$Name
  prod <- files[grepl("^produkt", files)]
  if (length(prod) == 0) return(data.frame())
  con <- unz(zip_path, prod[1])
  df <- utils::read.csv2(con, sep = ";", dec = ".", stringsAsFactors = FALSE,
                         strip.white = TRUE, na.strings = c("-999", "-999.0"))
  names(df) <- trimws(names(df))
  if (!"MESS_DATUM" %in% names(df)) return(data.frame())
  df$DATE <- as.Date(as.character(df$MESS_DATUM), format = "%Y%m%d")
  df[!is.na(df$DATE), ]
}

# Newest day in a DWD product zip, or NA when it cannot be read.
.dwd_zip_last_day <- function(path) {
  daily <- tryCatch(.dwd_parse_product(path), error = function(e) NULL, warning = function(w) NULL)
  if (is.null(daily) || !nrow(daily)) as.Date(NA) else max(daily$DATE)
}

# One station's series up to `last_day` from the historical and the recent file.
# An outage raises, so that a point never moves on to a farther station because of it.
.dwd_fetch_station <- function(station_id, hist_name, cache_dir, last_day) {
  columns <- c("DATE", "TXK", "TNK", "RSK", "SDK", "FM", "UPM", "VPM")
  read <- function(path) {
    daily <- .dwd_parse_product(path)
    for (name in setdiff(columns, names(daily))) daily[[name]] <- rep(NA_real_, nrow(daily))
    daily[columns]
  }
  out <- NULL
  if (!is.null(hist_name)) {
    local <- file.path(cache_dir, hist_name)
    if (!file.exists(local) || is.na(.dwd_zip_last_day(local)))
      .download_file(paste0(DWD_KL_URL, "historical/", hist_name), local,
                     valid = function(path) !is.na(.dwd_zip_last_day(path)))
    out <- read(local)
  }
  # Recent (last ~1.5 yr): predictable name, may not exist for closed stations.
  if (is.null(out) || max(out$DATE) < last_day) {
    name <- sprintf("tageswerte_KL_%s_akt.zip", station_id)
    local <- tryCatch(.period_file(paste0(DWD_KL_URL, "recent/", name), file.path(cache_dir, name),
                                   .dwd_zip_last_day, last_day, last_day),
                      dssat_file_missing = function(e) NULL)
    if (!is.null(local)) out <- rbind(out, read(local))
  }
  if (is.null(out)) return(data.frame())
  out <- out[!duplicated(out$DATE), ]
  out[order(out$DATE), ]
}


# --- Build a DSSAT-ready frame for one station over [start,end] ---------------
.dwd_build_frame <- function(daily, lat, start_year, end_year) {
  d <- daily[!is.na(daily$DATE), ]
  yr <- as.integer(format(d$DATE, "%Y"))
  d <- d[yr >= start_year & yr <= end_year, ]
  if (nrow(d) == 0) return(d)
  doy <- as.integer(format(d$DATE, "%j"))
  num <- function(col) if (col %in% names(d)) suppressWarnings(as.numeric(d[[col]])) else rep(NA_real_, nrow(d))
  out <- data.frame(
    DATE = sprintf("%d%03d", as.integer(format(d$DATE, "%Y")), doy),
    YEAR = as.integer(format(d$DATE, "%Y")),
    MM   = as.integer(format(d$DATE, "%m")),
    TMAX = num("TXK"), TMIN = num("TNK"), RAIN = num("RSK"),
    RH2M = num("UPM"), WIND = num("FM"),
    stringsAsFactors = FALSE)
  out$SRAD <- .dwd_srad_from_sunshine(lat, doy, num("SDK"))
  out$TDEW <- .dwd_tdew_from_vp(num("VPM"))
  out[!is.na(out$TMAX) & !is.na(out$TMIN), ]
}


# --- .WTH writer (shared format with the other weather modules) ---------------
.dwd_write_wth <- function(df, pid, lat, lon, elev, output_dir, allow_temperature_inversion = FALSE) {
  df <- weather_validate_daily_forcing(df, allow_temperature_inversion = allow_temperature_inversion)
  ta <- .wth_tav_amp(df$YEAR, df$MM, (df$TMAX + df$TMIN) / 2)
  tav <- ta[["tav"]]; amp <- ta[["amp"]]
  header <- sprintf(
    "$WEATHER DATA: DWD (Point ID: %s)\n%s\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
    pid, .format_wth_station("DWD", lat, lon, elev, tav, amp, 2.0, 10.0))

  d <- df; for (c in c("SRAD","TMAX","TMIN","RAIN","TDEW","RH2M","WIND")) d[[c]][is.na(d[[c]])] <- -99
  lines <- sprintf("%7s%s%s%s%s%s%s%s",
                   d$DATE, .format_wth_value(d$SRAD), .format_wth_value(d$TMAX), .format_wth_value(d$TMIN),
                   .format_wth_value(d$RAIN), .format_wth_value(d$TDEW), .format_wth_value(d$RH2M), .format_wth_value(.weather_wind_run(d$WIND)))
  lines <- gsub("-99.0", "  -99", lines, fixed = TRUE)
  weather_atomic_write(c(header, lines), file.path(output_dir, sprintf("%s.WTH", pid)))
}


# --- Public entry point -------------------------------------------------------
# For each point the nearest station with a complete record (within max_station_km) is
# used. Station downloads are cached and shared. The run stops when DWD cannot be reached.
process_weather_dwd <- function(shapefile, start_year, end_year, output_dir,
                                id_col, lat_col, lon_col, n_cores, log_file,
                                dwd_cache_dir, max_station_km = 70) {
  provider_prepare_output(output_dir, "process_weather_dwd")
  period <- .published_period(start_year, end_year, 1)
  message(sprintf("--- Starting DWD Download (Years: %d-%d) ---", start_year, end_year))

  stations <- .dwd_stations(dwd_cache_dir)
  hist_idx <- .dwd_historical_index(dwd_cache_dir)
  # Keep only stations whose record spans the requested window.
  settled <- min(period[2], Sys.Date() - .weather_latency_days)
  stations <- stations[stations$von <= as.integer(format(period[1], "%Y%m%d")) &
                         stations$bis >= as.integer(format(settled, "%Y%m%d")), ]
  if (nrow(stations) == 0) { message("DWD: no stations cover the requested period."); return(invisible()) }
  message(sprintf("DWD: %d candidate stations cover %d-%d.", nrow(stations), start_year, end_year))
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2])

  # Kept by each worker across its points; only the requested period stays in memory.
  station_cache <- new.env(parent = emptyenv())
  get_daily <- function(sid) {
    if (is.null(station_cache[[sid]])) {
      daily <- .dwd_fetch_station(sid, hist_idx[[sid]], dwd_cache_dir, period[2])
      station_cache[[sid]] <- if (nrow(daily)) daily[daily$DATE >= period[1], ] else daily
    }
    station_cache[[sid]]
  }

  write_point <- function(point) {
    tryCatch({
      km <- .ghcn_haversine(point$lat, point$lon, stations$lat, stations$lon)
      for (j in order(km)[seq_len(sum(km <= max_station_km))]) {
        daily <- get_daily(stations$station_id[j])
        if (!nrow(daily)) next
        frame <- .dwd_build_frame(daily, stations$lat[j], start_year, end_year)
        # Many stations measure no sunshine or no rain at all.
        if (!nrow(frame) || all(is.na(frame$SRAD)) || all(is.na(frame$RAIN))) next
        trimmed <- .weather_trim_latency(frame, period[2])
        complete <- tryCatch({
          weather_validate_daily_forcing(trimmed$data, period[1], trimmed$end, allow_temperature_inversion = TRUE)
          TRUE
        }, error = function(e) FALSE)
        if (!complete) next
        # Written at the coordinates of the station, where the observations are.
        .dwd_write_wth(trimmed$data, point$id, stations$lat[j], stations$lon[j], stations$elev[j], output_dir,
                       allow_temperature_inversion = TRUE)
        return(TRUE)
      }
      reason <- sprintf("no DWD station within %.0f km with data for %d-%d", max_station_km, start_year, end_year)
      record_provider_outcome(output_dir, point$id, "no_data", reason)
      stop(reason)
    }, error = function(e) {
      if (inherits(e, "dssat_connectivity_error")) stop(e)
      .log_point_failure(log_file, point$id, point$lat, point$lon, e)
      FALSE
    })
  }
  jobs <- lapply(seq_len(nrow(points)), function(k) as.list(points[k, ]))
  written <- sum(unlist(.provider_map(jobs, write_point, min(as.integer(n_cores), 4L))))
  message(sprintf("\nDWD processing complete: %d/%d points written to '%s'.\n", written, nrow(points), output_dir))
}
