# File: weather_openmeteo.R
# ---------------------------------------------------------------------------
# Open-Meteo Historical Weather (ERA5-Seamless reanalysis) -> DSSAT .WTH.
#
# WHY THIS SOURCE: truly GLOBAL daily coverage (Europe, Asia, Africa, Oceania,
# South America) from 1940 onward, NO API KEY, no registration. Complements
# DAYMET (North America) and GRIDMET (US). ERA5-Seamless preserves ERA5-Land
# temperature/humidity while supplying the complete forcing record DSSAT needs.
#
# API:     https://open-meteo.com/en/docs/historical-weather-api
# License: ERA5 data is CC-BY 4.0 (Copernicus/ECMWF) — cite when publishing.
#
# Same argument signature as process_weather_nasapower() — a drop-in source.
# ---------------------------------------------------------------------------

# Log-wind-profile factor: 10 m -> 2 m wind (FAO-56), ~0.748.
.OMET_WIND_10M_TO_2M <- 0.748

.openmeteo_daily_to_weather <- function(daily) {
  required_api <- c(
    "shortwave_radiation_sum", "temperature_2m_max", "temperature_2m_min",
    "precipitation_sum", "wind_speed_10m_mean", "dew_point_2m_mean",
    "relative_humidity_2m_mean"
  )
  missing_api <- setdiff(required_api, names(daily))
  empty_api <- required_api[vapply(required_api, function(nm) {
    nm %in% names(daily) && all(is.na(daily[[nm]]))
  }, logical(1))]
  if (length(missing_api) || length(empty_api)) {
    details <- c(
      if (length(missing_api)) paste0("missing columns: ", paste(missing_api, collapse = ", ")),
      if (length(empty_api)) paste0("all-null columns: ", paste(empty_api, collapse = ", "))
    )
    stop("Open-Meteo did not return complete daily DSSAT weather (",
         paste(details, collapse = "; "), ").")
  }

  dts <- as.Date(daily$time)
  weather_data <- data.frame(
    YEAR = lubridate::year(dts),
    MM   = lubridate::month(dts),
    DOY  = lubridate::yday(dts),
    SRAD = daily$shortwave_radiation_sum,
    TMAX = daily$temperature_2m_max,
    TMIN = daily$temperature_2m_min,
    RAIN = daily$precipitation_sum,
    WIND = daily$wind_speed_10m_mean * .OMET_WIND_10M_TO_2M,
    TDEW = daily$dew_point_2m_mean,
    RH2M = daily$relative_humidity_2m_mean
  )
  weather_data$DATE <- sprintf("%d%03d", weather_data$YEAR, weather_data$DOY)
  num_cols <- c("SRAD", "TMAX", "TMIN", "RAIN", "WIND", "TDEW", "RH2M")
  weather_data[num_cols] <- lapply(weather_data[num_cols],
                                   function(x) ifelse(is.na(x), -99, x))
  weather_data
}

# Daily archive of one point. Waits for hourly and minutely request limits; a daily or
# monthly limit, or a service that stays unreachable, stops the run (finished files are
# kept). `options` holds the settings read once by process_weather_openmeteo().
.openmeteo_fetch <- function(lat, lon, start, end, options, sleep = Sys.sleep) {
  failures <- waits <- 0L
  give_up <- function(...) stop(structure(
    list(message = paste0(...), call = NULL), class = c("dssat_connectivity_error", "error", "condition")))
  repeat {
    response <- tryCatch(
      .http_get(options$url, query = list(
                  latitude = lat, longitude = lon, start_date = as.character(start), end_date = as.character(end),
                  daily = options$variables, windspeed_unit = "ms",
                  # ERA5-Seamless uses ERA5-Land for temperature/humidity and ERA5 for
                  # forcing variables needed by a complete DSSAT WTH.
                  models = options$model, timezone = options$timezone), httr::timeout(180)),
      error = function(e) e)
    if (inherits(response, "error")) {
      status <- NA; reason <- conditionMessage(response)
    } else {
      status <- httr::status_code(response)
      body <- httr::content(response, as = "text", encoding = "UTF-8")
      if (status == 200L) {
        daily <- tryCatch(jsonlite::fromJSON(body)$daily, error = function(e) NULL)
        if (!length(daily$time)) stop("No data returned from Open-Meteo.")
        return(daily)
      }
      reason <- tryCatch(as.character(jsonlite::fromJSON(body)$reason), error = function(e) character())
      if (!length(reason)) reason <- substr(body, 1, 250)
      reason <- paste0("HTTP ", status, ": ", reason)
    }
    if (status %in% 429L) {
      # A long period counts as many requests (36 years of daily data as several hundred),
      # so the free service reaches its daily limit after a few points.
      if (grepl("daily|monthly", reason, ignore.case = TRUE))
        give_up("Open-Meteo: ", reason, " Finished files are kept; run again later to continue.")
      waits <- waits + 1L
      if (waits >= options$max_attempts) give_up("Open-Meteo request limit still exceeded")
      seconds <- if (grepl("hour", reason, ignore.case = TRUE)) options$hourly_sleep else options$minutely_sleep
      message(sprintf("Open-Meteo request limit reached; waiting %.0f s", seconds))
    } else {
      failures <- failures + 1L
      if (failures >= options$retries) {
        if (.provider_transient(structure(list(message = reason, http_status = if (is.na(status)) NULL else status))))  give_up("Open-Meteo fetch failed: ", reason)
        stop("Open-Meteo fetch failed: ", reason)
      }
      seconds <- options$backoff * failures
    }
    sleep(seconds)
  }
}

