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

process_weather_openmeteo <- function(shapefile, start_year, end_year, output_dir,
                                      id_col, lat_col, lon_col, n_cores, log_file) {
  provider_prepare_output(output_dir, "process_weather_openmeteo")

  start_date_str <- paste0(start_year, "-01-01")
  current_year <- lubridate::year(Sys.Date())
  if (end_year >= current_year) {
    end_date_str <- as.character(Sys.Date() - 6)  # ERA5 archive lags ~5 days
    message(sprintf("End year is current/future. Fetching data up to: %s", end_date_str))
  } else {
    end_date_str <- paste0(end_year, "-12-31")
  }

  daily_vars <- paste(c("temperature_2m_max", "temperature_2m_min",
                        "precipitation_sum", "shortwave_radiation_sum",
                        "wind_speed_10m_mean", "dew_point_2m_mean",
                        "relative_humidity_2m_mean"), collapse = ",")
  openmeteo_model <- as.character(.cropmodeldata_config_get(
    "weather.openmeteo.model",
    "era5_seamless"
  ))
  # Day boundaries: local time at the point, unless configured otherwise.
  openmeteo_timezone <- as.character(.cropmodeldata_config_get("weather.openmeteo.timezone", "auto"))
  message(sprintf("--- Starting Open-Meteo (%s) Download (Years: %d-%d) ---",
                  openmeteo_model, start_year, end_year))

  if (n_cores > 1) {
    message(sprintf(
      "Open-Meteo is rate-limited; using 1 weather core instead of %d to avoid 429 failures.",
      n_cores
    ))
    n_cores <- 1L
  }
  request_delay <- .cropmodeldata_config_number(
    "weather.openmeteo.request_delay_seconds",
    20
  )
  if (is.na(request_delay) || request_delay < 0) request_delay <- 20
  minutely_sleep <- .cropmodeldata_config_number(
    "weather.openmeteo.minutely_limit_sleep_seconds",
    75
  )
  if (is.na(minutely_sleep) || minutely_sleep < 1) minutely_sleep <- 75
  hourly_sleep <- .cropmodeldata_config_number(
    "weather.openmeteo.hourly_limit_sleep_seconds",
    3700
  )
  if (is.na(hourly_sleep) || hourly_sleep < 1) hourly_sleep <- 3700
  max_attempts <- as.integer(.cropmodeldata_config_number(
    "weather.openmeteo.max_attempts",
    12
  ))
  if (is.na(max_attempts) || max_attempts < 1L) max_attempts <- 12L
  archive_url <- .cropmodeldata_config_get(
    "weather.openmeteo.archive_url",
    "https://archive-api.open-meteo.com/v1/archive"
  )

  # Open-Meteo is deliberately rate-limited to one request stream above. Keep
  # that stream in-process instead of creating a one-worker PSOCK cluster. In
  # addition to avoiding needless process overhead, this makes injected HTTP
  # clients and test mocks apply to the code that actually sends the request.
  message("Running Open-Meteo sequentially in the current R process.")

  # Extract coordinates and IDs robustly
  coords_list <- .extract_coords(shapefile, id_col, lat_col, lon_col)
  ids <- coords_list$ids
  lats <- coords_list$lats
  lons <- coords_list$lons

  invisible(lapply(seq_len(nrow(shapefile)), function(i) {

    latitude  <- lats[i]
    longitude <- lons[i]
    point_id  <- ids[i]
    output_file <- file.path(output_dir, sprintf("%s.WTH", point_id))

    # Reuse a file only if it was written with the same day boundary.
    same_days <- file.exists(output_file) &&
      grepl(sprintf("days: %s)", openmeteo_timezone), readLines(output_file, n = 1L, warn = FALSE), fixed = TRUE)
    if (same_days && is_wth_valid(output_file, start_date=start_date_str, end_date=end_date_str, required_columns=c("SRAD", "TMAX", "TMIN", "RAIN"))) return(NULL)

    tryCatch({
      if (request_delay > 0 && i > 1) Sys.sleep(request_delay)

      # --- Fetch with back-off that respects Open-Meteo's rate-limit messages ---
      resp <- NULL
      last_status <- NA_integer_
      last_reason <- NA_character_
      for (attempt in seq_len(max_attempts)) {
        r <- httr::GET(archive_url,
                       query = list(latitude = latitude, longitude = longitude,
                                    start_date = start_date_str, end_date = end_date_str,
                                    daily = daily_vars, windspeed_unit = "ms",
                                    # ERA5-Seamless uses ERA5-Land for
                                    # temperature/humidity and ERA5 for forcing
                                    # variables needed by a complete DSSAT WTH.
                                    models = openmeteo_model,
                                    timezone = openmeteo_timezone),
                       httr::timeout(180))
        last_status <- httr::status_code(r)
        body_txt <- httr::content(r, as = "text", encoding = "UTF-8")
        if (last_status == 200) {
          resp <- r
          break
        }

        last_reason <- tryCatch({
          parsed <- jsonlite::fromJSON(body_txt)
          if (!is.null(parsed$reason)) as.character(parsed$reason) else substr(body_txt, 1, 250)
        }, error = function(e) substr(body_txt, 1, 250))

        wait_seconds <- 10 * attempt
        if (last_status == 429 && grepl("hour", last_reason, ignore.case = TRUE)) {
          wait_seconds <- hourly_sleep
        } else if (last_status == 429 && grepl("minute", last_reason, ignore.case = TRUE)) {
          wait_seconds <- minutely_sleep
        }
        retry_message <- sprintf(
          "Open-Meteo %s attempt %d/%d returned HTTP %s: %s; waiting %.0f sec",
          point_id, attempt, max_attempts, last_status, last_reason, wait_seconds
        )
        cat(retry_message, "\n")
        write(retry_message, file = log_file, append = TRUE)
        Sys.sleep(wait_seconds)
      }
      if (is.null(resp)) {
        stop(sprintf("Open-Meteo request failed after %d attempt(s). Last HTTP %s: %s",
                     max_attempts, last_status, last_reason))
      }

      d     <- jsonlite::fromJSON(httr::content(resp, as = "text", encoding = "UTF-8"))
      daily <- d$daily
      if (is.null(daily) || length(daily$time) == 0) stop("No data returned from Open-Meteo.")

      weather_data <- .openmeteo_daily_to_weather(daily)

      weather_validate_daily_forcing(weather_data, start_date_str, end_date_str, allow_temperature_inversion = TRUE)
      weather_data$TAVG <- (weather_data$TMAX + weather_data$TMIN) / 2
      ta <- .wth_tav_amp(weather_data$YEAR, weather_data$MM, weather_data$TAVG)
      tav <- ta[["tav"]]; amp <- ta[["amp"]]

      wth_header <- sprintf(
        "$WEATHER DATA: OPEN-METEO ERA5-SEAMLESS (Point ID: %s; days: %s)\n%s\n@  DATE  SRAD  TMAX  TMIN  RAIN  TDEW  RH2M  WIND",
        point_id, openmeteo_timezone, .format_wth_station("OMET", latitude, longitude, NULL, tav, amp, 2.0, 2.0))

      # Shared formatting preserves the DSSAT separator and checks width.

      weather_lines <- with(weather_data, sprintf(
        "%7s%s%s%s%s%s%s%s",
        DATE, .format_wth_value(SRAD), .format_wth_value(TMAX), .format_wth_value(TMIN),
        .format_wth_value(RAIN), .format_wth_value(TDEW), .format_wth_value(RH2M), .format_wth_value(.weather_wind_run(WIND))))
      weather_lines <- gsub("-99.0", "  -99", weather_lines, fixed = TRUE)

      weather_atomic_write(c(wth_header, weather_lines), output_file)

    }, error = function(e) {
      error_message <- sprintf(
        "\n--- ERROR on task %d ---\nFailed point ID: %s\nCoords: Lat %.3f, Lon %.3f\nError: %s\n",
        i, point_id, latitude, longitude, conditionMessage(e))
      cat(error_message)
      write(error_message, file = log_file, append = TRUE)
    })
  }))

  message(sprintf("\nOpen-Meteo processing complete. Check the '%s' directory.\n", output_dir))
}