process_weather_openmeteo <- function(shapefile, start_year, end_year, output_dir,
                                      id_col, lat_col, lon_col, n_cores, log_file) {
  provider_prepare_output(output_dir, "process_weather_openmeteo")
  number <- function(key, default, minimum = 0) {
    value <- .cropmodeldata_config_number(paste0("weather.openmeteo.", key), default)
    if (is.na(value) || value < minimum) default else value
  }
  text <- function(key, default) as.character(.cropmodeldata_config_get(paste0("weather.openmeteo.", key), default))
  options <- list(
    url = text("archive_url", "https://archive-api.open-meteo.com/v1/archive"),
    model = text("model", "era5_seamless"),
    # Day boundaries: local time at the point, unless configured otherwise.
    timezone = text("timezone", "auto"),
    variables = paste(c("temperature_2m_max", "temperature_2m_min", "precipitation_sum",
                        "shortwave_radiation_sum", "wind_speed_10m_mean", "dew_point_2m_mean",
                        "relative_humidity_2m_mean"), collapse = ","),
    max_attempts = number("max_attempts", 12, 1), retries = number("fetch_retries", 4, 1),
    backoff = number("fetch_backoff_seconds", 5),
    minutely_sleep = number("minutely_limit_sleep_seconds", 75, 1),
    hourly_sleep = number("hourly_limit_sleep_seconds", 3700, 1))
  request_delay <- number("request_delay_seconds", 20)
  period <- .published_period(start_year, end_year, number("archive_lag_days", 6))
  message(sprintf("--- Starting Open-Meteo (%s) Download (Years: %d-%d) ---",
                  options$model, start_year, end_year))
  if (n_cores > 1)
    message(sprintf("Open-Meteo limits requests; using 1 download stream instead of %d.", n_cores))

  # Reuse a file only if it was written with the same day boundary.
  current <- function(path, start, end) {
    file.exists(path) &&
      grepl(sprintf("days: %s)", options$timezone), readLines(path, n = 1L, warn = FALSE), fixed = TRUE) &&
      is_wth_valid(path, start_date = start, end_date = end, required_columns = c("SRAD", "TMAX", "TMIN", "RAIN"))
  }
  points <- .pending_points(shapefile, id_col, lat_col, lon_col, output_dir, period[1], period[2], current)
  for (i in seq_len(nrow(points))) {
    started <- Sys.time()
    tryCatch({
      weather <- .openmeteo_daily_to_weather(
        .openmeteo_fetch(points$lat[i], points$lon[i], period[1], period[2], options))
      weather_validate_daily_forcing(weather, period[1], period[2], allow_temperature_inversion = TRUE)
      weather_write_wth(weather, points$id[i], points$lat[i], points$lon[i], output_dir, insi = "OMET",
                        allow_temperature_inversion = TRUE,
                        title = sprintf("OPEN-METEO ERA5-SEAMLESS (Point ID: %s; days: %s)",
                                        points$id[i], options$timezone))
    }, error = function(e) {
      if (inherits(e, "dssat_connectivity_error")) stop(e)
      .log_point_failure(log_file, points$id[i], points$lat[i], points$lon[i], e)
    })
    if (i < nrow(points))
      Sys.sleep(max(0, request_delay - as.numeric(difftime(Sys.time(), started, units = "secs"))))
  }
  message(sprintf("\nOpen-Meteo processing complete. Check the '%s' directory.\n", output_dir))
}
